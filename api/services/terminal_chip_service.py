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
    def get_whales_penetration(code: str) -> Dict[str, Any]:
        """一站式全景主力穿透總裁雷達：整合分點、集保、斷頭階梯、共振成本與意圖綜判"""
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.data_router import DataRouter
        from core.broker_chip import BrokerChipEngine
        from core.tdcc_shareholder_engine import get_stock_tdcc_profile_with_intraweek_estimate
        from core.margin_chip_engine import calculate_margin_liquidation_ladder, get_stock_margin_profile
        from core.institutional_cost_engine import analyze_institutional_cost_profile
        from core.geo_branch_engine import GeoBranchEngine
        from core.cb_arbitrage_engine import cb_arbitrage_engine
        from core.whale_syndicate_engine import whale_syndicate_engine
        from core.broker_win_rate_engine import broker_win_rate_engine

        dates, opens, highs, lows, closes, volumes = DataRouter().get_ohlcv(clean_code)
        curr_price = closes[-1] if closes else 0.0

        chip_res = BrokerChipEngine().analyze_chips(clean_code, o=opens, h=highs, l=lows, c=closes, v=volumes)
        tdcc_res = get_stock_tdcc_profile_with_intraweek_estimate(clean_code) or {}
        ladder_res = calculate_margin_liquidation_ladder(clean_code, curr_price, dates, closes)
        margin_prof = get_stock_margin_profile(clean_code)
        cost_prof = analyze_institutional_cost_profile(clean_code, dates, highs, lows, closes, volumes)
        geo_res = GeoBranchEngine.get().detect_geo_anomalies(clean_code)
        cb_res = cb_arbitrage_engine.get_cb_analysis_for_stock(clean_code)
        syn_res = whale_syndicate_engine.analyze_syndicate(clean_code)
        win_rate_res = broker_win_rate_engine.analyze_stock_brokers(clean_code)

        verdict: List[str] = []
        is_scalper = chip_res.is_scalper_dominant
        tdcc_regime = tdcc_res.get('regime')
        winner_status = (cost_prof.get('winner_trapped') or {}).get('status')
        mmr_status = ladder_res.get('stress_status')
        if mmr_status == 'DATA_UNAVAILABLE':
            # 缺歷史 K 棒時引擎回報哨兵值；保持 None，避免下游當成「健康」
            mmr_status = None
        # margin profile 的真實欄名為 short_margin_ratio / squeeze_intensity；
        # 舊碼讀 short_ratio_pct / squeeze_level 永遠落空，才以 0/LOW 墊值。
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

        if is_scalper:
            verdict.append("【隔日沖鎖死·次日開高嚴防倒貨】")
        if tdcc_regime == "ACCUMULATION":
            verdict.append("【集保大戶偷偷吃貨·散戶籌碼沉澱】")
        elif tdcc_regime == "DISTRIBUTION":
            verdict.append("【主力高檔倒貨派發·散戶大舉接刀】")
        elif tdcc_regime == "CLEANSING":
            verdict.append("【底部浮額洗淨·籌碼趨於安定】")

        if winner_status == "CLEAR_SKY_PROFIT":
            verdict.append("【萬里無雲獲利盤·上方完全無套牢壓力】")
        elif winner_status == "DEEP_TRAPPED_EXHAUSTION":
            verdict.append("【全盤深幅套牢·逢反彈皆有解套賣壓】")

        if mmr_status == "LIQUIDATION_CASCADE":
            verdict.append("【融資殺破斷頭線·散戶多殺多超跌買點】")
        elif mmr_status == "MARGIN_CALL_WARNING":
            verdict.append("【逼近130%追繳線·融資多頭面臨停損賣壓】")

        if short_ratio is not None and short_ratio >= 30.0:
            verdict.append(f"【券資比高達 {short_ratio:.1f}%·具備強烈軋空引爆動能】")

        if geo_res.get("is_geo_insider_active"):
            top_g = (geo_res.get("anomalies") or [{}])[0]
            g_name = top_g.get("broker_name", "地緣分點")
            g_dist = top_g.get("distance_km", 0.0)
            verdict.append(f"【地緣分點急買·{g_name}({g_dist}km)內部資金異動】")

        if cb_res.get("has_cb"):
            top_cb = cb_res.get("top_cb") or {}
            cb_st = top_cb.get("state")
            cb_name = top_cb.get("cb_name", "可轉債")
            if cb_st == "ABOVE_130_REDEMPTION_ZONE":
                verdict.append(f"【{cb_name}突破130%強贖線·面臨轉股壓回或末升拉抬】")
            elif cb_st == "PUMP_TO_REDEMPTION_TARGET":
                verdict.append(f"【{cb_name}逼近130%強贖線·主力具強烈拉抬達標誘因】")
            elif cb_st == "DISCOUNT_ARBITRAGE":
                verdict.append(f"【{cb_name}出現折價套利空間·套利資金鎖定現貨對沖】")
            elif cb_st == "FLOOR_PROTECTION_ASYMMETRY":
                verdict.append(f"【{cb_name}貼近保底價·具備高凸性下檔保護】")

        if syn_res.get("has_data") and syn_res.get("syndicate_member_count", 0) > 0:
            syn_phase = syn_res.get("phase_label", "")
            syn_pnl = syn_res.get("unrealized_pnl_pct", 0.0)
            syn_name = syn_res.get("syndicate_name", "主力陣營")
            if syn_phase == "高檔對倒派發期":
                verdict.append(f"【{syn_name}高檔對倒派發·浮盈{syn_pnl:+.1f}%·嚴防倒貨】")
            elif syn_phase == "帶量點火拉抬期":
                verdict.append(f"【{syn_name}帶量點火拉抬·浮盈{syn_pnl:+.1f}%·右側突破】")
            elif syn_phase == "破底洗盤甩轎期":
                verdict.append(f"【{syn_name}破底翻洗盤甩轎·主力逆勢接籌】")
            elif syn_phase == "潛伏暗中吸籌期":
                verdict.append(f"【{syn_name}低調吸籌鎖碼·加權成本${syn_res.get('syndicate_vwap')}】")

            if syn_res.get("has_pseudo_foreign"):
                verdict.append("【偵測到假外資過水通道·外商席位高自沖對倒】")

        intra_est = tdcc_res.get("intraweek_estimate", {})
        if intra_est.get("trend") == "INTRAWEEK_ACCUMULATING":
            verdict.append(f"【週中動態加碼·大戶估計集中 {intra_est.get('ratio_delta', 0.0):+.2f}%】")

        intraday_def = syn_res.get("intraday_defense", {})
        def_st = intraday_def.get("defense_status")
        if def_st == "CRITICAL_DEFENSE_ZONE":
            verdict.append("【現價緊貼主力成本線·多頭重要防守保衛戰】")
        elif def_st == "COST_BREAKDOWN_DANGER":
            verdict.append("【現價跌破主力成本線·主力套牢慎防棄守】")

        sbl_info = cb_res.get("sbl_info", {})
        if sbl_info.get("arbitrage_loop_status") == "DELTA_HEDGED_LOCKED":
            verdict.append("【可轉債借券避險閉環·主力無風險鎖定價差】")

        if win_rate_res.get("winner_brokers"):
            top_w = win_rate_res["winner_brokers"][0]
            verdict.append(f"【常勝分點進駐·{top_w.get('broker_name')}(勝率 {top_w.get('win_rate_pct')}%)】")

        # 輸入不齊時不得生成「常態整理」這種看起來像量測結論的句子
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

        if not verdict and not missing_inputs:
            verdict.append("【主力結構常態整理·多空籌碼均衡】")

        primary_verdict = verdict[0] if verdict else None
        if not missing_inputs:
            verdict_status = "SUCCESS"
        elif verdict:
            verdict_status = "PARTIAL"
        else:
            verdict_status = "DATA_UNAVAILABLE"

        return {
            "code": clean_code,
            "current_price": curr_price,
            "chip_summary": {
                "available": chip_score_available,
                "score_coverage_pct": chip_coverage_pct,
                "score_components_missing": chip_missing_components,
                # 分數只在子項全數有真實輸入時才算實測值
                "chip_score": round(chip_res.chip_score, 1) if chip_score_available else None,
                "safety_grade": chip_res.safety_grade if chip_score_available else None,
                "concentration_top15_pct": round(chip_res.concentration_top15_pct, 2) if has_branch_data else None,
                "broker_breadth_diff": chip_res.broker_breadth_diff if has_branch_data else None,
                "dominant_faction": chip_res.dominant_faction if (is_inst_backed or has_branch_data) else None,
                "tactics_playbook": chip_res.tactics_playbook if (is_inst_backed or has_branch_data) else None,
                "is_scalper_dominant": is_scalper,
                "scalper_warning": chip_res.scalper_warning,
                "scalper_dump_lots": chip_res.scalper_dump_lots if has_branch_data else None
            },
            "tdcc_summary": {
                "available": tdcc_available,
                "regime": tdcc_res.get('regime'),
                "regime_label": tdcc_res.get('regime_label'),
                "whale_1000_ratio": tdcc_res.get('large_1000_ratio'),
                "whale_400_ratio": tdcc_res.get('large_400_ratio'),
                "retail_ratio": tdcc_res.get('retail_10_ratio'),
                "diff_1w_whale": tdcc_res.get('diff_1w_l1000'),
                "whale_streak": tdcc_res.get('whale_streak'),
                "gini": tdcc_res.get('gini'),
                "intraweek_estimate": intra_est
            },
            "margin_summary": {
                "available": margin_available,
                "ladder_available": margin_ladder_available,
                "profile_available": margin_profile_available,
                "mmr_pct": ladder_res.get('mmr_pct') if margin_available else None,
                "mmr_source": ladder_res.get('cost_source') if (margin_available and margin_ladder_available) else None,
                "stress_status": mmr_status if margin_available else None,
                "status_label": ladder_res.get('status_label') if margin_available else None,
                "trigger_price_130": ladder_res.get('trigger_price_130') if margin_available else None,
                "price_120_dump": ladder_res.get('price_120_dump') if margin_available else None,
                "distance_to_call_pct": ladder_res.get('distance_to_call_pct') if margin_available else None,
                "short_ratio_pct": short_ratio,
                "squeeze_level": squeeze_level
            },
            "cost_summary": {
                "available": cost_available,
                "decayed_vwap": (cost_prof.get('decay_cost') or {}).get('decayed_vwap'),
                "winner_ratio_pct": (cost_prof.get('winner_trapped') or {}).get('winner_ratio_pct'),
                "winner_status_label": (cost_prof.get('winner_trapped') or {}).get('status_label'),
                "trust_cost": (cost_prof.get('segmented_costs') or {}).get('trust_cost'),
                "trust_radar": (cost_prof.get('segmented_costs') or {}).get('trust_radar'),
                "resonance_label": (cost_prof.get('resonance_band') or {}).get('label'),
                "resonance_range": (cost_prof.get('resonance_band') or {}).get('cluster_range')
            },
            "geo_summary": {
                "available": geo_available,
                "is_geo_insider_active": geo_res.get("is_geo_insider_active"),
                "anomaly_count": geo_res.get("anomaly_count"),
                "top_gba_score": geo_res.get("top_gba_score"),
                "nearest_dist_km": geo_res.get("nearest_dist_km"),
                "headquarters": geo_res.get("headquarters"),
                "summary": geo_res.get("summary"),
                "anomalies": (geo_res.get("anomalies") or [])[:5],
                "geo_items": (geo_res.get("geo_items") or [])[:8]
            },
            "cb_summary": {
                "has_cb": cb_res.get("has_cb", False),
                "cb_count": cb_res.get("cb_count", 0),
                "quote_date": cb_res.get("quote_date"),
                "spot_price": cb_res.get("spot_price"),
                "summary": cb_res.get("summary", ""),
                "top_cb": cb_res.get("top_cb"),
                "sbl_info": sbl_info,
                "cb_list": cb_res.get("cb_list", [])
            },
            "syndicate_summary": {
                "available": bool(syn_res.get("has_data")),
                "syndicate_name": syn_res.get("syndicate_name"),
                "syndicate_type": syn_res.get("syndicate_type"),
                "member_count": syn_res.get("syndicate_member_count"),
                "members": (syn_res.get("members") or [])[:6],
                "pseudo_foreign_seats": syn_res.get("pseudo_foreign_seats", []),
                "has_pseudo_foreign": syn_res.get("has_pseudo_foreign", False),
                "inventory_lots": syn_res.get("total_inventory_lots"),
                "holding_pct": syn_res.get("holding_pct"),
                "syndicate_vwap": syn_res.get("syndicate_vwap"),
                "unrealized_pnl_pct": syn_res.get("unrealized_pnl_pct"),
                "lifecycle_phase": syn_res.get("lifecycle_phase", ""),
                "phase_label": syn_res.get("phase_label", ""),
                "phase_desc": syn_res.get("phase_desc", ""),
                "tactics_guidance": syn_res.get("tactics_guidance", ""),
                "intraday_defense": intraday_def,
                "summary": syn_res.get("summary", "")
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
        cost_20d = _positive_opt(res.anchor_cost, 2)
        cost_60d = _positive_opt(res.anchor_cost_60d, 2)

        return {
            "code": res.code,
            "price": price_known,
            # 分數與評級只在子項全數有真實輸入時才算測量值
            "chip_score": round(res.chip_score, 1) if detail_available else None,
            "safety_grade": res.safety_grade if detail_available else None,
            "score_coverage_pct": detail_coverage,
            "score_components_missing": detail_missing,
            "concentration": {
                "available": inst_backed,
                "day1_pct": round(res.concentration_1d, 2) if inst_backed else None,
                "day5_pct": round(res.concentration_5d, 2) if inst_backed else None,
                "day20_pct": _round_opt(res.concentration_20d, 2),
                "top15_diff_lots": res.net_top15_diff if branch_available else None,
                "top15_conc_pct": round(res.concentration_top15_pct, 2) if branch_available else None
            },
            "broker_breadth_diff": res.broker_breadth_diff if branch_available else None,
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
                "defense_zone": res.defense_zone if cost_20d is not None else None
            },
            "institutional_flow": {
                "date": res.inst_date,
                "foreign_net_lots": res.foreign_net_lots,
                "trust_net_lots": res.trust_net_lots,
                "dealer_prop_lots": res.dealer_prop_lots,
                "dealer_hedge_lots": res.dealer_hedge_lots,
                "foreign_5d_lots": res.foreign_5d_lots,
                "trust_5d_lots": res.trust_5d_lots,
                "foreign_streak": res.inst_streak_foreign,
                "trust_streak": res.inst_streak_trust,
                "inst_conviction_tag": res.inst_conviction_tag
            },
            "dominant_faction": res.dominant_faction,
            "tactics_playbook": res.tactics_playbook,
            "scalper_alert": {
                "is_scalper_dominant": res.is_scalper_dominant,
                "scalper_penetration_pct": round(res.scalper_penetration_pct, 2),
                "scalper_warning": res.scalper_warning,
                "scalper_dump_lots": res.scalper_dump_lots,
                "early_morning_tactics": res.early_morning_tactics
            },
            "top_buyers": [
                {
                    "bhid": b.get("bhid", ""),
                    "name": b.get("name") or b.get("bhid") or "主力券商",
                    "branch_name": b.get("name") or b.get("bhid") or "主力券商",
                    "buy_lots": b.get("buy_lots", 0),
                    "sell_lots": b.get("sell_lots", 0),
                    "net_lots": b.get("net_lots", 0),
                    "ratio_pct": b.get("ratio_pct", 0.0),
                    "vwap_cost": cost_20d if cost_20d is not None else price_known,
                    "tag": "SCALPER" if "隔日沖" in (b.get("scalper_tag") or "") else ("WHALE" if "QUANT" in (b.get("whale_type") or "") else "FOREIGN" if b.get("is_foreign") else "MAIN"),
                    "whale_type": b.get("whale_type") or "",
                    "scalper_tag": b.get("scalper_tag") or "",
                    "is_foreign": b.get("is_foreign", False)
                }
                for b in res.top_buyers[:15]
            ],
            "top_sellers": [
                {
                    "bhid": s.get("bhid", ""),
                    "name": s.get("name") or s.get("bhid") or "調節券商",
                    "branch_name": s.get("name") or s.get("bhid") or "調節券商",
                    "buy_lots": s.get("buy_lots", 0),
                    "sell_lots": s.get("sell_lots", 0),
                    "net_lots": s.get("net_lots", 0),
                    "ratio_pct": s.get("ratio_pct", 0.0),
                    "vwap_cost": cost_20d if cost_20d is not None else price_known,
                    "tag": "SCALPER" if "隔日沖" in (s.get("scalper_tag") or "") else ("WHALE" if "QUANT" in (s.get("whale_type") or "") else "FOREIGN" if s.get("is_foreign") else "MAIN"),
                    "whale_type": s.get("whale_type") or "",
                    "scalper_tag": s.get("scalper_tag") or "",
                    "is_foreign": s.get("is_foreign", False)
                }
                for s in res.top_sellers[:15]
            ],
            "whales": {
                "scalpers": res.scalper_actions,
                "swing_whales": res.swing_whales,
                "quant_foreign": res.quant_foreign_actions,
                "inst_hq": res.inst_hq_actions
            },
            "summary": res.summary
        }

    @staticmethod
    def get_tdcc_history(code: str, weeks: int = 26) -> Dict[str, Any]:
        """提供台股每週 TDCC 股權分散、千張大戶控盤比與散戶洗碼歷史時間序列"""
        import os
        from core.db_helper import get_db_connection
        from core.tdcc_shareholder_engine import get_stock_tdcc_profile, DB_PATH
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        profile = get_stock_tdcc_profile(clean_code)

        history = []
        if os.path.exists(DB_PATH):
            conn = get_db_connection(DB_PATH)
            cur = conn.cursor()
            cur.execute("""
                SELECT date, total_shareholders, total_shares,
                       large_1000_ratio, large_1000_people,
                       large_400_ratio, large_400_people,
                       retail_10_ratio, retail_10_people,
                       avg_shares_per_person
                FROM tdcc_distribution
                WHERE stock_id = ?
                ORDER BY date DESC
                LIMIT ?
            """, (clean_code, max(1, min(104, weeks))))
            rows = cur.fetchall()
            conn.close()

            for r in rows:
                history.append({
                    "date": r[0],
                    "total_shareholders": r[1],
                    "total_shares": r[2],
                    "large_1000_ratio": round(r[3], 2),
                    "large_1000_people": r[4],
                    "large_400_ratio": round(r[5], 2),
                    "large_400_people": r[6],
                    "retail_10_ratio": round(r[7], 2),
                    "retail_10_people": r[8],
                    "avg_shares_per_person": round(r[9], 2)
                })

        return {
            "code": clean_code,
            "profile": profile,
            "history": history
        }

    @staticmethod
    def get_margin_profile(code: str) -> Dict[str, Any]:
        """提供台股信用交易融資清算階梯、斷頭維持率真空區與軋空潛力評估"""
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.data_router import DataRouter
        from core.margin_chip_engine import calculate_margin_liquidation_ladder, get_stock_margin_profile

        dates, _, highs, lows, closes, volumes = DataRouter().get_ohlcv(clean_code)
        curr_price = closes[-1] if closes else 0.0

        ladder = calculate_margin_liquidation_ladder(clean_code, curr_price, dates, closes)
        profile = get_stock_margin_profile(clean_code)

        return {
            "code": clean_code,
            "current_price": curr_price,
            "ladder": ladder,
            "profile": profile
        }

    @staticmethod
    def get_whales_screener(radar: str = "all", limit: int = 25) -> Dict[str, Any]:
        """全市場主力異動與大戶穿透批次掃描雷達"""
        from core.whales_screener import WhalesScreenerEngine
        engine = WhalesScreenerEngine.get()
        radar_type = str(radar).lower().strip()

        if radar_type == "accumulation":
            data = engine.scan_accumulation(limit=limit)
            return {"status": "SUCCESS", "radar": "accumulation", "count": len(data), "items": data}
        elif radar_type in ("scalper", "scalpers"):
            data = engine.scan_scalpers(limit=limit)
            return {"status": "SUCCESS", "radar": "scalper", "count": len(data), "items": data}
        elif radar_type in ("margin", "margin_cascade"):
            data = engine.scan_margin_liquidation(limit=limit)
            return {"status": "SUCCESS", "radar": "margin_cascade", "count": len(data), "items": data}
        elif radar_type in ("squeeze", "short_squeeze"):
            data = engine.scan_short_squeeze(limit=limit)
            return {"status": "SUCCESS", "radar": "short_squeeze", "count": len(data), "items": data}
        elif radar_type in ("geo", "geo_insider"):
            data = engine.scan_geo_insiders(limit=limit)
            return {"status": "SUCCESS", "radar": "geo_insider", "count": len(data), "items": data}
        elif radar_type in ("cb", "cb_synergy"):
            data = engine.scan_cb_synergy(limit=limit)
            return {"status": "SUCCESS", "radar": "cb_synergy", "count": len(data), "items": data}
        elif radar_type in ("syn", "syndicate", "syndicates"):
            data = engine.scan_syndicates(limit=limit)
            return {"status": "SUCCESS", "radar": "syndicate", "count": len(data), "items": data}
        else:
            return engine.scan_all_radars(limit_per_radar=limit)

    @staticmethod
    def get_mandatory_short_recall_profile(
        code: str,
        agm_date: Optional[str] = None,
        ex_dividend_date: Optional[str] = None,
        as_of_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        全方位融券強制回補日曆推導與真實逼空指數 (True Squeeze Profile)
        整合信用融券、借券賣出、自由流通盤與股東會/除權息法規回補期限
        """
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.tw_mandatory_recall_engine import TaiwanMandatoryRecallEngine
        from core.data_router import DataRouter
        from core.margin_chip_engine import get_stock_margin_profile

        # 1. 取得行情與融資券資料
        dates, opens, highs, lows, closes, volumes = DataRouter().get_ohlcv(clean_code)
        margin_prof = get_stock_margin_profile(clean_code) or {}

        margin_short_shares = float(margin_prof.get("margin_short_balance", 0) or 0)
        sbl_shares = float(margin_prof.get("sbl_balance", 0) or 0)
        adv_20d = (sum(volumes[-20:]) / max(1, len(volumes[-20:]))) if volumes else 1000.0

        # 估算自由流通盤 (若無則以 20 日均量 * 50 作為保守估計)
        free_float = max(100_000.0, adv_20d * 40.0)

        # 2. 推導回補日曆 (若未傳入股東會日期，預設當年度 6 月 15 日為推估)
        agm_target = agm_date or f"{dates[-1][:4] if dates else '2026'}-06-15"
        agm_sched = TaiwanMandatoryRecallEngine.derive_agm_recall_schedule(agm_target)

        target_recall_date = agm_sched["last_recall_date"]
        ex_div_sched = None
        if ex_dividend_date:
            ex_div_sched = TaiwanMandatoryRecallEngine.derive_ex_dividend_recall_schedule(ex_dividend_date)
            # 若除權息回補日較早，以較早者為逼空窗口
            if ex_div_sched["last_recall_date"] < target_recall_date:
                target_recall_date = ex_div_sched["last_recall_date"]

        # 3. 計算真實逼空指數
        squeeze_res = TaiwanMandatoryRecallEngine.calculate_true_squeeze_index(
            symbol=clean_code,
            margin_short_balance_shares=margin_short_shares,
            sbl_short_balance_shares=sbl_shares,
            free_float_shares=free_float,
            adv_20d_shares=adv_20d,
            last_recall_date_str=target_recall_date,
            as_of_date_str=as_of_date or (dates[-1] if dates else None)
        )

        return {
            "status": "SUCCESS",
            "symbol": clean_code,
            "agm_schedule": agm_sched,
            "ex_dividend_schedule": ex_div_sched,
            "target_last_recall_date": target_recall_date,
            "squeeze_analysis": squeeze_res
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
            from core.macro_data_fetcher import MacroDataFetcher

            live = MacroDataFetcher.get_live_adr_and_fx()
            adr_usd = live.get("tsm_adr_usd")
            fx = live.get("usdtwd_rate")
            if not adr_usd or float(adr_usd) <= 0:
                return {"available": False, "reason": "ADR_QUOTE_UNAVAILABLE"}
            if not fx or float(fx) <= 0:
                return {"available": False, "reason": "USD_TWD_UNAVAILABLE"}
            engine = MacroArbitrageEngine()
            try:
                hist = engine.get_adr_history(days=60)
                premiums = [
                    float(r["premium_pct"]) for r in hist
                    if r.get("premium_pct") is not None
                ]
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

    def get_omni_intelligence_profile(
        code: str,
        current_price: Optional[float] = None,
        market_regime: Optional[str] = None
    ) -> Dict[str, Any]:
        """[T-Terminal <OMNI>] 六維全景情報神經網絡與動態體制感知總裁大腦 (OmniIntelligenceCIOBrain)

        2026-10-18 (AUDIT: 假中性 50 分): 特徵採集改由 OmniFeatureBus 單一入口負責，與
        orchestrator / latest_cycle 共用同一條已修好的 fail-closed 路徑：
          - 引擎失敗 → 特徵寫 None 並記入 _failed_engines，大腦據此把該維度排除加權，
            不再以 50 分中性值參與 PSS（舊碼在此端點另寫一套 except: pass 預設值，
            繞過了 OmniIntelligenceCIOBrain.resolve_unavailable_dims）。
          - OFI/VPIN 由 OrderFlowToxicityEngine 以真實 K 棒計算，不用 OHLCV 公式捏造。
          - 處置、融資、集保、分點勝率、可轉債、期交所等引擎的缺值一律 None，
            不以 0 / "NEUTRAL" / "IN_LINE" 冒充真實輸入。
        """
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        from core.omni_feature_bus import OmniFeatureBus
        from core.omni_intelligence_brain import OmniIntelligenceCIOBrain

        features, px = OmniFeatureBus().harvest_symbol_features(
            clean_code, current_price=current_price
        )
        if px is None or px <= 0:
            return {"status": "error", "reason": "DATA_UNAVAILABLE: 無法取得該標的之歷史或即時價格"}

        # ADR 平價：只餵入可驗證的資料；不可用時大腦不得宣稱套利進行中。
        features["adr_parity"] = TerminalChipService.get_adr_parity_context(clean_code, px)

        # 配對交易同業：僅在 SectorEngine 有真實資料時填入，否則保持 None。
        features["peer_code"] = None
        try:
            from core.sector_engine import SectorEngine
            sec_prof = SectorEngine().get_stock_profile(clean_code) or {}
            peers = sec_prof.get("direct_peers") or []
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
            "regime_name": report.regime_name,
            "risk_multiplier": report.risk_multiplier,
            "dimension_scores": report.dimension_scores,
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
