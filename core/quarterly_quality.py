"""Comparable quarterly observations for the TW equity screen.

The nine checks are a quarterly variant. They use quarter-end assets, absolute
long-term borrowings and ordinary share capital, not annual Piotroski ratios.
All money amounts in a comparison must use the same currency and scale.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import re

_QUARTERS = {"03-31": 1, "06-30": 2, "09-30": 3, "12-31": 4}
_PARENT = "EquityAttributableToOwnersOfParent"
_INCOME = {
    _PARENT: "parent_profit", "IncomeAfterTaxes": "net_income",
    "Revenue": "revenue", "GrossProfit": "gross_profit",
}
_BALANCE = {
    _PARENT: "parent_equity", "Equity": "equity", "TotalAssets": "assets",
    "CurrentAssets": "current_assets", "CurrentLiabilities": "current_liabilities",
    "LongtermBorrowings": "long_term_borrowings", "OrdinaryShare": "shares",
}
_CASH = {
    "CashFlowsFromOperatingActivities": "operating_cash_flow",
    "NetCashInflowFromOperatingActivities": "operating_cash_flow",
}


def finite(value):
    # JSON booleans and numeric strings are not statement observations.
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def period(day: str) -> tuple[int, int] | None:
    if (not isinstance(day, str) or not re.fullmatch(r"[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}", day)
            or day[5:] not in _QUARTERS or int(day[:4]) == 9999):
        return None
    return int(day[:4]), _QUARTERS[day[5:]]


def filing_month(year: int, season: int) -> str:
    from core.pit_engine import PointInTimeCalendar
    return PointInTimeCalendar.get_quarterly_deadline(year, season)[:7]


def cache_rows(records, *, fscore=False):
    """Return dated observations. A disputed period is unusable in either order."""
    values, disputed = {}, set()
    for row in records if isinstance(records, (list, tuple)) else ():
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            continue
        month, value = row
        if (not isinstance(month, str) or not re.fullmatch(r"[1-9][0-9]{3}-(03|05|08|11)", month)
                or not finite(value)):
            continue
        if fscore:
            if not 0 <= value <= 9 or int(value) != value:
                continue
            value = int(value)
        if month in values and values[month] != value:
            disputed.add(month)
        values[month] = value
    return [(k, values[k]) for k in sorted(values.keys() - disputed)]


def filed_rows(records, as_of, *, fscore=False):
    """Return filing month, fiscal quarter and observed value in publication order."""
    from core.pit_engine import PointInTimeCalendar

    rows = []
    for month, value in cache_rows(records, fscore=fscore):
        year, number = map(int, month.split("-"))
        season = {3: 4, 5: 1, 8: 2, 11: 3}[number]
        year -= int(season == 4)
        if PointInTimeCalendar.get_quarterly_deadline(year, season) <= as_of:
            rows.append((month, (year, season), value))
    return rows


def from_finmind(fin, bal, cf=(), *, code=None):
    """Map one issuer's quarterly earnings, point balances and cumulative OCF.

    FinMind uses the same parent key for *earnings* in FinancialStatements
    and *equity* in BalanceSheet. Require matching IDs on network responses.
    Already isolated, unlabelled statement sets are accepted without `code`.
    """
    issuer = str(code) if code is not None else None
    periods = {}
    for rows, table, fields in ((fin, "income", _INCOME), (bal, "balance", _BALANCE),
                                (cf, "cashflow", _CASH)):
        for row in rows or ():
            if not isinstance(row, dict) or not isinstance(row.get("type"), str):
                continue
            key, field = period(row.get("date")), fields.get(row["type"])
            if key is None or not field:
                continue
            ident = str(row.get("stock_id", "")).strip()
            if issuer is None:
                issuer = ident
            if ident != issuer:
                return []
            entry = periods.setdefault(key, {"year": key[0], "season": key[1],
                                             "income": {}, "balance": {}, "cashflow": {}})
            target = entry[table]
            value = row.get("value")
            if not finite(value) or (field in target and target[field] != value):
                value = None
            target[field] = value

    result = []
    for (year, q), entry in sorted(periods.items()):
        b = entry["balance"]
        if not b or not entry["income"]:
            continue
        if "parent_equity" in b:
            b.update(equity=b.pop("parent_equity"), equity_basis="parent")
        else:
            b["equity_basis"] = "total"
        cash = entry["cashflow"].get("operating_cash_flow")
        if q > 1:
            prev = periods.get((year, q - 1), {}).get("cashflow", {}).get("operating_cash_flow")
            cash = cash - prev if finite(cash) and finite(prev) else None
        # Do not mutate the cumulative figures needed to isolate the next quarter.
        result.append({**entry, "cashflow": {"operating_cash_flow": cash}})
    return result


@dataclass(frozen=True)
class QuarterResult:
    year: int
    season: int
    roe: float | None
    basis: str | None
    comparison: dict[str, tuple[float, float]] | None

    @property
    def checks(self):
        if self.comparison is None:
            return None
        return {k: (a < b if k == "lower_leverage" else a <= b if k == "no_dilution" else a > b)
                for k, (a, b) in self.comparison.items()}

    @property
    def month(self):
        return filing_month(self.year, self.season)

    @property
    def fscore(self):
        decisions = self.checks
        return sum(decisions.values()) if decisions is not None else None


def _return_on_equity(cur, prev):
    bi, bp = cur["balance"], prev["balance"]
    basis = bi.get("equity_basis", "total")
    if basis not in ("parent", "total") or basis != bp.get("equity_basis", "total"):
        return None, None
    profit = cur["income"].get("parent_profit" if basis == "parent" else "net_income")
    eq, eq_p = bi.get("equity"), bp.get("equity")
    if not all(finite(v) for v in (profit, eq, eq_p)) or min(eq, eq_p) <= 0:
        return None, None
    avg = (eq + eq_p) / 2
    if not finite(avg) or avg <= 0:
        return None, None
    result = profit / avg * 400
    return (round(result, 3), basis) if finite(result) else (None, None)


def _comparison(cur, prev):
    bi, bp = cur["balance"], prev["balance"]
    ii, ip = cur["income"], prev["income"]
    ni, ni_p = ii.get("net_income"), ip.get("net_income")
    ta, ta_p = bi.get("assets"), bp.get("assets")
    ca, cl = bi.get("current_assets"), bi.get("current_liabilities")
    ca_p, cl_p = bp.get("current_assets"), bp.get("current_liabilities")
    lb, lb_p = bi.get("long_term_borrowings"), bp.get("long_term_borrowings")
    sh, sh_p = bi.get("shares"), bp.get("shares")
    rev, rev_p = ii.get("revenue"), ip.get("revenue")
    gp, gp_p = ii.get("gross_profit"), ip.get("gross_profit")
    ocf = cur["cashflow"].get("operating_cash_flow")
    required = (ni, ni_p, ta, ta_p, ca, cl, ca_p, cl_p, lb, lb_p, sh, sh_p, rev, rev_p, gp, gp_p, ocf)
    if not all(finite(v) for v in required):
        return None
    if min(ta, ta_p, cl, cl_p, rev, rev_p, sh, sh_p) <= 0 or min(ca, ca_p, lb, lb_p) < 0:
        return None
    tests = {
        "positive_roa": (ni / ta, 0),
        "positive_ocf": (ocf, 0),
        "roa_improving": (ni / ta, ni_p / ta_p),
        "accruals_quality": (ocf, ni),
        "lower_leverage": (lb, lb_p),
        "higher_liquidity": (ca / cl, ca_p / cl_p),
        "no_dilution": (sh, sh_p),
        "higher_gross_margin": (gp / rev, gp_p / rev_p),
        "higher_asset_turnover": (rev / ta, rev_p / ta_p),
    }
    return tests if all(finite(x) for pair in tests.values() for x in pair) else None


def metrics(quarters) -> list[QuarterResult]:
    """Require adjacent single quarters from the same reporting scope."""
    result = []
    ordered = sorted(quarters, key=lambda row: (row["year"], row["season"]))
    for prev, cur in zip(ordered, ordered[1:]):
        year, season = cur["year"], cur["season"]
        prior = (year, season - 1) if season > 1 else (year - 1, 4)
        if ((prev["year"], prev["season"]) != prior or cur.get("scope") != prev.get("scope")):
            continue
        roe, basis = _return_on_equity(cur, prev)
        result.append(QuarterResult(year, season, roe, basis, _comparison(cur, prev)))
    return result


def series(results):
    return ([(r.month, r.roe) for r in results if r.roe is not None],
            [(r.month, r.fscore) for r in results if r.fscore is not None])

def verified_details(records, *, code, as_of, roe, previous, fscore):
    """Replay the exact three single quarters used by a saved research card.

    A legacy score or a later revision cannot substantiate the nine individual
    decisions. Only a complete match can reveal the extra statement detail.
    """
    from core.pit_engine import PointInTimeCalendar

    if (not isinstance(records, list) or len(records) != 3 or not all(finite(v) for v in (roe, previous, fscore))
            or not isinstance(code, str) or not re.fullmatch(r"[1-9][0-9]{3}", code)):
        return None
    year, season = PointInTimeCalendar.get_available_quarter(as_of)
    for i, row in enumerate(records):
        if (not isinstance(row, dict) or row.get("source") != "MOPS" or row.get("code") != code
                or row.get("scope") not in ("C", "A", "B")
                or type(row.get("year")) is not int or type(row.get("season")) is not int
                or not 1 <= row["season"] <= 4
                or row["year"] * 4 + row["season"] != year * 4 + season - 2 + i
                or not all(isinstance(row.get(k), dict) for k in ("income", "balance", "cashflow"))
                or row["balance"].get("equity_basis") not in ("total", "parent")):
            return None
    results = metrics(records)
    if (len(results) != 2 or results[0].roe != previous or results[1].roe != roe
            or results[1].fscore != fscore or results[0].basis != results[1].basis):
        return None
    current = results[1]
    checks = current.checks
    profit_field = "parent_profit" if current.basis == "parent" else "net_income"
    return {
        "source": "MOPS", "basis": current.basis, "unit": "TWD_THOUSANDS",
        "profit": records[-1]["income"][profit_field],
        "beginning": records[-2]["balance"]["equity"], "ending": records[-1]["balance"]["equity"],
        "checks": {key: [*pair, checks[key]] for key, pair in current.comparison.items()},
    }
