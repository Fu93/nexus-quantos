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

import os
import sys
from typing import Dict, Any, List, Optional
from .signals import DecisionCard, MarketType, MarketRegime, SignalDirection
from .engine_health import EngineHealthTracker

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


def evaluate_regime_sizing(confidence_score: float) -> Dict[str, Any]:
    """解析大盤體制 × 半凱利調節。

    2026-10-21 (靜默失效 BUILD): 抽成純函式以便驗證「讀取失敗 ⇒ 0.33x」的契約。
    舊碼把 exception 吞掉，`regime_mult` 停在 1.0，卡片回報「大盤常態多頭、全額定倉」
    —— 一則由失敗讀取產生的風控判決。此處的回傳值具備唯一來源：
      ok=False  ⇒ risk_multiplier 必為 UNKNOWN_RISK_MULTIPLIER，且 label 含有原因。
    """
    try:
        from .regime_sizing_engine import RegimeSizingEngine
        reg_state = RegimeSizingEngine().detect_regime()
        risk_mult = reg_state.risk_multiplier
        label = f"{reg_state.regime_name} ({reg_state.risk_multiplier}x)"
        is_cb = bool(reg_state.is_circuit_breaker)
        kelly_info = RegimeSizingEngine.calculate_fractional_kelly_multiplier(confidence_score=confidence_score)
        k_mul = kelly_info["kelly_risk_multiplier"]
        if k_mul > 0 and not is_cb:
            risk_mult = round(risk_mult * k_mul, 2)
            label += f" [{kelly_info['label']}]"
        return {
            "risk_multiplier": risk_mult,
            "label": label,
            "is_circuit_breaker": is_cb,
            "ok": True,
            "reason": None,
        }
    except Exception as exc:
        reason = f"{type(exc).__name__}: {exc}"
        return {
            "risk_multiplier": UNKNOWN_RISK_MULTIPLIER,
            "label": f"大盤體制不可用（{reason}）→ 未知視同風險 {UNKNOWN_RISK_MULTIPLIER}x",
            "is_circuit_breaker": False,
            "ok": False,
            "reason": reason,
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
    if check_result is None:
        return {"status": "DATA_UNAVAILABLE", "block_new_entries": True, "cap": 0.0,
                "is_disposition": False, "reason": "check_regulatory_risk() 無回傳值"}
    status = check_result.get("status")
    if status == "DISPOSITION":
        return {"status": "DISPOSITION", "block_new_entries": True, "cap": 0.0,
                "is_disposition": True, "reason": None}
    if status == "WARNING":
        return {"status": "WARNING", "block_new_entries": False, "cap": 0.5,
                "is_disposition": False, "reason": None}
    return {"status": "UNRESTRICTED", "block_new_entries": False, "cap": None,
            "is_disposition": False, "reason": None}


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


class UnifiedAssetEngine:
    def __init__(self, code: str, market: Optional[MarketType] = None):
        clean = code.strip()
        if market is None:
            c_up = clean.upper()
            if c_up.endswith(("USDT", "BUSD", "USDC", "-USD")) or c_up in ("BTC", "ETH", "SOL", "BNB"):
                market = MarketType.CRYPTO_FUTURES
            else:
                market = MarketType.TW_STOCK
        if market == MarketType.TW_STOCK:
            clean = clean.upper().replace(".TWO", "").replace(".TW", "").strip()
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
        return tracker.to_dict() if tracker is not None else {}

    def analyze(self) -> Optional[DecisionCard]:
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

        # 1. 取得歷史資料與股票名稱 (支援 .TW / .TWO 智能容錯)
        name_map_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "name_map.json")
        stock_name = ""
        board = None
        if os.path.exists(name_map_path):
            try:
                import json
                with open(name_map_path, "r", encoding="utf-8") as nf:
                    nmap = json.load(nf)
                if self.code in nmap:
                    stock_name = nmap[self.code].get("name", "")
                    board = nmap[self.code].get("board", None)
                self._record_stage("symbol_master", True)
            except Exception as e_symbol_master:
                self._record_stage("symbol_master", False, e_symbol_master)

        c, o, h, l, v, dates = None, None, None, None, None, None
        is_twse_num = (self.code.isdigit() and int(self.code) < 6000) or self.code in ("6415", "6669", "6533")
        boards_to_try = [board] if board else [".TW", ".TWO"] if is_twse_num else [".TWO", ".TW"]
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

        c = ta.clean(c); o = ta.clean(o); h = ta.clean(h); l = ta.clean(l)
        v = [x or 0 for x in v]
        # 2026-10-10 (bugfix): clean 只做向前填充；若整串全是 None（長期停牌/
        # Yahoo 全空報價），c[-1] 為 None 會污染下游全部計算。無價=無訊號。
        if c[-1] is None:
            return None
        price = c[-1]
        n = len(c)

        # 取得未還原收盤價 (用於除權息事件與斷層免疫分析)
        raw_c = c
        try:
            cache_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "tw_cache", f"{self.code}_TW.json")
            if not os.path.exists(cache_file):
                cache_file = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "tw_cache", f"{self.code}_TWO.json")
            if os.path.exists(cache_file):
                import json
                with open(cache_file, "r", encoding="utf-8") as cf:
                    c_data = json.load(cf)
                    if c_data.get("raw_c") and len(c_data["raw_c"]) == len(c):
                        raw_c = c_data["raw_c"]
        except Exception:
            raw_c = c

        dimensions = []

        # ── A. 產業族群與三級供應鏈圖譜 (3-Tier Supply Chain & Sector Matrix) ──
        from .sector_engine import SectorEngine
        sec_engine = SectorEngine()
        prof = sec_engine.get_stock_profile(self.code)
        sec_detail = sec_engine.analyze_sector(self.code) or sec_engine.analyze_sector(prof["sector_id"])

        regime_str = sec_detail.get('sector_regime', '【多空均衡】') if sec_detail else ""
        turnover_share = sec_detail.get('turnover_share_pct', 0.0) if sec_detail else 0.0
        turnover_lvl = sec_detail.get('turnover_level', '常態輪動') if sec_detail else ""
        rs_5d = sec_detail.get('rs_5d', 0.0) if sec_detail else 0.0
        ma20_b = sec_detail.get('ma20_breadth_pct', 0.0) if sec_detail else 0.0
        rank_str = f"全市場第 {sec_detail.get('rank')}/{sec_detail.get('total_sectors')} 名" if sec_detail else "族群排名前列"
        leader_str = f"領頭羊: {sec_detail['leader']['name']} ({sec_detail['leader']['pct']:+.1f}%)" if (sec_detail and sec_detail.get("leader")) else ""

        stock_role = sec_detail.get('stock_role', '') if sec_detail else ""
        role_desc = sec_detail.get('role_desc', '') if sec_detail else ""
        tactics_str = sec_detail.get('tactics', '') if sec_detail else ""

        # 若具備細分領域護城河龍頭地位，校正戰略定位標籤
        moat_title = prof.get("moat_leader_title", "")
        if moat_title and ("Follower" in stock_role or "跟隨" in stock_role):
            stock_role = "【細分領域指標龍頭 (Sub-Sector Benchmark)】"
            role_desc = f"{prof.get('sub_niche', '關鍵高階材料')}指標龍頭，受大板塊整理拖累，靜待下游傳導放量"

        tags_str = " ".join([f"[{t}]" for t in prof.get("thematic_tags", [])])
        peers_list = prof.get("peers_matrix", [])
        peers_str = "、".join([f"{p['name']} ({p['pct']:>+5.1f}%)" for p in peers_list[:4]]) if peers_list else ""
        chain_str = prof.get("supply_chain_chain", "")

        sec_desc_lines = [
            f"{regime_str} 【{prof['sector_name']}】[{prof.get('tier', '供應鏈核心')}] ({rank_str} | {turnover_lvl} 佔比 {turnover_share}%)",
            f"    ↳ 板塊動態: 5日相對大盤 RS: {rs_5d:+.1f}pp | 月線多頭佔比: {ma20_b:.1f}% | {leader_str}",
            f"    ↳ 個股戰略定位: {stock_role} — {role_desc}" if stock_role else "",
            f"    ↳ 利基護城河: {moat_title}" if moat_title else "",
            f"    ↳ 產品節點: {prof.get('node_detail', '')}",
            f"    ↳ 核心題材: {tags_str}" if tags_str else "",
        ]

        # 深入解析物理微觀規格、客戶配額與利差敏感度
        micro_specs = prof.get('micro_specs', {})
        if micro_specs:
            spec_strs = [f"{k}: {v}" for k, v in micro_specs.items()]
            sec_desc_lines.append(f"    ↳  物理微觀規格與認證: {' | '.join(spec_strs[:2])}")
            if len(spec_strs) > 2:
                sec_desc_lines.append(f"       {' | '.join(spec_strs[2:])}")

        client_alloc = prof.get('client_allocation', {})
        if client_alloc:
            alloc_strs = [f"{k}: {v}" for k, v in client_alloc.items()]
            sec_desc_lines.append(f"    ↳  客戶配額與滲透: {' | '.join(alloc_strs)}")

        margin_sens = prof.get('margin_sensitivity', {})
        if margin_sens:
            sens_strs = [f"{k}: {v}" for k, v in margin_sens.items()]
            sec_desc_lines.append(f"    ↳  利差成本與毛利彈性: {' | '.join(sens_strs)}")

        comp_matrix = prof.get('global_competitive_matrix', [])
        if comp_matrix:
            sec_desc_lines.append("    ↳  全球寡占競局:")
            for comp in comp_matrix:
                sec_desc_lines.append(f"       • {comp}")

        lead_lag = prof.get('lead_lag_cycle', '')
        if lead_lag:
            sec_desc_lines.append(f"    ↳ 產業鏈營收傳導時序: {lead_lag}")

        if chain_str:
            sec_desc_lines.append(f"    ↳ 供應鏈傳導路徑: {chain_str}")
        if peers_str:
            sec_desc_lines.append(f"    ↳ 同業即時連動: {peers_str}")

        intra_diag = sec_detail.get('intra_flow_diagnosis', '') if sec_detail else ""
        if intra_diag:
            sec_desc_lines.append(f"    ↳ 族群內部資金診斷: {intra_diag}")

        if tactics_str:
            sec_desc_lines.append(f"    ↳ 板塊戰術指南: {tactics_str}")

        sec_desc = "\n".join([l for l in sec_desc_lines if l])

        # 精算族群總評分 (連續定量模型：排名百分位 + 即時 RS 動態調節 + 族群內部分流 + 生態位加成)
        sec_score = 70.0
        sec_sub_formula = ""
        if sec_detail:
            rank = sec_detail.get('rank', 10)
            total_secs = max(19, sec_detail.get('total_sectors', 19))
            # 1. 全市場排名百分位基準分 (第1名92分，最後一名50分)
            s_rank_base = round(92.0 - ((rank - 1) / max(1, total_secs - 1)) * 42.0, 1)
            # 2. 5日相對大盤 RS 連續動態調節 (每 1pp 調節 1.5分，範圍 -8.0 ~ +8.0)
            s_rs_adj = round(max(-8.0, min(8.0, rs_5d * 1.5)), 1)
            # 3. 族群內部分流被抽血調節 (落後領頭羊幅度)
            diff_l = abs(sec_detail.get('diff_vs_leader', 0.0))
            s_disp_adj = round(-min(6.0, diff_l * 0.2), 1) if sec_detail.get('is_intra_divergence') else 0.0
            # 4. 個股生態位戰略加成
            if stock_role == "【族群領頭羊 (Sector Leader)】":
                s_role_adj = 6.0
            elif "龍頭" in stock_role or stock_role == "【中軍核心權重 (Core Pillar)】":
                s_role_adj = 3.0
            elif stock_role == "【族群拖累者 (Sector Drag)】":
                s_role_adj = -10.0
            else:
                s_role_adj = 0.0

            sec_score = round(max(40.0, min(100.0, s_rank_base + s_rs_adj + s_disp_adj + s_role_adj)), 1)
            sec_sub_formula = f"排名基準({s_rank_base:.1f}，全市場第{rank}/{total_secs}名) + RS動態調節({s_rs_adj:+.1f}) + 族群內部分流({s_disp_adj:+.1f}) + 生態位加成({s_role_adj:+.1f}) = {sec_score:.1f}"
            sec_desc_lines.append(f"    ↳ 產業評分推導: {sec_sub_formula}")
        else:
            sec_sub_formula = "族群常態基準分 = 70.0"

        sec_desc = "\n".join([l for l in sec_desc_lines if l])

        dimensions.append({
            "name": "產業族群 (Sector)",
            "score": sec_score,
            "desc": sec_desc
        })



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

        nearby_div_note = None
        try:
            from .dividend_calendar import DividendCalendar
            div_events = DividendCalendar.detect_dividend_events(dates, raw_c, c, o)
            valid_fvgs, neutralized_fvgs = DividendCalendar.sanitize_fvgs_for_dividends(active_fvgs, div_events)
            active_fvgs = valid_fvgs
            if div_events and len(dates) > 0:
                last_div = div_events[-1]
                if last_div.ex_date in dates and (len(dates) - 1 - dates.index(last_div.ex_date)) <= 25:
                    neut_tag = f" ｜ 已免疫 {len(neutralized_fvgs)} 個除息斷層假缺口" if neutralized_fvgs else ""
                    nearby_div_note = f"近期除息: {last_div.ex_date} 每股配息 {last_div.dividend_per_share} 元 (除息缺口已免疫{neut_tag})"
            self._record_stage("dividend_calendar", True)
        except Exception as e_div:
            # 除息缺口未免疫：FVG 清單可能含假缺口（技術面評分會因此偏高），必須現形。
            nearby_div_note = (
                (nearby_div_note + " ｜ ") if nearby_div_note else ""
            ) + f"除息斷層免疫不可用（{type(e_div).__name__}: {e_div}）；FVG 未經除息校正"
            self._record_stage("dividend_calendar", False, e_div)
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
        event_summary = None
        try:
            from .corporate_event_calendar import CorporateEventCalendar
            event_summary = CorporateEventCalendar().get_summary(self.code)
            if event_summary:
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
                
                ev_score = 60 if event_summary.status == "IMMINENT_RISK" else (88 if event_summary.status == "PRE_EVENT_DRIFT" else 75)
                dimensions.append({
                    "name": "重大事件與法說會 (Corporate Events)",
                    "score": ev_score,
                    "desc": "\n".join(ev_lines)
                })
            self._record_stage("corporate_events", True)
        except Exception as e_corporate_events:
            self._record_stage("corporate_events", False, e_corporate_events)

        # ── C. 券商分點主力籌碼 (Broker Chips & Concentration with Session Sensing) ──
        # 2026-10-17 修復(獨立探針 probe_failclosed): 時態標籤一律由台北時間 + 交易日曆
        #   判定，不得用機器本地時鐘或只看星期幾（詳見 tw_session_tag 的說明）。
        session_tag, chips_time_tag = tw_session_tag()

        from .broker_chip import BrokerChipEngine
        chip_engine = BrokerChipEngine()
        chip_res = chip_engine.analyze_chips(self.code, o, h, l, c, v)
        inst_cost = chip_res.anchor_cost

        # 官方三大法人動態 (交易所即時與歷史發布 - 含自營商避險解耦與20d波段)
        if chip_res.total_inst_lots != 0 or chip_res.trust_net_lots != 0 or chip_res.foreign_net_lots != 0 or chip_res.dealer_net_lots != 0:
            ratio_str = f" | 法人佔比: {chip_res.inst_volume_ratio:.1f}%" if chip_res.inst_volume_ratio > 0 else ""
            date_tag = f" [{chip_res.inst_date}]" if chip_res.inst_date else ""
            dealer_split = f"自營合計: {chip_res.dealer_net_lots:+.1f}張 (自行: {chip_res.dealer_prop_lots:+.1f}張 ｜ 避險: {chip_res.dealer_hedge_lots:+.1f}張)"
            inst_line = f"\n    ↳ 官方三大法人{date_tag}: 合計 {chip_res.total_inst_lots:+.1f}張 (外資: {chip_res.foreign_net_lots:+.1f}張 ｜ 投信: {chip_res.trust_net_lots:+.1f}張 ｜ {dealer_split}){ratio_str}"
            if chip_res.dealer_tactics:
                inst_line += f"\n    ↳  自營商真假買盤穿透: {chip_res.dealer_tactics}"
            
            streak_parts = []
            if chip_res.inst_streak_foreign != 0 or chip_res.foreign_5d_lots != 0:
                s_f = f"連買{chip_res.inst_streak_foreign}日" if chip_res.inst_streak_foreign > 0 else f"連賣{abs(chip_res.inst_streak_foreign)}日"
                streak_parts.append(f"外資5日 {chip_res.foreign_5d_lots:+.1f}張 / 20日 {chip_res.foreign_20d_lots:+.1f}張 ({s_f})")
            if chip_res.trust_net_lots != 0 or chip_res.trust_5d_lots != 0 or chip_res.trust_20d_lots != 0:
                s_t = f"連買{chip_res.inst_streak_trust}日" if chip_res.inst_streak_trust > 0 else f"連賣{abs(chip_res.inst_streak_trust)}日"
                streak_parts.append(f"投信5日 {chip_res.trust_5d_lots:+.1f}張 / 20日 {chip_res.trust_20d_lots:+.1f}張 ({s_t})")
            elif chip_res.trust_net_lots == 0:
                streak_parts.append("投信未顯著著墨")
            streak_str = " ｜ ".join(streak_parts)
            inst_multi_line = f"\n    ↳ 法人多週期波段水位: {streak_str} ｜ 格局: {chip_res.inst_conviction_tag}"
        else:
            inst_line = "\n    ↳ 官方三大法人: 本標的無顯著法人進駐 (純內資主力/散戶游資盤)"
            inst_multi_line = ""

        # 短線急拉爆量沖銷風險評估
        if chip_res.scalper_penetration_pct >= 28.0:
            scalper_line = f"\n    ↳ {chip_res.scalper_warning}"
        elif chip_res.scalper_penetration_pct >= 15.0:
            scalper_line = f"\n    ↳ {chip_res.scalper_warning}"
        else:
            scalper_line = f"\n    ↳ 短線急拉爆量沖銷風險: {chip_res.scalper_penetration_pct:.1f}% (比例極低，未見急拉倒貨隱患)"

        chip_cost_str = f"20日短波段 VWAP: {chip_res.anchor_cost:.2f} (偏離 {chip_res.deviation_pct:+.1f}%, Z: {chip_res.dev_z_20d:+.2f}σ) | 60日季線 VWAP: {chip_res.anchor_cost_60d:.2f} (偏離 {chip_res.deviation_60d_pct:+.1f}%)"
        
        # ── 事件錨定 VWAP (Anchored VWAP: 法人轉折/法說會/突破錨點) ──
        avwap_line = ""
        avwap_prof = None
        try:
            from .anchored_vwap_engine import calc_anchored_vwap_profile
            avwap_prof = calc_anchored_vwap_profile(self.code, dates, h, l, c, v)
            if avwap_prof and avwap_prof.get('status') == 'OK':
                anchors_desc = " ｜ ".join([f"{a['name']}[{a['anchor_date']}]: ${a['avwap']:.2f} ({a['deviation_pct']:+.1f}%, Z: {a.get('z_score', 0):+.2f}σ, 1σ通道: [{a.get('bands',{}).get('lower_1s','--')}~{a.get('bands',{}).get('upper_1s','--')}])" for a in avwap_prof['anchors'][:2]])
                avwap_line = f"\n    ↳  事件錨定主力成本 (AVWAP): {anchors_desc} ｜ {avwap_prof['regime_label']}"
                if avwap_prof.get('primary_vp'):
                    vp = avwap_prof['primary_vp']
                    avwap_line += f"\n    ↳  籌碼價值區量能剖面 (AVP): POC核心控盤線: ${vp['poc']:.2f} ｜ 70%價值區: [${vp['val']:.2f}~${vp['vah']:.2f}] ｜ {vp['node_desc']}"
            self._record_stage("anchored_vwap", True)
        except Exception as e_anchored_vwap:
            self._record_stage("anchored_vwap", False, e_anchored_vwap)

        obv_line = f"\n    ↳ 量能結構 (OBV): {chip_res.obv_status} — {chip_res.volume_structure_desc}"
        if chip_res.is_inst_backed:
            conc_str = f"官方三大法人集中度 {chip_res.concentration_5d:+.1f}% (5日K棒量能偏向 {chip_res.kline_vol_skew_5d:+.1f}%)"
        else:
            conc_str = f"5日K棒量能偏向 {chip_res.kline_vol_skew_5d:+.1f}% (無官方法人著墨)"


        branch_lines = []
        if chip_res.has_branch_data:
            d_tag = f" [{chip_res.branch_date}]" if chip_res.branch_date else ""
            if chip_res.top_foreign_sellers:
                f_sellers = [f"{x['name']}: 賣超 {abs(x['net_lots'])}張 ({x['ratio_pct']}%)" for x in chip_res.top_foreign_sellers[:5]]
                branch_lines.append(f"\n    ↳  外資賣超分點穿透{d_tag}: " + " | ".join(f_sellers))
            if chip_res.top_foreign_buyers:
                f_buyers = [f"{x['name']}: 買超 {x['net_lots']}張 ({x['ratio_pct']}%)" for x in chip_res.top_foreign_buyers[:3]]
                branch_lines.append(f"\n    ↳  外資買超分點穿透: " + " | ".join(f_buyers))
            if chip_res.foreign_custody_divergence:
                branch_lines.append(f"\n    ↳ {chip_res.foreign_divergence_note}")
            if getattr(chip_res, 'swing_whales', None):
                sw_items = [f"{x['name']}(+{x['net_lots']}張, 鎖碼純度{x.get('lock_purity_pct', 100.0):.0f}%)" for x in chip_res.swing_whales[:3]]
                branch_lines.append(f"\n    ↳  實質波段莊家鎖碼: " + " | ".join(sw_items))
            if chip_res.scalper_actions:
                sc_items = [f"{x['name']}({x.get('scalper_tag', '隔日沖')}) {'賣超' if x['net_lots'] < 0 else '買超'} {abs(x['net_lots'])}張" for x in chip_res.scalper_actions[:3]]
                branch_lines.append(f"\n    ↳  隔日沖分點警戒: " + " | ".join(sc_items))
            if getattr(chip_res, 'quant_foreign_actions', None):
                qf_items = [f"{x['name']}({x.get('scalper_tag', '量化席位')}) {'賣超' if x['net_lots'] < 0 else '買超'} {abs(x['net_lots'])}張" for x in chip_res.quant_foreign_actions[:3]]
                branch_lines.append(f"\n    ↳  外商量化高頻動態: " + " | ".join(qf_items))
            if getattr(chip_res, 'inst_hq_actions', None):
                hq_items = [f"{x['name']} {'賣超' if x['net_lots'] < 0 else '買超'} {abs(x['net_lots'])}張" for x in chip_res.inst_hq_actions[:2]]
                branch_lines.append(f"\n    ↳ 券商總部/自營避險: " + " | ".join(hq_items))
            top_b = f"{chip_res.top_buyers[0]['name']} (+{chip_res.top_buyers[0]['net_lots']}張)" if chip_res.top_buyers else "無"
            top_s = f"{chip_res.top_sellers[0]['name']} (-{abs(chip_res.top_sellers[0]['net_lots'])}張)" if chip_res.top_sellers else "無"
            net_15_label = f"淨差 {chip_res.net_top15_diff:+}張 (集中度 {chip_res.concentration_top15_pct:+.1f}%)"
            branch_lines.append(f"\n    ↳ 盤後前15大分點: {net_15_label} | 買一: {top_b} | 賣一: {top_s}")
            if getattr(chip_res, 'faction_purity', None) is not None:
                branch_lines.append(f"\n    ↳ 分點陣營血統: 純度 {chip_res.faction_purity:.1f}% ｜ 隔日沖鎖單: {chip_res.scalper_dump_lots}張 (早盤衝擊係數 {chip_res.dump_impact_pct:.1f}%)\n    ↳ 早盤戰術: {chip_res.early_morning_tactics}")
        branch_str = "".join(branch_lines)

        # 信用交易與借券賣出分析 (Margin & SBL Intelligence)
        margin_line = ""
        m_prof = None
        margin_stress_prof = None
        sq_prof = None
        try:
            from .margin_chip_engine import get_stock_margin_profile, calc_margin_stress_model, calc_short_squeeze_model
            m_prof = get_stock_margin_profile(self.code)
            if m_prof:
                m_diff_str = f"+{m_prof['margin_diff']:,}張" if m_prof['margin_diff'] >= 0 else f"{m_prof['margin_diff']:,}張"
                s_diff_str = f"+{m_prof['short_diff']:,}張" if m_prof['short_diff'] >= 0 else f"{m_prof['short_diff']:,}張"
                
                # 停券/停資狀態與原因穿透
                susp_detail = ""
                if m_prof.get('is_short_suspended'):
                    reason = f"[{m_prof['suspension_reason']}]" if m_prof.get('suspension_reason') else ""
                    susp_detail = f" (停券中{reason})"
                elif m_prof.get('is_margin_suspended'):
                    susp_detail = " (停資中)"
                
                # 券資比鈍化識別
                if m_prof.get('is_short_suspended'):
                    ratio_str = f"{m_prof['short_margin_ratio']:.1f}% (停券回補鈍化)"
                else:
                    ratio_str = f"{m_prof['short_margin_ratio']:.1f}%"

                squeeze_str = ""
                if m_prof.get('is_short_squeeze') and not m_prof.get('is_short_suspended'):
                    squeeze_str = f" ｜ 【高券資比軋空潛力 ({m_prof['squeeze_intensity']})】券資比高達 {m_prof['short_margin_ratio']:.1f}%！"
                elif m_prof.get('retail_overhang'):
                    squeeze_str = " ｜ 【散戶浮額沈重】融資大幅攀升，籌碼趨於凌亂"


                sbl_parts = []
                if m_prof.get('sbl_balance') is not None:
                    sbl_diff_str = f"{m_prof['sbl_diff']:+,}張"
                    sbl_parts.append(f"借券賣出: {m_prof['sbl_balance']:,}張 ({sbl_diff_str})")
                    if m_prof.get('sbl_limit'):
                        sbl_parts.append(f"可用放空限額: {m_prof['sbl_limit']:,}張 (額度使用率 {m_prof.get('sbl_utilization', 0):.1f}%)")
                sbl_str = f" ｜ {' | '.join(sbl_parts)}" if sbl_parts else ""
                
                margin_line = f"\n    ↳ 信用交易與資券籌碼: 融資 {m_prof['margin_balance']:,}張 ({m_diff_str}, 使用率 {m_prof['margin_utilization']:.2f}%) | 融券 {m_prof['short_balance']:,}張 ({s_diff_str}{susp_detail}) | 券資比: {ratio_str}{squeeze_str}{sbl_str}"

                # ── 融資維持率與 130% 斷頭壓力模型 (含三階清算階梯與真空反彈區) ──
                try:
                    # 2026-10-21 修復(靜默失效 BUILD): 舊碼多傳了 volumes（函式只收 4 個位置參數），
                    #   TypeError 被 `except: pass` 吞掉 → margin_stress_prof 永遠是 None，
                    #   LIQUIDATION_CASCADE 的 0.0x 風控與 MARGIN_CALL_WARNING 的 0.5x 從未生效。
                    margin_stress_prof = calc_margin_stress_model(self.code, c[-1], dates, c)
                    if margin_stress_prof:
                        ladder_desc = f"140%警戒: ${margin_stress_prof.get('price_140_watch', 0):.2f}  130%追繳: ${margin_stress_prof['trigger_price_130']:.2f}  120%斷頭出清: ${margin_stress_prof.get('price_120_dump', 0):.2f}"
                        stress_info = f"維持率 {margin_stress_prof['mmr_pct']:.1f}% ｜ 融資均價: ${margin_stress_prof['margin_cost']:.2f} ｜ 距130%追繳: {margin_stress_prof['distance_to_call_pct']:+.1f}% ｜ {margin_stress_prof['status_label']}\n    ↳  融資三階清算階梯: {ladder_desc} ｜ 斷頭超跌真空區: [${margin_stress_prof.get('vacuum_zone', (0, 0))[0]}~${margin_stress_prof.get('vacuum_zone', (0, 0))[1]}]"
                        margin_line += f"\n    ↳  融資維持率與斷頭防守: {stress_info}"
                    self._record_stage("chip_margin_stress", True)
                except Exception as e_chip_margin_stress:
                    self._record_stage("chip_margin_stress", False, e_chip_margin_stress)

                # ── 雙軌空頭擠壓與回補天數模型 (Dual-Track Short Squeeze & Days-to-Cover Model) ──
                try:
                    sq_prof = calc_short_squeeze_model(self.code, c[-1], dates, c, v)
                    if sq_prof:
                        margin_line += f"\n    ↳  雙軌軋空動能模型: 軋空指數 SSI {sq_prof['ssi']}/100 ｜ 回補天數: {sq_prof['days_to_cover']:.1f}天 ｜ 總放空部位: {sq_prof['total_short_lots']:,}張 (融券: {sq_prof['short_balance']:,}張 + 借券賣: {sq_prof['sbl_balance']:,}張) ｜ {sq_prof['label']}"
                    self._record_stage("chip_short_squeeze", True)
                except Exception as e_chip_short_squeeze:
                    self._record_stage("chip_short_squeeze", False, e_chip_short_squeeze)
                
                # 資券多空性格與土洋共振穿透
                regime_line = ""
                if chip_res.foreign_net_lots < -1000 and m_prof['margin_diff'] > 200:
                    regime_line = f"\n    ↳ 跨維度籌碼共振: 【土洋對作/散戶接刀】外資大賣 {chip_res.foreign_net_lots:+.1f}張，散戶融資逆勢承接 {m_diff_str}，高檔套牢警戒！"
                elif chip_res.foreign_net_lots < -1000 and m_prof.get('sbl_diff', 0) > 100:
                    regime_line = f"\n    ↳ 跨維度籌碼共振: 【外資現期雙殺壓制】外資現貨調節 {chip_res.foreign_net_lots:+.1f}張 且 借券賣出加空 {m_prof['sbl_diff']:+}張，空方高壓控盤！"
                elif chip_res.foreign_net_lots > 1000 and m_prof['margin_diff'] < -200:
                    regime_line = f"\n    ↳ 跨維度籌碼共振: 【法人洗盤收籌】外資大買 {chip_res.foreign_net_lots:+.1f}張 且 散戶融資大減 {m_diff_str}，籌碼迅速沉澱，主力鎖碼完成！"
                margin_line += regime_line
            self._record_stage("chip_resonance", True)
        except Exception as e_chip_resonance:
            self._record_stage("chip_resonance", False, e_chip_resonance)

        # 集保戶股權分散與散戶/大戶動向 (TDCC Shareholder Distribution)
        tdcc_line = ""
        tdcc_prof = None
        try:
            from .tdcc_shareholder_engine import get_stock_tdcc_profile
            tdcc_prof = get_stock_tdcc_profile(self.code)
            if tdcc_prof:
                diff_p_str = f"{tdcc_prof['diff_1w_people']:+,}人" if tdcc_prof.get('history_count', 0) > 1 else "基準週"
                diff_l_str = f"{tdcc_prof['diff_1w_l1000']:+.2f}%" if tdcc_prof.get('history_count', 0) > 1 else ""
                diff_str = f" (週變動: {diff_p_str}{', 大戶' + diff_l_str if diff_l_str else ''})" if tdcc_prof.get('history_count', 0) > 1 else ""
                
                tdcc_line = f"\n    ↳  集保股權分散 [{tdcc_prof['date']}]: 總股東 {tdcc_prof['total_shareholders']:,}人{diff_str} ｜ 千張大戶: {tdcc_prof['large_1000_ratio']:.2f}% ({tdcc_prof['large_1000_people']:,}人) ｜ 400張大戶: {tdcc_prof['large_400_ratio']:.2f}% ｜ 散戶(<=10張): {tdcc_prof['retail_10_ratio']:.2f}% (人均 {tdcc_prof['avg_shares_per_person']:.1f}張)"
                if tdcc_prof.get('regime_desc'):
                    tdcc_line += f"\n    ↳ 集保籌碼結構: {tdcc_prof['regime_label']} {tdcc_prof['regime_desc']}"
                # ── 動態大戶定價權門檻量化 (Dynamic Pricing Power Threshold) ──
                tot_sh = tdcc_prof.get('total_shares', 0)
                if tot_sh > 0 and price > 0:
                    val_300_lots = 300 * price * 1000 / 100000000.0
                    pct_300_lots = 300.0 / tot_sh * 100.0
                    threshold_tag = "中小型主力定價門檻: 200~400張" if tot_sh <= 80000 else ("超大權值定價門檻: 1000張以上" if tot_sh >= 1000000 else "中大型定價門檻: 400~1000張")
                    tdcc_line += f"\n    ↳  動態大戶定價權門檻: {threshold_tag} ｜ 300張市值: {val_300_lots:.2f}億 (佔股本 {pct_300_lots:.4f}%)"
                if 'gini' in tdcc_prof and 'hhi' in tdcc_prof:
                    streak_parts = []
                    if tdcc_prof.get('whale_streak', 0) > 1:
                        streak_parts.append(f"千張大戶連增 {tdcc_prof['whale_streak']}週")
                    if tdcc_prof.get('retail_exit_streak', 0) > 1:
                        streak_parts.append(f"散戶連退 {tdcc_prof['retail_exit_streak']}週")
                    streak_desc = f" ｜ {' ｜ '.join(streak_parts)}" if streak_parts else ""
                    tdcc_line += f"\n    ↳  股權集中度量化: Gini基尼係數 {tdcc_prof['gini']:.3f} ｜ HHI寡占指數: {tdcc_prof['hhi']:.0f}{streak_desc}"
                
                # ── 分點-集保指紋勾稽穿透 (Branch-to-TDCC Cross Matching) ──
                if chip_res.has_branch_data and chip_res.top_buyers:
                    top3_buy_sum = sum(b.get('net_lots', 0) for b in chip_res.top_buyers[:3] if b.get('net_lots', 0) > 0)
                    if top3_buy_sum > 0:
                        top_names = "、".join([b.get('name', '') for b in chip_res.top_buyers[:2]])
                        tdcc_line += f"\n    ↳  分點-集保指紋勾稽: 前三大買超分點單日吸籌 {top3_buy_sum:,}張 ({top_names})，持續滲透大戶庫存底牌。"
            self._record_stage("chip_tdcc_crosscheck", True)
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
                # 獲利盤與套牢盤勝率（無有效量能時為 None，不得格式化為 50%）
                wt = cost_prof.get('winner_trapped') or {}
                if wt.get('winner_ratio_pct') is None:
                    cost_lines.append(f"\n    ↳ 全市場持倉勝率: -- ({wt.get('status_label') or 'DATA_UNAVAILABLE'})")
                else:
                    cost_lines.append(f"\n    ↳ 全市場持倉勝率: 獲利籌碼比 {wt['winner_ratio_pct']:.1f}% ｜ 套牢浮額比 {wt['trapped_ratio_pct']:.1f}% ｜ 持倉平均盈虧 {wt['avg_unrealized_pnl_pct']:+.1f}% ｜ {wt['status_label']}")
                # 換手率衰減真持倉成本
                dc = cost_prof['decay_cost']
                cost_lines.append(f"\n    ↳ 換手衰減真成本: ${dc['decayed_vwap']:.2f} (累計換手 {dc['cumulative_turnover_pct']:.1f}%, 偏離 {dc['deviation_pct']:+.1f}%) ｜ 濾除歷史沉澱量能之活躍持有人均價")
                # 法人分層動態持倉成本 (投信/外資/自營自行)
                seg = cost_prof['segmented_costs']
                seg_parts = []
                if seg.get('has_trust_cost'):
                    act_it = f" (在倉~{seg['trust_active_lots']:,.0f}張)" if seg.get('trust_active_lots', 0) > 0 else ""
                    seg_parts.append(f"投信動態成本: ${seg['trust_cost']:.2f}{act_it} ({seg['trust_pnl_pct']:+.1f}%)")
                if seg.get('has_foreign_cost'):
                    act_fn = f" (在倉~{seg['foreign_active_lots']:,.0f}張)" if seg.get('foreign_active_lots', 0) > 0 else ""
                    seg_parts.append(f"外資動態成本: ${seg['foreign_cost']:.2f}{act_fn} ({seg['foreign_pnl_pct']:+.1f}%)")
                if seg.get('has_dealer_prop_cost'):
                    seg_parts.append(f"自營操盤手成本: ${seg['dealer_prop_cost']:.2f} ({seg['dealer_prop_pnl_pct']:+.1f}%)")
                if seg_parts:
                    radar_tag = f" ｜ {seg['trust_radar']}" if seg.get('has_trust_cost') else ""
                    cost_lines.append(f"\n    ↳  法人動態在倉成本流: {' ｜ '.join(seg_parts)}{radar_tag}")
                # 鈦金級成本共振帶
                rb = cost_prof['resonance_band']
                if rb.get('resonance_level') in ('TITANIUM_RESONANCE', 'STRONG_RESONANCE'):
                    cost_lines.append(f"\n    ↳  多機構成本共振帶: {rb['label']} [${rb['cluster_range'][0]:.2f} ~ ${rb['cluster_range'][1]:.2f}] ｜ 距共振中心: {rb['magnet_pull_pct']:+.1f}%")
            self._record_stage("cost_resonance", True)
        except Exception as e_cost_resonance:
            self._record_stage("cost_resonance", False, e_cost_resonance)
        cost_str = "".join(cost_lines)

        dimensions.append({
            "name": f"主力分點籌碼 (Chips){chips_time_tag}",
            "score": chip_res.chip_score,
            "desc": f"{chip_res.dominant_faction} {chip_res.safety_grade} | {conc_str}{inst_line}{inst_multi_line}{branch_str}{margin_line}{tdcc_line}{cost_str}\n    ↳ 主力成本錨定: {chip_cost_str}{avwap_line}\n    ↳ 主力防守共振區間: {chip_res.defense_zone}{obv_line}{scalper_line}\n    ↳ 操盤手起手式: {chip_res.tactics_playbook}\n    ↳ 盤中消化導引: {chip_res.digestion_guide}"
        })

        # ── C2. 市場微觀結構與訂單流 (Market Microstructure & Order Flow Engine) ──
        micro_prof = None
        liquidity_cap_str = ""
        playbook_warnings = []
        try:
            from .market_microstructure_engine import analyze_market_microstructure
            c_dict = {
                'foreign_net_lots': getattr(chip_res, 'foreign_net_lots', 0.0),
                'trust_net_lots': getattr(chip_res, 'trust_net_lots', 0.0),
                'dealer_net_lots': getattr(chip_res, 'dealer_net_lots', 0.0),
                'total_inst_lots': getattr(chip_res, 'total_inst_lots', 0.0),
                'scalper_dump_lots': getattr(chip_res, 'scalper_dump_lots', 0),
                'dump_impact_pct': getattr(chip_res, 'dump_impact_pct', 0.0),
                'faction_purity': getattr(chip_res, 'faction_purity', 100.0),
                'anchor_cost': getattr(chip_res, 'anchor_cost', 0.0),
                'anchor_cost_60d': getattr(chip_res, 'anchor_cost_60d', 0.0),
                'defense_zone': getattr(chip_res, 'defense_zone', ''),
                'has_branch_data': getattr(chip_res, 'has_branch_data', False),
                'top_buyers': getattr(chip_res, 'top_buyers', []),
                'top_sellers': getattr(chip_res, 'top_sellers', []),
                'top_foreign_buyers': getattr(chip_res, 'top_foreign_buyers', []),
                'top_foreign_sellers': getattr(chip_res, 'top_foreign_sellers', []),
                'scalper_actions': getattr(chip_res, 'scalper_actions', []),
                'concentration_top15_pct': getattr(chip_res, 'concentration_top15_pct', 0.0),
                'net_top15_diff': getattr(chip_res, 'net_top15_diff', 0),
                'dominant_faction': getattr(chip_res, 'dominant_faction', '')
            }
            m_dict = {
                'margin_diff': m_prof.get('margin_diff', 0) if m_prof else 0,
                'short_diff': m_prof.get('short_diff', 0) if m_prof else 0,
                'sbl_diff': m_prof.get('sbl_diff', 0) if m_prof else 0,
                'sbl_utilization': m_prof.get('sbl_utilization', 0.0) if m_prof else 0.0,
                'ssi': sq_prof.get('ssi', 0.0) if sq_prof else 0.0,
                'days_to_cover': sq_prof.get('days_to_cover', 0.0) if sq_prof else 0.0
            }
            t_dict = {
                'whale_streak': tdcc_prof.get('whale_streak', 0) if tdcc_prof else 0,
                'retail_exit_streak': tdcc_prof.get('retail_exit_streak', 0) if tdcc_prof else 0
            }
            micro_prof = analyze_market_microstructure(
                symbol=self.code,
                highs=h, lows=l, closes=c, volumes=v,
                chip_data=c_dict,
                margin_data=m_dict,
                tdcc_data=t_dict,
                cost_data=cost_prof
            )
            if micro_prof:
                cs = micro_prof['corwin_schultz']
                illiq = micro_prof['amihud_illiquidity']
                cvd = micro_prof['order_flow_cvd']
                exec_m = micro_prof['execution']
                spoof = micro_prof.get('spoofing', {})
                pb = micro_prof.get('institutional_playbook', {})
                
                m_score = 70.0
                if "吸收底背離" in cvd['divergence_tag'] or cvd['aggressor_buy_ratio_pct'] >= 55.0:
                    m_score += 10.0
                elif "派發頂背離" in cvd['divergence_tag'] or cvd['aggressor_buy_ratio_pct'] <= 45.0:
                    m_score -= 10.0
                if illiq['liquidity_tier'] in ('ULTRA_DEEP', 'HIGH_LIQUIDITY'):
                    m_score += 5.0
                elif illiq['liquidity_tier'] == 'ILLIQUID_DESERT':
                    m_score -= 15.0

                # 假掛單與劇本修正權重 (含真實機構冰山與散戶接刀陷阱)
                if spoof.get('spoofing_pattern') in ('ASK_SPOOFING_ACCUMULATION', 'GENUINE_INSTITUTIONAL_ICEBERG', 'ICEBERG_PASSIVE_ABSORPTION'):
                    m_score += 10.0
                elif spoof.get('spoofing_pattern') in ('BID_SPOOFING_DISTRIBUTION', 'RETAIL_ABSORPTION_TRAP'):
                    m_score -= 15.0

                if pb.get('playbook_id') in ('SHORT_SQUEEZE_IGNITION', 'WINDOW_DRESSING_RAMP', 'ACCUMULATION_ICEBERG'):
                    m_score += 10.0
                elif pb.get('playbook_id') in ('SCALPER_NEXT_DAY_DUMP', 'DIVERGENT_BAIT', 'RETAIL_FALLING_KNIFE'):
                    m_score -= 15.0

                m_score = round(max(20.0, min(98.0, m_score)), 0)
                
                micro_lines = [
                    f"造市商有效價差 (Corwin-Schultz): {cs['spread_pct']:.3f}% (${cs['spread_dollars']:.2f}) ｜ 狀態: {cs['efficiency_desc']}",
                    f"Amihud 缺乏流動性指標: {illiq['tier_label']} (每1億元衝擊: {illiq['price_impact_100m_pct']:.3f}%)",
                    f"訂單流 CVD 動能: {cvd['divergence_tag']} ｜ 主動買盤比: {cvd['aggressor_buy_ratio_pct']:.1f}% ｜ 5日 Delta 淨量: {cvd['net_delta_5d']:+,.0f}張",
                    f"演算法執行建議: 單筆安全容量 ≤ {exec_m['safe_single_order_lots']}張 ｜ 預期滑價: {exec_m['expected_slippage_ticks']} 檔 ｜ {exec_m['algo_guide']}"
                ]

                if spoof:
                    micro_lines.append(f"假掛單穿透識別: {spoof['pattern_label']} (信賴度 {spoof['confidence_pct']}%)\n    ↳ 盤口穿透: {spoof['desc']}\n    ↳ {spoof['tactical_warning']}")
                if pb:
                    micro_lines.append(f"法人操盤手劇本解碼: {pb['playbook_title']} ｜ 操盤勢力: {pb['actor']}\n    ↳ 劇本解析: {pb['blueprint']}\n    ↳ 實戰反制: {pb['tactical_action']}")
                    if pb.get('playbook_id'):
                        playbook_warnings.append(f"{pb['playbook_title']} -> {pb['tactical_action']}")
                # [注意] 僅保留以當下資料計算之排隊撮合機率 (book_depth)；
                liquidity_cap_str = f"單筆安全容量 ≤ {exec_m['safe_single_order_lots']}張 (預期滑價 {exec_m['expected_slippage_ticks']} 檔)"

                dimensions.append({
                    "name": "市場微觀結構與訂單流 (Microstructure & Order Flow)",
                    "score": int(m_score),
                    "desc": "\n    ↳ ".join([""] + micro_lines).strip()
                })
            self._record_stage("market_microstructure", True)
        except Exception as e_micro:
            self._record_stage("market_microstructure", False, e_micro)

        # ── D. 高頻月營收與 EPS 前瞻鎖定 (Monthly Revenue & EPS Projection) ──
        rev_res = None
        try:
            from .revenue_engine import RevenueEngine
            rev_engine = RevenueEngine()
            price_chg_10d = ((c[-1] / c[-11] - 1) * 100) if n >= 11 and c[-11] > 0 else None
            report = rev_engine.analyze_revenue(self.code, price_change_10d=price_chg_10d)
            if report.score is None:
                raise ValueError("Insufficient comparable monthly revenue")
            rev_res = report
            ath_tag = " 觀測期新高" if rev_res.is_ath else f" (創{rev_res.n_month_high}月新高)" if rev_res.n_month_high >= 6 else ""
            z_text = f"{rev_res.z_score:+.2f}" if rev_res.z_score is not None else "N/A"
            if rev_res.projected_annual_eps is not None and rev_res.projected_annual_eps > 0:
                eps_proj_str = f"前瞻年化 EPS: ${rev_res.projected_annual_eps:.2f} (預估單季約 ${rev_res.projected_q_eps:.2f} | 年增 {rev_res.projected_q_eps_growth:+.1f}%)"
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
            self._record_stage("revenue_engine", False, e_rev)

        # ── E. 產業自適應估值與基本面品質 (F-Score & Adaptive Valuation) ──
        try:
            adv_ind = adv.all_advanced(h, l, c, o, v)
            self._record_stage("advanced_indicators", True)
        except Exception as e_adv:
            adv_ind = {}
            self._record_stage("advanced_indicators", False, e_adv)

        # 2026-10-21 修復(靜默失效 BUILD): 舊碼把「讀取失敗」與「F-Score 真的等於 5」
        #   寫成同一個 curr_fs=5，卡片因此印出「Piotroski F-Score: 5/9 (門檻>=4)」——
        #   一則由失敗讀取產生的品質判決。改為可量測才給值；缺值時僅在加權上以中性
        #   5/9 計入（與營收支柱缺資料以中性 50 分計入同一政策），且維度說明必須標示。
        curr_fs_measured = None
        fscore_status = "UNAVAILABLE"
        fscore_reason = None
        try:
            fres = fp.get_fscore(self.code)
            if fres and isinstance(fres, list) and isinstance(fres[-1], (tuple, list)):
                curr_fs_measured = fres[-1][1]
                fscore_status = "MEASURED"
            else:
                fscore_reason = "F-Score 序列為空（無可用財報季度）"
            self._record_stage("fscore_engine", True)
        except Exception as e_fs:
            fscore_reason = f"{type(e_fs).__name__}: {e_fs}"
            self._record_stage("fscore_engine", False, e_fs)
        curr_fs = curr_fs_measured if curr_fs_measured is not None else 5

        # ROE 成長因子 (實證 Rank IC 正顯著)
        curr_roe = 0.0
        diff_roe = 0.0
        s_roe = 60.0
        roe_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "roe_monthly.json")
        if os.path.exists(roe_path):
            try:
                import json
                with open(roe_path, "r", encoding="utf-8") as rf:
                    roe_db = json.load(rf)
                r_series = roe_db.get(self.code, [])
                if r_series and len(r_series) >= 2:
                    curr_roe = r_series[-1][1]
                    prev_roe = r_series[-2][1]
                    diff_roe = curr_roe - prev_roe
                    roe_status = f"季增 {diff_roe:+.2f}%" if diff_roe != 0 else "持平"
                    s_roe = 85.0 if (curr_roe > 15 and diff_roe > 0) else (70.0 if curr_roe > 10 else 50.0)
                    dimensions.append({
                        "name": "基本面成長 (ROE)",
                        "score": int(s_roe),
                        "desc": f"最新 ROE: {curr_roe:.2f}% ({roe_status} | 體質{'優良' if curr_roe>15 else '一般'})"
                    })
                self._record_stage("roe_series", True)
            except Exception as e_roe_series:
                self._record_stage("roe_series", False, e_roe_series)

        # 基本面品質與成長矛盾交叉檢驗 (ROE vs F-Score Contradiction)
        fund_contradiction_desc = ""
        if curr_fs_measured is not None and curr_fs_measured < 4 and curr_roe > 15.0:
            fund_contradiction_desc = f"\n    ↳  基本面品質矛盾警示: 最新 ROE 高達 {curr_roe:.2f}% (體質優良)，但 Piotroski F-Score 僅 {curr_fs_measured}/9 (低於門檻4)。顯示高獲利表面下，伴隨營業現金流低於淨利或存貨/應收帳款週轉惡化，需嚴防原料轉嫁之帳面虛胖！"

        s_fscore = round(min(100.0, (curr_fs / 9.0) * 100.0), 1)
        if curr_fs_measured is not None:
            fscore_desc = f"Piotroski F-Score: {curr_fs_measured}/9 (門檻>=4){fund_contradiction_desc}"
        else:
            fscore_desc = (
                f"Piotroski F-Score 不可用（{fscore_reason}）：不以 5/9 冒充量測值，"
                f"本支柱僅以中性 5/9 計入加權（政策值，非讀數）"
            )
        dimensions.append({
            "name": "基本面品質 (F-Score)",
            "score": int(s_fscore),
            "desc": fscore_desc
        })

        # 依產業三級圖譜與週期特性自適應選擇估值模型 (整合 cyclical_detection 防止頂峰價值陷阱)
        sec_name = prof.get("sector_name", "") if prof else ""
        is_cyc = False
        cyc_reasons = []
        try:
            import cyclical_detection as cyc
            cyc_tag = cyc.CYCLICAL_CODES.get(self.code) or sec_name
            roe_hist = [r[1] for r in r_series] if 'r_series' in locals() and r_series else None
            is_cyc, cyc_conf, cyc_reasons = cyc.is_cyclical(
                roe_history=roe_hist,
                industry_tag=cyc_tag
            )
            self._record_stage("cyclical_detection", True)
        except Exception as e_cyclical_detection:
            self._record_stage("cyclical_detection", False, e_cyclical_detection)

        sec_code = prof.get("sector_code", "") if prof else ""
        thematic_tags = prof.get("thematic_tags", []) if prof else []

        if is_cyc or sec_code in ('15', '10', '03', '01', '09', '11'):
            val_type = 'cyclical'
            val_label = "Damodaran 獲利正常化模型 (景氣循環股)"
        elif "晶圓代工" in sec_name and (
            '先進' in sec_name or '龍頭' in sec_name or
            (sec_detail and sec_detail.get('leader', {}).get('code') == self.code) or
            self.code == '2330'
        ):
            val_type = 'foundry_leader'
            val_label = "全球晶圓代工與先進製程龍頭 PE 模型"
        elif (sec_code == '24' or "半導體" in sec_name) and any(k in " ".join(thematic_tags) or k in sec_name for k in ["IC 設計", "ASIC", "矽智財", "AI", "CoWoS", "矽光子", "GPU"]):
            val_type = 'ai_premium'
            val_label = "前瞻 AI/ASIC 溢價模型"
        elif sec_code in ('30', '36') or any(k in sec_name for k in ["資訊服務", "軟體", "系統整合", "資安", "SaaS"]):
            val_type = 'it_service'
            val_label = "資訊軟體與系統整合 PE 模型"
        elif sec_code in ('17', '23', '02', '27') or any(k in sec_name for k in ["金融", "電信", "食品", "傳產", "公用"]):
            val_type = 'stable'
            val_label = "DDM/穩定配息模型"
        elif sec_code in ('31', '25') or any(k in sec_name for k in ["代工", "EMS", "電腦週邊", "組裝"]):
            val_type = 'transforming'
            val_label = "代工轉型 PE 模型"
        else:
            val_type = 'market_median'
            val_label = "市場中位數標準 PE 模型"

        # 估值使用前瞻全年度年化 EPS，成長率合理封頂於 40% 以符 Damodaran 前瞻估值實務
        # [WARN] 嚴格杜絕循環論證 (Circular Tautology): 嚴禁以 price * 0.05 偽造 EPS 或以 price * 0.5 偽造 BVPS！
        eps_calc = rev_res.projected_annual_eps if (rev_res and rev_res.projected_annual_eps is not None and rev_res.projected_annual_eps > 0) else None
        growth_calc = max(10, min(40, rev_res.projected_q_eps_growth)) if (rev_res and rev_res.projected_q_eps_growth is not None and rev_res.projected_q_eps_growth > 0) else 15
        
        # 景氣循環股正常化參數準備 (依杜邦會計等式: BVPS = EPS / ROE，杜絕盲猜 PB=2.0)
        bvps_est = round(eps_calc / (curr_roe / 100.0), 2) if (eps_calc and curr_roe > 0) else None
        avg_roe_est = round((curr_roe / 100.0), 3) if curr_roe > 0 else 0.12
        
        # 歷史真實 EPS 序列 (自資料庫讀取真實歷史，嚴禁以 [eps*0.85, eps, eps*1.15] 捏造歷史數據)
        eps_hist_est = None
        eps_cache_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "eps_monthly.json")
        if os.path.exists(eps_cache_path):
            try:
                import json
                with open(eps_cache_path, "r", encoding="utf-8") as ef:
                    eps_db = json.load(ef)
                    if self.code in eps_db and eps_db[self.code]:
                        eps_hist_est = [float(x[1]) for x in eps_db[self.code] if float(x[1]) > 0]
                self._record_stage("eps_history", True)
            except Exception as e_eps_history:
                self._record_stage("eps_history", False, e_eps_history)
        if not eps_hist_est and eps_calc:
            eps_hist_est = [eps_calc]

        fv_obj = None
        if eps_calc is not None or val_type in ('stable', 'cyclical'):
            fv_obj = val.fair_value(
                val_type, 
                code=self.code,
                eps=eps_calc, 
                growth=growth_calc, 
                insti_cost=inst_cost,
                eps_history=eps_hist_est,
                bvps=bvps_est,
                avg_roe=avg_roe_est,
                prices=c,
                roe=curr_roe,
                current_price=price
            )
        fair_price = fv_obj.get('fair') if isinstance(fv_obj, dict) else None
        fair_bear = fv_obj.get('fair_bear', fair_price) if isinstance(fv_obj, dict) else fair_price
        fair_bull = fv_obj.get('fair_bull', fair_price) if isinstance(fv_obj, dict) else fair_price
        bands = fv_obj.get('bands') if isinstance(fv_obj, dict) else None
        rel_val = fv_obj.get('reliable') if isinstance(fv_obj, dict) else None
        
        # 安全邊際 (採用現價分母法: (合理價 - 現價) / 現價 * 100.0)
        # 理由: 1. 衡量當前市價買進相對於內在價值的折溢價緩衝空間; 2. 與上檔預期報酬率維持同量綱對稱性
        if fair_price and fair_price > 0:
            margin_pct = round((fair_price - price) / price * 100.0, 1) if price > 0 else 0.0
            # [瞬態] 機構級連續平滑評分：中樞 70 分，隨折價溢價連續過渡於 [40, 95]，消滅二元斷崖
            s_val = val.calc_valuation_score(margin_pct)
            cyc_warn = "\n    ↳  景氣循環股防禦機制: 依 Damodaran 正常化平滑歷史獲利波動，防止景氣頂峰低PE之誘多價值陷阱" if is_cyc else ""
            
            desc_lines = [
                f"採用【{val_label}】基準合理價: {fair_price:.2f} (悲觀防守 Bear: {fair_bear:.2f} ｜ 樂觀天花板 Bull: {fair_bull:.2f})"
            ]
            if bands:
                desc_lines.append(f"    ↳  動態PE河流圖: 目前分位 {bands['pe_percentile']:.1f}% (軌道: -1σ {bands['price_bands']['-1sigma']} ~ +1σ {bands['price_bands']['+1sigma']})")
            if fv_obj.get('clamp_note'):
                desc_lines.append(f"    ↳  {fv_obj['clamp_note']}")
            if fv_obj.get('chip_note'):
                desc_lines.append(f"    ↳  {fv_obj['chip_note']}")
            desc_lines.append(f"    ↳  安全邊際: {margin_pct:+.1f}% | 估值可靠度: {val._fmt_reliability(rel_val)}{cyc_warn}")
            
            dimensions.append({
                "name": "產業自適應估值 (Valuation)",
                "score": int(s_val),
                "desc": "\n".join(desc_lines)
            })
        else:
            margin_pct = 0.0
            s_val = 50.0
            dimensions.append({
                "name": "產業自適應估值 (Valuation)",
                "score": int(s_val),
                "desc": f"採用【{val_label}】\n    ↳  前瞻獲利檢驗: 公司當前處於虧損/轉機階段 (無正向前瞻 EPS)\n    ↳ 傳統本益比 (PE) 與股利折現模型 (DDM) 不適用，無法計算正向安全邊際\n    ↳ 風險提示: 轉機期個股高度依賴營收動能與主力籌碼驅動，建議以技術位階嚴格控管防守"
            })

        # ── F. CVD 訂單流背離 (Order Flow) ──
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
                        'name': 'CVD 訂單流背離',
                        'score': 85,
                        'desc': '偵測到底背離 (價格回測但主力主動買盤暗中累積)',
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
        market_reg_enum = MarketRegime.RANGE
        market_reg_reason = None
        try:
            import market_regime as _mr
            _mr_info = _mr.market_regime()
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
                market_reg_reason = f"market_regime() 回傳無法辨識的體制 {_m_stat!r}"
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
        dyn_weight_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "dynamic_factor_weights.json")
        if os.path.exists(dyn_weight_path):
            try:
                with open(dyn_weight_path, "r", encoding="utf-8") as f:
                    _dyn_json = json.load(f)
                    if _dyn_json.get("status") == "success" and "factor_weights" in _dyn_json:
                        dyn_weights = _dyn_json["factor_weights"]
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

        # 支柱 1: 產業族群 (Sector)
        s_sec = float(sec_score)

        # 支柱 2: 主力籌碼 (Chips) (內部已納入 OBV 量能結構與主力成本)
        s_chip = float(chip_res.chip_score)

        # Exclude a missing pillar and report the weights actually used.
        if rev_res:
            s_rev = float(rev_res.score)
            revenue_term = s_rev * w_rev
            revenue_text = f"營收 {w_rev*100:.0f}%×[{s_rev:.1f}]"
        else:
            remaining = w_sec + w_chip + w_fund + w_tech
            if remaining <= 0:
                raise ValueError("No usable pillar weights")
            w_sec, w_chip, w_fund, w_tech = (w / remaining for w in (w_sec, w_chip, w_fund, w_tech))
            w_rev = revenue_term = 0.0
            revenue_text = "營收 N/A"
            dimensions.append({
                "name": "月營收動能 (Revenue)",
                "score": "N/A",
                "desc": "缺少連續月營收或同比資料。其餘支柱按比例重新加權。",
            })
        # 支柱 4: 估值與品質 (Fund & Valuation)

        s_fund_raw = round(s_roe * 0.25 + s_fscore * 0.40 + s_val * 0.35, 1)
        fund_discount = 1.0
        fund_discount_str = ""
        if curr_roe >= 18.0 and curr_fs_measured is not None and curr_fs_measured < 4:
            fund_discount = 0.85
            fund_discount_str = "  [內部矛盾折價×0.85 (存貨/現金流品質弱)]"
        s_fund = round(s_fund_raw * fund_discount, 1)
        fund_sub_formula = (
            f"ROE({s_roe:.1f})×25% + F-Score({s_fscore:.1f})×40% + 估值({s_val:.1f})×35% = {s_fund_raw:.1f}"
            + (f"{fund_discount_str}  {s_fund:.1f}" if fund_discount < 1.0 else "")
        )

        # 支柱 5: 技術結構與形態 (Technicals & SMC)
        s_tech = tech_res.score
        tech_sub_formula = tech_res.formula_detail

        base_score = round(
            s_sec * w_sec +
            s_chip * w_chip +
            revenue_term +
            s_fund * w_fund +
            s_tech * w_tech,
            1
        )

        base_breakdown_str = (
            f"[{regime_weight_tag}]  "
            f"產業 {w_sec*100:.0f}%×[{s_sec:.1f}] + 籌碼 {w_chip*100:.0f}%×[{s_chip:.1f}] + "
            f"{revenue_text} + 基本 {w_fund*100:.0f}%×[{s_fund:.1f}] + 技術 {w_tech*100:.0f}%×[{s_tech:.1f}] = {base_score:.1f}"
        )

        # 2. 跨維度矛盾懲罰項明細帳 (Cross-Dimensional Divergence Penalties)
        # [WARN] 嚴格杜絕單一維度內部重複扣分，僅針對跨維度相互矛盾之系統性陷阱扣分！
        penalties = []

        # 跨維度矛盾 1: 營收表面雙增創高 (S級) vs 主力高檔派發出貨 (頂背離) [營收維度 vs 籌碼維度]
        if (rev_res and rev_res.score >= 85.0) and chip_res.is_distributing:
            penalties.append(("【跨維度矛盾: 營收創高vs主力派發】營收利多但籌碼頂背離暗中出貨", 5.0))

        # 跨維度矛盾 2: 個股高檔偏離 vs 族群板塊失血輪動 [個股籌碼維度 vs 產業族群維度]
        if chip_res.deviation_60d_pct >= 10.0 and (sec_detail and sec_detail.get('is_intra_divergence')):
            diff_l = abs(sec_detail.get('diff_vs_leader', 0.0))
            penalties.append((f"【跨維度矛盾: 個股高檔vs族群抽血】個股高檔孤立，資金被領頭羊抽走({diff_l:.1f}pp)易遭補跌", 4.0))

        # 跨維度矛盾 3: 估值極端過熱 (PE河流圖分位 >= 95% 且安全邊際為負) [估值維度 vs 技術/動能維度]
        if bands and bands.get('pe_percentile', 0) >= 95.0 and margin_pct < 0:
            penalties.append((f"【跨維度矛盾: 估值極端過熱】現價處歷史PE河流圖 {bands['pe_percentile']:.1f}% 極端高位且安全邊際為負({margin_pct:+.1f}%)", 5.0))

        # 跨維度矛盾 4: 實證空心動能熔斷 [營收基本面 vs 技術動能維度]
        # 依據 Protocol v2.1 全市場實證：當營收衰退 (YoY < 0%) 時追高動能，期望報酬邊際貢獻僅 +0.04%，純動能實質 Alpha 歸零
        if (rev_res and rev_res.yoy_pct < -5.0) and s_tech >= 70.0:
            penalties.append((f"【實證空心動能熔斷】最新月營收衰退 (YoY {rev_res.yoy_pct:+.1f}%) 但技術偏熱，實證顯示純動能缺乏基本面燃料極易回轉", 6.0))

        # 跨維度矛盾 5: Q5 極端營收爆發股高檔透支陷阱 [營收維度 vs 價格位階/籌碼維度]
        # 預防轉機妖股年增率暴衝但股價已先行大漲、主力藉利多出貨
        price_chg_60d = ((c[-1] - c[-60]) / c[-60] * 100.0) if n >= 60 else 0.0
        is_q5_exhaustion = False
        if rev_res and rev_res.yoy_pct >= 80.0 and price_chg_60d >= 50.0:
            is_q5_exhaustion = True
            penalties.append((f"【跨維度矛盾: Q5營收透支出貨】營收YoY高達{rev_res.yoy_pct:+.1f}%但近60日股價已累計大漲{price_chg_60d:+.1f}%，利多已完全反映，嚴防主力藉機倒貨", 4.0))

        # 實證雙因子強共振檢驗 (PEAD Top 30% ∩ 20日/60日均線多頭)
        is_pead_mom_confluence = False
        ma20_val = ta.sma(c, 20)[-1] if n >= 20 else None
        ma60_val = ta.sma(c, 60)[-1] if n >= 60 else None
        if rev_res and rev_res.yoy_pct >= 15.0 and ma20_val and c[-1] > ma20_val and ma60_val and c[-1] > ma60_val:
            is_pead_mom_confluence = True

        total_penalties = round(sum(p[1] for p in penalties), 1)
        confidence = round(max(10.0, min(95.0, base_score - total_penalties)), 1)

        formula_str = f"五大支柱加權 [{base_score}] - 跨維度矛盾懲罰 [-{total_penalties}] = {confidence}"
        penalty_details = " | ".join([f"[{p[0]}: -{p[1]}]" for p in penalties]) if penalties else "無跨維度矛盾懲罰 (五大支柱良性共振)"

        # 3. 建議動作與計畫狀態判定 (Action & Plan Status)
        # 包含硬性安全防空門檻 (Hard Anti-Trap Circuit Breaker)：
        # 若存在任一跨維度背離陷阱 (total_penalties > 0)，嚴禁發布 ACTIVE 激進追價指令，強制降級防禦！
        is_q5_insider_dump = is_q5_exhaustion and (chip_res.net_top15_diff < -500 or chip_res.is_distributing)
        is_margin_cascade = margin_stress_prof and margin_stress_prof.get('stress_status') == 'LIQUIDATION_CASCADE'
        is_margin_warning = margin_stress_prof and margin_stress_prof.get('stress_status') == 'MARGIN_CALL_WARNING'
        
        if is_margin_cascade:
            action = "融資全面斷頭警戒 / 嚴禁摸底接刀"
            plan_status = "【暫緩掛單 (ON-HOLD)】 (融資維持率跌破 130% 斷頭線，券商早盤市價強制多殺多斷頭，禁止掛單！)"
            verdict = "融資維持率跌破 130% 斷頭追繳線，即將引爆券商連鎖斷頭踩踏賣壓，嚴禁逆勢接刀"
        elif chip_res.is_scalper_dominant:
            action = "防開高倒貨 (嚴禁早盤追高)"
            plan_status = "【暫緩掛單 (ON-HOLD)】 (隔日沖游資重度插旗，明日早盤開高嚴防倒貨，禁止提前掛單！)"
            verdict = f"隔日沖大戶插旗(滲透率{chip_res.scalper_penetration_pct:.1f}%)，明日早盤防開高倒貨"
        elif is_q5_insider_dump:
            action = "利多出盡防倒貨 / 嚴禁接盤"
            plan_status = "【暫緩掛單 (ON-HOLD)】 (Q5轉機營收極端爆發但主力分點顯著出貨，觸發接盤俠防禦熔斷，禁止掛單！)"
            verdict = "Q5極端營收暴衝但主力前15大分點大額派發，判定為利多出盡主力下車，嚴防接最後一棒"
        elif is_margin_warning:
            action = "逼近融資斷頭警戒 / 嚴禁追價"
            plan_status = "【逢低防禦 (DEFENSIVE)】 (融資維持率逼近 130% 斷頭警戒，禁止追價，需待回踩支撐確認企穩)"
            verdict = f"融資維持率降至 {margin_stress_prof['mmr_pct']:.1f}% (距斷頭價僅 {margin_stress_prof['distance_to_call_pct']:+.1f}%)，散戶浮額承壓，僅能逢低防禦"
        elif confidence >= 75.0 and total_penalties == 0:
            action = "強勢共振買進 / 回踩積極做多"
            plan_status = "【現效可執行 (ACTIVE)】 (五大維度高度良性共振，無跨維度陷阱，進場區間可掛單佈局)"
            if is_pead_mom_confluence:
                verdict = f"觸發【實證雙因子強共振 (PEAD ∩ Mom)】：月營收 YoY {rev_res.yoy_pct:+.1f}% 且站上波段均線，符合全市場 Top 100 實證最佳期望報酬配置 (+4.58%/20日)"
            else:
                verdict = "五大維度高度共振，主力鎖碼與實質需求推進，突破與回踩皆為優質買點"
        elif confidence >= 60.0 or (confidence >= 75.0 and total_penalties > 0):
            action = "等回撤至支撐區或突破壓力後回踩確認再進; 不宜追高"
            if total_penalties > 0:
                plan_status = " 【逢低防禦 (DEFENSIVE)】 (觸發跨維度背離防空熔斷，禁止 ACTIVE 追價，需待回踩支撐確認企穩)"
                verdict = "多方動能表面強但觸發跨維度背離防空熔斷，嚴禁追高，僅能逢低防禦"
            else:
                plan_status = " 【逢低防禦 (DEFENSIVE)】 (多方結構但未達共振，需待盤中回踩確認企穩再手動介入)"
                verdict = "多方格局但存在結構矛盾，未達強共振，需嚴格等待回踩點位"
        else:
            action = "觀望防守 / 嚴防補跌"
            plan_status = " 【暫緩掛單 (ON-HOLD)】 (信心分未達 60 門檻且存在跨維度背離，進場區間僅作防禦觀察線，嚴禁提前掛單！)"
            verdict = "存在跨維度背離懲罰，信號偏弱，耐心等待結構轉強"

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




        atr_val = adv.ATR(h, l, c, 14)[-1] if adv and len(c) >= 15 else price * 0.03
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
            (entry_low, entry_high), sl, tp = align_trade_plan_ticks(entry_low, entry_high, sl, tp)
            entry_mid = round_to_tick((entry_low + entry_high) / 2.0)
            tick_aligned = True
            self._record_stage("tick_alignment", True)
        except Exception as e_tick_alignment:
            self._record_stage("tick_alignment", False, e_tick_alignment)


        lifecycle_info = {}
        try:
            from .signal_lifecycle import SignalLifecycleEngine, SignalLifeState
            lifecycle_res = SignalLifecycleEngine.audit_lifecycle(
                entry_low, entry_high, sl, tp,
                bars_high=[], bars_low=[], bars_close=[]
            )
            lifecycle_info = {
                "state": lifecycle_res.state.value,
                "label": lifecycle_res.status_label,
                "half_life_ratio": lifecycle_res.half_life_ratio,
                "directive": lifecycle_res.action_directive
            }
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
            target_1r = _r_tick(entry_mid + r_unit)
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
        if micro_prof and micro_prof.get('execution'):
            slip_entry = micro_prof['execution'].get('expected_slippage_ticks', 0.5)
            slip_exit = slip_entry

        net_res_mkt = TradingFrictionEngine.calculate_net_rr(
            entry_price=price,
            stop_loss=sl,
            take_profit=tp,
            slippage_ticks_entry=slip_entry,
            slippage_ticks_exit=slip_exit
        )
        rr_mkt = net_res_mkt.net_rr

        net_res_lim = TradingFrictionEngine.calculate_net_rr(
            entry_price=entry_mid,
            stop_loss=sl,
            take_profit=tp,
            slippage_ticks_entry=0.5,
            slippage_ticks_exit=slip_exit
        )
        rr_lim = net_res_lim.net_rr

        # 3. 訊號失效條件 (Invalidation Rules)
        leader_name = sec_detail.get("leader", {}).get("name", "族群領頭羊") if sec_detail else "族群領頭羊"
        from .tick_mesh import get_tick_size
        tick_unit = get_tick_size(entry_high)
        invalidation_rules = [
            f"價格破位失效: 盤中若實質跌破關鍵防守線 {sl:.2f}{sl_basis}  訊號即刻作廢，嚴禁逆勢摸底接刀",
            f"未踩先噴提前作廢 (Premature Surge): 盤中若未回踩進場區間即提前噴過第一目標價 {tp:.2f}  判定多頭動能提前釋放，後續拉回視為主動出貨，掛單強制熔斷撤單！",
            f"發條動力半衰期 (Time Decay): 日線信號有效窗口為 5 交易日 (Day 1~2: FRESH滿格  Day 3~4: DECAYING半衰  Day 5+: 自動作廢封存)",
            f"回踩品質與逆向選擇熔斷: 回踩進場區間需滿足量縮萎縮特徵 (盤中預估量或5分K均量 <= 5日均量 0.7倍)；若下殺爆量超過 5日均量 1.5 倍  判定為特定主力派發倒貨 (逆向選擇警報)，掛單即刻撤單熔斷，嚴禁接刀！",
            f"微觀撮合穿價深度 (LimitFill 1-Tick): 委託簿排隊撮合必須實質穿透進場上緣至少 1 個法定 Tick (<= {entry_high - tick_unit:.2f}) 方成立成交，杜絕浮貼碰價排隊踏空幻覺",
            f"板塊共振失效: 族群領頭羊 [{leader_name}] 盤中若重挫翻黑逾 -3.0%  族群支撐結構瓦解，進場計畫即刻撤銷"
        ]
        if micro_prof:
            ex_m = micro_prof['execution']
            invalidation_rules.append(f"微觀衝擊與單筆委託上限: 單筆不可超過 {ex_m['safe_single_order_lots']}張 (超過易引發 ≥ {ex_m['expected_slippage_ticks']} 檔滑價衝擊) ｜ {ex_m['algo_guide']}")
        if event_summary and event_summary.has_imminent_conference:
            invalidation_rules.append(f"法說會二元暴雷熔斷: 預計於 {event_summary.imminent_conference_desc} 召開法說會，若開盤跳空跌破關鍵防守線，進場計畫即刻作廢！")
        elif event_summary and event_summary.status == "POST_EVENT_DIGESTION":
            invalidation_rules.append(f"法說會利多出盡熔斷: 官方最新法說會剛召開，若盤中跌破主力成本防線 ({chip_res.anchor_cost:.2f})，判定為主力藉利多出脫派發，計畫即刻作廢！")

        # 融資斷頭壓力與事件錨定失效
        if margin_stress_prof and margin_stress_prof.get('stress_status') == 'LIQUIDATION_CASCADE':
            invalidation_rules.append(f"融資全面斷頭熔斷: 現價已跌破 130% 融資斷頭線 (${margin_stress_prof['trigger_price_130']:.2f})，券商全面啟動市價斷頭拋售，嚴禁逆勢摸底接刀！")
        elif margin_stress_prof and margin_stress_prof.get('stress_status') == 'MARGIN_CALL_WARNING':
            invalidation_rules.append(f"融資斷頭多殺多預警: 現價已逼近 130% 融資追繳線 (${margin_stress_prof['trigger_price_130']:.2f})，若盤中跌破該線引爆斷頭賣壓，計畫即刻作廢！")

        if avwap_prof and avwap_prof.get('primary_anchor'):
            p_anc = avwap_prof['primary_anchor']
            invalidation_rules.append(f"主力事件成本跌破熔斷: 若盤中實質跌破{p_anc['name']} (${p_anc['avwap']:.2f}) 逾 1.5%，判定主力放棄事件防守，計畫即刻作廢！")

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
        risk_dist = abs(entry_mid - sl)
        risk_dist_pct = (risk_dist / entry_mid * 100.0) if entry_mid > 0 else 5.0

        # 2026-10-21 修復(靜默失效 BUILD): 舊碼 `pass` 保留 regime_mult=1.0 與
        #   「大盤常態多頭」標籤 → 一次失敗的體制讀取變成「全額定倉」。決策邏輯已抽到
        #   evaluate_regime_sizing()，失敗必定回 0.33x 並带原因。
        _regime = evaluate_regime_sizing(confidence)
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
            regime_label += " [融資跌破130%斷頭線 風控歸零 0.0x]"
        elif margin_stress_prof and margin_stress_prof.get('stress_status') == 'MARGIN_CALL_WARNING':
            regime_mult = min(regime_mult, 0.5)
            regime_label += " [逼近130%融資斷頭警戒 0.5x]"


        if avwap_prof and avwap_prof.get('primary_vp', {}).get('node_type') == 'VA_BREAKDOWN_BEAR':
            regime_mult = min(regime_mult, 0.7)
            regime_label += " [跌破籌碼價值區下界 0.7x]"

        # 軋空噴出動能標註
        if sq_prof and sq_prof.get('regime') == 'ACUTE_SQUEEZE':
            regime_label += " [急性軋空動能增益]"


        reg_risk = None
        reg_guard = None
        try:
            from .regulatory_guardrail import check_regulatory_risk
            reg_risk = check_regulatory_risk(self.code)
            reg_guard = classify_regulatory_risk(reg_risk)
            self._record_stage("regulatory_guardrail", True)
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
            regime_label = f"處置股票排雷 ({reg_risk.get('disposition_type')}) 風控歸零 0.0x"
        elif reg_guard["status"] == "WARNING":
            regime_mult = min(regime_mult, 0.5)
            regime_label += " [列為注意股票 風控減半 0.5x]"
        elif reg_guard_unavailable:
            regime_mult = 0.0
            regime_label += f" [法規狀態不可用 風控歸零 0.0x: {reg_guard_reason}]"
            # 卡片上看得見的判斷也必須轉向：舊碼即使風控歸零，action 仍是「可回踩做多」。
            action = "觀望防守 / 法規狀態不可用"
            plan_status = (
                " 【暫緩掛單 (ON-HOLD)】 (處置/注意股票清單讀取失敗，無法確認法規狀態；"
                "依保守原則開倉預算歸零，不以「查無限制」代替未完成的查詢)"
            )
            verdict = "法規狀態不可用：無法確認是否處置/注意股票，本卡不提供進場建議"

        # ── 2. 市場內部寬度與「拉積盤」掩護出貨偵測 (Market Breadth) ──
        breadth_info = None
        try:
            from .market_breadth_engine import get_latest_market_breadth
            breadth_info = get_latest_market_breadth()
            if breadth_info:
                b_mul = breadth_info.get('risk_multiplier', 1.0)
                regime_mult = regime_mult * b_mul
                # AUDIT A-13: 不再用寫死清單當備援；市值排名不可用時回空集合，
                #   本次不給予任何個股「權值股豁免」，而不是暗中假設前五檔。
                mega_caps = breadth_info.get('mega_cap_symbols') or []
                if breadth_info.get('is_tsmc_camouflage') and self.code not in mega_caps:
                    regime_mult = min(regime_mult, 0.5)
                    regime_label += " [拉積盤/掩護出貨防禦 0.5x]"
                elif b_mul < 1.0:
                    regime_label += f" [寬度偏弱 {b_mul}x]"
            else:
                regime_label += " [市場寬度不可用: 無回傳值]"
            self._record_stage("market_breadth", True)
        except Exception as e_breadth:
            # 寬度是「額外壓低風險」的訊號；讀不到時不適用任何乘數，但必須揭露它沒被套用。
            regime_label += f" [市場寬度不可用: {type(e_breadth).__name__}]"
            self._record_stage("market_breadth", False, e_breadth)

        # ── 3. 期交所外資台指期 OI 與選擇權 P/C Ratio 宏觀天平 (TAIFEX Macro) ──
        macro_info = None
        try:
            from .taifex_macro_engine import get_latest_taifex_macro
            macro_info = get_latest_taifex_macro()
            if macro_info:
                m_mul = macro_info.get('macro_risk_multiplier', 1.0)
                regime_mult = regime_mult * m_mul
                if m_mul < 1.0:
                    regime_label += f" [期交所宏觀避險 {m_mul}x]"
            else:
                regime_label += " [期交所宏觀天平不可用: 無回傳值]"
            self._record_stage("taifex_macro", True)
        except Exception as e_macro:
            regime_label += f" [期交所宏觀天平不可用: {type(e_macro).__name__}]"
            self._record_stage("taifex_macro", False, e_macro)

        if reg_guard_unavailable:
            position_sizing_str = (
                " 【法規狀態不可用 (DATA_UNAVAILABLE)】證交所/櫃買處置與注意股票清單讀取失敗"
                f"（{reg_guard_reason}），無法確認本標的是否處於處置管制期；依保守原則將開倉預算歸零 "
                "(0.0%) 直至法規狀態可讀，不以「查無限制」代替未完成的查詢。"
            )
        elif is_disqualified_reg and reg_risk:
            d_type = "20分盤撮合(預收全部款券)" if reg_risk.get('disposition_type') == '20_MIN' else "5分盤撮合"
            position_sizing_str = f" 【證交所/櫃買處置股票排雷 (DISPOSITION)】該標的處於處置管制期 ({reg_risk.get('period', '')})，撮合間隔: {d_type}，流動性凍結且無即時市價停損，強制將開倉預算歸零 (0.0%) 嚴禁開倉！"
        elif is_cb:
            position_sizing_str = " 【大盤全域熔斷 (CIRCUIT BREAKER)】加權指數極端暴跌破季線，全系統禁止任何新開倉 (持倉 0.0%)！"
        elif "ACTIVE" in plan_status or "現效可執行" in plan_status:
            eff_risk = round(1.0 * regime_mult, 2)
            pos_limit_pct = 0.0 if eff_risk <= 0.0 else min(20.0, max(3.0, round(100.0 * (eff_risk / 100.0) / (risk_dist_pct / 100.0), 1)))
            position_sizing_str = (
                f"【主攻部位 (Standard ACTIVE)】大盤體制動態 {eff_risk:.2f}% 帳戶風險定倉 ({regime_label})  建議配置上限: {pos_limit_pct:.1f}% 資金 (承擔止損距離: "
                f"{risk_dist_pct:.1f}%，觸發止損時帳戶回撤鎖死於 {eff_risk:.2f}%)"
            )
        elif "DEFENSIVE" in plan_status or "逢低防禦" in plan_status:
            eff_risk = round(0.33 * regime_mult, 2)
            pos_limit_pct = 0.0 if eff_risk <= 0.0 else min(7.0, max(1.5, round(100.0 * (eff_risk / 100.0) / (risk_dist_pct / 100.0), 1)))
            position_sizing_str = (
                f"【先遣偵察倉 (Scout DEFENSIVE)】大盤體制動態 {eff_risk:.2f}% 帳戶風險定倉 ({regime_label})  建議配置上限: {pos_limit_pct:.1f}% 資金 (限定於進場區下半部 "
                f"{entry_low:.2f}~{entry_mid:.2f} 限價掛單)"
            )
        else:
            position_sizing_str = "【空倉防守 (ON-HOLD)】建議持倉 0.0% 資金，禁止任何預約掛單或市價委託。"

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
            and ("ACTIVE" in plan_status or "現效可執行" in plan_status)
        ):

            t1_cand_price = round(price if price <= entry_high * 1.02 else price * 0.99, 2)


            recent_5_low = min(l[-5:]) if len(l) >= 5 else (t1_cand_price - 1.5 * atr_val)
            t1_sl = max(recent_5_low, t1_cand_price - 1.5 * atr_val)
            if t1_sl >= t1_cand_price:
                t1_sl = round(t1_cand_price - 1.2 * atr_val, 2)
            else:
                t1_sl = round(t1_sl, 2)


            t1_tp = tp if (tp and tp > t1_cand_price) else (t1_cand_price + 2.0 * atr_val)


            from .trading_friction import TradingFrictionEngine
            t1_friction = TradingFrictionEngine.calculate_net_rr(
                entry_price=t1_cand_price,
                stop_loss=t1_sl,
                take_profit=t1_tp,
                slippage_ticks_entry=slip_entry,
                slippage_ticks_exit=slip_exit
            )
            t1_rr = t1_friction.net_rr or 0.0


            if t1_rr >= 1.80:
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

        return DecisionCard(
            symbol=display_symbol,
            market=MarketType.TW_STOCK,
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
                "data_date": str(dates[-1])[:10],
                "chart_pattern": m_patterns_list[0] if m_patterns_list else None,
                "engine_health": self._health_snapshot(),
                # AUDIT A-11: 供 core.staged_entry 用真實 ATR 計算階梯，
                #   而不是以進場區寬度近似波動度。
                "atr": round(float(atr_val), 4),
                "staged_entry": staged_entry,
                "staged_exit": staged_exit,
                "staged_exit_str": staged_exit_str,
                "playbook_warnings": playbook_warnings,
                "inst_cost": inst_cost,
                "decayed_vwap": cost_prof['decay_cost']['decayed_vwap'] if (cost_prof and 'decay_cost' in cost_prof) else None,
                "decay_turnover_pct": cost_prof['decay_cost']['cumulative_turnover_pct'] if (cost_prof and 'decay_cost' in cost_prof) else None,
                "decay_cycles": cost_prof['decay_cost']['turnover_cycles'] if (cost_prof and 'decay_cost' in cost_prof) else None,
                "fair_price": fair_price,
                "fair_bear": fair_bear,
                "fair_bull": fair_bull,
                "pe_bands": bands,
                "valuation_reliability": rel_val,
                "margin_pct": margin_pct,
                "take_profit_1": round(tp1, 2) if tp1 else None,
                "take_profit_2": tp2,
                "dual_tp_str": dual_tp_str,
                "fscore": curr_fs_measured,
                "fscore_status": fscore_status,
                "fscore_reason": fscore_reason,
                "market_regime": market_reg_str,
                "market_regime_reason": market_reg_reason,
                "regime_multiplier": regime_mult,
                "regime_label": regime_label,
                "data_status": {
                    "entry_zone": "MEASURED" if not entry_zone_fallback_reason else "SYNTHESIZED_FALLBACK",
                    "entry_zone_reason": entry_zone_fallback_reason,
                    "tick_alignment": "ALIGNED" if tick_aligned else "UNAVAILABLE",
                    "regulatory_guardrail": "DATA_UNAVAILABLE" if reg_guard_unavailable else "OK",
                },
                "base_score": base_score,
                "base_breakdown": base_breakdown_str,
                "pillar_weights": {"sector": w_sec, "chips": w_chip, "revenue": w_rev,
                                    "fundamental": w_fund, "technicals": w_tech},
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
                "margin_chip": m_prof
            }
        )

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


