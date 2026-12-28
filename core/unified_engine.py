# =============================================================================
# Nexus QuantOS — Unified Asset Decision Engine (Authoritative Python Source)
# =============================================================================
# Multi-dimensional asset analyzer combining technical structure, harmonic/chart
# patterns, valuation models, institutional chip flows, and regime-adaptive
# dynamic weighting under strict fail-closed semantics.
# =============================================================================
"""
core/unified_engine.py
全資產高階決策引擎 (Unified Asset Decision Engine)
統合 SMC, 估值, 法人籌碼, 諧波形態, 基本面與風控
"""

import json
import math
import os
import sys
from typing import Dict, Any, List, Optional
from .signals import DecisionCard, MarketType, MarketRegime, SignalDirection
from .engine_health import EngineHealthTracker
from .signal_lifecycle import SignalLifecycleEngine
from .decision_policy import (
    card_plan, dated_quarter_series, fundamental_score, mask_execution, observed_score, roe_points, valid_regime_weights,
)

#: 已接受健康度追蹤的子引擎階段。
#: 2026-10-10 接線(核心孤兒模組研究 O-5): engine_health.py 完整可用卻零呼叫，
#:   且曾在 2026-09-26 被接入本檔後於重構中掉線。此處僅做「觀測」接線：
#:   記錄階段成敗並隨卡片輸出完整度快照，**不改變任何決策結果**。
#:   自動降級閘門（should_downgrade → action="觀望"）屬行為變更，需獨立授權後再加。
#:   注意：total_engines 必須等於實際儀表化的階段數，否則完整度分數永遠偏低，
#:   會讓任何未來的閘門無條件觸發。故此處以 len() 由清單本身推導。
_INSTRUMENTED_STAGES = (
    # 2026-10-21 擴建(靜默失效 BUILD): 原本只追蹤 4 個階段，其餘 44 個
    #   `except Exception: pass` 在卡片上完全不可見。下列每一項都對應一個實際的
    #   `_record_stage("<name>", ...)` 呼叫；分母由清單長度推導，不再另外宣告。
    # 台股資料與符號
    "symbol_master",
    "dividend_calendar",
    "volume_profile",
    "corporate_events",
    "anchored_vwap",
    "market_microstructure",
    "advanced_indicators",
    "atr",
    # 台股五大支柱
    "revenue_engine",
    "fscore_engine",
    "roe_series",
    "cyclical_detection",
    "eps_history",
    "chip_margin_stress",
    "chip_short_squeeze",
    "chip_resonance",
    "chip_tdcc_crosscheck",
    "cost_resonance",
    "inst_flow_plugin",
    "backtest_divergence",
    "candle_reversal_tw",
    "master_patterns",
    # 台股風控與計畫
    "market_regime",
    "regime_sizing",
    "regulatory_guardrail",
    "market_breadth",
    "taifex_macro",
    "entry_zone_engine",
    "tick_alignment",
    "lifecycle",
    "trailing_stop_tw",
    "trailing_stop_display_tw",
    # 加密貨幣
    "crypto_hourly_ohlcv",
    "crypto_market_regime",
    "crypto_mtf",
    "crypto_structure",
    "crypto_candle_reversal",
    "crypto_continuation",
    "crypto_harmonic",
    "trailing_stop_crypto",
)

#: 體制/風控讀取失敗時採用的風險倍率。
#: 2026-10-21 修復(靜默失效 BUILD): 舊碼在 detect_regime() 拋錯時 `pass`，於是
#:   regime_mult 停在 1.0 且標籤寫著「大盤常態多頭」—— 一次失敗的讀取被呈現為
#:   「大盤多頭、全額定倉」。此處沿用本檔既有的「未知 ≠ 無風險」政策（法說會二元
#:   事件同為 0.33x），讀不到體制時一律降檔並揭露原因。
UNKNOWN_RISK_MULTIPLIER = 0.33


def evaluate_regime_sizing(
    confidence_score: float, *, as_of_date: Optional[str] = None,
    empirical_win_rate: Optional[float] = None, empirical_rr: Optional[float] = None,
) -> Dict[str, Any]:
    """Separate a descriptive score, a dated market state and measured outcomes."""
    try:
        from .regime_sizing_engine import RegimeSizingEngine

        engine = RegimeSizingEngine(allow_network_heal=as_of_date is None)
        state = engine.detect_regime(as_of_date) if as_of_date is not None else engine.detect_regime()
        observed = getattr(state, "as_of_date", None)
        if state.regime_name == "UNKNOWN_REGIME":
            raise ValueError(state.rationale)
        if as_of_date is not None and observed != as_of_date:
            raise ValueError(f"大盤日期 {observed} 與分析日 {as_of_date} 不符")
        mult = state.risk_multiplier
        if not math.isfinite(mult) or mult < 0 or mult > 1:
            raise ValueError("大盤倍率無效")
        label = f"{state.regime_name} ({mult}x)"
        kelly = engine.calculate_fractional_kelly_multiplier(
            confidence_score=confidence_score, empirical_win_rate=empirical_win_rate, empirical_rr=empirical_rr,
        )
        if state.is_circuit_breaker:
            mult = 0.0
        elif kelly["kelly_risk_multiplier"] is not None:
            mult = round(mult * kelly["kelly_risk_multiplier"], 2)
            label += f" [{kelly['label']}]"
        return {
            "risk_multiplier": mult, "label": label, "as_of_date": observed,
            "regime_name": state.regime_name, "is_circuit_breaker": bool(state.is_circuit_breaker),
            "kelly": kelly, "ok": True, "reason": None,
            "market_pause": getattr(state, "pause", None) if state.is_circuit_breaker else None,
        }
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        return {
            "risk_multiplier": UNKNOWN_RISK_MULTIPLIER, "label": f"大盤體制不可用（{reason}）",
            "regime_name": "UNKNOWN_REGIME", "as_of_date": None, "is_circuit_breaker": False,
            "kelly": None, "ok": False, "reason": reason,
        }


def classify_regulatory_risk(check_result=None, error: Optional[BaseException] = None) -> Dict[str, Any]:
    """把處置/注意股票查詢結果（或例外）轉成風控指令。

    2026-10-21 (靜默失效 BUILD): 舊碼在查詢拋錯時 `pass`，於是「清單讀不到」與
    「查無任何限制」完全同形，決策卡照樣建議 ACTIVE 開倉。此處的契約：
      DATA_UNAVAILABLE ⇒ block_new_entries=True 且 cap=0.0（fail closed）。
    """
    if error is not None:
        reason = f"{type(error).__name__}: {error}"
        return {"status": "DATA_UNAVAILABLE", "block_new_entries": True, "cap": 0.0,
                "is_disposition": False, "reason": reason}
    if not isinstance(check_result, dict):
        return {"status": "DATA_UNAVAILABLE", "block_new_entries": True, "cap": 0.0,
                "is_disposition": False, "reason": "check_regulatory_risk() 無回傳值"}
    status = check_result.get("status")
    if status == "DISPOSITION":
        return {"status": "DISPOSITION", "block_new_entries": True, "cap": 0.0,
                "is_disposition": True, "reason": None}
    if status == "WARNING":
        return {"status": "WARNING", "block_new_entries": False, "cap": 0.5,
                "is_disposition": False, "reason": None}
    if status in ("OK", "NORMAL", "UNRESTRICTED") and not check_result.get("is_disqualified"):
        return {"status": "UNRESTRICTED", "block_new_entries": False, "cap": None,
                "is_disposition": False, "reason": None}
    return {"status": "DATA_UNAVAILABLE", "block_new_entries": True, "cap": 0.0,
            "is_disposition": False, "reason": check_result.get("reason") or f"無法確認法規狀態 ({status!r})"}


def _taipei_now():
    """台北牆鐘時間 (naive datetime)；tzdata 不可用時回退固定 UTC+8（台灣無日光節約）。"""
    import datetime as _dt
    try:
        from zoneinfo import ZoneInfo
        return _dt.datetime.now(ZoneInfo("Asia/Taipei")).replace(tzinfo=None)
    except Exception:
        try:
            return (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(hours=8)).replace(tzinfo=None)
        except Exception:
            return _dt.datetime.now()


def tw_session_tag(now_tpe=None):
    """依台北時間 + 交易日曆回傳 (session_tag, chips_time_tag)。

    2026-10-17 修復(獨立探針 probe_failclosed): 原碼寫死在 UnifiedAssetEngine.analyze
    內，以機器本地時鐘 `datetime.datetime.now()` 字串比較 "09:00"/"13:30" 且只看
    weekday() ——
      (1) 非台北時區機器會把台北早盤標成盤後（倫敦 03:00）、盤後標成盤中；
      (2) 國定休市日（config/trading_calendar.json 的 extra_holidays）若是平日，
          仍會被標成「盤中即時交易」，讓決策卡的時態標籤說謊。
    抽出為純函式以便獨立驗證（analyze 全路徑需完整網路管線，測試無法觸達）。
    """
    now_tpe = now_tpe or _taipei_now()
    hour_min = now_tpe.strftime("%H:%M")
    try:
        from .trading_calendar import is_trading_day
        is_trading = is_trading_day(now_tpe.date())
    except Exception:
        is_trading = now_tpe.weekday() < 5
    if is_trading and "09:00" <= hour_min <= "13:30":
        return f"盤中即時交易 [{hour_min}]", " (T-1 盤後籌碼錨定)"
    if is_trading and "13:30" < hour_min < "18:30":
        return f"盤後等待分點明細 [{hour_min}]", " (T-1 盤後籌碼錨定)"
    return f"盤後籌碼完整審計 [{hour_min}]", " (T日 最新主力鎖碼)"


def _observed_industry_breadth(profile, detail, as_of):
    from core.sector_engine import observed_industry_breadth
    return observed_industry_breadth(profile, detail, as_of)


def _screen_adjustment_gaps(zones, dates, closes, adjusted_days, adjusted, *, lookback):
    """A three-bar gap must not straddle a change in the adjustment basis."""
    from core.data_router import _adjusted_series

    reference = dict(zip(*_adjusted_series(adjusted_days, adjusted), strict=True))
    keys, values = _adjusted_series(dates, closes)
    ratios = [reference[day] / close for day, close in zip(keys[-lookback:], values[-lookback:], strict=True)]
    # Small quoting and floating-point differences are not corporate events.
    changes = {i for i in range(1, len(ratios)) if abs(ratios[i] / ratios[i-1] - 1) > .0025}
    retained = []
    for zone in zones:
        i = zone["formed_idx"]  # relative to the input lookback window
        if not 2 <= i < len(ratios):
            raise ValueError("Invalid gap offset")
        if i not in changes and i - 1 not in changes:
            retained.append(zone)
    return retained, {"status": "CHECKED", "excluded_gaps": len(zones) - len(retained),
                      "factor_changes": [keys[-len(ratios):][i] for i in sorted(changes)]}


class UnifiedAssetEngine:
    def __init__(self, code: str, market: Optional[MarketType] = None):
        clean = code.strip()
        if market is None:
            c_up = clean.upper()
            if c_up.endswith(("USDT", "BUSD", "USDC", "-USD")) or c_up in ("BTC", "ETH", "SOL", "BNB"):
                market = MarketType.CRYPTO_FUTURES
            else:
                market = MarketType.TW_STOCK
        self.requested_board = None
        if market == MarketType.TW_STOCK:
            clean = clean.upper()
            if clean.endswith((".TW", ".TWO")):
                clean, suffix = clean.rsplit(".", 1)
                self.requested_board = "." + suffix
        self.code = clean
        self.market = market
        # 引擎健康度追蹤器（單次決策生命週期內有效；不變更決策結果）
        self._health = EngineHealthTracker(total_engines=len(_INSTRUMENTED_STAGES))

    def _record_stage(self, stage: str, success: bool, error: Optional[Exception] = None) -> None:
        """
        記錄子引擎階段執行結果（觀測用）。

        刻意不吞例外、不改回傳值：呼叫端仍維持原本的降級行為，
        本方法只是把「靜默失敗」變成「可觀測的失敗」。
        """
        tracker = getattr(self, "_health", None)
        if tracker is not None:
            tracker.record(stage, success, error)

    def _health_snapshot(self) -> Dict[str, Any]:
        """回傳健康度快照（供 DecisionCard.raw_data 序列化）。"""
        tracker = getattr(self, "_health", None)
        if tracker is None:
            return {}
        snapshot = tracker.to_dict()
        crypto = self.market == MarketType.CRYPTO_FUTURES
        applicable = [
            stage for stage in _INSTRUMENTED_STAGES if stage != "inst_flow_plugin"
            and (stage.startswith("crypto_") or stage.endswith("_crypto")) == crypto
        ]
        good = [s for s in applicable if s in snapshot["succeeded_engines"]]
        snapshot["market_scope"] = {
            "market": self.market.value, "applicable": len(applicable), "succeeded": len(good),
            "unrecorded": [s for s in applicable if s not in snapshot["details"]],
            "failed": [s for s in applicable if s in snapshot["failed_engines"]],
            "ratio": len(good) / len(applicable) if applicable else None,
        }
        return snapshot

    def analyze(self) -> Optional[DecisionCard]:
        self._health = EngineHealthTracker(total_engines=len(_INSTRUMENTED_STAGES))
        if self.market == MarketType.TW_STOCK:
            return self._analyze_tw_stock()
        else:
            return self._analyze_crypto()

    def _analyze_tw_stock(self) -> Optional[DecisionCard]:
        import tw_technical as ta
        import structure_filter as sf
        import patterns as pt
        import advanced_indicators as adv
        from core import valuation as val
        import fetch_piotroski as fp
        import entryzone_v4 as ez
        import trailing_stop as ts
        import synth_decision as sd

        import re
        from core.board_registry import guess_board
        if not re.fullmatch(r"[0-9]{4,6}[A-Z]?", self.code):
            return None
        name_map_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "name_map.json")
        stock_name = ""
        board = None
        if os.path.exists(name_map_path):
            try:
                with open(name_map_path, "r", encoding="utf-8") as nf:
                    nmap = json.load(nf)
                if self.code in nmap:
                    stock_name = nmap[self.code].get("name", "")
                    board = nmap[self.code].get("board", None)
                self._record_stage("symbol_master", True)
            except Exception as e_symbol_master:
                self._record_stage("symbol_master", False, e_symbol_master)

        c, o, h, l, v, dates = None, None, None, None, None, None
        if board and board not in (".TW", ".TWO"):
            return None
        if self.requested_board and board and self.requested_board != board:
            return None
        board = self.requested_board or board
        boards_to_try = [board] if board else sorted((".TW", ".TWO"), key=lambda b: b != guess_board(self.code))
        for b_try in boards_to_try:
            try:
                sym = self.code + b_try
                dates, o, h, l, c, v = ta.fetch_ohlcv(sym)
                if c and len(c) >= 30:
                    board = b_try
                    break
            except Exception:
                continue

        if not c or len(c) < 30:
            return None

        from datetime import date
        from .tick_mesh import tw_tick_flags
        if not dates or any(series is None or len(series) != len(c) for series in (dates, o, h, l, v)):
            return None
        try:
            dates = [date.fromisoformat(str(day)).isoformat() for day in dates]
        except ValueError:
            return None
        if any(a >= b for a, b in zip(dates, dates[1:])):
            return None
        for opening, high, low, close, shares in zip(o, h, l, c, v, strict=True):
            if (not all(type(x) in (float, int) and math.isfinite(x) and x > 0
                        for x in (opening, high, low, close, shares))
                    or not low <= min(close, opening) <= max(close, opening) <= high
                    or int(shares) != shares or shares >= 2**53):
                return None
        is_etf = tw_tick_flags(self.code)["is_etf"]
        observed_bars = (h, l, c, v)
        price = c[-1]
        n = len(c)

        dimensions = []

        # ── A. 產業族群與三級供應鏈圖譜 (3-Tier Supply Chain & Sector Matrix) ──
        from .sector_engine import SectorEngine
        signal_date = str(dates[-1])[:10]
        sec_engine = SectorEngine(as_of=signal_date)
        prof = sec_engine.get_stock_profile(self.code, include_peers=False)
        if not stock_name and prof.get("name") and prof["name"] != self.code:
            stock_name = prof["name"]
        self._record_stage("symbol_master", bool(stock_name))
        sec_detail = sec_engine.analyze_sector(self.code)
        if sec_detail and sec_detail.get("date") != signal_date:
            sec_detail = None
        sec_score, sec_sub_formula = _observed_industry_breadth(prof, sec_detail, signal_date)
        industry = prof.get("sector_name") or "分類未收錄"
        recorded = prof.get("classification_date")
        stamp = (f"{prof['classification_period']} 月報，依 {recorded} 申報期限，可能含後續更正"
                 if prof.get("classification_period") else f"分類日期 {recorded}")
        sec_lines = [f"{industry}（{stamp}）" if recorded else industry, sec_sub_formula]
        if prof.get("node_detail"):
            sec_lines.append(prof["node_detail"])
        if prof.get("supply_chain_chain"):
            sec_lines.append(prof["supply_chain_chain"])
        dimensions.append({
            "name": "產業族群 (Sector)", "score": sec_score if sec_score is not None else "N/A",
            "desc": "\n    ↳ ".join(sec_lines),
        })
        # A later classification can describe the security but is unavailable
        # for historical sector-sensitive calculations.
        if recorded and recorded > signal_date:
            prof = {}
            sec_detail = None

        ts_res = {}
        try:
            ts_res = ts.trailing_stop(h, l, c, direction='long')
            self._record_stage("trailing_stop_tw", True)
        except Exception as e_trailing_stop_tw:
            self._record_stage("trailing_stop_tw", False, e_trailing_stop_tw)
        ce_val = ts_res.get('chandelier')
        st_val = ts_res.get('supertrend')


        from .technical_engine import TechnicalAnalysisEngine
        tech_engine = TechnicalAnalysisEngine()
        tech_res = tech_engine.analyze(o, h, l, c, v, supertrend=st_val, chandelier=ce_val)


        active_fvgs = sf.fvg_zone(h, l, c, lookback=120, need_active=True)

        # A factor change can indicate a split or distribution. Without
        # issuer records it cannot establish the amount of a cash dividend.
        gap_check = {"status": "UNAVAILABLE", "excluded_gaps": None}
        try:
            from core.data_router import DataRouter
            adjusted_days, adjusted = DataRouter().get_ohlcv_adj(
                self.code + board, range_="1y", expected_raw=(dates, c), local_only=True,
            )
            active_fvgs, gap_check = _screen_adjustment_gaps(
                active_fvgs, dates, c, adjusted_days, adjusted, lookback=120,
            )
            self._record_stage("dividend_calendar", True)
        except (OSError, RuntimeError, ValueError, TypeError, LookupError, ArithmeticError) as exc:
            self._record_stage("dividend_calendar", False, exc)
        bull_fvgs = [g for g in active_fvgs if g['side'] == 'bull']
        top_fvg = bull_fvgs[0] if bull_fvgs else None

        dimensions.append({
            'name': '趨勢動能與均線 (Trend & Momentum)',
            'score': int(tech_res.score_trend * 3.3333333333333335),
            'desc': f"{tech_res.trend_state}\n    ↳ 動能指標: {tech_res.adx_desc}",
        })
        dimensions.append({
            "name": "SMC 市場結構學 (Smart Money Concepts)",
            "score": int(tech_res.score_smc * (100.0 / 30.0)),
            "desc": tech_res.smc_desc
        })
        dimensions.append({
            "name": "VCP 波動與量能收斂 (Volatility Contraction)",
            "score": int(tech_res.score_vcp * (100.0 / 20.0)),
            "desc": tech_res.vcp_desc
        })

        # ── 成本密集區 (Volume Profile: POC 磁吸價 & 70% 價值區) ──
        vp_res = None
        poc_price = None
        try:
            import volume_profile as vp
            vp_res = vp.volume_profile(h, l, c, v, lookback=120)
            if vp_res and vp_res.get('poc'):
                poc_price = vp_res['poc']
                vah = vp_res['vah']
                val_p = vp_res['val']
                hvn_cnt = len(vp_res.get('hvn', []))
                lvn_cnt = len(vp_res.get('lvn', []))
                poc_dist = ((price - poc_price) / poc_price) * 100.0
                dimensions.append({
                    "name": "成交量分佈 (Volume Profile)",
                    "score": 85 if abs(poc_dist) <= 3.0 else (75 if price > poc_price else 60),
                    "desc": f"籌碼最大共識價 POC: {poc_price:.2f} (偏離 {poc_dist:+.1f}%) | 70% 價值區: [{val_p:.2f} ~ {vah:.2f}]\n    ↳ 結構分佈: 籌碼密集節點 (HVN) {hvn_cnt} 個 / 流動性真空帶 (LVN) {lvn_cnt} 個"
                })
            self._record_stage("volume_profile", True)
        except Exception as e_volume_profile:
            self._record_stage("volume_profile", False, e_volume_profile)

        # ── 企業重大事件與法說會日曆 (Corporate Action & Conference Calendar) ──
        now = _taipei_now()
        closed = SignalLifecycleEngine.last_closed_session(now)
        event_summary = None
        try:
            from .corporate_event_calendar import CorporateEventCalendar
            if os.getenv("QUANTOS_FROZEN_DEMO") != "1" and signal_date == closed:
                event_summary = CorporateEventCalendar().get_summary(self.code)
            if event_summary and (event_summary.upcoming_events or event_summary.recent_past_events):
                ev_lines = [f"{event_summary.banner}"]
                if event_summary.tactical_guide:
                    ev_lines.append(f"    ↳ 操盤指引: {event_summary.tactical_guide}")
                if event_summary.upcoming_events:
                    up_strs = []
                    for e in event_summary.upcoming_events[:2]:
                        t_str = f" {e.event_time}" if e.event_time else ""
                        inf_str = f" ({e.information})" if e.information else ""
                        up_strs.append(f"[{e.event_date}{t_str}] {e.event_name}{inf_str}")
                    ev_lines.append(f"    ↳ 近期日程: {' | '.join(up_strs)}")
                elif event_summary.recent_past_events:
                    past_strs = []
                    for e in event_summary.recent_past_events[:2]:
                        t_str = f" {e.event_time}" if e.event_time else ""
                        inf_str = f" ({e.information})" if e.information else ""
                        past_strs.append(f"[{e.event_date}{t_str}] {e.event_name}{inf_str}")
                    ev_lines.append(f"    ↳ 近期歷史: {' | '.join(past_strs)}")
                
                dimensions.append({
                    "name": "重大事件與法說會 (Corporate Events)",
                    "score": "N/A",
                    "desc": "\n".join(ev_lines)
                })
            else:
                event_summary = None
            self._record_stage("corporate_events", event_summary is not None)
        except Exception as e_corporate_events:
            self._record_stage("corporate_events", False, e_corporate_events)

        # ── C. 券商分點主力籌碼 (Broker Chips & Concentration with Session Sensing) ──
        # 2026-10-17 修復(獨立探針 probe_failclosed): 時態標籤一律由台北時間 + 交易日曆
        #   判定，不得用機器本地時鐘或只看星期幾（詳見 tw_session_tag 的說明）。
        session_tag = f"日線收盤 {signal_date}"
        chips_time_tag = "（各來源日期另列）"

        from .broker_chip import BrokerChipEngine
        chip_engine = BrokerChipEngine()
        chip_res = chip_engine.analyze_chips(self.code, o, h, l, c, v, dates=dates)
        inst_cost = chip_res.anchor_cost

        # Keep each publication date beside its observation. Branch counts
        # and future trades cannot be reconstructed from the two top-15 lists.
        inst_line, inst_multi_line = "", ""
        if chip_res.inst_date:
            inst_line = (
                f"\n    ↳ 法人日報 {chip_res.inst_date} 合計 {chip_res.total_inst_lots:+.1f} 張"
                f"（外資 {chip_res.foreign_net_lots:+.1f}、投信 {chip_res.trust_net_lots:+.1f}、"
                f"自營 {chip_res.dealer_net_lots:+.1f} 張）"
            )
            for width in (5, 20):
                if chip_res.matched_inst_sessions >= width:
                    foreign = getattr(chip_res, f"foreign_{width}d_lots")
                    trust = getattr(chip_res, f"trust_{width}d_lots")
                    inst_multi_line += f"\n    ↳ {width} 日淨額（張） 外資 {foreign:+.1f}、投信 {trust:+.1f}"
        spike_line = f"\n    ↳ {chip_res.price_volume_note}" if chip_res.price_volume_note else ""
        chip_cost_str = "、".join(
            f"{width} 日 {getattr(chip_res, field):.2f}"
            for width, field in ((20, "anchor_cost"), (60, "anchor_cost_60d"))
            if chip_res.vwap_sessions >= width
        ) or "資料不足"

        # ── 事件錨定 VWAP (Anchored VWAP: 法人轉折/法說會/突破錨點) ──
        avwap_line = ""
        avwap_prof = None
        try:
            from .anchored_vwap_engine import calc_anchored_vwap_profile
            avwap_prof = calc_anchored_vwap_profile(self.code, dates, h, l, c, v)
            if avwap_prof and avwap_prof.get('status') == 'OK':
                anchors_desc = " ｜ ".join(
                    f"{a['name']}[{a['anchor_date']}] {a['avwap']:.2f}（偏離 {a['deviation_pct']:+.1f}%，"
                    f"1σ 區間 {a['bands']['lower_1s']:.2f}–{a['bands']['upper_1s']:.2f}）"
                    for a in avwap_prof['anchors'][:2]
                )
                avwap_line = f"\n    ↳ 錨定加權典型價 (AVWAP) {anchors_desc} ｜ {avwap_prof['regime_label']}"
                vp = avwap_prof['primary_vp']
                if vp.get('poc') is not None:
                    avwap_line += (f"\n    ↳ 日線估算量峰 {vp['poc']:.2f} ｜ 70% 價值區 "
                                   f"[{vp['val']:.2f}–{vp['vah']:.2f}] ｜ {vp['node_desc']}")
                else:
                    avwap_line += f"\n    ↳ {vp['node_desc']}"
            self._record_stage("anchored_vwap", True)
        except Exception as e_anchored_vwap:
            self._record_stage("anchored_vwap", False, e_anchored_vwap)

        obv_line = f"\n    ↳ 量能結構 (OBV): {chip_res.obv_status} — {chip_res.volume_structure_desc}"
        conc_str = chip_res.summary
        branch_str = ""
        if chip_res.has_branch_data:
            branch_str = (
                f"\n    ↳ 分點排行 {chip_res.branch_date}，榜內淨額 {chip_res.net_top15_diff:+,} 張"
                f"（買超 {len(chip_res.top_buyers)} 家，賣超 {len(chip_res.top_sellers)} 家）"
            )

        # 信用交易與借券賣出分析 (Margin & SBL Intelligence)
        margin_line = ""
        m_prof = None
        margin_stress_prof = None
        sq_prof = None
        try:
            from .margin_chip_engine import get_stock_margin_profile, calc_margin_stress_model, calc_short_squeeze_model
            m_prof = get_stock_margin_profile(self.code, as_of_date=signal_date)
            if m_prof and m_prof.get("date") != signal_date:
                m_prof = None
            if m_prof:
                def lots(value):
                    return f"{value:,} 張" if value is not None else "未取得"

                ratio = m_prof.get("short_margin_ratio")
                ratio_label = f"{ratio:.2f}%" if ratio is not None else "未取得"
                margin_line = (
                    f"\n    ↳ {signal_date} 信用交易，融資 {lots(m_prof.get('margin_balance'))}，"
                    f"融券 {lots(m_prof.get('short_balance'))}，券資比 {ratio_label}，"
                    f"借券賣出餘額 {lots(m_prof.get('sbl_balance'))}。"
                )
                try:
                    if m_prof.get("margin_balance"):
                        margin_stress_prof = calc_margin_stress_model(self.code, c[-1], dates, c)
                    measured = bool(margin_stress_prof and margin_stress_prof.get("mmr_pct") is not None)
                    if measured:
                        margin_line += f"\n    ↳  融資情境，{margin_stress_prof['desc']}"
                    self._record_stage("chip_margin_stress", measured)
                except Exception as exc:
                    self._record_stage("chip_margin_stress", False, exc)
                try:
                    sq_prof = calc_short_squeeze_model(self.code, c[-1], dates, c, v)
                    measured = bool(sq_prof and sq_prof.get("ssi") is not None)
                    if measured:
                        margin_line += (
                            f"\n    ↳  情境分數 SSI {sq_prof['ssi']}/100。融券與借券賣出餘額合計為"
                            f"近 20 日均量的 {sq_prof['days_to_cover']:.2f} 倍，無法據此預測回補時間。"
                        )
                    self._record_stage("chip_short_squeeze", measured)
                except Exception as exc:
                    self._record_stage("chip_short_squeeze", False, exc)

            self._record_stage("chip_resonance", m_prof is not None)
        except Exception as e_chip_resonance:
            self._record_stage("chip_resonance", False, e_chip_resonance)

        # 集保戶股權分散與散戶/大戶動向 (TDCC Shareholder Distribution)
        tdcc_line = ""
        tdcc_prof = None
        try:
            from .tdcc_shareholder_engine import get_stock_tdcc_profile
            tdcc_prof = get_stock_tdcc_profile(self.code, as_of_date=signal_date)
            if tdcc_prof and not (tdcc_prof.get("date") and tdcc_prof["date"] <= signal_date):
                tdcc_prof = None
            if tdcc_prof:
                tdcc_line = (
                    f"\n    ↳ 集保 {tdcc_prof['date']}，股東 {tdcc_prof['total_shareholders']:,} 人，"
                    f"超過千張級距占 {tdcc_prof['large_1000_ratio']:.2f}%。"
                    "持股分級無法識別特定分點或交易人。"
                )
            self._record_stage("chip_tdcc_crosscheck", tdcc_prof is not None)
        except Exception as e_chip_tdcc_crosscheck:
            self._record_stage("chip_tdcc_crosscheck", False, e_chip_tdcc_crosscheck)

        # ── 機構多維成本精算 (Institutional Multi-Dimensional Cost Engineering) ──
        cost_prof = None
        cost_lines = []
        try:
            from .institutional_cost_engine import analyze_institutional_cost_profile
            av_c = avwap_prof.get('primary_cost') if avwap_prof else None
            poc_c = avwap_prof.get('primary_vp', {}).get('poc') if avwap_prof else None
            mg_c = margin_stress_prof.get('margin_cost') if margin_stress_prof else None
            cost_prof = analyze_institutional_cost_profile(
                self.code, dates, h, l, c, v,
                avwap_cost=av_c, poc_cost=poc_c, margin_cost=mg_c
            )
            if cost_prof:
                wt = cost_prof.get("winner_trapped") or {}
                if wt.get("winner_ratio_pct") is not None:
                    cost_lines.append(
                        f"\n    ↳ 近期 {wt['observations']} 筆日線，估計現價以下或相等的成交量占比 "
                        f"{wt['winner_ratio_pct']:.1f}%（假設每日成交量均勻分布）"
                    )
                dc = cost_prof["decay_cost"]
                if dc["decayed_vwap"] is not None:
                    cost_lines.append(
                        f"\n    ↳ 換手衰減均價 {dc['decayed_vwap']:.2f}，集保基準日 {dc['tdcc_date']}"
                    )
                seg = cost_prof["segmented_costs"]
                refs = [
                    f"{label} {seg[key + '_cost']:.2f}"
                    for key, label in (("trust", "投信"), ("foreign", "外資"), ("dealer_prop", "自營"))
                    if seg.get("has_" + key + "_cost")
                ]
                if refs:
                    cost_lines.append(f"\n    ↳ 淨買超加權典型價 {'、'.join(refs)}")
                rb = cost_prof["resonance_band"]
                if rb.get("cluster_range"):
                    low, high = rb["cluster_range"]
                    cost_lines.append(f"\n    ↳ {rb['density_count']} 項參考價位於 {low:.2f} 至 {high:.2f}")
            self._record_stage("cost_resonance", True)
        except Exception as e_cost_resonance:
            self._record_stage("cost_resonance", False, e_cost_resonance)
        cost_str = "".join(cost_lines)

        dimensions.append({
            "name": f"籌碼與成交結構 (Chips){chips_time_tag}",
            "score": chip_res.chip_score if chip_res.score_coverage_pct == 100 else "N/A",
            "coverage_pct": chip_res.score_coverage_pct,
            "desc": (
                f"{conc_str}{inst_line}{inst_multi_line}{branch_str}{margin_line}{tdcc_line}{cost_str}"
                f"\n    ↳ 成交量加權典型價 {chip_cost_str}{avwap_line}{obv_line}{spike_line}"
            )
        })

        # ── C2. 市場微觀結構與訂單流 (Market Microstructure & Order Flow Engine) ──
        micro_prof = None
        liquidity_cap_str = ""
        playbook_warnings = []
        try:
            from .market_microstructure_engine import analyze_market_microstructure
            micro_prof = analyze_market_microstructure(self.code, *observed_bars, cost_data=cost_prof)
            if micro_prof["status"] == "SUCCESS":
                cs = micro_prof["corwin_schultz"]
                illiq = micro_prof["amihud_illiquidity"]
                cvd = micro_prof["order_flow_cvd"]
                exec_m = micro_prof["execution"]
                pb = micro_prof["institutional_playbook"]
                location = cvd["clv_location_pct"]
                m_score = 70 + (10 if location >= 55 else -10 if location <= 45 else 0)
                if illiq["liquidity_tier"] in ("ULTRA_DEEP", "HIGH_LIQUIDITY"):
                    m_score += 5
                elif illiq["liquidity_tier"] == "ILLIQUID_DESERT":
                    m_score -= 15
                liquidity_cap_str = (
                    f"單筆情境量 {exec_m['scenario_lots']:,} 張，"
                    f"滑價假設 {exec_m['expected_slippage_ticks']:.2f} 檔"
                )
                micro_lines = [
                    f"Corwin–Schultz 日線估計價差 {cs['spread_pct']:.3f}%（NT$ {cs['spread_dollars']:.3f}），"
                    f"{cs['samples']} 組相鄰日，未校正隔夜跳空。",
                    f"Amihud 非流動性比率 {illiq['illiq_ratio']:.4f}%／億元，{illiq['samples']} 筆。",
                    f"量加權收盤位置 {location:.1f}%，五日 CLV 加權量 {cvd['net_delta_5d']:+,.1f} 張。",
                    f"{liquidity_cap_str}。{exec_m['algo_guide']}",
                    micro_prof["spoofing"]["desc"],
                ]
                if pb["references"]:
                    micro_lines.append(f"{pb['playbook_title']} {pb['blueprint']}")
                dimensions.append({
                    "name": "日線價差與流動性 (Daily spread and liquidity)",
                    "score": int(m_score),
                    "desc": "\n    ↳ ".join([""] + micro_lines).strip(),
                })
            else:
                liquidity_cap_str = micro_prof["execution"]["algo_guide"]
            self._record_stage("market_microstructure", True)
        except Exception as e_micro:
            self._record_stage("market_microstructure", False, e_micro)

        # ── D. 高頻月營收與 EPS 前瞻鎖定 (Monthly Revenue & EPS Projection) ──
        rev_res = None
        try:
            from .revenue_engine import RevenueEngine
            rev_engine = RevenueEngine()
            price_chg_10d = ((c[-1] / c[-11] - 1) * 100) if n >= 11 and c[-11] > 0 else None
            if is_etf:
                raise ValueError("ETF 不適用個股營收")
            from .pit_engine import PointInTimeCalendar
            report = rev_engine.analyze_revenue(
                self.code, name=stock_name, price_change_10d=price_chg_10d, as_of_date=signal_date,
            )
            if report.score is None or report.latest_month != PointInTimeCalendar.get_available_revenue_month(signal_date):
                raise ValueError("Insufficient comparable monthly revenue")
            rev_res = report
            ath_tag = " 觀測期新高" if rev_res.is_ath else f" (創{rev_res.n_month_high}月新高)" if rev_res.n_month_high >= 6 else ""
            z_text = f"{rev_res.z_score:+.2f}" if rev_res.z_score is not None else "N/A"
            if rev_res.projected_annual_eps is not None and rev_res.projected_annual_eps > 0:
                eps_proj_str = f"年化 EPS 情境 {rev_res.projected_annual_eps:.2f}（假設成長 {rev_res.projected_q_eps_growth:+.1f}%）"
            else:
                eps_proj_str = "前瞻 EPS 資料不足"
            dimensions.append({
                "name": "月營收動能 (Revenue)",
                "score": int(rev_res.score),
                "desc": (
                    f"【{rev_res.rating}】{rev_res.latest_month} 營收 {rev_res.revenue:,.1f}M{ath_tag}"
                    f"\n    ↳ MoM: {rev_res.mom_pct:+.1f}% | YoY: {rev_res.yoy_pct:+.1f}% "
                    f"(加速度 {rev_res.alpha_rev:+.1f}pp | Z-Score: {z_text})"
                    f"\n    ↳ {eps_proj_str} | PEAD: {rev_res.pead_status or 'N/A'}"
                ),
            })
            self._record_stage("revenue_engine", True)
        except Exception as e_rev:
            rev_res = None
            self._record_stage("revenue_engine", False, e_rev)

        # ── E. 產業自適應估值與基本面品質 (F-Score & Adaptive Valuation) ──
        try:
            adv_ind = adv.all_advanced(h, l, c, o, v)
            self._record_stage("advanced_indicators", True)
        except Exception as e_adv:
            adv_ind = {}
            self._record_stage("advanced_indicators", False, e_adv)

        # A missing observation earns no weight. A measured zero stays in the denominator.
        fres = []
        curr_fs_measured = s_fscore = None
        fscore_reason = "ETF 不適用" if is_etf else "當期財報不足"
        try:
            fres = dated_quarter_series(fp.get_fscore(self.code), signal_date, fscore=True) if not is_etf else []
            if fres:
                curr_fs_measured = int(fres[-1][1])
                s_fscore = round(curr_fs_measured / 9 * 100, 1)
                fscore_reason = None
        except Exception as exc:
            fscore_reason = f"無法讀取財報 ({type(exc).__name__})"
        fscore_status = "MEASURED" if curr_fs_measured is not None else "UNAVAILABLE"
        self._record_stage("fscore_engine", curr_fs_measured is not None, fscore_reason)
        dimensions.append({
            "name": "基本面品質 (F-Score)",
            "score": s_fscore if s_fscore is not None else "N/A",
            "desc": f"季度財務檢查 {curr_fs_measured}/9" if curr_fs_measured is not None else fscore_reason,
        })

        curr_roe = s_roe = None
        r_series = []
        roe_desc = "ETF 不適用" if is_etf else "缺少連續兩期的 ROE"
        roe_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "roe_monthly.json")
        try:
            if not is_etf and os.path.isfile(roe_path):
                with open(roe_path, encoding="utf-8") as rf:
                    r_series = dated_quarter_series(json.load(rf).get(self.code, []), signal_date)
            if len(r_series) >= 2:
                curr_roe = r_series[-1][1]
                change = curr_roe - r_series[-2][1]
                roe_desc = f"最近一期 ROE {curr_roe:.2f}%，較上期 {change:+.2f} 個百分點"
                s_roe = roe_points(curr_roe, r_series[-2][1])
            self._record_stage("roe_series", s_roe is not None, roe_desc if s_roe is None else None)
        except Exception as exc:
            self._record_stage("roe_series", False, exc)
        dimensions.append({
            "name": "基本面成長 (ROE)", "score": s_roe if s_roe is not None else "N/A", "desc": roe_desc,
        })

        # Keep cyclical classification descriptive. A present-day model, a guessed
        # growth rate or the current price cannot substitute for historical inputs.
        cyclical = None
        try:
            if not is_etf and (r_series or prof.get("sector_name")):
                from cyclical_detection import is_cyclical
                cyclical, _, _ = is_cyclical(roe_history=[item[1] for item in r_series] or None,
                                             industry_tag=prof.get("sector_name") or "")
            self._record_stage("cyclical_detection", cyclical is not None)
        except Exception as exc:
            self._record_stage("cyclical_detection", False, exc)

        from .pit_engine import PITFinancialService
        fair_price = fair_bear = fair_bull = bands = margin_pct = s_val = None
        scenario = {}
        valuation_inputs = None
        valuation_reason = "ETF 不適用個股盈餘模型" if is_etf else "缺少合時的財報、月營收或同日收盤價"
        valuation_desc = valuation_reason
        try:
            profile = PITFinancialService.get_pit_valuation_profile(self.code, signal_date) if not is_etf else {}
            latest = profile.get("latest_pit_quarter")
            self._record_stage("eps_history", bool(latest and latest.get("eps_annualized") is not None))
            scenario = profile.get("valuation") or {}
            if (profile.get("status") == "OK" and profile.get("as_of_date") == signal_date
                    and profile.get("price_date") == signal_date and profile.get("current_price") == round(price, 2)):
                fair_price, fair_bear, fair_bull = (scenario[key] for key in ("fair_base", "fair_bear", "fair_bull"))
                margin_pct = scenario["margin_of_safety_pct"]
                bands = profile.get("pe_pb_bands")
                s_val = val.calc_valuation_score(margin_pct)
                valuation_desc = (
                    f"採用已到申報期限的年化 EPS，假設本益比 {scenario['pe_range'][0]:g} 至 "
                    f"{scenario['pe_range'][1]:g} 倍。估值區間 {fair_bear:.2f} 至 {fair_bull:.2f}，"
                    f"基準 {fair_price:.2f}，安全邊際 {margin_pct:+.1f}%。未驗證實際公告或更正時點。"
                )
                valuation_inputs = {
                    "annualized_eps": latest["eps_annualized"],
                    "quarter": latest["quarter_str"],
                    "earnings_deadline": latest["filing_deadline"],
                    "revenue_month": profile["latest_pit_revenue"]["year_month"],
                    "revenue_deadline": profile["latest_pit_revenue"]["filing_deadline"],
                    "revenue_yoy_pct": scenario["revenue_yoy_pct"],
                    "assumed_pe": scenario["scenario_pe"],
                    "pe_range": scenario["pe_range"],
                }
                valuation_reason = None
        except Exception as exc:
            self._record_stage("eps_history", False, exc)
        dimensions.append({
            "name": "本益比情境 (Valuation)", "score": s_val if s_val is not None else "N/A",
            "desc": valuation_desc,
        })

        if n >= 20:
            try:
                import volume_momentum as vm
                # 2026-10-21 修復(靜默失效 BUILD): volume_momentum 只提供 cvd(o,h,l,c,v)
                #   （回傳 (cvd_list, delta_list)）；舊碼呼叫不存在的 calc_cvd(c,o,h,l,v)，
                #   AttributeError 被吞掉 → CVD 背離維度從未產生。
                cvd_seq, _cvd_delta = vm.cvd(o, h, l, c, v)
                cvd = list(cvd_seq)
                p_min_idx = min(range(n-10, n), key=lambda i: l[i])
                cvd_min_idx = min(range(n-10, n), key=lambda i: cvd[i])
                if p_min_idx > n-5 and cvd_min_idx < p_min_idx and cvd[-1] > cvd[p_min_idx]:
                    dimensions.append({
                        'name': '日線量價背離（CVD 代理值）',
                        'score': "N/A",
                        'desc': '近十日價格低點晚於累積量價指標低點。日線無法辨認主動買賣或帳戶身分。',
                    })
                self._record_stage("backtest_divergence", True)
            except Exception as e_backtest_divergence:
                self._record_stage("backtest_divergence", False, e_backtest_divergence)

        # ── G. K棒短線反轉確認 (Candlestick Reversal Trigger) ──
        try:
            import candlestick_reversal as cr
            rev_c = cr.detect_reversal(o, h, l, c)
            if rev_c:
                pat_name_map = {
                    'hammer': '錘子線 (Hammer)',
                    'inverted_hammer': '倒錘線 (Inverted Hammer)',
                    'bull_engulfing': '看漲吞噬 (Bullish Engulfing)',
                    'morning_star': '啟明星 (Morning Star)',
                    'piercing': '曙光初現 (Piercing Line)',
                }
                p_disp = pat_name_map.get(rev_c['pattern'], rev_c['pattern'])
                pos_disp = {'trend_end': '跌勢末段低檔反轉', 'support': '關鍵支撐確認', 'mid': '上升回檔買點', 'noise': '整理區間'}.get(rev_c['position'], rev_c['position'])
                dimensions.append({
                    "name": "K棒短線反轉 (Candle Trigger)",
                    "score": rev_c['strength'],
                    "desc": f"日K偵測到【{p_disp}】 (形態強度: {rev_c['strength']}/100 | 位置: {pos_disp})\n    ↳ 實證下影線支撐錨點: {rev_c.get('ztl'):.2f}"
                })
            self._record_stage("candle_reversal_tw", True)
        except Exception as e_candle_reversal_tw:
            self._record_stage("candle_reversal_tw", False, e_candle_reversal_tw)

        # 檢測四大持續形態與古典反轉 (供交易計畫目標價與止損規劃使用)
        cont_list = []
        for lb in [40, 60]:
            if n >= lb:
                for cp in pt.detect_continuation(h, l, c, v, lookback=lb):
                    if cp['type'] not in [x['type'] for x in cont_list]:
                        cont_list.append(cp)
        pat_top = cont_list[0] if cont_list else None

        # 結合實證大師形態學 (莎拉N字/金包銀/破底翻/朱家泓多頭突破)
        m_patterns_list = []
        try:
            from core.master_patterns import scan_master_patterns
            m_patterns_list = scan_master_patterns(o, h, l, c, v, cur_price=price)
            self._record_stage("master_patterns", True)
        except Exception as e_master_patterns:
            self._record_stage("master_patterns", False, e_master_patterns)

        pat_desc_final = tech_res.pattern_desc
        pat_score_final = int(tech_res.score_pattern * (100.0 / 20.0))
        if m_patterns_list:
            top_mp = m_patterns_list[0]
            mp_name = top_mp.get('pattern', '')
            mp_grade = top_mp.get('grade', '')
            mp_status = top_mp.get('status', '')
            mp_tgt = top_mp.get('target')
            mp_sl = top_mp.get('stop_loss')
            mp_score = int(top_mp.get('quality_score', 60.0))
            mp_desc_str = f"【{mp_name} (評級:{mp_grade})】{mp_status} ｜ 目標: ${mp_tgt:.2f} ｜ 防守: ${mp_sl:.2f}"
            if "無顯著" in pat_desc_final:
                pat_desc_final = mp_desc_str
                pat_score_final = max(pat_score_final, mp_score)
            else:
                pat_desc_final = f"{pat_desc_final} ｜ 實證大師形態: {mp_desc_str}"
                pat_score_final = max(pat_score_final, mp_score)

        dimensions.append({
            "name": "幾何形態與大師形態學 (Geometry & Master Patterns)",
            "score": pat_score_final,
            "desc": pat_desc_final
        })

        if tech_res.harmonic_desc and "無有效" not in tech_res.harmonic_desc:
            dimensions.append({
                "name": "諧波形態 (Harmonics) [視覺參考]",
                "score": "N/A",
                "desc": tech_res.harmonic_desc
            })

        # ── Optional external signal hook (excluded from public core build) ──
        self._record_stage("inst_flow_plugin", False, "optional_plugin_not_installed")

        # ── E. 可追溯透明量化信心計算體系 (Traceable Factor Score & Cross-Divergence Ledger) ──
        # 1. 大盤體制自適應動態因子加權 (Regime-Adaptive Dynamic Factor Weights, Weights Sum = 100%)
        # 2026-10-21 修復(靜默失效 BUILD): 舊碼初始化為「多頭」且讀取失敗時 `pass`，
        #   於是讀不到大盤體制就自動採用最積極的多頭權重（族群30%/技術15%），
        #   使用者看不到任何「體制未知」的痕跡。改為：缺值/失敗 → 採盤整（防禦）權重
        #   並在權重標籤中直接揭露原因。
        market_reg_str = "未知"
        market_reg_enum = MarketRegime.UNKNOWN
        market_reg_reason = None
        try:
            import market_regime as _mr
            _mr_info = _mr.market_regime(as_of_date=signal_date)
            _m_stat = _mr_info.get("regime")
            if _m_stat == "空頭":
                market_reg_str = "空頭"
                market_reg_enum = MarketRegime.BEAR
            elif _m_stat == "盤整":
                market_reg_str = "盤整"
                market_reg_enum = MarketRegime.RANGE
            elif _m_stat == "多頭":
                market_reg_str = "多頭"
                market_reg_enum = MarketRegime.BULL
            else:
                market_reg_reason = _mr_info.get("error") or f"無法辨識的體制 {_m_stat!r}"
            self._record_stage("market_regime", market_reg_str != "未知", None)
        except Exception as e_mreg:
            market_reg_reason = f"{type(e_mreg).__name__}: {e_mreg}"
            self._record_stage("market_regime", False, e_mreg)

        # 根據大盤體制動態切換五大支柱權重 (牛市放大族群動能、盤整強化主力鎖碼與估值、熊市強化防禦與止損)
        if market_reg_str == "多頭":
            w_sec, w_chip, w_rev, w_fund, w_tech = 0.30, 0.25, 0.20, 0.10, 0.15
            regime_weight_tag = "多頭體制動能權重 (族群30% 籌碼25% 營收20% 估值10% 技術15%)"
        elif market_reg_str == "空頭":
            w_sec, w_chip, w_rev, w_fund, w_tech = 0.10, 0.20, 0.15, 0.30, 0.25
            regime_weight_tag = "空頭體制防守權重 (估值30% 技術25% 籌碼20% 營收15% 族群10%)"
        else:
            w_sec, w_chip, w_rev, w_fund, w_tech = 0.15, 0.35, 0.20, 0.20, 0.10
            if market_reg_str == "盤整":
                regime_weight_tag = "盤整體制防禦權重 (籌碼35% 營收20% 估值20% 族群15% 技術10%)"
            else:
                regime_weight_tag = (
                    f"體制不可用（{market_reg_reason}）→ 採盤整防禦權重 "
                    "(籌碼35% 營收20% 估值20% 族群15% 技術10%)"
                )

        # 讀取實證滾動 Rank IC 產出之動態因子權重 (若存在則進行 50% 貝葉斯收縮調和)
        from core.paths import DATA_DIR as runtime_data
        dyn_weight_path = runtime_data / "dynamic_factor_weights.json"
        if os.path.exists(dyn_weight_path):
            try:
                with open(dyn_weight_path, "r", encoding="utf-8") as f:
                    _dyn_json = json.load(f)
                    if (_dyn_json.get("status") == "success" and _dyn_json.get("basis") == "recorded_pillars_v1"
                            and _dyn_json.get("as_of") == signal_date):
                        dyn_weights = valid_regime_weights(_dyn_json, signal_date)
                        w_chip_dyn = dyn_weights.get("institutional_chip", w_chip)
                        w_sec_dyn = dyn_weights.get("sector_industry", w_sec)
                        w_tech_dyn = dyn_weights.get("smc_structure", w_tech)
                        w_val_dyn = dyn_weights.get("revenue_valuation", w_rev + w_fund)
                        
                        tot_val_base = max(0.01, w_rev + w_fund)
                        rev_ratio = w_rev / tot_val_base
                        fund_ratio = w_fund / tot_val_base

                        w_chip = 0.5 * w_chip + 0.5 * w_chip_dyn
                        w_sec = 0.5 * w_sec + 0.5 * w_sec_dyn
                        w_tech = 0.5 * w_tech + 0.5 * w_tech_dyn
                        w_rev = 0.5 * w_rev + 0.5 * (w_val_dyn * rev_ratio)
                        w_fund = 0.5 * w_fund + 0.5 * (w_val_dyn * fund_ratio)

                        tot_w = w_sec + w_chip + w_rev + w_fund + w_tech
                        if tot_w > 0:
                            w_sec, w_chip, w_rev, w_fund, w_tech = (
                                round(w_sec / tot_w, 3),
                                round(w_chip / tot_w, 3),
                                round(w_rev / tot_w, 3),
                                round(w_fund / tot_w, 3),
                                round(w_tech / tot_w, 3),
                            )
                            diff = round(1.0 - (w_sec + w_chip + w_rev + w_fund + w_tech), 3)
                            w_chip = round(w_chip + diff, 3)
                        regime_weight_tag += f" (動態實證調和: 籌碼{w_chip*100:.0f}% 族群{w_sec*100:.0f}% 營收{w_rev*100:.0f}% 基本{w_fund*100:.0f}% 技術{w_tech*100:.0f}%)"
            except Exception as e_dynw:
                # 動態權重（實證 Rank IC）讀不到時仍用體制靜態權重，但必須說明這次沒有調和。
                regime_weight_tag += f"（動態實證權重不可用: {type(e_dynw).__name__}；採體制靜態權重）"

        # The effective denominator includes only measured subcomponents. In
        # particular, one observed subcomponent cannot claim the entire 20%.
        previous_roe = r_series[-2][1] if curr_roe is not None else None
        fundamental = fundamental_score(curr_roe, previous_roe, curr_fs_measured, s_val)
        s_fund = fundamental["adjusted"]

        def terms(result, labels):
            return " + ".join(
                f"{label} {result['weights'][k]*100:.1f}%×[{value:.1f}]" if value is not None
                else f"{label} N/A"
                for k, label in labels.items() for value in (result["scores"][k],)
            )

        fund_sub_formula = terms(fundamental, {"roe": "ROE", "fscore": "F-Score", "valuation": "估值"})
        if fundamental.get("discount"):
            fund_sub_formula += "（高 ROE 與低 F-Score 並存，乘以 0.85）"
        if not rev_res:
            dimensions.append({
                "name": "月營收動能 (Revenue)", "score": "N/A",
                "desc": "ETF 不適用" if is_etf else "缺少合時的連續月營收或同比資料。",
            })
        s_tech = tech_res.score
        tech_sub_formula = tech_res.formula_detail
        complete_chips = chip_res.score_coverage_pct == 100
        weights = dict(sector=w_sec, chips=w_chip, revenue=w_rev, fundamental=w_fund, technicals=w_tech)
        measured = dict(weights, fundamental=w_fund * fundamental["observed_weight"])
        usable = sum(measured.values())
        if usable <= 0:
            return None
        evidence = observed_score(
            dict(sector=sec_score, chips=chip_res.chip_score if complete_chips else None,
                 revenue=rev_res.score if rev_res else None, fundamental=s_fund, technicals=s_tech),
            {k: w / usable for k, w in measured.items()},
        )
        if evidence["score"] is None:
            return None
        evidence.update(
            observed_weight=round(evidence["observed_weight"] * usable, 6), original_weights=weights,
            fundamental_inputs=fundamental, chip_coverage_pct=chip_res.score_coverage_pct,
            as_of=signal_date, kind="DESCRIPTIVE_INDEX", win_probability=None,
        )
        evidence["issuer"] = self.code
        if curr_roe is not None or curr_fs_measured is not None:
            from core.mops_fundamentals import quarterly_inputs
            year, season = r_series[-1][0] if curr_roe is not None else fres[-1][0]
            evidence["quarter"] = {
                "period": f"{year}Q{season}", "roe": curr_roe,
                "previous_roe": previous_roe,
                "statements": (quarterly_inputs(os.path.dirname(roe_path), self.code, signal_date)
                               if curr_roe is not None and curr_fs_measured is not None else None),
            }
        if sec_score is not None:
            evidence["industry"] = {
                "date": sec_detail["date"], "above": sec_detail.get("ma20_above_count"),
                "sample": sec_detail["ma20_samples"], "period": prof.get("classification_period"),
                "classified": prof.get("classification_date"), "sector_code": prof.get("sector_code"),
            }
        if rev_res is not None:
            evidence["monthly"] = {
                "period": rev_res.latest_month, "yoy": rev_res.yoy_pct, "mom": rev_res.mom_pct,
                "delta_yoy": rev_res.alpha_rev,
            }
        base_score = evidence["score"]
        base_breakdown_str = terms(evidence, dict(sector="產業", chips="籌碼", revenue="營收",
                                                    fundamental="基本", technicals="技術"))
        base_breakdown_str += f" = {base_score:.1f}（原始權重覆蓋 {evidence['observed_weight']:.1%}）"

        penalties = []
        if rev_res and rev_res.score >= 85.0 and complete_chips and chip_res.is_distributing:
            penalties.append(("高營收分數與籌碼指標背離", 5.0))
        if (complete_chips and chip_res.deviation_60d_pct >= 10.0 and sec_detail
                and sec_detail.get("is_intra_divergence")):
            penalties.append(("股價偏離均價且落後族群", 4.0))
        if bands and (bands.get("pe_percentile") or 0) >= 95.0 and margin_pct is not None and margin_pct < 0:
            penalties.append(("固定年化 EPS 情境下價格分位偏高且安全邊際為負", 5.0))
        if rev_res and rev_res.yoy_pct < -5.0 and s_tech >= 70.0:
            penalties.append((f"月營收年減 {abs(rev_res.yoy_pct):.1f}%，技術分數偏高", 6.0))
        if (rev_res and rev_res.yoy_pct >= 80 and n >= 61 and c[-61] and c[-61] > 0
                and c[-1] / c[-61] >= 1.5):
            penalties.append(("營收年增至少 80%，近 60 個交易日股價漲幅已達 50%", 4.0))

        total_penalties = round(sum(p[1] for p in penalties), 1)
        confidence = round(max(0.0, min(100.0, base_score - total_penalties)), 1)
        formula_str = f"觀測加權分 {base_score} − 指標背離扣分 {total_penalties} = {confidence}（研究分數，未估計勝率）"
        penalty_details = " | ".join(f"{p[0]} −{p[1]}" for p in penalties) or "已觀測項目無額外扣分"

        # ── F. 進場計畫與雙軌盈虧比 (Confluence Zone, Dynamic ATR & Direction Logic) ──
        z_v4 = None
        entry_zone_fallback_reason = None
        try:
            z_v4 = ez.entry_zone_v4(o, h, l, c, v, price=price, dyn_atr=True)
            if not (z_v4 and z_v4.get('entry_low') and z_v4.get('entry_high')):
                entry_zone_fallback_reason = "entryzone_v4 未回傳完整區間"
            self._record_stage("entry_zone_engine", entry_zone_fallback_reason is None)
        except Exception as e_ez:
            # 2026-10-21 修復(靜默失效 BUILD): 舊碼 `pass` 後走入下面的價格偏移備援，
            #   卡片照樣印出一個看起來可執行的進場區間。備援仍保留（可辨識的觀察區），
            #   但必須標明它是推定值，且不得單獨構成「就位」的結論。
            entry_zone_fallback_reason = f"{type(e_ez).__name__}: {e_ez}"
            self._record_stage("entry_zone_engine", False, e_ez)

        if z_v4 and z_v4.get('entry_low') and z_v4.get('entry_high'):
            entry_low = z_v4['entry_low']
            entry_high = z_v4['entry_high']
            entry_mid = (entry_low + entry_high) / 2.0
            tp_v4 = z_v4.get('target1')
            supports_types = list(z_v4.get('support_types', []))
        else:
            # 備援支撐交匯
            raw_el = min(price * 0.985, (top_fvg['bottom'] if (top_fvg and 'bottom' in top_fvg) else inst_cost * 0.98))
            raw_eh = min(price * 1.01, (top_fvg['top'] if (top_fvg and 'top' in top_fvg) else inst_cost * 1.02))
            entry_low = min(raw_el, raw_eh)
            entry_high = max(raw_el, raw_eh)
            if entry_low == entry_high:
                entry_low, entry_high = entry_low * 0.99, entry_high * 1.01
            entry_mid = (entry_low + entry_high) / 2.0
            tp_v4 = None
            supports_types = []

        # ── 支撐交匯與堡壘防禦等級評定 (Support Fortress Grading) ──
        support_score = z_v4.get('support_strength', 60) if z_v4 else 60
        if top_fvg and "FVG" not in supports_types:
            supports_types.append("FVG")
        if not supports_types:
            supports_types = ["MA20", "Pivot"]

        type_name_map = {
            "POC": "POC(最大量共識價)",
            "HVN": "HVN(高量籌碼沉澱)",
            "FVG": "FVG(價值失衡缺口)",
            "OB": "OB(機構訂單塊)",
            "VWAP": "VWAP(主力成本線)",
            "MA20": "MA20(月線)",
            "MA60": "MA60(季線)",
            "MA120": "MA120(半年線)",
            "PIVOT": "Pivot(前波碎形低點)",
            "FP60.0.5": "Fib50%",
            "FP60.0.618": "Fib61.8%",
            "FP60.0.382": "Fib38.2%",
            "BOLL": "Boll下軌",
        }
        support_confluence_str = " + ".join(type_name_map.get(t, t) for t in supports_types)
        n_members = len(supports_types)
        has_heavy = any(k in supports_types for k in ('POC', 'HVN', 'FVG', 'OB', 'VWAP'))

        if (support_score >= 80 or n_members >= 4) and has_heavy:
            support_grade = "強共識交匯防守區 (4+重)"
            grade_badge = f"【強共識交匯防守區 ({n_members}重)】"
            grade_desc = "≥4重跨領域指標交匯(含籌碼/流動性核心)，市場焦點博弈區；易吸引機構流動性獵殺，須嚴守結構底線"
        elif (support_score >= 65 or n_members >= 3):
            support_grade = "多重共振防守區 (2~3重)"
            grade_badge = f"【多重共振防守區 ({n_members}重)】"
            grade_desc = "2~3重結構與均線共振，具備技術性緩衝力道"
        elif support_score >= 50 or n_members >= 2:
            support_grade = "標準技術交匯區"
            grade_badge = "【標準技術交匯區】"
            grade_desc = "普通雙重指標重疊，防守力道一般，需等待明確止跌訊號"
        else:
            support_grade = "單一指標參考區"
            grade_badge = "【單一指標參考區】"
            grade_desc = "單一或次級指標，防守薄弱，不具備獨立防禦意義"

        support_grade_info = {
            "grade": support_grade,
            "badge": grade_badge,
            "score": support_score,
            "types": supports_types,
            "confluence_desc": support_confluence_str,
            "desc": grade_desc
        }
        supports_str = f" ｜ {grade_badge} (交匯: {support_confluence_str})"




        try:
            atr_val = adv.ATR(h, l, c, 14)[-1]
            if type(atr_val) not in (int, float) or not math.isfinite(atr_val) or atr_val <= 0:
                raise ValueError("無可用的 14 日 ATR")
        except (ArithmeticError, IndexError, TypeError, ValueError) as exc:
            self._record_stage("atr", False, exc)
            return None
        self._record_stage("atr", True)
        sl_basis = ""
        struct_candidates = []
        if top_fvg and top_fvg.get('bottom') and top_fvg['bottom'] < entry_low:
            struct_candidates.append(('未補 FVG 缺口底', round(top_fvg['bottom'] - 0.3 * atr_val, 2)))
        recent_low = min(l[-20:]) if len(l) >= 20 else min(l)
        if recent_low < entry_low and recent_low > entry_low * 0.88:
            struct_candidates.append(('近20日波段低點', round(recent_low - 0.3 * atr_val, 2)))
        if pat_top and pat_top.get('stop') and pat_top['stop'] < entry_low and pat_top['stop'] > entry_low * 0.88:
            struct_candidates.append(('形態結構防線', round(pat_top['stop'], 2)))
        struct_candidates.append(('支撐交匯下緣游離0.8×ATR', round(entry_low - 0.8 * atr_val, 2)))

        valid_candidates = [(name, val) for name, val in struct_candidates if val < entry_low and val > 0]
        if valid_candidates:
            best_name, best_val = valid_candidates[0]
            dist_pct = (entry_mid - best_val) / entry_mid * 100.0 if entry_mid > 0 else 6.0
            if dist_pct > 8.5:
                sl = round(entry_mid * 0.92, 2)
                sl_basis = f" (嚴控 8.0% 實戰風險上限，錨定進場中軸 {entry_mid:.2f})"
            elif dist_pct < 4.0:
                sl = round(entry_low - 0.8 * atr_val, 2)
                sl_basis = f" (依據: 支撐交匯下緣游離 0.8×ATR，防守距離: {((entry_mid-sl)/entry_mid*100):.1f}%)"
            else:
                sl = round(best_val, 2)
                sl_basis = f" (依據: {best_name} {sl:.2f} 結構防守，防守距離: {dist_pct:.1f}%)"
        else:
            sl = round(z_v4.get('stop') or (entry_low * 0.94) if z_v4 else (entry_low * 0.94), 2)
            dist_pct = (entry_mid - sl) / entry_mid * 100.0 if entry_mid > 0 else 6.0
            sl_basis = f" (依據: 支撐交匯防守，防守距離: {dist_pct:.1f}%)"

        # 目標價規劃：兼顧形態量幅測距 target、技術支撐交匯阻力、波段前高與歷史天花板 ATH
        # [WARN] 嚴格風控審計：若形態處於「收斂中/未突破」，嚴禁直接採用「突破後全額量幅目標」假造超高 RR！
        # 必須以型態邊界阻力位為第一保守目標，突破確認後方得切換為量幅測距目標。
        # 且嚴格受制於歷史最高點 ATH 與近 20/60 日波段阻力，杜絕盲目 +35% 估值浮誇溢價。
        recent_h20 = max(h[-20:]) if len(h) >= 20 else price
        recent_h60 = max(h[-60:]) if len(h) >= 60 else price
        ath_h = max(h) if h else price

        if pat_top:
            p_status = pat_top.get('status', '')
            p_done = pat_top.get('done', False)
            if (p_done or '放量確認' in p_status) and pat_top.get('target') and pat_top['target'] > price * 1.03:
                tp = pat_top['target']
            elif pat_top.get('breakout') and pat_top['breakout'] > price * 1.05:
                tp = pat_top['breakout']
            elif tp_v4 and tp_v4 > price * 1.03:
                tp = min(tp_v4, ath_h) if ath_h > price else tp_v4
            elif recent_h20 > price * 1.03:
                tp = recent_h20
            elif recent_h60 > price * 1.05:
                tp = recent_h60
            elif fair_price and fair_price > price:
                tp = min(ath_h, round(fair_price, 2)) if ath_h > price else round(fair_price, 2)
            elif pat_top.get('target') and pat_top['target'] > price:
                tp = pat_top['target']
            else:
                tp = round(price + 2.0 * atr_val, 2)
        elif tp_v4 and tp_v4 > price:
            tp = min(tp_v4, ath_h) if ath_h > price else tp_v4
        elif recent_h20 > price * 1.03:
            tp = recent_h20
        elif recent_h60 > price * 1.05:
            tp = recent_h60
        elif fair_price and fair_price > price:
            tp = min(ath_h, round(fair_price, 2)) if ath_h > price else round(fair_price, 2)
        else:
            tp = round(price + 2.0 * atr_val, 2)


        # 2026-10-21: 舊碼 raw_data 硬寫 tick_aligned=True，即使對齊失敗也這麼說。
        tick_aligned = False
        try:
            from .tick_mesh import align_trade_plan_ticks, round_to_tick
            (entry_low, entry_high), sl, tp = align_trade_plan_ticks(entry_low, entry_high, sl, tp, is_etf=is_etf)
            entry_mid = round_to_tick((entry_low + entry_high) / 2.0, is_etf=is_etf)
            tick_aligned = True
            self._record_stage("tick_alignment", True)
        except Exception as e_tick_alignment:
            self._record_stage("tick_alignment", False, e_tick_alignment)


        lifecycle_info = {}
        try:
            lifecycle_info = SignalLifecycleEngine.audit_publication(signal_date, now)
            self._record_stage("lifecycle", True)
        except Exception as e_lifecycle:
            self._record_stage("lifecycle", False, e_lifecycle)

        # 雙軌動態停利體系 (Dual Take-Profit: TP1 微觀量幅/前高 ｜ TP2 樂觀估值天花板 Bull)
        tp1 = tp
        tp2 = round(fair_bull, 2) if (fair_bull and fair_bull > tp1 and fair_bull > price) else None
        dual_tp_str = f"TP1 首選波段: {tp1:.2f} (微觀阻力/量幅) ｜ TP2 樂觀估值: {tp2:.2f} (Bull 價)" if tp2 else f"首選波段: {tp1:.2f}"

        # ── 雙軌階梯分批出場與時間停損引擎 (Dual-Track Scaling Exit & Time Stop Engine) ──
        # 1. 計算單位風險 R (Risk per share = entry_mid - sl)
        r_unit = max(0.5, round(entry_mid - sl, 2)) if (entry_mid > sl) else max(0.5, round(atr_val, 2))
        try:
            from .tick_mesh import round_to_tick as _r_tick
            target_1r = _r_tick(entry_mid + r_unit, is_etf=is_etf)
        except Exception:
            target_1r = round(entry_mid + r_unit, 2)
        gain_1r_pct = round((target_1r - entry_mid) / entry_mid * 100.0, 2) if entry_mid > 0 else 0.0

        staged_exit = {
            "enabled": True,
            "risk_unit": round(r_unit, 2),
            "tier1_1r": {
                "target_price": round(target_1r, 2),
                "gain_pct": gain_1r_pct,
                "action_pct": 40,
                "rule": f"到達 1R 目標 ${target_1r:.2f} ({gain_1r_pct:+.1f}%) 時平倉 40% 鎖利，並將剩餘 60% 部位止損直接上移至保本價 ${entry_mid:.2f}，徹底消除持倉本金風險！"
            },
            "tier2_runner": {
                "target_price": round(tp1, 2),
                "action_pct": 60,
                "rule": f"剩餘 60% 部位啟動追蹤止損 (Chandelier/均線)，目標直指波段阻力 TP1 ${tp1:.2f}" + (f" 乃至樂觀估值 TP2 ${tp2:.2f}" if tp2 else "") + "，讓獲利奔跑！"
            },
            "time_stop": {
                "max_bars": 7,
                "rule": f"時間停損：若進場後 7 個交易日收盤價仍在成本區間 [${entry_low:.2f}~${entry_high:.2f}] 內橫盤未脫離，發條動能耗盡，建議無條件時間停損平倉換股，釋放資金效率！"
            }
        }
        staged_exit_str = (
            f"① 1R 鎖利保本 (40%部位): 達 ${target_1r:.2f} ({gain_1r_pct:+.1f}%) 平倉40%，止損移至保本 ${entry_mid:.2f} ｜ "
            f"② 波段追蹤 (60%部位): 目標 TP1 ${tp1:.2f} 配合 Chandelier 追蹤 ｜ ③ 時間停損: 7日未脫離成本區強制出場"
        )

        # 動態進場語意判讀 (徹底修復現價在進場區下方卻盲目叫等待回踩的方向倒錯 Bug)

        if price > entry_high:
            entry_status_hint = "等待回踩確認 (Pullback)"
            entry_zone_desc = f"{entry_low:.2f} ~ {entry_high:.2f} (等待回踩支撐確認){supports_str}"
        elif price < entry_low:
            entry_status_hint = "等待放量突破/站上確認 (Reclaim)"
            entry_zone_desc = f"{entry_low:.2f} ~ {entry_high:.2f} (上檔壓力防線，需放量站上再行介入){supports_str}"
        else:
            entry_status_hint = "已就位支撐交匯區 (In-Zone)"
            entry_zone_desc = f"{entry_low:.2f} ~ {entry_high:.2f} (目前已就位支撐帶，可分批佈局){supports_str}"

        if entry_zone_fallback_reason:
            entry_status_hint = "進場區不可量測 (Unmeasured) — 僅供觀察"
            entry_zone_desc += (
                f" ｜ [進場區為暫定推定值：{entry_zone_fallback_reason}；非 entryzone_v4 量測結果，不得視為已就位]"
            )

        # 1. 交易摩擦與真實淨盈虧比 (Trading Friction & Net RR)
        from .trading_friction import TradingFrictionEngine
        slip_entry = 0.5
        slip_exit = 0.5
        # Only a complete daily spread estimate can replace the half-tick scenario.
        daily_execution = (micro_prof or {}).get("execution") or {}
        estimate = daily_execution.get("expected_slippage_ticks")
        if estimate is not None:
            slip_entry = slip_exit = estimate

        net_res_mkt = TradingFrictionEngine.calculate_net_rr(
            entry_price=price,
            stop_loss=sl,
            take_profit=tp,
            slippage_ticks_entry=slip_entry,
            slippage_ticks_exit=slip_exit,
            code=self.code,
        )
        rr_mkt = net_res_mkt.net_rr

        net_res_lim = TradingFrictionEngine.calculate_net_rr(
            entry_price=entry_mid,
            stop_loss=sl,
            take_profit=tp,
            slippage_ticks_entry=0.5,
            slippage_ticks_exit=slip_exit,
            code=self.code,
        )
        rr_lim = net_res_lim.net_rr

        # 3. 訊號失效條件 (Invalidation Rules)
        from .tick_mesh import tick_step
        one_tick_below = tick_step(entry_high, -1, is_etf=is_etf)
        invalidation_rules = [
            f"價格破位失效: 盤中若實質跌破關鍵防守線 {sl:.2f}{sl_basis}  訊號即刻作廢，嚴禁逆勢摸底接刀",
            f"未踩先噴提前作廢 (Premature Surge): 盤中若未回踩進場區間即提前噴過第一目標價 {tp:.2f}  判定多頭動能提前釋放，後續拉回視為主動出貨，掛單強制熔斷撤單！",
            f"發條動力半衰期 (Time Decay): 日線信號有效窗口為 5 交易日 (Day 1~2: FRESH滿格  Day 3~4: DECAYING半衰  Day 5+: 自動作廢封存)",
            f"回踩品質與逆向選擇熔斷: 回踩進場區間需滿足量縮萎縮特徵 (盤中預估量或5分K均量 <= 5日均量 0.7倍)；若下殺爆量超過 5日均量 1.5 倍  判定為特定主力派發倒貨 (逆向選擇警報)，掛單即刻撤單熔斷，嚴禁接刀！",
            f"微觀撮合穿價深度 (LimitFill 1-Tick): 委託簿排隊撮合必須實質穿透進場上緣至少 1 個法定 Tick (<= {one_tick_below:.2f}) 方成立成交，杜絕浮貼碰價排隊踏空幻覺",
        ]
        if daily_execution.get("available"):
            invalidation_rules.append(f"{liquidity_cap_str}。{daily_execution['algo_guide']}")
        elif estimate is None:
            invalidation_rules.append(f"{liquidity_cap_str or '日線資料不足。'}市價情境採每邊半檔滑價假設。")
        elif liquidity_cap_str:
            invalidation_rules.append(liquidity_cap_str)
        if event_summary and event_summary.has_imminent_conference:
            invalidation_rules.append(f"法說會預定於 {event_summary.imminent_conference_desc} 召開。若開盤跌破計畫停損價，取消模擬進場。")
        elif event_summary and event_summary.status == "POST_EVENT_DIGESTION":
            if chip_res.vwap_sessions >= 20:
                invalidation_rules.append(
                    f"法說會後若跌破 20 日成交量加權典型價（{chip_res.anchor_cost:.2f}），取消模擬進場。"
                )

        # 融資斷頭壓力與事件錨定失效
        if margin_stress_prof and margin_stress_prof.get('stress_status') == 'LIQUIDATION_CASCADE':
            invalidation_rules.append(f"融資情境低於 130% 門檻（${margin_stress_prof['trigger_price_130']:.2f}），暫停新增模擬部位。")
        elif margin_stress_prof and margin_stress_prof.get('stress_status') == 'MARGIN_CALL_WARNING':
            invalidation_rules.append(f"融資情境介於 130% 與 140% 之間，130% 對應價格為 ${margin_stress_prof['trigger_price_130']:.2f}。")

        if avwap_prof and avwap_prof.get('primary_anchor'):
            p_anc = avwap_prof['primary_anchor']
            invalidation_rules.append(f"若價格低於{p_anc['name']}起算的 AVWAP（{p_anc['avwap']:.2f}）逾 1.5%，依研究規則取消計畫。")

        # 4. 動態追蹤止損 (Chandelier Exit + SuperTrend)
        trailing_stop_str = None
        try:
            ts_res = ts.trailing_stop(h, l, c, direction="long")
            ce_val = ts_res.get('chandelier')
            st_val = ts_res.get('supertrend')
            st_dir = ts_res.get('supertrend_dir', '多頭')
            if ce_val is not None and st_val is not None:
                if ce_val > price:
                    ce_note = f"Chandelier 吊燈止損: {ce_val:.2f} (現價已跌破，轉入波段回檔整理)"
                else:
                    ce_dist = (price - ce_val) / price * 100.0
                    ce_note = f"Chandelier 吊燈防線: {ce_val:.2f} (多頭動態防守，距現價 {ce_dist:.1f}%)"
                trailing_stop_str = f"{ce_note} | SuperTrend 防線: {st_val:.2f} ({st_dir})"
            self._record_stage("trailing_stop_display_tw", True)
        except Exception as e_trailing_stop_display_tw:
            self._record_stage("trailing_stop_display_tw", False, e_trailing_stop_display_tw)

        # 5. 大盤體制動態定倉體系 (TWII Regime-Adaptive Position Sizing)
        # Apply the limit-zone gate and risk cap at its most expensive entry.
        limit_upper = TradingFrictionEngine.calculate_net_rr(
            entry_price=entry_high, stop_loss=sl, take_profit=tp,
            slippage_ticks_entry=.5, slippage_ticks_exit=slip_exit, code=self.code,
        )
        risk_dist_pct = limit_upper.net_risk / entry_high * 100 if entry_high > 0 else None

        _regime = evaluate_regime_sizing(confidence, as_of_date=signal_date)
        regime_mult = _regime["risk_multiplier"]
        regime_label = _regime["label"]
        is_cb = _regime["is_circuit_breaker"]
        self._record_stage("regime_sizing", _regime["ok"], None if _regime["ok"] else RuntimeError(_regime["reason"]))
        # 逢 3 日內即將召開法說會之極端二元事件，強制風險降檔至 0.33x

        if event_summary and event_summary.has_imminent_conference:
            regime_mult = min(regime_mult, 0.33)
            regime_label += " [法說會二元事件強制降檔 0.33x]"

        # 融資斷頭風控調校
        if margin_stress_prof and margin_stress_prof.get('stress_status') == 'LIQUIDATION_CASCADE':
            regime_mult = 0.0
            regime_label += " [融資情境低於 130%，風險預算 0.0x]"
        elif margin_stress_prof and margin_stress_prof.get('stress_status') == 'MARGIN_CALL_WARNING':
            regime_mult = min(regime_mult, 0.5)
            regime_label += " [融資壓力情境達警戒值，風險上限 0.5x]"


        if avwap_prof and avwap_prof.get('primary_vp', {}).get('node_type') == 'VA_BREAKDOWN_BEAR':
            regime_mult = min(regime_mult, 0.7)
            regime_label += " [低於估算價值區下緣，風險上限 0.7x]"

        reg_risk = None
        reg_guard = None
        try:
            from .regulatory_guardrail import check_regulatory_risk
            reg_risk = check_regulatory_risk(self.code, as_of_date=signal_date)
            reg_guard = classify_regulatory_risk(reg_risk)
            self._record_stage("regulatory_guardrail", reg_guard["status"] != "DATA_UNAVAILABLE", reg_guard["reason"])
        except Exception as e_reg:
            # 2026-10-21 修復(靜默失效 BUILD): 舊碼 `pass` 使處置股清單讀取失敗
            #   與「沒有任何法規限制」完全同形 → 卡片照樣用 ACTIVE 建議開倉。
            reg_guard = classify_regulatory_risk(error=e_reg)
            self._record_stage("regulatory_guardrail", False, e_reg)
        is_disqualified_reg = bool(reg_guard["is_disposition"])
        reg_guard_unavailable = reg_guard["status"] == "DATA_UNAVAILABLE"
        reg_guard_reason = reg_guard["reason"]
        if reg_guard["status"] == "DISPOSITION":
            regime_mult = 0.0
            regime_label = "當日處置，新增部位預算 0%"
        elif reg_guard["status"] == "WARNING":
            regime_mult = min(regime_mult, 0.5)
            regime_label += " [列為注意股票，僅供觀察]"
        elif reg_guard_unavailable:
            regime_mult = 0.0
            regime_label += f" [法規狀態不可用 風控歸零 0.0x: {reg_guard_reason}]"

        breadth_info = None
        try:
            from .market_breadth_engine import get_latest_market_breadth
            breadth_info = get_latest_market_breadth(target_date=signal_date)
            if breadth_info and breadth_info.get("date") == signal_date:
                b_mul = breadth_info["risk_multiplier"]
                if type(b_mul) not in (int, float) or not (0 <= b_mul <= 1 or b_mul == 1.1):
                    raise ValueError("市場寬度倍率無效")
                # These indicators can trim the existing budget, never expand it.
                breadth_info = dict(breadth_info, applied_risk_multiplier=min(1., b_mul))
                regime_mult *= breadth_info["applied_risk_multiplier"]
                if b_mul > 1:
                    regime_label += " [市場寬度偏強，維持原風險上限]"
                # AUDIT A-13: 不再用寫死清單當備援；市值排名不可用時回空集合，
                #   本次不給予任何個股「權值股豁免」，而不是暗中假設前五檔。
                mega_caps = breadth_info.get('mega_cap_symbols') or []
                if breadth_info.get('is_tsmc_camouflage') and self.code not in mega_caps:
                    regime_mult = min(regime_mult, 0.5)
                    regime_label += " [權值股走強但市場寬度偏弱，倍率上限 0.5x]"
                elif b_mul < 1.0:
                    regime_label += f" [寬度偏弱 {b_mul}x]"
            else:
                breadth_info = None
                regime_label += " [缺少同日市場寬度]"
            self._record_stage("market_breadth", bool(breadth_info))
        except Exception as e_breadth:
            breadth_info = None
            # 寬度是「額外壓低風險」的訊號；讀不到時不適用任何乘數，但必須揭露它沒被套用。
            regime_label += f" [市場寬度不可用: {type(e_breadth).__name__}]"
            self._record_stage("market_breadth", False, e_breadth)

        # ── 3. 期交所外資台指期 OI 與選擇權 P/C Ratio 宏觀天平 (TAIFEX Macro) ──
        macro_info = None
        try:
            from .taifex_macro_engine import get_latest_taifex_macro
            macro_info = get_latest_taifex_macro(target_date=signal_date)
            if macro_info and macro_info.get("date") == signal_date:
                m_mul = macro_info["macro_risk_multiplier"]
                if type(m_mul) not in (int, float) or not (0 <= m_mul <= 1 or m_mul in (1.05, 1.15)):
                    raise ValueError("期交所風險倍率無效")
                macro_info = dict(macro_info, applied_risk_multiplier=min(1., m_mul))
                regime_mult *= macro_info["applied_risk_multiplier"]
                if m_mul > 1:
                    regime_label += " [期交所部位偏多，維持原風險上限]"
                if m_mul < 1.0:
                    regime_label += f" [期交所宏觀避險 {m_mul}x]"
            else:
                macro_info = None
                regime_label += " [缺少同日期交所資料]"
            self._record_stage("taifex_macro", bool(macro_info))
        except Exception as e_macro:
            macro_info = None
            regime_label += f" [期交所宏觀天平不可用: {type(e_macro).__name__}]"
            self._record_stage("taifex_macro", False, e_macro)

        risk_flags = []
        if margin_stress_prof and margin_stress_prof.get("stress_status") in (
            "LIQUIDATION_CASCADE", "MARGIN_CALL_WARNING"
        ):
            risk_flags.append("融資壓力情境超過警戒值")
        if not daily_execution.get("available"):
            risk_flags.append("缺少完整的流動性估計")
        if not lifecycle_info:
            risk_flags.append("缺少訊號日期檢查")
        plan = card_plan(
            score=confidence, penalties=total_penalties, evidence=evidence, as_of=signal_date,
            last_closed=closed, is_etf=is_etf, regime_ok=_regime["ok"] and market_reg_enum != MarketRegime.UNKNOWN,
            regulatory=reg_guard["status"], circuit_breaker=is_cb, risk_multiplier=regime_mult,
            entry_measured=not entry_zone_fallback_reason and tick_aligned,
            valid_prices=bool(tp and 0 < sl < entry_low <= entry_high < tp and sl < price < tp),
            net_rr=limit_upper.net_rr, net_risk_pct=risk_dist_pct, risk_flags=risk_flags,
        )
        if plan["entry_allowed"]:
            # Preserve the inputs used by the gate for downstream revalidation.
            plan["exit_slippage_ticks"] = slip_exit
            plan["net_rr_at_limit"] = limit_upper.net_rr
        plan_status = plan["status"]
        if plan["entry_allowed"]:
            action = "模擬做多觀察"
            verdict = "符合模型的模擬進場條件。分數僅描述當期指標，沒有經驗證的獲利機率。"
            position_sizing_str = (
                f"模擬情境風險預算 {plan['account_risk_pct']:.2f}%，"
                f"以區間上緣及稅費滑價推算，資金比重上限 {plan['max_allocation_pct']:.2f}%。"
                "跳空或成交不足可能擴大損失。"
            )
        else:
            action = "觀望"
            verdict = "、".join(plan["reasons"]) + "。僅保留研究觀察。"
            position_sizing_str = "只供觀察，新增部位預算 0%。"

        # ── 雙階梯動態進場與嚴格風報比 (RR) 審計 (Dual-Bracket Staged Entry with Hard RR Gate) ──
        staged_entry = None
        # 2026-12-25 (Wave 4 硬風控封堵): 處置股(DISPOSITION)、全域熔斷(is_cb)、體制乘數<=0、
        #   法規不可用或 ON-HOLD 狀態，一律不得透過 confidence>=75 繞過而產生掛單計畫。
        if (
            (not reg_guard_unavailable)
            and (not is_disqualified_reg)
            and (not is_cb)
            and (regime_mult > 0)
            and confidence >= 70.0
            and plan["entry_allowed"]
        ):

            t1_cand_price = round_to_tick(price if price <= entry_high * 1.02 else price * .99, is_etf=is_etf)


            recent_5_low = min(l[-5:]) if len(l) >= 5 else (t1_cand_price - 1.5 * atr_val)
            t1_sl = max(recent_5_low, t1_cand_price - 1.5 * atr_val)
            if t1_sl >= t1_cand_price:
                t1_sl = round(t1_cand_price - 1.2 * atr_val, 2)
            else:
                t1_sl = round(t1_sl, 2)


            t1_sl = round_to_tick(t1_sl, is_etf=is_etf)
            t1_tp = tp


            from .trading_friction import TradingFrictionEngine
            t1_friction = TradingFrictionEngine.calculate_net_rr(
                entry_price=t1_cand_price,
                stop_loss=t1_sl,
                take_profit=t1_tp,
                slippage_ticks_entry=slip_entry,
                slippage_ticks_exit=slip_exit,
                code=self.code,
            )
            t1_rr = t1_friction.net_rr or 0.0


            if t1_rr >= 1.80 and 0 < t1_sl < t1_cand_price < t1_tp:
                tier1_risk = t1_friction.net_risk / t1_cand_price * 100
                if tier1_risk > risk_dist_pct:
                    cap = math.floor(10000 * plan["account_risk_pct"] / tier1_risk) / 100
                    plan["max_allocation_pct"] = min(plan["max_allocation_pct"], cap)
                    position_sizing_str = (
                        f"兩階梯合計風險預算 {plan['account_risk_pct']:.2f}%，"
                        f"按較高風險估計資金比重上限 {plan['max_allocation_pct']:.2f}%。"
                        "跳空或成交不足可能擴大損失。"
                    )
                staged_entry = {
                    "enabled": True,
                    "tier1": {
                        "label": "第一階梯先遣底倉 (防踏空)",
                        "weight_pct": 35,
                        "target_price": t1_cand_price,
                        "stop_loss": t1_sl,
                        "take_profit": t1_tp,
                        "rr": round(t1_rr, 2),
                        "mode": "市價/淺回踩進場 (嚴守緊湊止損)"
                    },
                    "tier2": {
                        "label": "第二階梯核心主攻 (攤低成本)",
                        "weight_pct": 65,
                        "range": (round(entry_low, 2), round(entry_high, 2)),
                        "stop_loss": round(sl, 2),
                        "take_profit": round(tp, 2) if tp else None,
                        "rr": round(rr_lim, 2) if rr_lim else None,
                        "mode": "關鍵支撐交匯帶限價掛單"
                    }
                }
                position_sizing_str += (
                    f" ｜ 【雙階梯進場 (雙重RR驗證通過)】① 先遣底倉 35% 於 ${t1_cand_price:.2f} (獨立緊湊止損: ${t1_sl:.2f}, 階梯RR {t1_rr:.2f}:1)；② 核心主攻 65% 於買區 $"
                    f"{entry_low:.2f}~${entry_high:.2f} 逢低限價承接 (買區RR {rr_lim:.2f}:1)。"
                )
            else:
                staged_entry = {
                    "enabled": False,
                    "rejected_tier1": {
                        "target_price": t1_cand_price,
                        "stop_loss": t1_sl,
                        "take_profit": t1_tp,
                        "rr": round(t1_rr, 2),
                        "reason": f"高位淺進場淨盈虧比不足 (RR {t1_rr:.2f}:1 < 1.80:1，肉少刺多)，觸發風控保護，強制關閉第一階梯追價，僅保留深層核心買區掛單"
                    },
                    "tier2": {
                        "label": "核心防守買區",
                        "weight_pct": 100,
                        "range": (round(entry_low, 2), round(entry_high, 2)),
                        "stop_loss": round(sl, 2),
                        "rr": round(rr_lim, 2) if rr_lim else None,
                        "mode": "限價回踩承接"
                    }
                }
                position_sizing_str += (
                    f" ｜ 【風控否決高位追價】若於高位 ${t1_cand_price:.2f} 介入，淨盈虧比僅 {t1_rr:.2f}:1 (<1.8:1 門檻，空間不足)，嚴禁高位開倉！請耐性等待回踩核心買區 $"
                    f"{entry_low:.2f}~${entry_high:.2f} (限價買區 RR 升至 {rr_lim:.2f}:1)。"
                )

        display_symbol = f"{self.code} {stock_name}".strip() if stock_name else self.code

        card = DecisionCard(
            symbol=display_symbol,
            market=MarketType.TW_STOCK,
            direction=SignalDirection.LONG if plan["entry_allowed"] else SignalDirection.NEUTRAL,
            regime=market_reg_enum,
            action=action,
            confidence=confidence,
            price=price,
            entry_range=(round(entry_low, 2), round(entry_high, 2)),
            staged_entry=staged_entry,
            staged_exit=staged_exit,
            stop_loss=round(sl, 2),
            take_profit=round(tp, 2) if tp else None,
            rr_ratio=rr_lim,
            rr_market=rr_mkt,
            rr_limit=rr_lim,
            session_tag=session_tag,
            position_advice=position_sizing_str,
            liquidity_cap=liquidity_cap_str,
            verdict=verdict,
            dimensions=dimensions,
            raw_data={
                "data_date": signal_date, "board": board, "stock_name": stock_name,
                "chart_pattern": m_patterns_list[0] if m_patterns_list else None,
                "engine_health": self._health_snapshot(),
                # AUDIT A-11: 供 core.staged_entry 用真實 ATR 計算階梯，
                #   而不是以進場區寬度近似波動度。
                "atr": round(float(atr_val), 4),
                "staged_entry": staged_entry,
                "staged_exit": staged_exit,
                "staged_exit_str": staged_exit_str,
                "playbook_warnings": playbook_warnings,
                "inst_cost": None,  # Actual investor holdings and execution prices are unknown.
                "volume_weighted_typical_20": inst_cost if chip_res.vwap_sessions >= 20 else None,
                "valuation_inputs": valuation_inputs,
                "decayed_vwap": cost_prof['decay_cost']['decayed_vwap'] if (cost_prof and 'decay_cost' in cost_prof) else None,
                "decay_turnover_pct": cost_prof['decay_cost']['cumulative_turnover_pct'] if (cost_prof and 'decay_cost' in cost_prof) else None,
                "decay_cycles": cost_prof['decay_cost']['turnover_cycles'] if (cost_prof and 'decay_cost' in cost_prof) else None,
                "fair_price": fair_price,
                "fair_bear": fair_bear,
                "fair_bull": fair_bull,
                "pe_bands": bands,
                "valuation_reliability": None,
                "valuation_reason": valuation_reason,
                "pe_range": scenario.get("pe_range") if fair_price else None,
                "cyclical": cyclical,
                "margin_pct": margin_pct,
                "take_profit_1": round(tp1, 2) if tp1 else None,
                "take_profit_2": tp2,
                "dual_tp_str": dual_tp_str,
                "fscore": curr_fs_measured,
                "fscore_status": fscore_status,
                "fscore_reason": fscore_reason,
                "market_regime": market_reg_str,
                "market_regime_reason": market_reg_reason,
                "market_pause": _regime.get("market_pause"),
                "regime_multiplier": regime_mult,
                "regime_label": regime_label,
                "data_status": {
                    "entry_zone": "MEASURED" if not entry_zone_fallback_reason else "SYNTHESIZED_FALLBACK",
                    "entry_zone_reason": entry_zone_fallback_reason,
                    "tick_alignment": "ALIGNED" if tick_aligned else "UNAVAILABLE",
                    "regulatory_guardrail": reg_guard["status"],
                    "regime_sizing": _regime["regime_name"],
                    "current_session": signal_date == closed,
                    "adjustment_gap_check": gap_check,
                },
                "base_score": base_score,
                "base_breakdown": base_breakdown_str,
                "weight_policy": regime_weight_tag,
                "pillar_weights": evidence["weights"],
                "evidence": evidence, "plan": plan, "kelly": _regime["kelly"],
                "sub_pillar_formulas": {
                    "sector": sec_sub_formula,
                    "chips": chip_res.formula_detail,
                    "revenue": rev_res.formula_detail if rev_res else "月營收歷史資料不足",
                    "fundamental": fund_sub_formula,
                    "technicals": tech_sub_formula
                },
                "penalties": penalties,
                "total_penalties": total_penalties,
                "formula_str": formula_str,
                "penalty_details": penalty_details,
                "plan_status": plan_status,
                "entry_zone_desc": entry_zone_desc,
                "entry_status_hint": entry_status_hint,
                "invalidation_rules": invalidation_rules,
                "trailing_stop": trailing_stop_str,
                "margin_stress": margin_stress_prof,
                "anchored_vwap": avwap_prof,
                "tdcc_profile": tdcc_prof,
                "sl_basis": sl_basis,
                "position_sizing": position_sizing_str,
                "tick_aligned": tick_aligned,
                "lifecycle": lifecycle_info,
                "support_grade": support_grade_info,
                "regulatory_risk": reg_risk,
                "market_breadth": breadth_info,
                "taifex_macro": macro_info,
                "short_interest": sq_prof,
                "margin_chip": m_prof
            }
        )

        return card if plan["entry_allowed"] else mask_execution(card)

    def _analyze_crypto(self) -> Optional[DecisionCard]:
        import crypto_futures as cf
        import tw_technical as ta
        import structure_filter as sf
        import entryzone_v4 as ez
        import harmonic as hm
        # 2026-10-04 修復: 原本缺這行, downstream 的 pt.detect_continuation 在
        # try/except 內拋 NameError 被吞掉, 導致 crypto 決策卡「幾何整理形態」
        # 維度從未產生 (TW 路徑 :70 有, crypto 路徑漏了)。
        import patterns as pt

        # 1. 符號正規化 (支援 BTCUSDT, BTC-USD, BTC, ETH 等)
        code = self.code.upper().strip()
        if code.endswith('-USD'):
            base = code[:-4]
            binance_sym = f'{base}USDT'
            ysym = code
        elif code.endswith('USDT') or code.endswith('BUSD') or code.endswith('USDC'):
            binance_sym = code
            ysym = cf.SYM2CODE.get(binance_sym, f'{code[:-4]}-USD')
        else:
            binance_sym = f'{code}USDT'
            ysym = cf.SYM2CODE.get(binance_sym, f'{code}-USD')

        # 2. 獲取 4h 與 1h K 線 (首選 Binance 官方實時端點)
        ohlcv_4h = cf.get_ohlcv(ysym, '4h', '3mo', prefer_binance=True)
        if not ohlcv_4h or not ohlcv_4h[3] or len(ohlcv_4h[3]) < 30:
            return None
        o4, h4, l4, c4, v4 = ohlcv_4h
        # 2026-10-10 (bugfix): 與 TW 路徑同理，空報價列不得流入計算。
        if c4[-1] is None:
            return None
        price = c4[-1]
        n4 = len(c4)

        o1, h1, l1, c1, v1 = None, None, None, None, None
        try:
            ohlcv_1h = cf.get_ohlcv(ysym, '1h', '1mo', prefer_binance=True)
            if ohlcv_1h and ohlcv_1h[3] and len(ohlcv_1h[3]) >= 30:
                o1, h1, l1, c1, v1 = ohlcv_1h
            self._record_stage("crypto_hourly_ohlcv", o1 is not None)
        except Exception as e_1h:
            # 1h 時框是可選增強（無它仍可用 4h 決策），但不能默默當作「無此資料」。
            self._record_stage("crypto_hourly_ohlcv", False, e_1h)

        dimensions = []

        # ── A. 大盤市況與 BTC 關聯 (Macro & BTC Dominance) ──
        # 2026-10-21 修復(靜默失效 BUILD): 舊碼在讀取失敗時寫下「BTC 盤態正常」與
        #   「盤整」，等於用一句安心的話冒充讀數。改為明確不可用狀態。
        crypto_regime_status = 'UNAVAILABLE'
        try:
            regime_data = cf.market_regime_crypto()
            if regime_data:
                btc_note = regime_data.get('note') or (
                    f"BTC 24h {regime_data['btc_chg']:+.1f}%" if regime_data.get('btc_chg') is not None
                    else 'BTC 24h 報價不可用'
                )
                crypto_regime_str = regime_data.get('regime') or 'UNKNOWN'
                crypto_regime_status = 'MEASURED' if regime_data.get('regime') else 'PARTIAL'
            else:
                btc_note = 'BTC 盤勢不可用（market_regime_crypto 無回傳值）'
                crypto_regime_str = 'UNKNOWN'
            self._record_stage("crypto_market_regime", crypto_regime_status == 'MEASURED')
        except Exception as e_creg:
            btc_note = f'BTC 盤勢不可用（{type(e_creg).__name__}: {e_creg}）'
            crypto_regime_str = 'UNKNOWN'
            self._record_stage("crypto_market_regime", False, e_creg)

        # ── B. 合約衍生品資金面 (Funding, OI & Long/Short Ratio) ──
        funding_rate = cf.get_funding(binance_sym, limit=1)
        oi = cf.get_oi(binance_sym)
        oi_chg = cf.get_oi_chg(binance_sym, hours=24)
        ls_ratio = cf.get_longshort(binance_sym)

        funding_str = f'{funding_rate:+.4f}%' if funding_rate is not None else 'N/A'
        oi_str = f'{oi:,.1f}' if oi is not None else 'N/A'
        # 舊碼把缺失的 OI 變化寫成 '0.0%'（假裝量測到「無變化」），並把缺失的資金費率
        # 詮釋成「費率正常」、缺失的多空比詮釋成「多空平衡」——三個都是無讀數的安心詞。
        oi_chg_str = f'{oi_chg:+.2f}%' if oi_chg is not None else 'N/A（不可用）'
        ls_str = f'{ls_ratio:.2f}' if ls_ratio is not None else 'N/A'

        fund_interp = cf._funding_interpret(funding_rate) if funding_rate is not None else '費率不可用'
        ls_interp = cf._ls_interpret(ls_ratio) if ls_ratio is not None else '多空比不可用'
        deriv_unavailable = [
            name for name, val in (
                ('資金費率', funding_rate), ('未平倉量', oi), ('多空人數比', ls_ratio),
            ) if val is None
        ]

        deriv_score = 70
        if ls_ratio and ls_ratio > 1.2:
            deriv_score += 10
        elif ls_ratio and ls_ratio < 0.8:
            deriv_score -= 10
        if funding_rate is not None and abs(funding_rate) < 0.02:
            deriv_score += 5

        deriv_desc_lines = [
            f'資金費率: {funding_str} ({fund_interp}) | 多空人數比: {ls_str} ({ls_interp})',
            f'    ↳ 未平倉持倉量 (OI): {oi_str} (24h變化: {oi_chg_str})',
            f'    ↳ BTC 大盤背景: {btc_note} (市場環境: {crypto_regime_str})',
        ]
        if deriv_unavailable:
            deriv_desc_lines.append(
                f"    ↳ 衍生品讀數不可用: {'、'.join(deriv_unavailable)}；本維度以中性 70 分計入（政策值，非讀數）"
            )
        dimensions.append({
            'name': '合約資金面 (Derivatives Flow)',
            'score': deriv_score,
            'desc': '\n'.join(deriv_desc_lines),
        })

        # ── C. 多週期共振 (MTF Resonance) ──
        mtf_score = 60
        mtf_dir = '盤整'
        try:
            level, mtf_dir, _ = cf.mtf_direction(ysym)
            mtf_score = 85 if mtf_dir == '多頭' else (40 if mtf_dir == '空頭' else 60)
            mtf_desc = f'長/中/短三層時框共振: 【{mtf_dir}】 (共振強度: {level}/3)'
            self._record_stage("crypto_mtf", True)
        except Exception as e_mtf:
            # 舊碼寫 '多週期共振: 運算正常' —— 一次失敗被印成「運算正常」。
            mtf_dir = 'UNKNOWN'
            mtf_score = 60
            mtf_desc = f'多週期共振不可用（{type(e_mtf).__name__}: {e_mtf}）；本維度以中性 60 分計入（政策值）'
            self._record_stage("crypto_mtf", False, e_mtf)
        dimensions.append({
            'name': '多週期共振 (MTF Resonance)',
            'score': mtf_score,
            'desc': mtf_desc,
        })

        # ── D. SMC 結構與訂單流 (SMC & FVG) ──
        sc_score = 60
        struct_desc_lines = []
        try:
            sc, scdesc, sc_confirm, sc_reversal = cf.structure_crypto_split(o4, h4, l4, c4, v4, o1, h1, l1, c1, v1)
            sc_score = sc
            struct_desc_lines.append(f'4h 結構評級: {sc}/100 | {scdesc}')
            self._record_stage("crypto_structure", True)
        except Exception as e_struct:
            # 舊碼寫 '4h 結構確認就位' —— 結構引擎掛掉卻回報「就位」。
            struct_desc_lines.append(
                f'4h 結構不可用（{type(e_struct).__name__}: {e_struct}）；評分 60 為中性政策值'
            )
            self._record_stage("crypto_structure", False, e_struct)

        fvg4 = sf.fvg_zone(list(h4), list(l4), list(c4), lookback=60)
        active_bull_fvg = [g for g in fvg4 if g.get('side') == 'bull' and not g.get('mitigated')]
        active_bear_fvg = [g for g in fvg4 if g.get('side') == 'bear' and not g.get('mitigated')]
        fvg_ce = None
        if active_bull_fvg:
            top_fvg = active_bull_fvg[-1]
            fvg_ce = (top_fvg['bottom'] + top_fvg['top']) / 2.0
            struct_desc_lines.append(f"    ↳ 4h 多頭 FVG 支撐: {top_fvg['bottom']:.2f} ~ {top_fvg['top']:.2f} | 回補 50% CE: {fvg_ce:.2f}")
        elif active_bear_fvg:
            top_fvg = active_bear_fvg[-1]
            fvg_ce = (top_fvg['bottom'] + top_fvg['top']) / 2.0
            struct_desc_lines.append(f"    ↳ 4h 空頭 FVG 阻力: {top_fvg['bottom']:.2f} ~ {top_fvg['top']:.2f} | 回測 50% CE: {fvg_ce:.2f}")

        sweep_res = sf.detect_sweep(h4, l4, c4)
        if sweep_res and (sweep_res.get('bull_sweep') or sweep_res.get('bear_sweep')):
            lvl = sweep_res.get('level') or sweep_res.get('price_level', c4[-1])
            if sweep_res.get('bull_sweep'):
                struct_desc_lines.append(f'    ↳ 流動性掃除:  觸發多頭獵殺反轉 (Bull Sweep @ {lvl:.2f})')
            elif sweep_res.get('bear_sweep'):
                struct_desc_lines.append(f'    ↳ 流動性掃除:  觸發空頭誘多掃除 (Bear Sweep @ {lvl:.2f})')

        dimensions.append({
            'name': 'SMC 結構與訂單流 (SMC & FVG)',
            'score': sc_score,
            'desc': '\n'.join(struct_desc_lines),
        })

        # ── E. K棒短線反轉觸發 ──
        try:
            import candlestick_reversal as cr
            rev4 = cr.detect_reversal(o4, h4, l4, c4)
            if rev4:
                pat_name_map = {
                    'hammer': '錘子線 (Hammer)',
                    'inverted_hammer': '倒錘線 (Inverted Hammer)',
                    'bull_engulfing': '看漲吞噬 (Bullish Engulfing)',
                    'morning_star': '啟明星 (Morning Star)',
                    'piercing': '曙光初現 (Piercing Line)',
                }
                p_disp = pat_name_map.get(rev4['pattern'], rev4['pattern'])
                pos_disp = {'trend_end': '跌勢末段反轉', 'support': '關鍵支撐確認', 'mid': '上升趨勢回踩', 'noise': '區間整理'}.get(rev4['position'], rev4['position'])
                dimensions.append({
                    'name': 'K棒短線反轉 (Candle Trigger)',
                    'score': rev4['strength'],
                    'desc': f"4h時框偵測到【{p_disp}】 (形態強度: {rev4['strength']}/100 | 位置: {pos_disp})\n    ↳ 實證下影線支撐錨點: {rev4.get('ztl'):.2f}",
                })
            self._record_stage("crypto_candle_reversal", True)
        except Exception as e_crypto_candle_reversal:
            self._record_stage("crypto_candle_reversal", False, e_crypto_candle_reversal)

        # ── F. 幾何整理與形態延續 ──
        cont_list_crypto = []
        try:
            for lb in (40, 60):
                if len(c4) >= lb:
                    for cp in pt.detect_continuation(h4, l4, c4, v4, lookback=lb, params={'atr_mult': 0.75, 'vol_mult': 1.2, 'tf': '4h'}):
                        if cp['type'] not in [x['type'] for x in cont_list_crypto]:
                            cont_list_crypto.append(cp)
            self._record_stage("crypto_continuation", True)
        except Exception as e_crypto_continuation:
            self._record_stage("crypto_continuation", False, e_crypto_continuation)

        pat_geom_score = 60
        cp_type = ''
        if cont_list_crypto:
            cp_top = cont_list_crypto[0]
            cp_type = cp_top.get('type', '整理形態')
            cp_status = cp_top.get('status', '整理中')
            cp_bk = cp_top.get('breakout', price)
            cp_target = cp_top.get('target', price)
            cp_stop = cp_top.get('stop', price)
            cp_note = cp_top.get('note', '')
            if '上升' in cp_type or ('對稱' in cp_type and cp_top.get('_dir_up', True)) or '多' in cp_type:
                pat_geom_score = 85 if '已突破' in cp_status else 75
            elif '下降' in cp_type or '空' in cp_type:
                pat_geom_score = 40
            else:
                pat_geom_score = 60
            dimensions.append({
                'name': '幾何整理形態 (Continuation Pattern)',
                'score': int(pat_geom_score),
                'desc': f'【{cp_type}】({cp_status}) | 關鍵突破位: {cp_bk:.2f}  目標: {cp_target:.2f} (防守: {cp_stop:.2f})\n    ↳ 形態備註: {cp_note}',
            })

        harmonics_score = 60
        try:
            harmonics = hm.detect_harmonic(h4, l4, c4)
            if harmonics:
                latest_h = harmonics[-1]
                h_name = latest_h.get('pattern', '和諧形態')
                h_dir = '看漲' if latest_h.get('direction') == 'bullish' else '看跌'
                h_prz = latest_h.get('prz', price)
                harmonics_score = 85 if latest_h.get('direction') == 'bullish' else 40
                dimensions.append({
                    'name': '諧波形態 (Harmonic)',
                    'score': harmonics_score,
                    'desc': f'偵測到 {h_name} ({h_dir}) | 潛在反轉區(PRZ): {h_prz:.2f}',
                })
            self._record_stage("crypto_harmonic", True)
        except Exception as e_crypto_harmonic:
            self._record_stage("crypto_harmonic", False, e_crypto_harmonic)

        # ── 空方 Alpha 檢查 ──
        is_short = (mtf_dir == '空頭' and sc_score < 45)


        if is_short and not getattr(cf, 'ENABLE_SHORT_ALPHA', False):
            return None


        liq_info = {}
        liq_status = 'UNAVAILABLE'
        liq_reason = 'calculate_liquidation_clusters 無回傳值'
        long_50 = price * 0.985
        short_50 = price * 1.015
        mag_dir = '清算資料不可用'
        mag_intensity = '未知'
        liq_score = 70
        try:
            liq_info = cf.calculate_liquidation_clusters(
                price=price,
                h=h4,
                l=l4,
                v=v4,
                funding_rate=funding_rate,
                ls_ratio=ls_ratio,
            )
            if liq_info:
                liq_status = (
                    'MEASURED'
                    if liq_info.get('long_100x') is not None and liq_info.get('short_100x') is not None
                    else 'PARTIAL'
                )
                long_100 = liq_info.get('long_100x', price * 0.995)
                long_50 = liq_info.get('long_50x', price * 0.985)
                long_25 = liq_info.get('long_25x', price * 0.965)
                short_100 = liq_info.get('short_100x', price * 1.005)
                short_50 = liq_info.get('short_50x', price * 1.015)
                short_25 = liq_info.get('short_25x', price * 1.035)
                mag_dir = liq_info.get('magnet_direction', '雙向清算')
                mag_intensity = liq_info.get('magnet_intensity', '常態')
                mag_warn = liq_info.get('risk_warning', '')


                if '向上' in mag_dir and not is_short:
                    liq_score = 88
                elif '向下' in mag_dir and is_short:
                    liq_score = 88
                elif '向下' in mag_dir and not is_short:
                    liq_score = 50
                elif '向上' in mag_dir and is_short:
                    liq_score = 50
                else:
                    liq_score = 70

                liq_desc = (
                    f'【{mag_dir} | {mag_intensity}】7日波段範圍: {liq_info.get("lo_7d"):.2f} ~ {liq_info.get("hi_7d"):.2f}'
                    f'\n    ↳ 多頭爆倉點: 100x: {long_100:.2f} | 50x: {long_50:.2f} | 25x: {long_25:.2f}'
                    f'\n    ↳ 空頭強平點: 100x: {short_100:.2f} | 50x: {short_50:.2f} | 25x: {short_25:.2f}'
                    f'\n    ↳ 清算動能警告: {mag_warn}'
                )
                dimensions.append({
                    'name': '清算磁吸帶 (Liquidation Magnet)',
                    'score': liq_score,
                    'desc': liq_desc,
                })
        except Exception as e_liq:
            liq_status = 'UNAVAILABLE'
            liq_reason = f"{type(e_liq).__name__}: {e_liq}"
        if liq_status != 'MEASURED':
            # 舊碼在失敗/無回傳時直接不產生這個維度，並讓 mod2 默默用 liq_score=70，
            # 使用者只看得到「雙向清算 | 常態」這種安心詞。現在必須現形。
            detail = (
                f'清算磁吸不可用（{liq_reason}）；本維度以中性 70 分計入（政策值，非讀數）'
                if liq_status == 'UNAVAILABLE'
                else '清算磁吸僅部分可用（爆倉點以現價偏移推定，非量測值）'
            )
            dimensions.append({
                'name': '清算磁吸帶 (Liquidation Magnet)',
                'score': liq_score,
                'desc': detail,
            })


        n_sub = min(80, len(c4))
        if not is_short:
            z = ez.entry_zone_v4(
                o4[-n_sub:], h4[-n_sub:], l4[-n_sub:], c4[-n_sub:], [float(x) if x else 0 for x in v4[-n_sub:]],
                price=price, use_120=False, dyn_atr=True, atr_p=7
            )
            # 2026-10-21: 舊碼在 entry_zone_v4 回空時以現價 ±% 現造進場區/止損/目標，
            #   卡片於是把「引擎沒回話」印成一個可執行區間。此處仍保留暫定值供顯示，
            #   但標記 entry_zone_status，後續計畫狀態不得因此進入 ACTIVE。
            entry_zone_status = 'MEASURED'
            if z.get('entry_low') is None or z.get('entry_high') is None or z.get('stop') is None:
                entry_zone_status = 'SYNTHESIZED_FALLBACK'
            if fvg_ce and fvg_ce < price and fvg_ce > price * 0.95:
                entry_low = active_bull_fvg[-1]['bottom']
                entry_high = fvg_ce
            else:
                entry_low = z.get('entry_low') or price * 0.985
                entry_high = z.get('entry_high') or price * 1.005

            entry_mid = (entry_low + entry_high) / 2.0
            sl = z.get('stop') or entry_low * 0.975
            tp = z.get('target1') or price * 1.05
            direction_str = 'long'
            if price > entry_high:
                entry_status_hint = '等待回踩確認 (Pullback)'
                action = '回踩進場做多'
            elif price < entry_low:
                entry_status_hint = '等待放量突破/站上確認 (Reclaim)'
                action = '等待站上做多'
            else:
                entry_status_hint = '已就位支撐交匯區 (In-Zone)'
                action = '區間掛單做多'
        else:
            v_sub = [float(x) if x else 0.0 for x in v4[-n_sub:]]
            sz = cf.entry_zone_short(o4[-n_sub:], h4[-n_sub:], l4[-n_sub:], c4[-n_sub:], v_sub, price=price, atr_p=7)
            entry_zone_status = 'MEASURED'
            if sz.get('entry_low') is None or sz.get('entry_high') is None or sz.get('stop') is None:
                entry_zone_status = 'SYNTHESIZED_FALLBACK'
            entry_low = sz.get('entry_low') or price * 0.995
            entry_high = sz.get('entry_high') or price * 1.015
            entry_mid = (entry_low + entry_high) / 2.0
            sl = sz.get('stop') or entry_high * 1.025
            tp = sz.get('target1') or price * 0.95
            direction_str = 'short'
            if price < entry_low:
                entry_status_hint = '等待反彈確認 (Bounce)'
                action = '反彈掛單做空'
            elif price > entry_high:
                entry_status_hint = '等待跌破確認 (Breakdown)'
                action = '破位追空'
            else:
                entry_status_hint = '已就位壓力交匯區 (In-Zone)'
                action = '空頭順勢開空'


        net_rr_lim, cost_pct = cf.net_rr(entry_mid, sl, tp, direction_str, funding_rate, maker=True)
        net_rr_mkt, _ = cf.net_rr(price, sl, tp, direction_str, funding_rate, maker=False)
        # 2026-10-21 修復(靜默失效 BUILD): 舊碼把「算不出來」的淨 RR 填成恰好 1.5，
        #   而下方風控閘門是 rr_lim < 1.5 —— 失敗讀取因此永遠通過 RR 檢查。
        rr_lim_measured = bool(net_rr_lim and net_rr_lim > 0)
        rr_mkt_measured = bool(net_rr_mkt and net_rr_mkt > 0)
        rr_lim = round(net_rr_lim, 2) if rr_lim_measured else 1.5
        rr_mkt = round(net_rr_mkt, 2) if rr_mkt_measured else 1.0





        mod1_score = float(mtf_score)
        mod2_score = round(deriv_score * 0.5 + liq_score * 0.5, 1)
        pattern_cand = max(pat_geom_score, harmonics_score)
        mod3_score = round(sc_score * 0.6 + pattern_cand * 0.4, 1)
        base_crypto_score = round(mod1_score * 0.35 + mod2_score * 0.35 + mod3_score * 0.3, 1)


        crypto_penalties = []
        total_crypto_penalties = 0.0


        mag_conflict = False
        if not is_short and '向下' in mag_dir and ('強烈' in mag_intensity or '顯著' in mag_intensity):
            crypto_penalties.append('清算磁吸逆勢衝突 [-15.0] (多頭防守遭遇向下強烈爆倉磁吸，存在下砸清算踩踏風險)')
            total_crypto_penalties += 15.0
            mag_conflict = True
        elif is_short and '向上' in mag_dir and ('強烈' in mag_intensity or '顯著' in mag_intensity):
            crypto_penalties.append('清算磁吸逆勢衝突 [-15.0] (空頭承壓遭遇向上強烈逼空磁吸，存在軋空軋爆風險)')
            total_crypto_penalties += 15.0
            mag_conflict = True


        rr_too_low = False
        if not rr_lim_measured or not rr_mkt_measured:
            rr_unavailable = True
            crypto_penalties.append('淨盈虧比不可用 (net_rr 無法計算；不以 1.50 代填通過風控)')
            total_crypto_penalties += 10.0
        else:
            rr_unavailable = False
        if rr_lim_measured and rr_lim < 1.5:
            crypto_penalties.append(f'真實淨盈虧比不足 [-10.0] (回踩限價 Net RR: {rr_lim:.2f} < 1.50，期望值結構偏低)')
            total_crypto_penalties += 10.0
            rr_too_low = True

        confidence = round(max(10.0, min(100.0, base_crypto_score - total_crypto_penalties)), 1)
        penalty_details = ' | '.join(crypto_penalties) if crypto_penalties else '無 (多空結構與風控邊界自洽)'

        formula_str = (
            f'基準分 [{base_crypto_score:.1f}] - 跨維度懲罰 ['
            f'{total_crypto_penalties:.1f}] = 最終結構分 ['
            f'{confidence:.1f}]'
        )
        base_breakdown = f'多週期 35%×[{mod1_score:.1f}] + 衍生品與清算 35%×[{mod2_score:.1f}] + 幾何結構 30%×[{mod3_score:.1f}] = {base_crypto_score:.1f}'

        sub_pillar_formulas = {
            '多週期共振 [35%]': f'4h/1h/15m 三時框評分: {mod1_score:.1f} ({mtf_dir})',
            '衍生品與清算 [35%]': f'資金與OI: {deriv_score} (費率 {funding_str}, LS {ls_str}) + 清算磁吸: {liq_score} ({mag_dir} | {mag_intensity})',
            '幾何結構與訂單流 [30%]': f'SMC 訂單塊評分: {sc_score} + 幾何/諧波形態: {pattern_cand} ({cp_type if cont_list_crypto else "未偵測到整理形態"})',
        }


        if mag_conflict or rr_too_low or rr_unavailable or entry_zone_status != 'MEASURED':
            reason_parts = []
            if mag_conflict:
                reason_parts.append('向下清算強烈磁吸帶引力過大')
            if rr_too_low:
                reason_parts.append(f'真實淨 RR {rr_lim:.2f} 低於 1.50 底線')
            if rr_unavailable:
                reason_parts.append('淨盈虧比不可用（net_rr 未回傳有效值）')
            if entry_zone_status != 'MEASURED':
                reason_parts.append('進場區間為暫定推定值（entry zone 引擎未回傳完整區間/止損）')
            plan_status = f"【暫緩掛單 (ON-HOLD)】 (觸發風控熔斷: {'；'.join(reason_parts)})"
            action = '觀望防守 / 嚴防插針獵殺'
        else:
            plan_status = '【計畫執行 (ACTIVE)】 (多維共振就緒，淨盈虧比符合交易數學)'

        invalidation_rules = []
        if not is_short:
            invalidation_rules.append(f'4h 收盤實體跌破關鍵止損位 {sl:.2f}')
            invalidation_rules.append(f'盤中若下殺爆破 50x 多頭爆倉密集區 {long_50:.2f} 且未迅速收回，多頭結構全面失效')
            invalidation_rules.append('資金費率異常飆升 (>+0.05%) 顯示散戶多頭過熱，防範多殺多踩踏')
        else:
            invalidation_rules.append(f'4h 收盤實體突破關鍵止損位 {sl:.2f}')
            invalidation_rules.append(f'盤中若拉抬爆破 50x 空頭強平密集區 {short_50:.2f} 且站穩，空頭結構全面失效')

        mag_dir_tag = liq_info.get('magnet_direction', '雙向清算')
        verdict = f"{'多方結構佔優' if not is_short else '空方承壓結構'} | {mag_dir_tag} | 資金費率 {funding_str} | 回踩掛單淨 RR {rr_lim:.2f}:1"


        trailing_stop_str = None
        try:
            import trailing_stop as ts
            ts_res = ts.trailing_stop(h4, l4, c4, direction='short' if is_short else 'long')
            ce_val = ts_res.get('chandelier')
            st_val = ts_res.get('supertrend')
            st_dir = ts_res.get('supertrend_dir', '多頭' if not is_short else '空頭')
            if ce_val is not None and st_val is not None:
                trailing_stop_str = f'Chandelier 吊燈止損: {ce_val:.2f} (動態 ATR 防線) | SuperTrend 防線: {st_val:.2f} ({st_dir})'
            self._record_stage("trailing_stop_crypto", True)
        except Exception as e_trailing_stop_crypto:
            self._record_stage("trailing_stop_crypto", False, e_trailing_stop_crypto)


        risk_dist = abs(entry_mid - sl)
        risk_dist_pct = (risk_dist / entry_mid * 100.0) if entry_mid > 0 else 5.0
        pos_limit_pct = round(100.0 / risk_dist_pct, 1) if risk_dist_pct > 0 else 20.0
        lev_implied = round(pos_limit_pct / 100.0, 1)
        position_sizing_str = f'單筆固定 1% 帳戶風險定倉 -> 建議名義持倉上限: {pos_limit_pct:.1f}% 淨值 (隱含槓桿: {lev_implied:.1f}x | 承擔止損距離: {risk_dist_pct:.1f}%)'


        hedge_status = None
        try:
            btc_candles = cf.get_candles('BTCUSDT', interval='4h', limit=210)
            if btc_candles and len(btc_candles) >= 200:
                btc_c_list = [x[4] for x in btc_candles]
                btc_ma200 = sum(btc_c_list[-200:]) / 200.0
                btc_is_bear = btc_c_list[-1] < btc_ma200
                if btc_is_bear and ls_ratio and ls_ratio > 1.3:
                    hedge_status = f'【觸發 Paper V2 避險警戒】BTC 跌破 4h MA200 ({btc_ma200:.1f})，多空比 ({ls_ratio:.2f}) 偏高，建議對沖放空或減碼多單避險'
                elif btc_is_bear:
                    hedge_status = f'【Paper V2 避險防禦】BTC 處於 4h MA200 ({btc_ma200:.1f}) 下方空頭環境，嚴控多單槓桿與部位'
                else:
                    hedge_status = f'【Paper V2 避險監控】BTC 位於 4h MA200 ({btc_ma200:.1f}) 上方多頭環境，未觸發空頭避險閘門'
            else:
                hedge_status = '【Paper V2 避險監控】不可用（BTC 4h K 線不足 200 根，未達 MA200 判準）'
        except Exception as e_hedge:
            # 舊碼把讀取失敗寫成「常態多空監控」——失敗被印成「一切正常」。
            hedge_status = f'【Paper V2 避險監控】不可用（{type(e_hedge).__name__}: {e_hedge}）'

        return DecisionCard(
            symbol=binance_sym,
            market=MarketType.CRYPTO_FUTURES,
            regime=MarketRegime.BULL if crypto_regime_str == '多頭' else (MarketRegime.BEAR if crypto_regime_str == '空頭' else MarketRegime.RANGE),
            action=action,
            confidence=confidence,
            price=price,
            entry_range=(round(entry_low, 2), round(entry_high, 2)),
            stop_loss=round(sl, 2),
            take_profit=round(tp, 2),
            rr_ratio=rr_lim,
            rr_market=rr_mkt,
            rr_limit=rr_lim,
            session_tag='24H 全天候合約',
            verdict=verdict,
            dimensions=dimensions,
            raw_data={
                'engine_health': self._health_snapshot(),
                'funding_rate': funding_rate,
                'oi': oi,
                'ls_ratio': ls_ratio,
                'liq_info': liq_info,
                'base_breakdown': base_breakdown,
                'sub_pillar_formulas': sub_pillar_formulas,
                'formula_str': formula_str,
                'penalty_details': penalty_details,
                'plan_status': plan_status,
                'invalidation_rules': invalidation_rules,
                'entry_status_hint': entry_status_hint,
                'trailing_stop': trailing_stop_str,
                'position_sizing': position_sizing_str,
                'hedge_status': hedge_status,
                # 2026-10-21: 每個非量測維度都帶出狀態，讓下游能區分「真的中性」與「讀不到」。
                'data_status': {
                    'market_regime': crypto_regime_status,
                    'liquidation': liq_status,
                    'entry_zone': entry_zone_status,
                    'net_rr': 'MEASURED' if (rr_lim_measured and rr_mkt_measured) else 'UNAVAILABLE',
                    'derivatives_missing': deriv_unavailable,
                },
            },
        )


