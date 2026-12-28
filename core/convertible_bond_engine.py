"""Local, dated convertible quotations. Parity is quoted per TWD 100 face."""
from __future__ import annotations

from datetime import date
import json
import math
from pathlib import Path
import re
import sqlite3

from core.cb_arbitrage_advanced import BORROW_RATE, FACE
from core.db_helper import db_session
from core.trading_constants import is_foreign_currency_etf
from core.institutional_flows import reporting_day
from core.paths import DATA_DIR
from core.revenue_history import report_date
from core.trading_calendar import is_trading_day
from core.trading_constants import (
    CONVERTIBLE_BOND_FEE_RATE as CB_FEE,
    CONVERTIBLE_BOND_TAX_RATE, SWING_TAX_RATE, commission_rate,
)

CB_FILE = DATA_DIR / "taiwan_convertible_bonds.json"
INST_DB_PATH = DATA_DIR / "institutional.db"
CODE = re.compile(r"[0-9]{2}[0-9A-Z]{2,6}")


def symbol(value):
    code = re.sub(r"\.TWO?$", "", str(value).strip().upper())
    if not CODE.fullmatch(code):
        raise ValueError("Invalid stock symbol")
    return code


def _number(value):
    if type(value) in (int, float) and 0.0001 <= value <= 1e7:
        return float(value)
    return None


def _day(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def _term(row, cutoff):
    day = _day(row.get("quote_date"))
    maturity = _day(row.get("maturity_date"))
    return bool(
        day and day.isoformat() <= cutoff and is_trading_day(day)
        and maturity and 1 <= (maturity - day).days <= 365 * 50
        and _number(row.get("conversion_price")) and _number(row.get("cb_market_price"))
        and not is_foreign_currency_etf(row.get("underlying_code"))
        and all(isinstance(row.get(k), str) and CODE.fullmatch(row[k]) for k in ("cb_code", "underlying_code"))
    )


def read_registry(path, cutoff):
    """A file is one snapshot per issue. Ambiguous identities invalidate the file."""
    excluded = 0
    managed = None
    if not path.exists() and path.name == "taiwan_convertible_bonds.json":
        # An explicit user file takes precedence. Never fall through a malformed
        # file to silently serve an older observation.
        options = [p for p in (path.parent / "convertible_quotes").glob("*.json")
                   if _day(p.stem) and p.stem <= cutoff]
        if options:
            managed = path = max(options, key=lambda p: p.stem)
    rows = json.loads(path.read_text(encoding="utf-8"))
    if managed:
        from core.convertible_quotes import SCHEMA
        if (not isinstance(rows, dict) or rows.get("format") != SCHEMA or rows.get("quote_date") != path.stem
                or not isinstance(rows.get("bonds"), list) or rows.get("paired_count") != len(rows["bonds"])
                or type(rows.get("board_count")) is not int or rows["board_count"] < len(rows["bonds"])):
            raise ValueError("Inconsistent managed convertible report")
        excluded = rows["board_count"] - len(rows["bonds"])
        for row in rows["bonds"]:
            if (not isinstance(row, dict) or row.get("source") != SCHEMA or row.get("quote_date") != path.stem
                    or row.get("registry_date") != rows.get("registry_date")
                    or not _day(row.get("registry_date")) or row["registry_date"] < path.stem
                    or not _number(row.get("reported_spot")) or not _day(row.get("effective_date"))
                    or row["effective_date"] > path.stem or not _day(row.get("conversion_start"))
                    or row.get("conversion_end") != row.get("maturity_date")
                    or not _term(row, cutoff) or row["conversion_start"] > row["conversion_end"]):
                raise ValueError("Inconsistent managed convertible terms")
        rows = rows["bonds"]
    if not isinstance(rows, list):
        raise ValueError("Invalid convertible registry")
    good = {}
    for row in rows:
        if not isinstance(row, dict) or not _term(row, cutoff):
            continue
        key = row["cb_code"]
        if key in good:
            raise ValueError("Duplicate bond quotation")
        good[key] = row
    return list(good.values()), excluded + len(rows) - len(good)


def _label(row, key):
    value = row.get(key)
    return value.strip()[:100] if isinstance(value, str) else ""


def _observed(day, close, cutoff):
    when = _day(day)
    if when and day <= cutoff and is_trading_day(when) and _number(close):
        return {"date": day, "close": float(close)}
    return None


class ConvertibleBondEngine:
    def __init__(self, data_file=None, inst_db_path=None):
        self.path = Path(data_file or CB_FILE)
        self.database = Path(inst_db_path or INST_DB_PATH)
        self.cutoff = report_date(self.database.parent, reporting_day())
        self.reason = None
        self.rejected = 0
        self._cb_registry = []
        try:
            self._cb_registry, self.rejected = read_registry(self.path, self.cutoff)
            if not self._cb_registry:
                self.reason = "NEED_DATED_QUOTES"
        except FileNotFoundError:
            self.reason = "NO_REGISTRY"
        except (OSError, TypeError, ValueError, RecursionError):
            self.reason = "INVALID_REPORT"

    def get_all_bonds(self):
        return [dict(row) for row in self._cb_registry]

    def latest_spot(self, code):
        """Only the manual calculator can use the latest dated underlying close."""
        code = symbol(code)
        if is_foreign_currency_etf(code):
            return None
        if self.database.is_file():
            try:
                with db_session(self.database, readonly=True) as db:
                    rows = db.execute(
                        "SELECT date,close FROM daily_quotes WHERE code=? AND date<=? ORDER BY date DESC LIMIT 2",
                        (code, self.cutoff),
                    ).fetchall()
                if rows:
                    if len(rows) == 2 and rows[0][0] == rows[1][0]:
                        return None
                    return _observed(*rows[0], self.cutoff)
            except (OSError, sqlite3.Error):
                return None
        if self.database == DATA_DIR / "institutional.db":
            from core.data_provider import DataProvider
            bars = DataProvider.get_cached_close_series(code, days=512)
            if bars:
                for day, close in reversed(list(zip(*bars, strict=True))):
                    if day <= self.cutoff:
                        return _observed(day, close, self.cutoff)
        return None

    def evaluate_bond(self, cb_item, spot_price=None):
        """Direct inputs support arithmetic only. Registry joins are performed in _pairs."""
        spot = _number(spot_price)
        k = _number(cb_item.get("conversion_price"))
        price = _number(cb_item.get("cb_market_price"))
        day, maturity = _day(cb_item.get("quote_date")), _day(cb_item.get("maturity_date"))
        put_day, put_price = _day(cb_item.get("next_put_date")), _number(cb_item.get("put_price"))
        term = (maturity - day).days if day and maturity and maturity > day else None
        to_put = (put_day - day).days if term and put_day and day < put_day <= maturity else None
        parity = 100 * spot / k if spot and k else None
        premium = 100 * (price / parity - 1) if price and parity else None
        # Indicative round-trip allowance in percentage points of conversion value.
        # No borrow inventory, settlement timing or actual fills can be inferred.
        cost = None
        if premium is not None:
            cost = 100 * (SWING_TAX_RATE + 2 * commission_rate() + BORROW_RATE * 5 / 365
                          + (2 * CB_FEE + CONVERTIBLE_BOND_TAX_RATE) * price / parity)
        category, label = ("NO_MARKET_PRICE", "未取得可轉債報價")
        if price and premium is None:
            category, label = "MISSING_PARITY", "缺少同日股價或轉換價"
        elif premium is not None:
            category, label = ("DISCOUNT", "折價") if premium < 0 else (
                ("PREMIUM", "溢價") if premium > 0 else ("AT_PARITY", "平價"))
        put_yield = None
        if to_put and price and put_price:
            growth = math.log(put_price / price) * 365 / to_put
            if growth < 12:
                put_yield = round(math.expm1(growth) * 100, 4)
        return {
            "cb_code": _label(cb_item, "cb_code"), "cb_name": _label(cb_item, "cb_name"),
            "underlying_code": _label(cb_item, "underlying_code"),
            "underlying_name": _label(cb_item, "underlying_name"),
            "quote_date": day.isoformat() if day else None,
            "conversion_price": k, "cb_market_price": price, "spot_price": spot,
            "parity": round(parity, 6) if parity else None,
            "premium_pct": round(premium, 6) if premium is not None else None,
            "premium_diff": round(price - parity, 6) if premium is not None else None,
            "bond_floor": None, "shares_per_bond": FACE / k if k else None,
            "put_price": put_price, "next_put_date": put_day.isoformat() if to_put else None,
            "days_to_put": to_put, "maturity_date": maturity.isoformat() if term else None,
            "days_to_maturity": term, "credit_rating": _label(cb_item, "credit_rating") or None,
            "is_secured": cb_item.get("is_secured") if type(cb_item.get("is_secured")) is bool else None,
            "category": category, "category_label": label, "arbitrage_flag": False,
            "arbitrage_friction_pct": round(cost, 6) if cost is not None else None,
            "net_arbitrage_yield_pct": round(-premium - cost, 6) if cost is not None else None,
            "put_ytm_pct": put_yield, "total_issue_size_m": _number(cb_item.get("total_issue_size_m")),
        }

    def _pairs(self, rows):
        from core.whales_screener import same_day_closes

        pairs = {(r["underlying_code"], r["quote_date"]) for r in rows}
        closes = same_day_closes(pairs, self.database)
        matched = []
        for row in rows:
            spot = _number(closes.get((row["underlying_code"], row["quote_date"])))
            if spot and row.get("reported_spot", spot) == spot:
                item = self.evaluate_bond(row, spot)
                from core.convertible_quotes import SCHEMA
                if row.get("source") == SCHEMA:
                    for field in ("source", "registry_date", "effective_date", "conversion_start", "conversion_end",
                                  "put_start", "put_end", "call_start", "call_end", "delist_date"):
                        item[field] = _label(row, field) or None
                    item["call_price"] = _number(row.get("call_price"))
                    item["coupon_pct"] = row.get("coupon_pct") if type(row.get("coupon_pct")) in (int, float) else None
                matched.append(item)
        return sorted(matched, key=lambda r: (-_day(r["quote_date"]).toordinal(), r["cb_code"]))

    def get_cbs_for_underlying(self, code):
        ticker = symbol(code)
        return self._pairs([r for r in self._cb_registry if r["underlying_code"] == ticker])

    def get_market_cb_dashboard(self):
        pairs = self._pairs(self._cb_registry)
        return {
            "status": "success" if pairs else "DATA_UNAVAILABLE",
            "reason": None if pairs else self.reason or "NO_MATCHING_CLOSE",
            "as_of_date": pairs[0]["quote_date"] if pairs else None, "cutoff": self.cutoff,
            "total_tracked_cbs": len(pairs), "rejected": self.rejected + len(self._cb_registry) - len(pairs),
            "discount_count": sum(p["category"] == "DISCOUNT" for p in pairs) if pairs else None,
            "arbitrage_count": None, "equity_like_count": None, "floor_defense_count": None,
            "bonds": pairs, "arbitrage_opportunities": [],
        }
