# -*- coding: utf-8 -*-
"""
api/services/terminal_security_service.py
================================================================================
T-Terminal 個股描述、結構性因子與結構防守停損服務 (Terminal Security Service)
================================================================================
職責：
- 彭博經典 Security Description 全方位個股基本面概況 (52週位置、市值、EPS、PE/PB、集保籌碼)
- 台股特有 22 檔結構性 Alpha 因子評估 (TaiwanStructuralFactors)
- 大量換手 K 棒之結構支撐錨點防守停損線計算 (VolumeCostAnchorEngine)
"""
import logging
import math
from datetime import date, timedelta

from core.data_provider import dated_multiples, dated_quality
from core.paths import DATA_DIR
from typing import Dict, Any, Tuple, Optional

logger = logging.getLogger("twquant.api.terminal.security")


def _num(value, *, positive=False):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return value if math.isfinite(value) and (not positive or value > 0) else None


def _dated_multiples(code, cutoff=None):
    from core.revenue_history import report_date
    return dated_multiples(DATA_DIR, code, min(cutoff or "9999-12-31", report_date(DATA_DIR)))


def _dated_roe(code, cutoff):
    return dated_quality(DATA_DIR, code, cutoff)


def _close_window(series):
    if not series or len(series) != 2 or len(series[0]) != len(series[1]):
        return []
    bars = []
    for stamp, raw in zip(*series):
        try:
            day = date.fromisoformat(str(stamp))
        except ValueError:
            return []
        price = _num(raw, positive=True)
        if price is None or (bars and bars[-1][0] >= day):
            return []
        bars.append((day, price))
    return [(d.isoformat(), v) for d, v in bars if d > bars[-1][0] - timedelta(weeks=52)]


class TerminalSecurityService:
    @staticmethod
    def get_security_description(code: str) -> Dict[str, Any]:
        """Return independently dated price, custody and issuer observations."""
        from core.data_provider import DataProvider
        from core.pit_engine import PITFinancialService
        from core.mops_fundamentals import local_quality
        from core.revenue_history import report_date
        from core.securities_master import SecuritiesMaster
        from core.sector_engine import SectorEngine
        from core.tdcc_shareholder_engine import get_stock_tdcc_profile
        clean = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        security = SecuritiesMaster.get().lookup(clean)
        name = security.name if security else clean
        fund = bool(security and security.kind == "ETF")
        window = _close_window(DataProvider.get_cached_close_series(clean, days=260))
        prices = [v for _, v in window]
        close_date, close = window[-1] if window else (None, None)
        sectors = SectorEngine(as_of=close_date) if close_date else SectorEngine()
        profile = sectors.get_stock_profile(clean, include_peers=False) if close_date else sectors.get_stock_profile(clean)
        sector = profile.get("official_sector_name") or profile.get("sector_name") or (security.sector if security else None) or None
        # The directory can be newer than this symbol's last close. Keep a
        # labelled reference for the desk without changing the as-of profile.
        later_industry = None
        boundary = report_date(DATA_DIR)
        if not sector and close_date and close_date < boundary:
            current = SectorEngine(as_of=boundary).get_stock_profile(clean, include_peers=False)
            name_now, stamp = current.get("official_sector_name"), current.get("classification_date")
            if name_now and stamp and stamp > close_date:
                later_industry = {"name": name_now, "date": stamp}
        high, low = max(prices, default=None), min(prices, default=None)
        percentile = round(100 * (close - low) / (high - low), 1) if prices and high > low else None

        tdcc = (get_stock_tdcc_profile(clean, as_of_date=close_date) or {}) if close_date else {}
        if tdcc:
            try:
                custody_day = date.fromisoformat(tdcc["date"]).isoformat()
                if custody_day != tdcc["date"] or custody_day > close_date:
                    tdcc = {}
            except (TypeError, ValueError, KeyError):
                tdcc = {}
        lots = _num(tdcc.get("total_shares"), positive=True)
        recorded = tdcc.get("custody_shares")
        shares = recorded if type(recorded) is int and recorded > 0 else (round(lots * 1000) if lots else None)
        custody_date = tdcc.get("date")
        equity_proxy = shares * close if (shares and close and custody_date and custody_date <= close_date) else None
        market = _dated_multiples(clean, close_date) if close_date and not fund else {}
        excluded_date = None
        if not market and close_date and not fund:
            from api.services.terminal_reference import closing_valuation

            latest = _dated_multiples(clean).get("date")
            if latest and latest > close_date:
                excluded_date = latest
            market = closing_valuation(clean, close_date, close)
        reports = PITFinancialService.get_pit_quarterly_eps(clean, close_date, 1) if close_date and not fund else []
        earnings = reports[0] if reports else {}
        roe_month, roe = _dated_roe(clean, close_date) if not fund else (None, None)
        from api.services.terminal_reference import statement_reference
        filing = statement_reference(clean, close_date, close) if not fund and close_date else None
        quality = None
        if close_date and roe is not None:
            match = local_quality(DATA_DIR, [clean], close_date, include_details=True).get(clean)
            if match and match["roe"] == roe:
                quality = match
        return {
            "symbol": clean + (security.board if security else ""), "code": clean, "name": name,
            "exchange": security.market if security else None, "kind": security.kind if security else None,
            "sector": sector, "classification_date": profile.get("classification_date"), "currency": "TWD",
            "current_price": close, "price_date": close_date,
            "later_industry": later_industry, "excluded_multiples_date": excluded_date,
            "52w_high": high, "52w_low": low, "52w_position_pct": percentile,
            "52w_start": window[0][0] if window else None, "52w_observations": len(window),
            "tdcc_date": custody_date, "tdcc_shares": shares, "shares_outstanding": None,
            "tdcc_share_precision": ("shares" if recorded else "whole_lots") if shares else None,
            "capital_stock_twd": None, "market_cap_twd": None, "market_cap_usd": None,
            "custody_value_estimate_twd": equity_proxy,
            "ttm_eps": earnings.get("eps_ttm"), "annualized_eps": earnings.get("eps_annualized"),
            "earnings_period": earnings.get("quarter_str"), "multiples_date": market.get("date"),
            "multiples_source": market.get("source"),
            "pe_ratio": market.get("pe"), "pb_ratio": market.get("pb"), "dividend_yield_pct": market.get("yield_pct"),
            "roe_month": roe_month, "roe_pct": roe, "quarterly_quality": quality, "filing": filing,
            "whale_holding_ratio": _num(tdcc.get("large_1000_ratio")),
            "retail_holding_ratio": _num(tdcc.get("retail_10_ratio")),
            "total_shareholders": _num(tdcc.get("total_shareholders"), positive=True),
            "business_summary": f"{name}（{sector or '產業分類未收錄'}）",
            "thematic_tags": profile.get("thematic_tags") or [],
            "primary_revenue_sources": [], "primary_revenue_sources_status": "UNAVAILABLE",
        }

    @staticmethod
    def get_structural_factors(code: str) -> Dict[str, Any]:
        """台股特有 22 檔結構性 Alpha 因子"""
        from core.taiwan_structural_factors import TaiwanStructuralFactors
        clean_code = str(code).replace('.TWO', '').replace('.TW', '').strip()
        return TaiwanStructuralFactors.evaluate_stock_structural_alpha(clean_code)

    @staticmethod
    def resolve_structural_initial_stop(symbol: str, entry_price: float) -> Tuple[float, Dict[str, Any]]:
        """以「大量換手 K 棒」的結構支撐錨點決定初始防守停損線"""
        fallback = round(float(entry_price) * 0.95, 2)
        code = str(symbol).upper().replace(".TWO", "").replace(".TW", "").strip()
        if not code:
            return fallback, {"source": "fallback", "reason": "無有效標的代號"}

        try:
            from core.data_provider import DataProvider
            from core.volume_cost_anchor import VolumeCostAnchorEngine

            kline = DataProvider.get_kline(code, days=200)
            n = len(getattr(kline, "closes", None) or []) if kline else 0
            if n < 22:
                return fallback, {"source": "fallback", "reason": f"K 棒不足 ({n} < 22)"}

            opens = [float(x) for x in kline.opens] if getattr(kline, "opens", None) else None
            anchor = VolumeCostAnchorEngine.find_structural_cost_anchor(
                highs=[float(x) for x in kline.highs],
                lows=[float(x) for x in kline.lows],
                closes=[float(x) for x in kline.closes],
                volumes=[float(x) for x in kline.volumes],
                opens=opens or None,
                lookback=120,
            )
            if not anchor:
                return fallback, {"source": "fallback", "reason": "未偵測到符合條件的方向性大量 K 棒"}

            stop = float(anchor.get("recommended_initial_stop") or 0.0)
            anchor_meta: Dict[str, Any] = {
                "anchor_type": anchor.get("anchor_type"),
                "bars_ago": anchor.get("bars_ago"),
                "z_score": anchor.get("z_score"),
                "support_anchor": anchor.get("support_anchor"),
                "resistance_anchor": anchor.get("resistance_anchor"),
                "dist_to_support_pct": anchor.get("dist_to_support_pct"),
                "is_healthy_pullback": anchor.get("is_healthy_pullback"),
            }
            if not (0.0 < stop < float(entry_price)):
                return fallback, {
                    "source": "fallback",
                    "reason": f"結構錨點 {stop} 未嚴格低於進場價 {entry_price}",
                    "structural_anchor": anchor_meta,
                }

            stop_dist_pct = (float(entry_price) - stop) / float(entry_price) * 100.0
            if not (2.0 <= stop_dist_pct <= 5.0):
                return fallback, {
                    "source": "fallback",
                    "reason": (f"結構錨點停損距離 {stop_dist_pct:.2f}% 超出安全帶 [2%, 5%]"
                               f"（舊預設 -5%，不得放寬）"),
                    "structural_anchor": anchor_meta,
                    "stop_dist_pct": round(stop_dist_pct, 2),
                }

            return round(stop, 2), {
                "source": "volume_cost_anchor",
                "stop_dist_pct": round(stop_dist_pct, 2),
                "structural_anchor": anchor_meta,
            }
        except Exception as e:
            logger.warning(f"[resolve_structural_initial_stop] 結構錨點計算失敗 {code}: {e}")
            return fallback, {"source": "fallback", "reason": f"計算失敗: {e}"}
