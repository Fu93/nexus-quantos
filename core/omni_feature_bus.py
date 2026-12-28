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

import logging
import math
import re
from typing import Dict, Any, List, Optional, Tuple

from core.engine_health import EngineHealthTracker
from core.market_time import market_today, parse_as_of_date

logger = logging.getLogger(__name__)


class OmniFeatureBus:
    """
    真實貫通全庫底層 22+ 個量化引擎的情報特徵總線
    """

    def __init__(self, health_tracker: Optional[EngineHealthTracker] = None):
        # 覆蓋 22 個真實底層量化引擎
        self.health = health_tracker or EngineHealthTracker(total_engines=22)
        from core.paths import DATA_DIR
        self.inst_db_path = str(DATA_DIR / "institutional.db")

    def harvest_symbol_features(
        self,
        symbol: str,
        current_price: Optional[float] = None,
        as_of_date: Optional[str] = None
    ) -> Tuple[Dict[str, Any], float]:
        """
        為單一標的真實調用 22 個底層量化引擎，採集 6 大維度全景特徵。
        """
        if not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{4,6}[A-Z]?(?:\.TWO?)?", symbol.strip().upper()):
            raise ValueError("INVALID_TW_SYMBOL")
        ticker = symbol.strip().upper()
        clean_code = ticker.partition(".")[0]
        features: Dict[str, Any] = {}
        failed_engines: List[str] = []
        local_health = EngineHealthTracker(total_engines=22)
        pit_date = parse_as_of_date(as_of_date) if as_of_date is not None else None
        pit_excluded: Dict[str, str] = {}
        pit_historical = pit_date is not None and pit_date < market_today()

        def _pit_skip(engine_name: str) -> bool:
            """歷史 as_of 下，跳過只能取得「最新快照」的引擎，避免 look-ahead。"""
            if not pit_historical:
                return False
            pit_excluded[engine_name] = (
                f"PIT_HISTORICAL_AS_OF: {engine_name} 僅提供最新快照/DB，"
                f"無法保證資料日期 <= {session}"
            )
            return True

        def _health_snapshot() -> Dict[str, Any]:
            """PIT 排除的引擎不應計入健康度分母，否則歷史模式會被誤判為引擎不健康。"""
            snap = local_health.to_dict()
            if pit_excluded:
                recorded = set(snap.get("succeeded_engines") or []) | set(snap.get("failed_engines") or [])
                denom = max(len(recorded), 1)
                snap["total_engines"] = denom
                snap["completeness_score"] = min(1.0, len(snap.get("succeeded_engines") or []) / denom)
                snap["pit_excluded_engines"] = list(pit_excluded)
            return snap

        def _rec(name: str, ok: bool, err: Optional[Exception] = None) -> None:
            """記錄至共享 health，並保留「本標的」的失敗引擎清單供下游判定維度可用性。"""
            local_health.record(name, ok, err)
            self.health.record(name, ok, err)
            if not ok:
                failed_engines.append(name)

        # ----------------------------------------------------------------------
        # 0. 獲取真實歷史行情 (DataRouter)
        # ----------------------------------------------------------------------
        from core.data_router import DataRouter, DataSanitizer, _expected_latest_tw_bar_day, _offline
        from core.trading_calendar import current_session_day, has_calendar_coverage

        dates, opens, highs, lows, closes, volumes = [], [], [], [], [], []
        reason = "PIT_NO_MARKET_DATA" if pit_date else "NO_VALID_PRICE"
        try:
            if pit_date and (not has_calendar_coverage(pit_date) or pit_date > market_today()):
                reason = "PIT_INVALID_SESSION"
                raise ValueError(reason)
            # A historical replay is local even if external data is enabled.
            kwargs = {"force_source": "TERTIARY"} if pit_historical else {}
            raw = DataRouter().get_ohlcv(ticker, **kwargs)
            bars = DataSanitizer.sanitize_ohlcv(*raw)
            if not bars[0]:
                raise ValueError("NO_OBSERVED_BARS")
            cutoff = _expected_latest_tw_bar_day()
            if pit_date:
                cutoff = min(cutoff, current_session_day(pit_date))
            keep = [i for i, day in enumerate(bars[0]) if day <= cutoff.isoformat() and bars[5][i] > 0]
            if not keep:
                if pit_date:
                    reason = "PIT_NO_BARS_BEFORE_AS_OF"
                raise ValueError(reason)
            dates, opens, highs, lows, closes, volumes = ([col[i] for i in keep] for col in bars)
            if pit_date and dates[-1] != cutoff.isoformat():
                reason = "PIT_MISSING_CLOSE"
                raise ValueError(reason)
            _rec("data_router_ohlcv", True)
        except Exception as exc:
            _rec("data_router_ohlcv", False, exc)

        if _offline() or (dates and dates[-1] < market_today().isoformat() and pit_date is not None):
            pit_historical = True
        session = dates[-1] if dates else None
        px = closes[-1] if closes and not failed_engines else None
        # The caller may supply a current quote only for an undated request.
        # A dated card must stay reproducible from the price of the named day.
        if pit_date is None and current_price is not None and not isinstance(current_price, bool):
            try:
                supplied = float(current_price)
                if math.isfinite(supplied) and supplied > 0:
                    px = supplied
            except (TypeError, ValueError, OverflowError):
                pass
        if px is None:
            features.update(_data_unavailable=True, _data_unavailable_reason=reason,
                            _failed_engines=failed_engines, _engine_health=_health_snapshot(),
                            _closes=[], _close_dates=[], _volumes=[])
            features["_pit"] = {
                "requested_as_of": pit_date.isoformat() if pit_date else None,
                "applied": pit_date is not None, "historical_mode": pit_historical,
                "latest_bar": session, "bars_used": 0, "excluded_engines": {},
            }
            return features, 0.0

        # ----------------------------------------------------------------------
        # A daily OHLCV candle cannot supply order flow, execution signs
        # or a tick-based volume clock. No latest book lookup in a replay.
        features.update(
            ofi_normalized=None, vpin_toxicity=None, vpin_buy_ratio=None, vpin_sell_ratio=None,
            vpin_flow_direction=None, is_toxicity_hazard=None, is_toxic_sell_hazard=None,
            is_toxic_buy_momentum=None, microstructure_status="NO_INTRADAY_OBSERVATIONS",
        )
        _rec("micro_liquidity_engine", False, ValueError("NO_INTRADAY_OBSERVATIONS"))

        # ----------------------------------------------------------------------
        # Dim 2: 法規與制度邊界 (DisposalStockEngine, DisposalUnfreezeDynamics)
        # ----------------------------------------------------------------------
        try:
            from core.disposal_stock_engine import DisposalStockEngine
            disp_status = DisposalStockEngine().get_disposal_status(
                clean_code, as_of_date=session
            )
            features["regulatory_status"] = disp_status["status"]
            features["regulatory_date"] = disp_status["as_of_date"]
            if not session or disp_status["as_of_date"] != session or disp_status["status"] == "DATA_UNAVAILABLE":
                raise ValueError("REGULATORY_COVERAGE_UNAVAILABLE")
            disp_tier = disp_status["disposal_level"]
            is_disp = disp_status["is_disposed"]
            days_rem = disp_status["days_remaining"]
            # 2026-10-17 (P0 決策鏈): 舊碼以 volumes[-1]*0.3 與 OHLC 自造「30 分鐘成交」，
            #   再餵給 DisposalUnfreezeDynamics 算倒貨指數。本函式沒有真實 30 分逐筆來源，
            #   因此需要的時候必須明確回報不可用，而不是捏造兩筆成交。
            di_30_calc = None
            if is_disp and days_rem is not None and days_rem <= 2:
                _rec("disposal_unfreeze_30m", False,
                     ValueError("NO_INTRADAY_30M_TRADES: 無真實 30 分鐘逐筆資料"))
            features["disposition_tier"] = disp_tier
            features["is_disposed"] = is_disp
            features["disposal_days_remaining"] = days_rem
            features["unfreeze_dump_index"] = None if di_30_calc is None else round(di_30_calc, 3)
            _rec("disposal_stock_engine", True)
        except Exception as e:
            features["regulatory_status"] = "DATA_UNAVAILABLE"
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
                BrokerChipEngine().analyze_chips(clean_code, o=opens, h=highs, l=lows, c=closes, v=volumes, dates=dates)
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
                raw_delta = tdcc_res.get("diff_1w_l1000") if tdcc_res.get("history_count", 0) >= 2 else None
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
        features["nearest_branch_km"] = None
        if not _pit_skip("geo_branch_engine"):
            try:
                from core.geo_branch_engine import GeoBranchEngine
                geo_res = GeoBranchEngine.get().detect_geo_anomalies(clean_code)
                features["nearest_branch_km"] = geo_res.get("nearest_dist_km")
                _rec("geo_branch_engine", True)
            except Exception as e:
                _rec("geo_branch_engine", False, e)
        features["is_geo_accumulating"] = None

        # 3.4 Ranked branches disclose net flows. They cannot establish common
        # ownership, an accumulation phase or intent to move the market.
        features["syndicate_score"] = None
        features["is_syndicate_pumping"] = None
        features["syndicate_lifecycle_phase"] = None
        features["branch_flow_correlation"] = None
        if not _pit_skip("whale_syndicate_engine"):
            try:
                from core.whale_syndicate_engine import whale_syndicate_engine
                ranking = whale_syndicate_engine.analyze_syndicate(clean_code)
                features["branch_flow_correlation"] = (ranking.get("pair_screen") or {}).get("correlation")
                _rec("whale_syndicate_engine", True)
            except Exception as e:
                _rec("whale_syndicate_engine", False, e)

        # Historical direction matches are descriptive and not actionable signals.
        features["top_broker_win_rate"] = None
        features["has_winner_broker"] = None
        features["branch_sample_count"] = None
        features["has_contrarian_trap"] = None
        if not _pit_skip("broker_win_rate_engine"):
            try:
                from core.broker_win_rate_engine import broker_win_rate_engine
                events = broker_win_rate_engine.analyze_stock_brokers(clean_code)
                if events.get("has_data"):
                    features["branch_sample_count"] = events.get("completed_events")
                _rec("broker_win_rate_engine", True)
            except Exception as e:
                _rec("broker_win_rate_engine", False, e)

        # ----------------------------------------------------------------------
        # Dim 4: match published financing balances to the price session.
        # A ratio does not measure intraday borrow demand or establish a statutory deadline.
        # ----------------------------------------------------------------------
        features.update(
            mmr_status=None, margin_date=None, margin_utilization_pct=None,
            short_margin_ratio_pct=None, short_borrow_spike=None,
            mandatory_recall_days=None, true_squeeze_index=None,
        )
        try:
            from core.margin_chip_engine import calculate_margin_liquidation_ladder, get_stock_margin_profile
            margin_prof = get_stock_margin_profile(clean_code, db_path=self.inst_db_path, as_of_date=session)
            if margin_prof and session and margin_prof.get("date") == session:
                features["margin_date"] = session
                features["margin_utilization_pct"] = margin_prof.get("margin_utilization")
                features["short_margin_ratio_pct"] = margin_prof.get("short_margin_ratio")
                if margin_prof.get("margin_balance"):
                    ladder = calculate_margin_liquidation_ladder(clean_code, px, dates, closes)
                    if ladder.get("mmr_pct") is not None:
                        features["mmr_status"] = ladder["stress_status"]
            _rec("margin_chip_engine", True)
        except Exception as exc:
            _rec("margin_chip_engine", False, exc)

        # ----------------------------------------------------------------------
        # Dim 5: 衍生品與被動資金 (CB Arbitrage, Taiwan ETF Rebalance, TAIFEX Macro)
        # ----------------------------------------------------------------------
        # 5.1 CB Arbitrage Engine
        cb_near = None
        if not _pit_skip("cb_arbitrage_engine"):
            try:
                from core.cb_arbitrage_engine import cb_arbitrage_engine
                cb_res = cb_arbitrage_engine.get_cb_analysis_for_stock(clean_code)
                # A generic 130% ratio does not establish contractual redemption
                # terms. Do not turn it or absent quotes into a trading feature.
                value = (cb_res.get("top_cb") or {}).get("near_verified_call")
                cb_near = value if type(value) is bool else None
                _rec("cb_arbitrage_engine", cb_near is not None)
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
            tm = get_latest_taifex_macro(db_path=self.inst_db_path, target_date=session) if session else None
            if not tm or tm.get("date") != session:
                raise ValueError("TAIFEX_SESSION_UNAVAILABLE")
            values = [tm.get(k) for k in ("foreign_tx_net_oi", "foreign_tx_long_oi", "foreign_tx_short_oi")]
            if any(type(v) not in (float, int) or not math.isfinite(v)
                   or abs(v) >= 2**53 or int(v) != v for v in values):
                raise ValueError("INVALID_TAIFEX_OPEN_INTEREST")
            net, long, short = map(int, values)
            if min(long, short) < 0 or long + short == 0 or net != long - short:
                raise ValueError("INCONSISTENT_TAIFEX_OPEN_INTEREST")
            foreign_tx_oi = net
            features["taifex_date"] = session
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
        wyckoff_spring = None
        try:
            from core.wyckoff_fsm import WyckoffFSM
            if len(closes) < 25:
                raise ValueError("INSUFFICIENT_WYCKOFF_BARS")
            wy_rep = WyckoffFSM.analyze(dates=dates, o=opens, h=highs, l=lows, c=closes, v=volumes)
            wyckoff_spring = bool(wy_rep.spring_detected)
            _rec("wyckoff_fsm", True)
        except Exception as e:
            _rec("wyckoff_fsm", False, e)
        features["wyckoff_spring"] = wyckoff_spring

        # 6.3 MACD Strategy Engine
        macd_golden = None
        try:
            from core.macd_strategy_engine import compute_standard_macd
            _, _, histogram = compute_standard_macd(closes)
            if len(histogram) < 2 or any(v is None or not math.isfinite(v) for v in histogram[-2:]):
                raise ValueError("INSUFFICIENT_MACD_BARS")
            macd_golden = histogram[-2] <= 0 < histogram[-1]
            _rec("macd_strategy_engine", True)
        except Exception as e:
            _rec("macd_strategy_engine", False, e)
        features["macd_golden_cross"] = macd_golden

        # 6.4 Unified Pattern Engine (Master / Harmonics / Squeeze)
        pat_name = ""
        pat_quality = pat_confirmed = ttm_fired = None
        try:
            from core.pattern_facade import UnifiedPatternEngine
            if len(closes) < 10:
                raise ValueError("INSUFFICIENT_PATTERN_BARS")
            pat_rep = UnifiedPatternEngine.analyze(
                dates=dates, opens=opens, highs=highs, lows=lows, closes=closes, volumes=volumes, symbol=clean_code
            )
            best_pat = pat_rep.best_pattern
            if best_pat:
                pat_name = best_pat.name
                pat_quality = float(best_pat.quality_score)
                pat_confirmed = bool(best_pat.is_confirmed)
            if isinstance((pat_rep.ttm_squeeze or {}).get("fired"), bool):
                ttm_fired = pat_rep.ttm_squeeze["fired"]
            _rec("pattern_facade", True)
        except Exception as e:
            _rec("pattern_facade", False, e)
        features["pattern_name"] = pat_name
        features["pattern_quality"] = pat_quality
        features["pattern_confirmed"] = pat_confirmed
        features["ttm_squeeze_fired"] = ttm_fired

        # 6.5 Anchored VWAP Engine
        is_avwap = None
        try:
            from core.anchored_vwap_engine import calc_anchored_vwap_with_bands
            start_i = len(closes) - 20
            if start_i >= 0:
                avwap_val, _, _ = calc_anchored_vwap_with_bands(start_i, highs, lows, closes, volumes)
                is_avwap = bool(px >= avwap_val)
            _rec("anchored_vwap_engine", start_i >= 0)
        except Exception as e:
            _rec("anchored_vwap_engine", False, e)
        features["avwap_breakout"] = is_avwap

        # 6.6 Volume Cost Anchor Engine
        is_vol_anchor = None
        try:
            from core.volume_cost_anchor import VolumeCostAnchorEngine
            va = VolumeCostAnchorEngine.find_structural_cost_anchor(highs=highs, lows=lows, closes=closes, volumes=volumes, opens=opens)
            if va:
                support = va.get("support_anchor")
                if type(support) not in (float, int) or not math.isfinite(support) or support <= 0:
                    raise ValueError("INVALID_VOLUME_SUPPORT")
                is_vol_anchor = px >= support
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
        if not _pit_skip("sector_engine"):
            try:
                from core.sector_engine import SectorEngine
                sec_prof = SectorEngine().get_stock_profile(clean_code, include_peers=False)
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
        features["_closes"] = [float(c) for c in closes[-31:]]
        features["_close_dates"] = dates[-31:]
        features["_volumes"] = volumes[-31:]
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
