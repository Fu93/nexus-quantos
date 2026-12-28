"""Revenue expectations from prior filings and a conditional EPS scenario.

The public ANR route retains its original name. No analyst feed is connected.
All amounts in the revenue model are in NT$ millions, including overrides.
"""
from __future__ import annotations

import logging
import os
import sqlite3
from typing import Any, Optional

from core.db_helper import db_session
from core.revenue_history import finite, local_history, prior_month, report_date

logger = logging.getLogger(__name__)
BASE_DIR = os.getenv("QUANT_HOME") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
REVENUE_FILE = os.path.join(DATA_DIR, "revenue_monthly.json")
MARKET_DB_FILE = os.path.join(DATA_DIR, "market_data.db")


def normalize_revenue_val(val: float) -> float:
    """Compatibility function for callers already using NT$ millions."""
    amount = finite(val)
    if amount is None:
        raise ValueError("Revenue must be finite")
    return amount


def _display(amount: float | None) -> str:
    return "—" if amount is None else f"{amount:,.2f} 百萬元"


def _expected(records: list[dict], target_ym: str) -> tuple[float | None, str | None]:
    by_month = {r["ym"]: r for r in records if r["ym"] < target_ym}
    months = [prior_month(target_ym, lag) for lag in (1, 2, 3)]
    if not all(month in by_month for month in months):
        return None, None
    recent = [by_month[m] for m in months]
    base = by_month.get(prior_month(target_ym, 12))
    if base and base["revenue"] > 0 and all(r["yoy"] is not None for r in recent):
        growth = max(-50.0, min(100.0, sum(r["yoy"] for r in recent) / 3))
        return round(base["revenue"] * (1 + growth / 100), 3), "PRIOR_YEAR_TREND"
    mean = sum(r["revenue"] * weight for r, weight in zip(recent, (0.5, 0.3, 0.2)))
    return (round(mean, 3), "PRIOR_THREE_MONTHS") if mean > 0 else (None, None)


def _surprise(value: float | None) -> tuple:
    if value is None:
        return None, None, None, None
    if value >= 8:
        return "BIG_BEAT", "明顯高於模型", 10, "red"
    if value >= 2:
        return "BEAT", "高於模型", 6, "red"
    if value >= -2:
        return "IN_LINE", "接近模型", 0, "blue"
    if value >= -8:
        return "MISS", "低於模型", -6, "green"
    return "BIG_MISS", "明顯低於模型", -10, "green"


class AnalystConsensusEngine:
    def _history(self, symbol: str) -> list[dict]:
        return local_history(symbol, DATA_DIR, cache_path=REVENUE_FILE)

    def get_latest_actual_revenue(self, symbol: str) -> dict | None:
        records = self._history(symbol)
        return records[-1] if records else None

    def _fetch_market_metrics(self, symbol: str) -> dict[str, float | None]:
        res = {"pe": None, "pb": None, "yield": None, "inst_total": None}
        if not os.path.isfile(MARKET_DB_FILE):
            return res
        try:
            with db_session(MARKET_DB_FILE, readonly=True) as conn:
                row = conn.execute(
                    "SELECT pe, pb, yield, inst_total FROM market WHERE code = ? LIMIT 1", (symbol,),
                ).fetchone()
            if row:
                res.update({k: finite(v) for k, v in zip(res, row)})
        except (sqlite3.Error, OSError) as exc:
            logger.debug("Valuation inputs unavailable for %s: %s", symbol, exc)
        return res

    def evaluate_stock_consensus(
        self, symbol: str, current_price: Optional[float] = None, override_actual_revenue: Optional[float] = None,
    ) -> dict[str, Any]:
        from core.data_provider import DataProvider
        from core.pit_engine import PITFinancialService

        code = str(symbol).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        name = DataProvider.get_stock_name(code)
        records = self._history(code)
        latest = records[-1] if records else {}
        period = latest.get("ym")
        supplied = override_actual_revenue is not None
        actual = normalize_revenue_val(override_actual_revenue) if supplied else latest.get("revenue")
        yoy = None if supplied else latest.get("yoy")
        if supplied:
            prior = next((r for r in records if period and r["ym"] == prior_month(period, 12)), None)
            if prior and prior["revenue"] > 0:
                yoy = round((actual / prior["revenue"] - 1) * 100, 2)
        expected, method = _expected(records, period) if period else (None, None)
        surprise = (
            round((actual / expected - 1) * 100, 2)
            if actual is not None and expected is not None and expected > 0 else None
        )
        category, label, score, color = _surprise(surprise)

        price = finite(current_price)
        if price is None or price <= 0:
            bars = DataProvider.get_kline(code, days=1)
            price = finite(bars.closes[-1]) if bars and len(bars.closes) else None
        price = price if price and price > 0 else None
        market = self._fetch_market_metrics(code)
        as_of = report_date(DATA_DIR)
        quarterly = PITFinancialService.get_pit_quarterly_eps(code, as_of_date=as_of, quarters=1)
        annual_eps = finite(quarterly[0].get("eps_annualized")) if quarterly else None
        forward_eps = fair_pe = target = high = low = upside = None
        if annual_eps and annual_eps > 0 and yoy is not None:
            forward_eps = round(annual_eps * (1 + max(-0.25, min(0.40, yoy / 100))), 2)
            # Keep the observed market multiple unchanged in the base scenario.
            # Neither missing ROE nor an absent quote should create a default P/E.
            pe = market["pe"]
            if (pe is None or pe <= 0) and price is not None:
                pe = price / annual_eps
            if pe and pe > 0 and forward_eps > 0:
                fair_pe = round(pe, 4)
                target = round(forward_eps * fair_pe, 1)
                high, low = round(target * 1.15, 1), round(target * 0.85, 1)
                if price is not None:
                    upside = round((target / price - 1) * 100, 2)

        zh = "使用自行輸入的營收。" if supplied else "以已公告資料估算。"
        en = "Revenue input supplied by the user." if supplied else "Based on reported observations."
        if actual is not None:
            zh += f" {period or '當期'} 營收 {_display(actual)}。"
            en += f" {period or 'Current'} revenue NT$ {actual:,.2f}M."
        else:
            zh += " 沒有可用的月營收資料。"
            en += " No reported monthly revenue is available."
        if surprise is None:
            zh += " 需要前三個月的連續資料才能估算預期差。"
            en += " Three consecutive prior months are required to estimate the surprise."
        else:
            zh += f" 模型預期 {_display(expected)}，實際差異 {surprise:+.2f}%。"
            en += f" Model estimate NT$ {expected:,.2f}M. Surprise {surprise:+.2f}%."
        if target is not None:
            zh += " 估值情境維持觀察本益比，將營收年增率限制在 −25% 到 40% 後套用於年化 EPS。"
            en += " The scenario holds P/E constant and applies revenue growth capped at −25% to +40% to annualized EPS."

        return {
            "symbol": code, "name": name, "as_of_date": as_of,
            "has_formal_coverage": False, "rating_consensus": None, "analyst_count": 0,
            "period": period, "revenue_unit": "NTD_million", "model_method": method,
            "revenue_source": "caller" if supplied else ("reported" if actual is not None else None),
            "actual_revenue": actual, "expected_revenue": expected,
            "actual_revenue_display": _display(actual), "expected_revenue_display": _display(expected),
            "surprise_pct": surprise, "surprise_category": category, "surprise_label": label,
            "surprise_score": score, "badge_color": color,
            "fair_pe": fair_pe, "target_median": target, "target_high": high, "target_low": low,
            "current_price": price, "upside_pct": upside, "expected_eps_fy": forward_eps,
            "yoy_reported": yoy, "comment": zh, "comment_en": en,
        }


def get_consensus_engine() -> AnalystConsensusEngine:
    return AnalystConsensusEngine()


def get_consensus_card(
    symbol: str, current_price: float = 0.0, override_actual_revenue: Optional[float] = None,
) -> dict[str, Any]:
    return get_consensus_engine().evaluate_stock_consensus(symbol, current_price, override_actual_revenue)
