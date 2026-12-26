# -*- coding: utf-8 -*-
"""
api/services/terminal_financial_service.py
================================================================================
T-Terminal 財報與營收雷達服務 (Terminal Financial & Revenue Radar Service)
================================================================================
職責：
- 高頻月營收動能雷達、YoY/MoM 季節性 Z-Score、PEAD 漂移判定
- Point-in-Time 嚴格無偏財報、EPS 季度序列與歷史河流圖估值
"""
from typing import Dict, Any, Optional
import logging
import math

from api.services.terminal_symbol_guard import data_unavailable_payload

logger = logging.getLogger("twquant.api.terminal.financial")


def _finite_or_none(value: Any) -> Optional[float]:
    """缺值一律 None。0.0 是「量測到零」，不是「沒量到」。"""
    if value is None or value == "":
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class TerminalFinancialService:
    @staticmethod
    def get_revenue_radar(code: str) -> Dict[str, Any]:
        """提供台股高頻月營收動能雷達、YoY/MoM 季節性 Z-Score、PEAD 漂移判定

        2026-10-20 (fail-closed 邊界): 舊碼把缺值換成 0.0，使 RevenueEngine 的
        「資料不足」分支 (score 50.0 / rating B 級 / pit_compliant True) 原封不動
        通過 HTTP 邊界，不存在的代號因此得到一個看起來算過的中性評等。
        現在：無營收序列 -> DATA_UNAVAILABLE，所有量測欄位為 null，且不輸出
        score / rating / pead_status。
        """
        from core.revenue_engine import RevenueEngine
        from core.pit_engine import PointInTimeCalendar
        from core.revenue_history import prior_month
        from core.securities_master import normalize_token
        clean_code = normalize_token(code)
        engine = RevenueEngine()
        res = engine.analyze_stock(clean_code)
        # A single filing has observable sales but cannot establish momentum.
        raw_source = res.history
        latest_month = str(res.latest_month or "")
        if not raw_source or latest_month in ("", "N/A"):
            payload = {
                "code": res.code,
                "symbol_name": res.symbol_name or clean_code,
                "latest_month": None,
                "revenue": None,
                "revenue_million": None,
                "mom_pct": None,
                "yoy_pct": None,
                "alpha_rev": None,
                "z_score": None,
                "is_ath": None,
                "ath_intensity_pct": None,
                "n_month_high": None,
                "projected_annual_eps": None,
                "projected_q_eps": None,
                "projected_q_eps_growth": None,
                "pead_status": None,
                "rating": None,
                "score": None,
                "score_available": False,
                "comment": None,
                "filing_deadline": None,
                "pit_compliant": False,
                "history": [],
            }
            payload.update(data_unavailable_payload(
                clean_code,
                context="revenue_radar",
                reason="NO_REVENUE_HISTORY",
                missing=["revenue_series"],
                detail=f"標的 {clean_code} 無月營收序列 (RevenueEngine 回報「資料不足」)，拒絕輸出動能評分。",
            ))
            return payload

        hist_list = []
        sorted_source = sorted(raw_source, key=lambda x: str(x.get("ym") or x.get("year_month") or ""))
        for i, r in enumerate(sorted_source):
            ym_str = str(r.get("ym") or r.get("year_month") or "")
            rev_val = _finite_or_none(r.get("revenue")) if r.get("revenue") is not None else _finite_or_none(r.get("revenue_million"))
            mom_val = _finite_or_none(r.get("mom")) if r.get("mom") is not None else _finite_or_none(r.get("mom_pct"))
            yoy_val = _finite_or_none(r.get("yoy")) if r.get("yoy") is not None else _finite_or_none(r.get("yoy_pct"))
            start_idx = max(0, i - 2)
            window_revs = []
            for j in range(start_idx, i + 1):
                jr = sorted_source[j]
                window_revs.append(
                    _finite_or_none(jr.get("revenue")) if jr.get("revenue") is not None
                    else _finite_or_none(jr.get("revenue_million"))
                )
            ma_3m = (
                round(sum(window_revs) / len(window_revs), 2)
                if len(window_revs) == 3 and all(v is not None for v in window_revs)
                and sorted_source[start_idx].get("ym") == prior_month(ym_str, 2)
                else None
            )
            hist_list.append({
                "year_month": ym_str,
                "ym": ym_str,
                "revenue": rev_val,
                "revenue_million": rev_val,
                "mom_pct": round(mom_val, 2) if mom_val is not None else None,
                "yoy_pct": round(yoy_val, 2) if yoy_val is not None else None,
                "ma_3m": ma_3m,
                # 只有當期月營收有季節性 Z-Score；其餘月份未計算，必須回傳 null 而非捏造 0.0
                "z_score": round(res.z_score, 2) if (i == len(sorted_source) - 1 and res.z_score is not None) else None,
                "filing_deadline": PointInTimeCalendar.get_revenue_deadline(ym_str),
                "pit_compliant": PointInTimeCalendar.is_revenue_available(ym_str, res.as_of_date),
            })
        hist_list.reverse()

        payload = {
            "status": "success",
            "available": True,
            "code": res.code,
            "symbol_name": res.symbol_name,
            "latest_month": res.latest_month,
            "revenue": _finite_or_none(res.revenue),
            "revenue_million": _finite_or_none(res.revenue),
            "mom_pct": round(res.mom_pct, 2) if res.mom_pct is not None else None,
            "yoy_pct": round(res.yoy_pct, 2) if res.yoy_pct is not None else None,
            "alpha_rev": round(res.alpha_rev, 2) if res.alpha_rev is not None else None,
            "z_score": round(res.z_score, 2) if res.z_score is not None else None,
            "is_ath": res.is_ath,
            "ath_intensity_pct": round(res.ath_intensity_pct, 2) if res.ath_intensity_pct is not None else None,
            "n_month_high": res.n_month_high,
            "projected_annual_eps": res.projected_annual_eps,
            "projected_q_eps": res.projected_q_eps,
            "projected_q_eps_growth": round(res.projected_q_eps_growth, 2) if res.projected_q_eps_growth is not None else None,
            "pead_status": res.pead_status,
            "rating": res.rating,
            "score": round(res.score, 1) if res.score is not None else None,
            "score_available": res.score is not None,
            "as_of_date": res.as_of_date,
            "revenue_unit": "NTD_million",
            "comment": res.comment,
            "filing_deadline": res.filing_deadline,
            "pit_compliant": res.pit_compliant,
            "history": hist_list
        }
        return payload

    @staticmethod
    def get_financials_pit(code: str, as_of_date: Optional[str] = None) -> Dict[str, Any]:
        """提供嚴格無偏 Point-in-Time 財報、EPS 季度序列與河流圖估值"""
        from core.pit_engine import PITFinancialService
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        profile = PITFinancialService.get_pit_valuation_profile(clean_code, as_of_date=as_of_date)
        if profile and "pe_pb_bands" in profile and profile["pe_pb_bands"]:
            bands = profile["pe_pb_bands"]
            pe_dict = bands.get("pe_bands", {})
            px_dict = bands.get("price_bands", {})
            raw_px = profile.get("current_price")
            curr_p = float(raw_px) if raw_px is not None else None
            labels = [
                ("-2sigma", "-2σ (極度低估 / 護城河)"),
                ("-1sigma", "-1σ (偏低 / 安全邊際)"),
                ("mean", "Mean (歷史均值合理價)"),
                ("+1sigma", "+1σ (溢價擴張)"),
                ("+2sigma", "+2σ (極度高估 / 獲利了結)")
            ]
            rivers = []
            for key, label in labels:
                pe_mul = _finite_or_none(pe_dict.get(key))
                px_val = _finite_or_none(px_dict.get(key))
                # 缺值不回 0.0 (0 元目標價 / 0% 價差都是偽造)，整列保持 null
                spread_pct = (
                    round(((curr_p - px_val) / px_val) * 100, 2)
                    if (curr_p is not None and px_val is not None and px_val > 0)
                    else None
                )
                rivers.append({
                    "level_name": label,
                    "pe_multiple": f"{pe_mul:.1f}x" if pe_mul is not None else None,
                    "target_price": round(px_val, 2) if px_val is not None else None,
                    "spread_pct": spread_pct
                })
            bands["pe_rivers"] = rivers
        return profile or {}
