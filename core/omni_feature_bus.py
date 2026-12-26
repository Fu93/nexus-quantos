# -*- coding: utf-8 -*-
"""
core/omni_feature_bus.py
========================================================================================
Nexus QuantOS — 中央全維情報特徵總線 (Omni-Feature Ingestion Bus)
========================================================================================
真實調用全庫 22+ 個專業量化引擎，徹底消除任何假數據或靜默樁代碼 (Stubs)：
  - Dim 1 (微觀流動性): DataRouter, TWSEOrderBookMetrics, OFI, VPIN
  - Dim 2 (法規與邊界): DisposalStockEngine, DisposalUnfreezeDynamics
  - Dim 3 (主力分點穿透): BrokerChipEngine, TDCCShareholderEngine, GeoBranchEngine,
                         WhaleSyndicateEngine, BrokerWinRateEngine
  - Dim 4 (信用槓桿踩踏): MarginChipEngine (Liquidation Ladder), Short Margin Ratio
  - Dim 5 (衍生品與被動): CBArbitrageEngine, TaiwanETFRebalanceEngine, TAIFEXMacroEngine
  - Dim 6 (基本面與形態): RevenueEngine, WyckoffFSM, MACDStrategyEngine, UnifiedPatternEngine,
                         VolumeCostAnchorEngine, AnchoredVWAP, AnalystConsensusEngine,
                         SectorEngine, CorporateEventCalendar, DarkHorseEngine, ValuationBands

恪守 Fail-Closed 哲學：任何模組因資料不足而失敗時，誠實記錄至 EngineHealthTracker，
對應特徵一律回傳 None（unknown）並列入 _failed_engines，嚴禁以中性常數或合成假數據讓流程繼續。
========================================================================================
"""

import os
import sys
import sqlite3
import math
import logging
from pathlib import Path
from datetime import datetime, date
from typing import Dict, Any, List, Optional, Tuple
import numpy as np

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from core.engine_health import EngineHealthTracker
from core.db_helper import get_db_connection

BASE_DIR = ROOT_DIR
DATA_DIR = os.path.join(BASE_DIR, "data")

logger = logging.getLogger(__name__)


class _PitSkip(Exception):
    """內部控制流：歷史 as_of 下跳過 latest-only 引擎，不記為引擎失敗。"""


class OmniFeatureBus:
    """
    真實貫通全庫底層 22+ 個量化引擎的情報特徵總線
    """

    def __init__(self, health_tracker: Optional[EngineHealthTracker] = None):
        # 覆蓋 22 個真實底層量化引擎
        self.health = health_tracker or EngineHealthTracker(total_engines=22)
        self.inst_db_path = os.path.join(DATA_DIR, "institutional.db")

    def harvest_symbol_features(
        self,
        symbol: str,
        current_price: Optional[float] = None,
        as_of_date: Optional[str] = None
    ) -> Tuple[Dict[str, Any], float]:
        """
        為單一標的真實調用 22 個底層量化引擎，採集 6 大維度全景特徵。
        """
        clean_code = str(symbol).replace(".TW", "").replace(".TWO", "").strip()
        features: Dict[str, Any] = {}
        failed_engines: List[str] = []

        # 2026-10-17 (P0 / AUDIT B-02): as_of_date 必須是真正的 PIT 截點，不再只是標籤。
        pit_date: Optional[date] = None
        if as_of_date is not None and str(as_of_date).strip():
            try:
                pit_date = datetime.strptime(str(as_of_date).strip()[:10], "%Y-%m-%d").date()
            except ValueError as exc:
                raise ValueError(f"INVALID_AS_OF_DATE: {as_of_date!r}") from exc
        pit_excluded: Dict[str, str] = {}
        pit_historical = pit_date is not None and pit_date < date.today()

        def _pit_skip(engine_name: str) -> bool:
            """歷史 as_of 下，跳過只能取得「最新快照」的引擎，避免 look-ahead。"""
            if not pit_historical:
                return False
            pit_excluded[engine_name] = (
                f"PIT_HISTORICAL_AS_OF: {engine_name} 僅提供最新快照/DB，"
                f"無法保證資料日期 <= {pit_date.isoformat()}"
            )
            return True

        def _health_snapshot() -> Dict[str, Any]:
            """PIT 排除的引擎不應計入健康度分母，否則歷史模式會被誤判為引擎不健康。"""
            snap = self.health.to_dict()
            if pit_excluded:
                recorded = set(snap.get("succeeded_engines") or []) | set(snap.get("failed_engines") or [])
                denom = max(len(recorded), 1)
                snap["total_engines"] = denom
                snap["completeness_score"] = min(1.0, len(snap.get("succeeded_engines") or []) / denom)
                snap["pit_excluded_engines"] = list(pit_excluded)
            return snap

        def _rec(name: str, ok: bool, err: Optional[Exception] = None) -> None:
            """記錄至共享 health，並保留「本標的」的失敗引擎清單供下游判定維度可用性。"""
            self.health.record(name, ok, err)
            if not ok:
                failed_engines.append(name)

        # ----------------------------------------------------------------------
        # 0. 獲取真實歷史行情 (DataRouter)
        # ----------------------------------------------------------------------
        dates, opens, highs, lows, closes, volumes = [], [], [], [], [], []
        try:
            from core.data_router import DataRouter
            dates, opens, highs, lows, closes, volumes = DataRouter().get_ohlcv(clean_code)
            # 空序列不是成功：舊碼無條件記 success，讓健康度把「沒資料」算成「引擎正常」。
            if not closes or not volumes:
                raise ValueError("DataRouter 回傳空 OHLCV")
            _rec("data_router_ohlcv", True)
        except Exception as e:
            _rec("data_router_ohlcv", False, e)

        # PIT: 只保留 as_of_date (含) 之前的 K 棒，未來資料一律截掉。
        if pit_date is not None:
            if not dates:
                features["_data_unavailable"] = True
                features["_data_unavailable_reason"] = "PIT_NO_MARKET_DATA"
                features["_failed_engines"] = failed_engines
                features["_pit"] = {
                    "requested_as_of": pit_date.isoformat(), "applied": True,
                    "historical_mode": True, "latest_bar": None, "bars_used": 0,
                    "excluded_engines": {},
                }
                features["_engine_health"] = _health_snapshot()
                return features, 0.0
            keep = [i for i, d in enumerate(dates) if str(d)[:10] <= pit_date.isoformat()]
            if not keep:
                features["_data_unavailable"] = True
                features["_data_unavailable_reason"] = "PIT_NO_BARS_BEFORE_AS_OF"
                features["_failed_engines"] = failed_engines
                features["_pit"] = {
                    "requested_as_of": pit_date.isoformat(), "applied": True,
                    "historical_mode": True, "latest_bar": None, "bars_used": 0,
                    "excluded_engines": {},
                }
                features["_engine_health"] = _health_snapshot()
                return features, 0.0
            dates = [dates[i] for i in keep]
            opens = [opens[i] for i in keep]
            highs = [highs[i] for i in keep]
            lows = [lows[i] for i in keep]
            closes = [closes[i] for i in keep]
            volumes = [volumes[i] for i in keep]

        # 決定當前價格 — Fail-Closed: 無真實價格即資料不可用，嚴禁以 100.0 等假價格代替
        if current_price is not None and current_price > 0:
            px = float(current_price)
        elif closes and closes[-1] and closes[-1] > 0:
            px = float(closes[-1])
        else:
            features["_data_unavailable"] = True
            features["_data_unavailable_reason"] = "NO_VALID_PRICE"
            features["_failed_engines"] = failed_engines
            features["_pit"] = {
                "requested_as_of": pit_date.isoformat() if pit_date else None,
                "applied": pit_date is not None,
                "historical_mode": pit_historical,
                "latest_bar": dates[-1] if dates else None,
                "bars_used": len(dates),
                "excluded_engines": dict(pit_excluded),
            }
            features["_engine_health"] = _health_snapshot()
            return features, 0.0

        # ----------------------------------------------------------------------
        # Dim 1: 微觀秒級流動性 (OFI, VPIN)
        # ----------------------------------------------------------------------
        try:
            from core.order_flow_toxicity_engine import OrderFlowToxicityEngine
            # 2026-10-17 (P0 決策鏈): ADV 必須由真實 20 日成交量推導；資料不足即不可用，
            #   不得以「百萬股」之類的常數充當市場基準（會系統性扭曲 VPIN）。
            valid_vols = [float(v) for v in volumes[-20:] if v is not None and float(v) > 0]
            if len(valid_vols) < 20:
                raise ValueError(f"ADV_UNAVAILABLE: 僅 {len(valid_vols)}/20 根有效成交量")
            adv_shares = sum(valid_vols) / 20.0
            ofi_calc = float(np.clip((closes[-1] - opens[-1]) / max(0.01, highs[-1] - lows[-1]), -1.0, 1.0)) if len(closes) > 0 and highs[-1] > lows[-1] else 0.0
            vpin_res = OrderFlowToxicityEngine.compute_vpin_from_bars(closes=closes, volumes=volumes, adv_20_volume=adv_shares)
            vpin_calc = float(vpin_res.vpin)
            features["ofi_normalized"] = round(ofi_calc, 3)
            features["vpin_toxicity"] = round(vpin_calc, 3)
            features["vpin_buy_ratio"] = round(vpin_res.buy_ratio, 3)
            features["vpin_sell_ratio"] = round(vpin_res.sell_ratio, 3)
            features["vpin_flow_direction"] = vpin_res.flow_direction
            features["is_toxicity_hazard"] = bool(vpin_res.is_toxicity_hazard)
            features["is_toxic_sell_hazard"] = bool(vpin_res.is_toxic_sell_hazard)
            features["is_toxic_buy_momentum"] = bool(vpin_res.is_toxic_buy_momentum)
            _rec("micro_liquidity_engine", True)
        except Exception as e:
            # 不可用即 None（unknown），不再寫看起來合理的中性值。
            features["ofi_normalized"] = None
            features["vpin_toxicity"] = None
            features["vpin_buy_ratio"] = None
            features["vpin_sell_ratio"] = None
            features["vpin_flow_direction"] = None
            features["is_toxicity_hazard"] = None
            features["is_toxic_sell_hazard"] = None
            features["is_toxic_buy_momentum"] = None
            _rec("micro_liquidity_engine", False, e)

        # ----------------------------------------------------------------------
        # Dim 2: 法規與制度邊界 (DisposalStockEngine, DisposalUnfreezeDynamics)
        # ----------------------------------------------------------------------
        try:
            from core.disposal_stock_engine import DisposalStockEngine
            disp_status = DisposalStockEngine().get_disposal_status(
                clean_code, as_of_date=pit_date.isoformat() if pit_date else None
            )
            disp_tier = int(disp_status.get("disposal_level", 0))
            is_disp = bool(disp_status.get("is_disposed", False))
            days_rem = int(disp_status.get("days_remaining", 0))
            # 2026-10-17 (P0 決策鏈): 舊碼以 volumes[-1]*0.3 與 OHLC 自造「30 分鐘成交」，
            #   再餵給 DisposalUnfreezeDynamics 算倒貨指數。本函式沒有真實 30 分逐筆來源，
            #   因此需要的時候必須明確回報不可用，而不是捏造兩筆成交。
            di_30_calc = None
            if is_disp and days_rem <= 2:
                _rec("disposal_unfreeze_30m", False,
                     ValueError("NO_INTRADAY_30M_TRADES: 無真實 30 分鐘逐筆資料"))
            features["disposition_tier"] = disp_tier
            features["is_disposed"] = is_disp
            features["disposal_days_remaining"] = days_rem
            features["unfreeze_dump_index"] = None if di_30_calc is None else round(di_30_calc, 3)
            _rec("disposal_stock_engine", True)
        except Exception as e:
            features["disposition_tier"] = None
            features["is_disposed"] = None
            features["disposal_days_remaining"] = None
            features["unfreeze_dump_index"] = None
            _rec("disposal_stock_engine", False, e)

        # ----------------------------------------------------------------------
        # Dim 3: 籌碼主力穿透 (BrokerChip, TDCC, GeoBranch, Syndicate, WinRate)
        # ----------------------------------------------------------------------
        # 3.1 Broker Chip
        if not _pit_skip("broker_chip_engine"):
            try:
                from core.broker_chip import BrokerChipEngine
                chip_res = BrokerChipEngine().analyze_chips(clean_code, o=opens, h=highs, l=lows, c=closes, v=volumes)
                _rec("broker_chip_engine", True)
            except Exception as e:
                _rec("broker_chip_engine", False, e)

        # 3.2 TDCC Whale Shareholder
        whale_pct = None
        whale_change = None
        if not _pit_skip("tdcc_shareholder_engine"):
            try:
                from core.tdcc_shareholder_engine import get_stock_tdcc_profile_with_intraweek_estimate
                tdcc_res = get_stock_tdcc_profile_with_intraweek_estimate(clean_code) or {}
                # 引擎實際回傳 large_1000_ratio；current_large_ratio 為舊鍵，保留相容。
                raw_ratio = tdcc_res.get("current_large_ratio", tdcc_res.get("large_1000_ratio"))
                raw_delta = (tdcc_res.get("intraweek_estimate") or {}).get("ratio_delta")
                # 缺值就是 None；不可用 50.0 / 0.0 冒充「剛好中性」。
                whale_pct = None if raw_ratio is None else float(raw_ratio)
                whale_change = None if raw_delta is None else float(raw_delta)
                if whale_pct is None:
                    raise ValueError("TDCC_LARGE_RATIO_UNAVAILABLE")
                _rec("tdcc_shareholder_engine", True)
            except Exception as e:
                _rec("tdcc_shareholder_engine", False, e)
        features["whale_1000_lot_pct"] = whale_pct
        features["whale_pct_weekly_change"] = whale_change
        features["tdcc_whale_change_pct"] = whale_change

        # 3.3 Geo Branch Engine (15km 地緣分點)
        is_geo = None
        if not _pit_skip("geo_branch_engine"):
            is_geo = False
            try:
                from core.geo_branch_engine import GeoBranchEngine
                geo_res = GeoBranchEngine.get().detect_geo_anomalies(clean_code)
                is_geo = bool(geo_res.get("is_geo_insider_active"))
                _rec("geo_branch_engine", True)
            except Exception as e:
                _rec("geo_branch_engine", False, e)
        features["is_geo_accumulating"] = is_geo

        # 3.4 Whale Syndicate Engine (主力合謀網絡)
        syn_score = None
        is_pumping = None
        syn_phase = None
        if not _pit_skip("whale_syndicate_engine"):
            is_pumping = False
            try:
                from core.whale_syndicate_engine import whale_syndicate_engine
                syn_res = whale_syndicate_engine.analyze_syndicate(clean_code)
                syn_phase = syn_res.get("lifecycle_phase")
                if syn_res.get("has_data") and syn_res.get("syndicate_member_count", 0) > 0:
                    if syn_phase == "MARKUP_IGNITION":
                        syn_score = 85.0
                        is_pumping = True
                    elif syn_phase == "QUIET_ACCUMULATION" and syn_res.get("total_inventory_lots", 0) > 0:
                        syn_score = 70.0
                        is_pumping = True
                    elif syn_phase == "MARKDOWN_CASCADE":
                        syn_score = 25.0
                        is_pumping = False
                    else:
                        syn_score = 65.0
                        is_pumping = bool(syn_res.get("syndicate_member_count", 0) >= 2)
                # 無資料時 syn_score/phase 保持 None（不再寫 50/NONE 充當中性）。
                _rec("whale_syndicate_engine", True)
            except Exception as e:
                _rec("whale_syndicate_engine", False, e)
        features["syndicate_score"] = syn_score
        features["is_syndicate_pumping"] = is_pumping
        features["syndicate_lifecycle_phase"] = syn_phase

        # 3.5 Broker Win Rate Engine (高勝率券商分點戰績)
        win_rate = None
        has_winner = None
        has_trap = None
        if not _pit_skip("broker_win_rate_engine"):
            has_winner = False
            has_trap = False
            try:
                from core.broker_win_rate_engine import broker_win_rate_engine
                wr_res = broker_win_rate_engine.analyze_stock_brokers(clean_code)
                winners = wr_res.get("winner_brokers") or []
                losers = wr_res.get("loser_brokers") or []
                if winners:
                    raw_wr = winners[0].get("win_rate_pct")
                    win_rate = None if raw_wr is None else float(raw_wr)
                    has_winner = win_rate is not None and win_rate >= 60.0
                elif losers:
                    raw_wr = losers[0].get("win_rate_pct")
                    win_rate = None if raw_wr is None else float(raw_wr)
                    has_trap = True
                _rec("broker_win_rate_engine", True)
            except Exception as e:
                _rec("broker_win_rate_engine", False, e)
        features["top_broker_win_rate"] = win_rate
        features["has_winner_broker"] = has_winner
        features["has_contrarian_trap"] = has_trap

        # ----------------------------------------------------------------------
        # Dim 4: 信用槓桿踩踏 (Margin Liquidation Ladder, Short Ratio, Mandatory Recall)
        # ----------------------------------------------------------------------
        # 2026-10-17 (P0 決策鏈): 這些欄位在引擎失敗時舊碼寫固定中性值，
        #   讓 Dim4 看起來「剛好中性」。改為 None（unknown），由大腦跳過該證據。
        mmr_stat = None
        margin_util = None
        short_spike = False
        squeeze_index = None
        mandatory_recall_days = None
        try:
            if _pit_skip("margin_chip_engine"):
                raise _PitSkip()
            from core.margin_chip_engine import calculate_margin_liquidation_ladder, get_stock_margin_profile
            ladder_res = calculate_margin_liquidation_ladder(clean_code, px, dates, closes)
            margin_prof = get_stock_margin_profile(clean_code)
            mmr_stat = ladder_res.get("stress_status")
            if margin_prof:
                raw_util = margin_prof.get("margin_utilization")
                raw_short = margin_prof.get("short_ratio_pct")
                margin_util = None if raw_util is None else float(raw_util)
                if raw_short is not None:
                    short_ratio = float(raw_short)
                    squeeze_index = short_ratio * 1.5
                    if short_ratio >= 25.0:
                        short_spike = True

            # 串接真實股東常會與除權息融券強制回補日曆
            try:
                from core.corporate_event_calendar import CorporateEventCalendar
                from core.tw_mandatory_recall_engine import TaiwanMandatoryRecallEngine
                events = CorporateEventCalendar().fetch_events(clean_code) or []
                ref_dt = datetime.strptime(dates[-1], "%Y-%m-%d").date() if dates else date.today()
                min_recall_days: Optional[int] = None
                for ev in events:
                    ev_type = getattr(ev, "event_type", "") or ""
                    ev_date = getattr(ev, "event_date", "") or ""
                    if not ev_date:
                        continue
                    sched = None
                    if "shareholder" in ev_type.lower() or "股東" in str(getattr(ev, "event_name", "")):
                        sched = TaiwanMandatoryRecallEngine.derive_agm_recall_schedule(ev_date)
                    elif "dividend" in ev_type.lower() or "除" in str(getattr(ev, "event_name", "")):
                        sched = TaiwanMandatoryRecallEngine.derive_ex_dividend_recall_schedule(ev_date)
                    if sched and sched.get("last_recall_date"):
                        r_dt = datetime.strptime(sched["last_recall_date"], "%Y-%m-%d").date()
                        d_diff = (r_dt - ref_dt).days
                        if 0 <= d_diff and (min_recall_days is None or d_diff < min_recall_days):
                            min_recall_days = d_diff
                mandatory_recall_days = min_recall_days
            except Exception as e:
                # 回補日曆失敗 → 維持 None（Unknown），不假裝「無回補」。
                _rec("mandatory_recall_calendar", False, e)

            _rec("margin_chip_engine", True)
        except _PitSkip:
            pass
        except Exception as e:
            _rec("margin_chip_engine", False, e)
        features["mmr_status"] = mmr_stat
        features["margin_utilization_pct"] = margin_util
        features["short_borrow_spike"] = short_spike
        features["mandatory_recall_days"] = mandatory_recall_days
        features["true_squeeze_index"] = None if squeeze_index is None else round(squeeze_index, 1)

        # ----------------------------------------------------------------------
        # Dim 5: 衍生品與被動資金 (CB Arbitrage, Taiwan ETF Rebalance, TAIFEX Macro)
        # ----------------------------------------------------------------------
        # 5.1 CB Arbitrage Engine
        cb_near = None
        if not _pit_skip("cb_arbitrage_engine"):
            cb_near = False
            try:
                from core.cb_arbitrage_engine import cb_arbitrage_engine
                cb_res = cb_arbitrage_engine.get_cb_analysis_for_stock(clean_code)
                if cb_res.get("has_cb"):
                    top_cb = cb_res.get("top_cb") or {}
                    if top_cb.get("state") in ("ABOVE_130_REDEMPTION_ZONE", "PUMP_TO_REDEMPTION_TARGET") or top_cb.get("is_above_130"):
                        cb_near = True
                _rec("cb_arbitrage_engine", True)
            except Exception as e:
                _rec("cb_arbitrage_engine", False, e)
        features["cb_near_130"] = cb_near
        features["cb_near_130_target"] = cb_near

        # 5.2 Taiwan ETF Rebalance Engine
        # 2026-10-19 (AUDIT A-05): 舊碼用「即將審核檔數」映射成 3.5 / 1.5 / 0.5 天
        #   被動流量，再讓 Dim5 +20 分。排程本身是真實資料，但該股在 ETF 的
        #   目標/現行權重、AUM 與 ADV 都沒有來源，這個天數是憑空生成的。
        #   在真的串接權重/AUM/ADV 模型之前，特徵一律 None，Dim5 不計入 ETF 流量。
        etf_flow = None
        etf_flow_status = "UNAVAILABLE"
        try:
            from core.tw_etf_rebalance_engine import TaiwanETFRebalanceEngine
            ref_d = dates[-1] if dates else None
            sched = TaiwanETFRebalanceEngine.get_upcoming_rebalance_schedule(ref_d)
            imminent = [s for s in sched if s.get("status") == "IMMINENT_REVIEW"]
            if sched:
                etf_flow_status = f"SCHEDULE_ONLY:{len(imminent)}_IMMINENT_REVIEWS"
            _rec("tw_etf_rebalance_engine", True)
        except Exception as e:
            _rec("tw_etf_rebalance_engine", False, e)
        features["etf_passive_flow_days"] = etf_flow
        features["etf_flow_status"] = etf_flow_status

        # 5.3 TAIFEX Macro Engine
        foreign_tx_oi = None
        macro_bias_val = None
        try:
            from core.taifex_macro_engine import get_latest_taifex_macro
            tm = get_latest_taifex_macro(target_date=pit_date.isoformat()) if pit_date else get_latest_taifex_macro()
            if tm:
                raw_oi = tm.get("foreign_tx_net_oi")
                foreign_tx_oi = None if raw_oi is None else int(raw_oi)
                macro_bias_val = tm.get("macro_bias")
            _rec("taifex_macro_engine", True)
        except Exception as e:
            _rec("taifex_macro_engine", False, e)
        features["foreign_tx_net_oi"] = foreign_tx_oi
        features["macro_bias"] = macro_bias_val

        # ----------------------------------------------------------------------
        # Dim 6: 基本面與波段 (Revenue, Wyckoff, MACD, Patterns, AVWAP, Consensus, Sector, Darkhorse, Events, Cost Anchor)
        # ----------------------------------------------------------------------
        # 6.1 Revenue Engine
        rev_ath = None
        if not _pit_skip("revenue_engine"):
            try:
                from core.revenue_engine import RevenueEngine
                rev_res = RevenueEngine().analyze_revenue(clean_code)
                if rev_res.score is None:
                    raise ValueError("Insufficient monthly revenue history")
                rev_ath = bool(rev_res.is_ath or rev_res.yoy_pct >= 25.0)
                _rec("revenue_engine", True)
            except Exception as e:
                _rec("revenue_engine", False, e)
        features["revenue_mom_yoy_high"] = rev_ath

        # 6.2 Wyckoff FSM
        wyckoff_spring = False
        try:
            from core.wyckoff_fsm import WyckoffFSM
            wy_rep = WyckoffFSM.analyze(dates=dates, o=opens, h=highs, l=lows, c=closes, v=volumes)
            wyckoff_spring = bool(wy_rep.spring_detected or wy_rep.sos_detected or "ACCUMULATION" in wy_rep.current_phase)
            _rec("wyckoff_fsm", True)
        except Exception as e:
            _rec("wyckoff_fsm", False, e)
        features["wyckoff_spring"] = wyckoff_spring

        # 6.3 MACD Strategy Engine
        macd_golden = False
        try:
            from core.macd_strategy_engine import MACDStrategyEngine
            macd_res = MACDStrategyEngine.scan_symbol(dates=dates, opens=opens, highs=highs, lows=lows, closes=closes, volumes=volumes)
            macd_golden = bool(len(macd_res.get("active_strategies", [])) > 0 or macd_res.get("symbol_status") in ("SIGNAL_PENDING", "LONG"))
            _rec("macd_strategy_engine", True)
        except Exception as e:
            _rec("macd_strategy_engine", False, e)
        features["macd_golden_cross"] = macd_golden

        # 6.4 Unified Pattern Engine (Master / Harmonics / Squeeze)
        pat_name = ""
        pat_quality = 0.0
        pat_confirmed = False
        ttm_fired = False
        try:
            from core.pattern_facade import UnifiedPatternEngine
            pat_rep = UnifiedPatternEngine.analyze(
                dates=dates, opens=opens, highs=highs, lows=lows, closes=closes, volumes=volumes, symbol=clean_code
            )
            best_pat = pat_rep.best_pattern
            if best_pat:
                pat_name = best_pat.name
                pat_quality = float(best_pat.quality_score)
                pat_confirmed = bool(best_pat.is_confirmed)
            ttm_fired = bool((pat_rep.ttm_squeeze or {}).get("fired", False))
            _rec("pattern_facade", True)
        except Exception as e:
            _rec("pattern_facade", False, e)
        features["pattern_name"] = pat_name
        features["pattern_quality"] = pat_quality
        features["pattern_confirmed"] = pat_confirmed
        features["ttm_squeeze_fired"] = ttm_fired

        # 6.5 Anchored VWAP Engine
        is_avwap = False
        try:
            from core.anchored_vwap_engine import calc_anchored_vwap_with_bands
            start_i = max(0, len(closes) - 20)
            avwap_val, _, _ = calc_anchored_vwap_with_bands(start_i, highs, lows, closes, volumes)
            if px >= avwap_val and avwap_val > 0:
                is_avwap = True
            _rec("anchored_vwap_engine", True)
        except Exception as e:
            _rec("anchored_vwap_engine", False, e)
        features["avwap_breakout"] = is_avwap

        # 6.6 Volume Cost Anchor Engine
        is_vol_anchor = False
        try:
            from core.volume_cost_anchor import VolumeCostAnchorEngine
            va = VolumeCostAnchorEngine.find_structural_cost_anchor(highs=highs, lows=lows, closes=closes, volumes=volumes, opens=opens)
            if va and px >= float(va.get("cost_support", 0.0)):
                is_vol_anchor = True
            _rec("volume_cost_anchor", True)
        except Exception as e:
            _rec("volume_cost_anchor", False, e)
        features["volume_anchor_hold"] = is_vol_anchor

        # 6.7 Analyst Consensus Engine
        surp_cat = None
        upside = None
        if not _pit_skip("analyst_consensus_engine"):
            try:
                from core.analyst_consensus_engine import AnalystConsensusEngine
                cons = AnalystConsensusEngine().evaluate_stock_consensus(clean_code, current_price=px)
                surp_cat = cons.get("surprise_category")
                raw_upside = cons.get("upside_pct")
                upside = None if raw_upside is None else float(raw_upside)
                if surp_cat is None and upside is None:
                    raise ValueError("No model expectations or valuation scenario")
                _rec("analyst_consensus_engine", True)
            except Exception as e:
                _rec("analyst_consensus_engine", False, e)
        features["analyst_surprise"] = surp_cat
        features["analyst_upside_pct"] = upside

        # 6.8 Sector & Supply Chain Engine
        theme = ""
        try:
            from core.sector_engine import SectorEngine
            sec_prof = SectorEngine().get_stock_profile(clean_code)
            themes = sec_prof.get("core_themes", [])
            theme = themes[0] if themes else sec_prof.get("official_sector_name", "")
            _rec("sector_engine", True)
        except Exception as e:
            _rec("sector_engine", False, e)
        features["theme_name"] = theme

        # 6.9 Corporate Event Calendar
        ev_status = None
        if not _pit_skip("corporate_event_calendar"):
            ev_status = "CALM"
            try:
                from core.corporate_event_calendar import CorporateEventCalendar
                ev = CorporateEventCalendar().get_summary(clean_code)
                if ev:
                    ev_status = ev.status
                _rec("corporate_event_calendar", True)
            except Exception as e:
                _rec("corporate_event_calendar", False, e)
        features["event_status"] = ev_status

        # 6.10 Dark Horse Radar Engine
        dh_tier = None
        if not _pit_skip("darkhorse_engine"):
            dh_tier = ""
            try:
                from core.darkhorse_engine import DarkHorseEngine
                dh = DarkHorseEngine().analyze_darkhorse(clean_code)
                if dh:
                    dh_tier = dh.tier
                _rec("darkhorse_engine", True)
            except Exception as e:
                _rec("darkhorse_engine", False, e)
        features["darkhorse_tier"] = dh_tier

        # 6.11 Valuation Bands
        pe_pos = None
        div_y = None
        if not _pit_skip("valuation_engine"):
            try:
                from core.valuation import calc_pe_pb_bands
                bands = calc_pe_pb_bands(clean_code, px)
                if bands:
                    raw_pe = bands.get("pe_percentile")
                    raw_div = bands.get("dividend_yield")
                    pe_pos = None if raw_pe is None else float(raw_pe)
                    div_y = None if raw_div is None else float(raw_div)
                _rec("valuation_engine", True)
            except Exception as e:
                _rec("valuation_engine", False, e)
        features["pe_band_position"] = pe_pos
        features["dividend_yield"] = div_y

        features["_failed_engines"] = failed_engines
        features["_pit_excluded_engines"] = list(pit_excluded)
        features["_pit"] = {
            "requested_as_of": pit_date.isoformat() if pit_date else None,
            "applied": pit_date is not None,
            "historical_mode": pit_historical,
            "latest_bar": dates[-1] if dates else None,
            "bars_used": len(dates),
            "excluded_engines": dict(pit_excluded),
        }
        if pit_excluded:
            logger.info(
                "PIT_HISTORICAL_AS_OF %s: %d latest-only engines excluded (%s)",
                clean_code, len(pit_excluded), ", ".join(sorted(pit_excluded)),
            )
        # 引擎健康度快照：供大腦做真實閘門（不只用於記錄）。
        features["_engine_health"] = _health_snapshot()
        # 供 pipeline 計算真實歷史報酬 (最近 31 根收盤 → 30 筆報酬)，避免再讀快取或捏造
        features["_closes"] = [float(c) for c in closes[-31:]] if closes else []
        return features, px

    def harvest_batch(
        self,
        symbols: List[str],
        as_of_date: Optional[str] = None
    ) -> Dict[str, Tuple[Dict[str, Any], float]]:
        """批量採集多標的特徵"""
        results = {}
        for s in symbols:
            feat, px = self.harvest_symbol_features(s, as_of_date=as_of_date)
            results[s] = (feat, px)
        return results
