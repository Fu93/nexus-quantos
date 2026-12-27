# -*- coding: utf-8 -*-
"""
api/services/terminal_chip_service.py
================================================================================
T-Terminal 主力穿透、分點籌碼與戰績服務 (Terminal Chip & Whales Service)
================================================================================
"""
from typing import Dict, Any, List, Optional
import logging
from pathlib import Path
import numpy as np

logger = logging.getLogger("twquant.api.terminal.chip")

# 與 terminal_portfolio_service 相同的專案根目錄慣例（舊碼引用未定義的 REPO_ROOT，
# 導致週選擇權 DB 查詢永遠 NameError 而謊報 DATA_UNAVAILABLE）。
REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class TerminalChipService:
    @staticmethod
    def history(code):
        """A missing bar cache must not hide other dated chip disclosures."""
        from core.data_router import DataRouter
        from core.exchange_quotes import continuous_tail, session_quotes

        try:
            return DataRouter().get_ohlcv(code)
        except RuntimeError:
            rows = continuous_tail(session_quotes(code))
            if not rows:
                return tuple([] for _ in range(6))
            return tuple(list(column) for column in zip(*rows, strict=True))

    @staticmethod
    def get_whales_penetration(code: str) -> Dict[str, Any]:
        """分開呈現分點、集保、資券及成交量模型的實測日期、樣本和可用性。"""
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.broker_chip import BrokerChipEngine
        from core.tdcc_shareholder_engine import get_stock_tdcc_profile_with_intraweek_estimate
        from core.margin_chip_engine import calculate_margin_liquidation_ladder, get_stock_margin_profile
        from core.institutional_cost_engine import analyze_institutional_cost_profile
        from core.geo_branch_engine import GeoBranchEngine
        from core.cb_arbitrage_engine import cb_arbitrage_engine
        from core.whale_syndicate_engine import whale_syndicate_engine
        from core.broker_win_rate_engine import broker_win_rate_engine

        dates, opens, highs, lows, closes, volumes = TerminalChipService.history(clean_code)
        curr_price = closes[-1] if closes and isinstance(closes[-1], (int, float)) and np.isfinite(closes[-1]) and closes[-1] > 0 else None

        chip_res = BrokerChipEngine().analyze_chips(clean_code, o=opens, h=highs, l=lows, c=closes, v=volumes, dates=dates)
        tdcc_res = get_stock_tdcc_profile_with_intraweek_estimate(clean_code) or {}
        ladder_res = calculate_margin_liquidation_ladder(clean_code, curr_price, dates, closes)
        margin_prof = get_stock_margin_profile(clean_code)
        cost_prof = analyze_institutional_cost_profile(clean_code, dates, highs, lows, closes, volumes)
        geo_res = GeoBranchEngine.get().detect_geo_anomalies(clean_code)
        cb_res = cb_arbitrage_engine.get_cb_analysis_for_stock(clean_code)
        syn_res = whale_syndicate_engine.analyze_syndicate(clean_code)
        win_rate_res = broker_win_rate_engine.analyze_stock_brokers(clean_code)

        mmr_status = ladder_res.get("stress_status")
        if mmr_status == "DATA_UNAVAILABLE":
            mmr_status = None
        short_ratio = None
        squeeze_level = None
        if margin_prof:
            short_ratio = margin_prof.get('short_ratio_pct', margin_prof.get('short_margin_ratio'))
            squeeze_level = margin_prof.get('squeeze_level', margin_prof.get('squeeze_intensity'))

        # ---- 輸入可用性（2026-10-20 AUDIT）------------------------------
        # 缺資料一律 None，不以 0 / 50 / "常態" 冒充實測值。
        chip_coverage_pct = float(getattr(chip_res, "score_coverage_pct", 0.0) or 0.0)
        chip_missing_components = list(getattr(chip_res, "score_components_missing", []) or [])
        chip_score_available = chip_coverage_pct >= 100.0
        has_branch_data = bool(getattr(chip_res, "has_branch_data", False))
        is_inst_backed = bool(getattr(chip_res, "is_inst_backed", False))
        tdcc_available = bool(tdcc_res)
        margin_ladder_available = ladder_res.get('mmr_pct') is not None
        margin_profile_available = bool(margin_prof)
        # 融資面板需要真實資券資料；指數或無資券檔無 profile 時，
        # 不以 K 棒均價推估的階梯冒充「融資維持率」。
        margin_available = margin_profile_available
        if not margin_profile_available:
            # 無資券 profile 時，階梯僅是 K 棒推估，不得觸發融資斷頭/追繳結論
            mmr_status = None
        cost_available = (cost_prof.get('winner_trapped') or {}).get('winner_ratio_pct') is not None
        geo_available = bool(geo_res.get('has_data'))

        # Preserve the original five-source coverage contract. The optional
        # rankings, CB quotes and event history report their own sample counts.
        intra_est = tdcc_res.get("intraweek_estimate") or {}
        if intra_est.get("status") != "SCENARIO_ONLY":
            intra_est = {}
        if not intra_est.get("is_interpolated"):
            intra_est = None
        sbl_info = cb_res.get("sbl_info") or {}
        missing_inputs: List[str] = []
        if not chip_score_available:
            missing_inputs.append("chip_score")
            missing_inputs.extend(f"chip:{m}" for m in chip_missing_components)
        if not tdcc_available:
            missing_inputs.append("tdcc_distribution")
        if not margin_available:
            missing_inputs.append("margin_short")
        if not cost_available:
            missing_inputs.append("cost_basis")
        if not geo_available:
            missing_inputs.append("geo_branches")

        verdict: List[str] = []
        if syn_res.get("has_data") and syn_res.get("summary"):
            verdict.append(syn_res["summary"])
        if chip_score_available:
            verdict.append(f"籌碼指標 {chip_res.chip_score:.1f} 分，輸入覆蓋率 {chip_coverage_pct:g}%。")
        if tdcc_res.get("large_1000_ratio") is not None:
            verdict.append(f"超過千張級距的集保持股占比 {tdcc_res['large_1000_ratio']:.2f}%。")
        if margin_available and margin_ladder_available:
            verdict.append(f"收盤均價模型估計融資維持率 {ladder_res['mmr_pct']:.2f}%。")
        if cost_available:
            verdict.append(f"現價以下的模型成交量占比 {cost_prof['winner_trapped']['winner_ratio_pct']:.2f}%。")
        if geo_available and geo_res.get("nearest_dist_km") is not None:
            verdict.append(f"可定位的上榜分點最近約 {geo_res['nearest_dist_km']:.2f} 公里。")
        primary_verdict = verdict[0] if verdict else None
        verdict_status = "SUCCESS" if not missing_inputs else (
            "PARTIAL" if verdict or any((tdcc_available, margin_available, geo_available,
                                         has_branch_data, is_inst_backed)) else "DATA_UNAVAILABLE"
        )

        return {
            "code": clean_code,
            "current_price": curr_price,
            "price_date": dates[-1] if curr_price is not None and dates and len(dates) == len(closes) else None,
            "chip_summary": {
                "available": chip_score_available,
                "score_coverage_pct": chip_coverage_pct,
                "score_components_missing": chip_missing_components,
                # 分數只在子項全數有真實輸入時才算實測值
                "chip_score": round(chip_res.chip_score, 1) if chip_score_available else None,
                "safety_grade": None,
                "branch_date": getattr(chip_res, "branch_date", None) or None,
                "institutional_date": getattr(chip_res, "inst_date", None) or None,
                "concentration_top15_pct": round(chip_res.concentration_top15_pct, 2) if has_branch_data else None,
                "broker_breadth_diff": None,
                "net_top15_diff_lots": getattr(chip_res, "net_top15_diff", None) if has_branch_data else None,
                "matched_institutional_sessions": getattr(chip_res, "matched_inst_sessions", 0),
                "institutional_net_lots": getattr(chip_res, "total_inst_lots", None)
                if getattr(chip_res, "inst_date", None) else None,
                "dominant_faction": None, "tactics_playbook": None,
                "is_scalper_dominant": None, "scalper_warning": None, "scalper_dump_lots": None,
            },
            "tdcc_summary": {
                "date": tdcc_res.get("date"),
                "available": tdcc_available,
                "regime": tdcc_res.get('regime'),
                "regime_label": tdcc_res.get("regime"),
                "whale_1000_ratio": tdcc_res.get('large_1000_ratio'),
                "whale_400_ratio": tdcc_res.get('large_400_ratio'),
                "retail_ratio": tdcc_res.get('retail_10_ratio'),
                "diff_1w_whale": tdcc_res.get('diff_1w_l1000') if tdcc_res.get('history_count', 2) > 1 else None,
                "whale_streak": tdcc_res.get('whale_streak') if tdcc_res.get("history_count", 0) > 1 else None,
                "gini": tdcc_res.get('gini'),
                "intraweek_estimate": intra_est
            },
            "margin_summary": {
                "available": margin_available,
                "date": (margin_prof or {}).get("date"),
                "cost_observations": ladder_res.get("cost_observations"),
                "ladder_available": margin_ladder_available,
                "profile_available": margin_profile_available,
                "mmr_pct": ladder_res.get('mmr_pct') if margin_available else None,
                "mmr_source": ladder_res.get('cost_source') if (margin_available and margin_ladder_available) else None,
                "stress_status": mmr_status if margin_available else None,
                "status_label": mmr_status if margin_available else None,
                "trigger_price_130": ladder_res.get('trigger_price_130') if margin_available else None,
                "price_120_dump": ladder_res.get('price_120_dump') if margin_available else None,
                "distance_to_call_pct": ladder_res.get('distance_to_call_pct') if margin_available else None,
                "short_ratio_pct": short_ratio,
                "squeeze_level": squeeze_level
            },
            "cost_summary": {
                "observations": (cost_prof.get("winner_trapped") or {}).get("observations"),
                "available": cost_available,
                "decayed_vwap": (cost_prof.get('decay_cost') or {}).get('decayed_vwap'),
                "winner_ratio_pct": (cost_prof.get('winner_trapped') or {}).get('winner_ratio_pct'),
                "winner_status_label": None,
                "trust_cost": (cost_prof.get('segmented_costs') or {}).get('trust_cost') or None,
                "trust_radar": None,
                "resonance_label": None,
                "resonance_range": (cost_prof.get('resonance_band') or {}).get('cluster_range')
            },
            "geo_summary": {
                "available": geo_available,
                "is_geo_insider_active": None,
                "date": geo_res.get("trade_date"),
                "anomaly_count": geo_res.get("anomaly_count"),
                "top_gba_score": geo_res.get("top_gba_score"),
                "nearest_dist_km": geo_res.get("nearest_dist_km"),
                "headquarters": geo_res.get("headquarters"),
                "summary": geo_res.get("summary"),
                "anomalies": (geo_res.get("anomalies") or [])[:5],
                "geo_items": (geo_res.get("geo_items") or [])[:8]
            },
            "cb_summary": {
                "has_cb": True if cb_res.get("has_cb") else None,
                "cb_count": cb_res.get("cb_count") if cb_res.get("has_cb") else None,
                "quote_date": cb_res.get("quote_date"),
                "spot_price": cb_res.get("spot_price"),
                "summary": None,
                "top_cb": cb_res.get("top_cb"),
                "sbl_info": sbl_info,
                "cb_list": cb_res.get("cb_list", [])
            },
            "syndicate_summary": {
                **syn_res,
                "available": bool(syn_res.get("has_data")),
                "member_count": syn_res.get("syndicate_member_count"),
                "inventory_lots": None,
            },
            "broker_win_rate_profile": win_rate_res,
            "smart_money_verdict": verdict,
            "verdict_status": verdict_status,
            "primary_verdict": primary_verdict,
            # 缺輸入清單：前端可直接呈現，不得自行補「常態」故事
            "missing_inputs": missing_inputs,
            "data_coverage": {
                "chip": {
                    "available": chip_score_available,
                    "score_coverage_pct": chip_coverage_pct,
                    "missing_components": chip_missing_components,
                },
                "tdcc": tdcc_available,
                "margin": margin_available,
                "cost": cost_available,
                "geo": geo_available,
            },
        }

    @staticmethod
    def get_chip_details(code: str) -> Dict[str, Any]:
        """提供台股微觀券商分點主力買賣超明細、主力派別判定與大戶成本軌道"""
        from core.broker_chip import BrokerChipEngine
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        engine = BrokerChipEngine()
        res = engine.analyze_chips(clean_code)

        branch_available = bool(getattr(res, "has_branch_data", False))
        inst_backed = bool(getattr(res, "is_inst_backed", False))
        detail_coverage = float(getattr(res, "score_coverage_pct", 0.0) or 0.0)
        detail_missing = list(getattr(res, "score_components_missing", []) or [])
        detail_available = detail_coverage >= 100.0

        def _round_opt(v, digits):
            return round(v, digits) if isinstance(v, (int, float)) else None

        def _positive_opt(v, digits):
            """0.0 是引擎的缺值哨兵，不是量測到的價格/成本；一律回 None。"""
            return round(v, digits) if isinstance(v, (int, float)) and v > 0 else None

        price_known = _positive_opt(res.price, 2)
        vwap_days = getattr(res, "vwap_sessions", 0)
        match_days = getattr(res, "matched_inst_sessions", 0)
        cost_20d = _positive_opt(res.anchor_cost, 2) if vwap_days >= 20 else None
        cost_60d = _positive_opt(res.anchor_cost_60d, 2) if vwap_days >= 60 else None

        def ranked_branch(row):
            return {
                "rank": row.get("rank"), "bhid": row.get("bhid"),
                "name": row.get("name"), "branch_name": row.get("name"),
                "buy_lots": row.get("buy_lots"), "sell_lots": row.get("sell_lots"),
                "net_lots": row.get("net_lots"), "ratio_pct": row.get("ratio_pct"),
                "vwap_cost": None, "tag": None, "whale_type": None, "scalper_tag": None,
                "is_foreign": None,
            }

        # Later statements are display-only. Never add them to the historical score.
        newer = None
        manager = getattr(engine, "inst_mgr", None)
        cutoff = getattr(res, "price_date", None)
        if manager is not None and cutoff:
            report = manager.get_stock_institutional(clean_code, limit=1, refresh=False)
            if report["has_data"] and report["inst_date"] > cutoff:
                newer = {
                    "date": report["inst_date"], "source": report["inst_source"], "unit": "lots",
                    "foreign_net_lots": report["foreign_net_lots"], "trust_net_lots": report["trust_net_lots"],
                    "dealer_net_lots": report["dealer_net_lots"], "total_net_lots": report["total_inst_lots"],
                    "dealer_prop_lots": report["dealer_prop_lots"], "dealer_hedge_lots": report["dealer_hedge_lots"],
                }

        return {
            "code": res.code,
            "newer_institutional_flow": newer,
            "price": price_known,
            "price_date": getattr(res, "price_date", None),
            "matched_institutional_sessions": match_days,
            # 分數與評級只在子項全數有真實輸入時才算測量值
            "chip_score": round(res.chip_score, 1) if detail_available else None,
            "safety_grade": None,
            "branch_date": getattr(res, "branch_date", None) or None,
            "full_branch_lists": bool(getattr(res, "full_branch_lists", False)),
            "price_volume_spike": getattr(res, "price_volume_spike", None),
            "score_coverage_pct": detail_coverage,
            "score_components_missing": detail_missing,
            "concentration": {
                "available": inst_backed,
                "day1_pct": _round_opt(res.concentration_1d, 2) if match_days >= 1 else None,
                "day5_pct": round(res.concentration_5d, 2) if inst_backed else None,
                "day20_pct": _round_opt(res.concentration_20d, 2),
                "top15_diff_lots": res.net_top15_diff if branch_available else None,
                "top15_conc_pct": round(res.concentration_top15_pct, 2) if branch_available else None
            },
            "broker_breadth_diff": None,
            "anchor_cost": {
                # 2026-10-20 (fail-closed 來源修正): 舊碼無條件 round(res.anchor_cost, 2)，
                #   引擎在無 K 棒時把 0.0 當哨兵，畫面因此顯示「主力成本 0.00、
                #   防線 0.00 ~ 0.00」—— 一個 0 元成本是偽造的測量值。
                "available": cost_20d is not None,
                "cost_20d": cost_20d,
                "cost_60d": cost_60d,
                "deviation_pct": (
                    round(res.deviation_pct, 2)
                    if (price_known is not None and cost_20d is not None)
                    else None
                ),
                "defense_zone": res.defense_zone if cost_60d is not None else None
            },
            "institutional_flow": {
                "date": res.inst_date or None,
                "source": getattr(res, "inst_source", None),
                "unit": "lots",
                "dealer_net_lots": getattr(res, "dealer_net_lots", None) if res.inst_date else None,
                "total_net_lots": getattr(res, "total_inst_lots", None) if res.inst_date else None,
                "total_5d_lots": getattr(res, "total_5d_lots", None) if inst_backed else None,
                "foreign_net_lots": res.foreign_net_lots if res.inst_date else None,
                "trust_net_lots": res.trust_net_lots if res.inst_date else None,
                "dealer_prop_lots": res.dealer_prop_lots if res.inst_date else None,
                "dealer_hedge_lots": res.dealer_hedge_lots if res.inst_date else None,
                "foreign_5d_lots": res.foreign_5d_lots if inst_backed else None,
                "trust_5d_lots": res.trust_5d_lots if inst_backed else None,
                "foreign_streak": res.inst_streak_foreign if res.inst_date else None,
                "trust_streak": res.inst_streak_trust if res.inst_date else None,
                "inst_conviction_tag": None,
            },
            "dominant_faction": None, "tactics_playbook": None,
            "scalper_alert": {
                "is_scalper_dominant": None, "scalper_penetration_pct": None,
                "scalper_warning": None, "scalper_dump_lots": None, "early_morning_tactics": None,
            },
            "top_buyers": [ranked_branch(row) for row in res.top_buyers[:15]],
            "top_sellers": [ranked_branch(row) for row in res.top_sellers[:15]],
            "whales": {"scalpers": [], "swing_whales": [], "quant_foreign": [], "inst_hq": []},
            "summary": None
        }

    @staticmethod
    def get_tdcc_history(code: str, weeks: int = 26) -> Dict[str, Any]:
        """Report weekly custody bands and date-specific changes from a single read."""
        from core.tdcc_shareholder_engine import get_stock_tdcc_history
        clean_code = str(code).upper().strip().removesuffix(".TWO").removesuffix(".TW")
        history = get_stock_tdcc_history(clean_code, weeks=weeks)
        return {
            "code": clean_code, "available": bool(history),
            "reason": None if history else "TDCC_DATA_UNAVAILABLE",
            "profile": history[0] if history else None, "history": history,
        }

    @staticmethod
    def get_margin_profile(code: str) -> Dict[str, Any]:
        """Dated credit statements and a separate close-based financing scenario."""
        clean_code = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        from core.margin_chip_engine import calculate_margin_liquidation_ladder, get_stock_margin_profile

        dates, _, _, _, closes, _ = TerminalChipService.history(clean_code)
        profile = get_stock_margin_profile(clean_code)
        if (not closes or not dates or len(dates) != len(closes) or type(closes[-1]) not in (int, float)
                or not np.isfinite(closes[-1]) or closes[-1] <= 0):
            if not profile:
                raise ValueError("No usable close or credit statement")
            return {
                "code": clean_code, "status": "PARTIAL", "price_date": None, "current_price": None,
                "ladder": None, "profile": profile, "same_session": False,
            }
        ladder = None
        if profile and profile.get("margin_balance"):
            ladder = calculate_margin_liquidation_ladder(code, closes[-1], dates, closes)
        return {
            "code": clean_code, "status": "success" if profile else "PARTIAL",
            "current_price": closes[-1], "price_date": dates[-1],
            "ladder": ladder, "profile": profile,
            "same_session": bool(profile and profile.get("date") == dates[-1]),
        }

    @staticmethod
    def get_whales_screener(radar: str = "all", limit: int = 25) -> Dict[str, Any]:
        """Read and rank dated public reports. See the coverage information per source."""
        from core.whales_screener import WhalesScreenerEngine
        return WhalesScreenerEngine.get().scan(radar, limit)

    @staticmethod
    def get_mandatory_short_recall_profile(
        code: str,
        agm_date: Optional[str] = None,
        ex_dividend_date: Optional[str] = None,
        as_of_date: Optional[str] = None,
        book_closure_start: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read dated notices, or illustrate a user-specified event without making an order."""
        from core import margin_chip_engine as credit
        from core.data_router import DataRouter
        from core.market_time import market_now
        from core.recall_notices import local_notices
        from core.revenue_history import report_date
        from core.securities_master import SecuritiesMaster
        from core.signal_lifecycle import SignalLifecycleEngine
        from core.trading_calendar import current_session_day
        from core.tw_mandatory_recall_engine import (
            TaiwanMandatoryRecallEngine as Engine, checked_date, remaining_sessions,
        )

        token = str(code).strip().upper()
        clean = token.removesuffix(".TWO").removesuffix(".TW")
        security = SecuritiesMaster.get().lookup(clean)
        if (not security or not security.market or token not in (clean, clean + security.board)):
            raise ValueError("SECURITY_MARKET_UNAVAILABLE")
        if ex_dividend_date is not None:
            # The old parameter name invited entering an ex-date in a formula
            # that actually requires the first day of book closure.
            raise ValueError("USE_BOOK_CLOSURE_START")
        if agm_date is not None and security.kind != "STOCK":
            raise ValueError("AGM_REQUIRES_ORDINARY_STOCK")

        now = market_now()
        limit = checked_date(report_date(Path(credit.DB_PATH).parent, now.date().isoformat()))
        observed = checked_date(as_of_date) if as_of_date is not None else limit
        if observed > limit:
            raise ValueError("FUTURE_OBSERVATION")
        latest_close = checked_date(SignalLifecycleEngine.last_closed_session(now))
        session = min(latest_close, current_session_day(observed))
        day = session.isoformat()
        market = security.market.upper()
        feed = local_notices(market, clean, observed)
        notices = feed["events"] if feed else []
        source_state = "NO_SNAPSHOT"
        if feed:
            if feed["observed_at"][:10] < day:
                source_state = "OLDER_SNAPSHOT"
            else:
                source_state = "MATCH" if notices else "NO_MATCH"

        agm = Engine.derive_agm_recall_schedule(agm_date) if agm_date is not None else None
        dividend = (Engine.derive_ex_dividend_recall_schedule(book_closure_start)
                    if book_closure_start is not None else None)
        manual = [entry for entry in (agm, dividend) if entry]
        for event in notices + manual:
            state, count = remaining_sessions(session, checked_date(event["last_recall_date"]))
            event.update(deadline_status=state, remaining_sessions=count)
        # Never merge hypothetical dates into an official schedule. Preserve
        # all matching events (several reasons can share one suspension).
        candidates = manual or (notices if source_state == "MATCH" else [])
        active = [item for item in candidates if item["deadline_status"] != "PAST"]
        target = min((item["last_recall_date"] for item in active), default=None)
        base = {
            "symbol": clean, "market": market, "as_of_date": observed.isoformat(),
            "session_date": day, "notice_status": source_state, "notice_report": feed,
            "agm_schedule": agm, "ex_dividend_schedule": dividend,
            "basis": "USER_SCENARIO" if manual else "EXCHANGE_NOTICE",
            "target_last_recall_date": target, "squeeze_analysis": None,
            "margin_date": None, "missing_inputs": [],
        }
        if not candidates:
            return {**base, "status": "DATA_UNAVAILABLE", "available": False, "reason": source_state}
        if not target:
            return {**base, "status": "SUCCESS", "available": True, "reason": "PAST_EVENTS_ONLY"}

        profile = credit.get_stock_margin_profile(clean, as_of_date=day) or {}
        base["margin_date"] = profile.get("date")
        short = sbl = adv = None
        if (profile.get("date") == day and profile.get("unit") == "lots"
                and str(profile.get("market")).upper() == market):
            if profile.get("short_balance") is not None:
                short = profile["short_balance"] * 1000
            if profile.get("sbl_verified") is True:
                sbl = profile.get("sbl_balance_shares")
        if short is not None:
            try:
                dates, _, _, _, _, volumes = DataRouter().get_ohlcv(
                    clean + security.board, force_source="TERTIARY"
                )
                if len(dates) == len(volumes) and dates.count(day) == 1:
                    stop = dates.index(day) + 1
                    adv = credit.average_daily_shares(dates[:stop], volumes[:stop], day)
            except (OSError, ValueError, RuntimeError, TypeError):
                pass
        if short is None:
            base["missing_inputs"].append("SAME_SESSION_CREDIT")
        elif adv is None:
            base["missing_inputs"].append("TWENTY_SESSION_VOLUME")
        analysis = Engine.calculate_true_squeeze_index(
            clean, margin_short_balance_shares=short, sbl_short_balance_shares=sbl,
            free_float_shares=None, adv_20d_shares=adv, last_recall_date_str=target,
            as_of_date_str=day,
        )
        return {
            **base, "status": "PARTIAL" if base["missing_inputs"] else "SUCCESS",
            "available": True, "reason": None, "squeeze_analysis": analysis,
        }

    @staticmethod
    def get_weekly_options_max_pain_profile(
        spot_price: Optional[float] = None,
        strikes: Optional[List[float]] = None,
        call_ois: Optional[List[int]] = None,
        put_ois: Optional[List[int]] = None,
        dealer_gamma_sign: int = 1,
        open_contracts: int = 15000,
        price_shock: float = 50.0,
        tau_years: float = 0.005
    ) -> Dict[str, Any]:
        """台指週選擇權 (W-TXO) 最大痛點、造市商 Gamma 釘盤引力與 PCR 分析 (TAIFEXWeeklyOptionsEngine)"""
        from core.taifex_weekly_options_engine import (
            TXOContractOI,
            DynamicMaxPainSolver,
            PinRiskAndGammaGravity,
            PutCallRatioAnalyzer
        )
        if not strikes:
            try:
                from core.db_helper import get_db_connection
                db_file = REPO_ROOT / "data" / "institutional.db"
                if db_file.exists():
                    con = get_db_connection(str(db_file), readonly=True)
                    try:
                        cur = con.cursor()
                        cur.execute("""
                            SELECT strike, 
                                   SUM(CASE WHEN option_type='Call' THEN open_interest ELSE 0 END) as c_oi,
                                   SUM(CASE WHEN option_type='Put' THEN open_interest ELSE 0 END) as p_oi
                            FROM taifex_options_daily
                            WHERE trade_date = (SELECT trade_date FROM taifex_options_daily WHERE open_interest > 0 ORDER BY trade_date DESC LIMIT 1)
                            GROUP BY strike
                            HAVING (c_oi + p_oi) > 0
                            ORDER BY strike ASC
                        """)
                        rows = cur.fetchall()
                        if rows:
                            if spot_price and spot_price > 0:
                                win_rows = [r for r in rows if abs(r[0] - spot_price) <= 2500]
                                if len(win_rows) >= 5:
                                    rows = win_rows
                            strikes = [float(r[0]) for r in rows]
                            call_ois = [int(r[1]) for r in rows]
                            put_ois = [int(r[2]) for r in rows]
                    finally:
                        con.close()
            except Exception as e:
                logger.warning(f"[terminal_chip] Failed to query taifex_options_daily: {e}")

        missing = []
        if spot_price is None or spot_price <= 0:
            missing.append("spot_price")
        if not strikes:
            missing.append("taifex_options_open_interest")
        if missing:
            return {
                "status": "DATA_UNAVAILABLE",
                "available": False,
                "missing": missing,
                "message": "週選擇權分析缺少必要真實輸入，不以 23000 等常數代打 (DATA_UNAVAILABLE)",
                "spot_price": spot_price,
            }
        spot_price = float(spot_price)

        contracts = []
        c_oi_list = call_ois or [1000] * len(strikes)
        p_oi_list = put_ois or [1000] * len(strikes)
        for k, c_oi, p_oi in zip(strikes, c_oi_list, p_oi_list):
            contracts.append(TXOContractOI(strike=k, call_oi=c_oi, put_oi=p_oi))

        max_pain_res = DynamicMaxPainSolver.calculate_max_pain(contracts)
        pin_res = PinRiskAndGammaGravity.evaluate_pinning_force(
            spot=spot_price,
            pin_strike=max_pain_res["max_pain_strike"],
            tau_years=tau_years,
            dealer_gamma_sign=dealer_gamma_sign,
            open_contracts=open_contracts,
            price_shock=price_shock
        )
        total_p_oi = sum(c.put_oi for c in contracts)
        total_c_oi = sum(c.call_oi for c in contracts)
        pcr_res = PutCallRatioAnalyzer.evaluate_pcr_regime(total_p_oi, total_c_oi)

        return {
            "status": "SUCCESS",
            "spot_price": spot_price,
            "assumptions": {
                "dealer_gamma_sign": {"value": dealer_gamma_sign, "note": "造市商 Gamma 方向情境假設"},
                "open_contracts": {"value": open_contracts, "note": "Pinning 壓力情境的未平倉合約數假設"},
                "price_shock": {"value": price_shock, "note": "Gamma 敏感度情境的價格衝擊假設"},
                "tau_years": {"value": tau_years, "note": "距到期時間假設（年）"},
            },
            "max_pain": max_pain_res,
            "pinning_dynamics": pin_res,
            "put_call_ratio": pcr_res
        }

    @staticmethod
    def get_adr_parity_context(code: str, tw_price: float) -> Dict[str, Any]:
        """取得可驗證的 ADR 平價資料；取不到就明確回報不可用。

        2026-10-19 (AUDIT): 大腦舊碼對 2330/2303/3711/2454 無條件宣稱
        ADR_ARBITRAGE_ACTIVE。本專案只有 2330 (TSM, 1 ADR = 5 股) 有可驗證
        換股比；用 TSMC ADR 去推算其他標的等於同時捏造標的映射與溢價。
        """
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        if clean_code != "2330":
            return {"available": False, "reason": "NO_VERIFIED_ADR_MAPPING"}
        try:
            from core.macro_arbitrage import MacroArbitrageEngine
            from core.macro_data_fetcher import MacroDataFetcher, same_adr_session
            from core.data_provider import DataProvider

            live = MacroDataFetcher.get_live_adr_and_fx()
            adr_usd = live.get("tsm_adr_usd")
            fx = live.get("usdtwd_rate")
            if not adr_usd or float(adr_usd) <= 0:
                return {"available": False, "reason": "ADR_QUOTE_UNAVAILABLE"}
            if not fx or float(fx) <= 0:
                return {"available": False, "reason": "USD_TWD_UNAVAILABLE"}
            stock = DataProvider.get_cached_close_series("2330", days=1)
            if not stock or not stock[0] or not stock[1] or stock[1][-1] != tw_price or not same_adr_session(live, stock[0][-1]):
                return {"available": False, "reason": "ADR_SESSION_MISMATCH"}
            engine = MacroArbitrageEngine()
            try:
                hist = engine.get_adr_history(days=61)
                premiums = [
                    float(r["premium_pct"]) for r in hist
                    if r.get("premium_pct") is not None and r["date"] < stock[0][-1]
                ][-60:]
            except Exception as exc:
                logger.warning("OMNI_ADR_HISTORY_UNAVAILABLE error=%s", exc)
                premiums = []
            parity = engine.calculate_adr_parity(
                float(tw_price), float(adr_usd), float(fx),
                historical_premiums=premiums,
            )
            return {
                "available": True,
                "adr_symbol": "TSM",
                "premium_pct": parity.premium_pct,
                "z_score": parity.z_score,
                "signal": parity.signal,
                "baseline_available": parity.baseline_available,
            }
        except Exception as exc:
            logger.warning("OMNI_ADR_PARITY_UNAVAILABLE symbol=%s error=%s", clean_code, exc)
            return {"available": False, "reason": f"ADR_PARITY_ERROR:{type(exc).__name__}"}

    @staticmethod
    def get_omni_intelligence_profile(
        code: str,
        current_price: Optional[float] = None,
        market_regime: Optional[str] = None,
        as_of_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Assess evidence for one daily close or an explicitly labelled price scenario."""
        from core.data_router import _offline
        from core.omni_feature_bus import OmniFeatureBus
        from core.omni_intelligence_brain import OmniIntelligenceCIOBrain

        ticker = str(code).strip().upper()
        clean_code = ticker.partition(".")[0]
        features, px = OmniFeatureBus().harvest_symbol_features(
            ticker, current_price=current_price, as_of_date=as_of_date
        )
        historical = as_of_date is not None or _offline() or (features.get("_pit") or {}).get("historical_mode")
        if not px or px <= 0:
            features["_data_unavailable"] = True
        # No undated ADR or sector lookup may enrich a dated or frozen decision.
        features["peer_code"] = None
        if not historical and not features.get("_data_unavailable"):
            features["adr_parity"] = TerminalChipService.get_adr_parity_context(clean_code, px)
            try:
                from core.sector_engine import SectorEngine
                peers = (SectorEngine().get_stock_profile(clean_code) or {}).get("direct_peers") or []
                if peers:
                    features["peer_code"] = peers[0]
            except Exception as exc:
                logger.warning("OMNI_PEER_UNAVAILABLE symbol=%s error=%s", clean_code, exc)

        report = OmniIntelligenceCIOBrain.evaluate_omni_intelligence(
            symbol=clean_code,
            current_price=px,
            raw_dim_data=features,
            market_regime_override=market_regime
        )

        data_unavailable = any(
            str(r).startswith("DATA_UNAVAILABLE") for r in report.veto_reasons
        )
        return {
            "status": "DATA_UNAVAILABLE" if data_unavailable else "SUCCESS",
            "symbol": report.symbol,
            "price": px if px and px > 0 else None,
            "price_source": ("UNAVAILABLE" if not px or px <= 0 else
                             "SCENARIO" if current_price is not None and as_of_date is None else "DAILY_CLOSE"),
            "reason": features.get("_data_unavailable_reason"),
            "regime_override": market_regime,
            "regime_name": report.regime_name,
            "risk_multiplier": report.risk_multiplier,
            "dimension_scores": report.dimension_scores,
            "score_coverage": report.score_coverage,
            "orthogonal_alphas": report.orthogonal_alphas,
            "dynamic_weights": report.dynamic_weights,
            "perfect_storm_score": report.perfect_storm_score,
            "resonance_boosters": report.resonance_boosters,
            "is_hard_veto_triggered": report.is_hard_veto_triggered,
            "veto_reasons": report.veto_reasons,
            "strategic_action": report.strategic_action,
            "target_position_pct": report.target_position_pct,
            "carrier_recommendation": report.carrier_recommendation,
            "key_verdicts": report.key_verdicts,
            "tactical_operations": report.tactical_operations,
            "unavailable_dims": report.unavailable_dims,
            "imputed_dims": report.imputed_dims,
            "engine_health_gate": report.engine_health_gate,
            "pit_context": report.pit_context,
        }
