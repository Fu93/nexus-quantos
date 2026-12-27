# -*- coding: utf-8 -*-
"""
core/pit_engine.py
月營收與財報的日期篩選。以申報期限近似可用日期，沒有逐筆公告時刻或歷次更正版本。
================================================================================
依據證券交易法第 36 條與臺灣證券交易所 (TWSE) / 證券櫃檯買賣中心 (TPEx) 資訊申報作業標準：

1. 月營收法定時效：
   - 每月 10 日 23:59:59 前公告上月自結營收。
   - 若 query_date < (上月次月 10 日)，該月營收尚未公告，嚴格禁止納入回測或特徵計算。

2. 季報法定時效：
   - Q1 季報 (截至 03-31)：法定申報截止日為當年 05 月 15 日。
   - Q2 季報 (截至 06-30)：法定申報截止日為當年 08 月 14 日。
   - Q3 季報 (截至 09-30)：法定申報截止日為當年 11 月 14 日。
   - Q4 年度財報 (截至 12-31)：法定申報截止日為次年 03 月 31 日。

3. 日期均以日結為單位。法定截止日無法驗證延遲申報、假日順延或盤中可得性。
"""

import os
import json
import datetime
import logging
from pathlib import Path
import re
import sqlite3
import sys
from typing import Dict, Any, List, Optional, Tuple
from core.db_helper import db_session
from core.revenue_history import finite, report_date

logger = logging.getLogger(__name__)

BASE_DIR = (
    os.environ.get("QUANT_HOME") or
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
DB_PATH = os.path.join(BASE_DIR, "data", "institutional.db")


class PointInTimeCalendar:
    """臺灣市場法定財報公告日曆管理器"""

    @staticmethod
    def get_revenue_deadline(year_month: str) -> str:
        """
        計算特定月營收的法定申報死線 (次月 10 日)。
        e.g. '2026-08' -> '2026-09-10'
             '2026-12' -> '2027-01-10'
        """
        match = re.fullmatch(r"([1-9][0-9]{3})-(0[1-9]|1[0-2])", str(year_month).strip())
        if not match:
            return "9999-12-31"
        y, m = map(int, match.groups())
        return f"{y + m // 12:04d}-{m % 12 + 1:02d}-10"

    @staticmethod
    def get_quarterly_deadline(year: int, season: int) -> str:
        """
        計算季度財報之法定申報死線。
        Q1: 05-15, Q2: 08-14, Q3: 11-14, Q4: 次年 03-31
        """
        if not (1000 <= year < 9999):
            return "9999-12-31"
        if season == 1:
            return f"{year:04d}-05-15"
        elif season == 2:
            return f"{year:04d}-08-14"
        elif season == 3:
            return f"{year:04d}-11-14"
        elif season == 4:
            return f"{year + 1:04d}-03-31"
        else:
            return "9999-12-31"

    @classmethod
    def is_revenue_available(cls, year_month: str, as_of_date: str) -> bool:
        """驗證特定月份之營收在基準日 as_of_date 是否已具備投資可得性"""
        deadline = cls.get_revenue_deadline(year_month)
        return str(as_of_date)[:10] >= deadline

    @classmethod
    def is_quarterly_available(cls, year: int, season: int, as_of_date: str) -> bool:
        """驗證特定季度財報在基準日 as_of_date 是否已具備投資可得性"""
        deadline = cls.get_quarterly_deadline(year, season)
        return str(as_of_date)[:10] >= deadline

    @classmethod
    def get_available_revenue_month(cls, as_of_date: Optional[str] = None) -> str:
        """取得在 as_of_date 截點下，市場上最新法定合規可得之營收月份"""
        if not as_of_date:
            as_of_date = datetime.date.today().strftime("%Y-%m-%d")
        dt = datetime.datetime.strptime(str(as_of_date)[:10], "%Y-%m-%d").date()

        # 若在當月 10 日前，最新法定月份為上上個月；若在 10 日(含)之後，為上個月
        if dt.day >= 10:
            # 上個月
            first_of_month = dt.replace(day=1)
            prev_month_last_day = first_of_month - datetime.timedelta(days=1)
            return prev_month_last_day.strftime("%Y-%m")
        else:
            # 上上個月
            first_of_month = dt.replace(day=1)
            prev_month_last_day = first_of_month - datetime.timedelta(days=1)
            prev_first = prev_month_last_day.replace(day=1)
            prev_prev_last_day = prev_first - datetime.timedelta(days=1)
            return prev_prev_last_day.strftime("%Y-%m")

    @classmethod
    def get_available_quarter(cls, as_of_date: Optional[str] = None) -> Tuple[int, int]:
        """取得在 as_of_date 截點下，市場上最新法定合規可得之季度財報 (年, 季)"""
        if not as_of_date:
            as_of_date = datetime.date.today().strftime("%Y-%m-%d")
        d_str = str(as_of_date)[:10]
        y = int(d_str[:4])
        md = d_str[5:10]

        if md >= "11-14":
            return (y, 3)
        elif md >= "08-14":
            return (y, 2)
        elif md >= "05-15":
            return (y, 1)
        elif md >= "03-31":
            return (y - 1, 4)
        else:
            return (y - 1, 3)


class PITFinancialService:
    """Historical reports with a disclosed end-of-day filing calendar proxy."""

    @classmethod
    def get_pit_revenue_history(
        cls,
        code: str,
        as_of_date: Optional[str] = None,
        months: int = 24
    ) -> List[Dict[str, Any]]:
        """
        獲取符合 PIT 申報時序的月營收歷史列表 (由新至舊排列)。
        嚴格過濾掉 deadline > as_of_date 之尚未公告數據。
        """
        from core.revenue_history import local_history

        if months <= 0:
            return []
        rows = local_history(code, os.path.join(BASE_DIR, "data"), db_path=DB_PATH, as_of=as_of_date)
        return [
            {
                "year_month": row["ym"], "revenue_million": row["revenue"],
                "mom_pct": row["mom"], "yoy_pct": row["yoy"],
                "filing_deadline": PointInTimeCalendar.get_revenue_deadline(row["ym"]),
                "pit_compliant": True,
            }
            for row in reversed(rows[-months:])
        ]

    @classmethod
    def get_pit_quarterly_eps(
        cls,
        code: str,
        as_of_date: Optional[str] = None,
        quarters: int = 8,
        *,
        data_dir: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Quarter-end reports, newest first, using the filing calendar proxy.

        Official income statements store fiscal year-to-date EPS. The legacy
        JSON contains only the normalized annual estimate. Neither can supply
        a missing standalone quarter or a trailing four-quarter observation.
        """
        if quarters <= 0:
            return []
        clean = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        folder = Path(data_dir) if data_dir is not None else Path(BASE_DIR) / "data"
        database = folder / "institutional.db" if data_dir is not None else DB_PATH
        as_of = report_date(folder, as_of_date)
        reports = {}

        def add(year, season, ytd, annual, op=None, pretax=None):
            if not isinstance(year, int) or not isinstance(season, int):
                return
            deadline = PointInTimeCalendar.get_quarterly_deadline(year, season)
            if deadline > as_of:
                return
            ytd, annual = finite(ytd), finite(annual)
            if ytd is None and annual is None:
                return
            if ytd is not None:
                ytd = round(ytd, 2)
                if annual is None or season == 4:
                    from core.market_data_sync import normalize_and_annualize_eps
                    annual = normalize_and_annualize_eps(ytd, season, finite(op), None, finite(pretax))
            reports[year, season] = {
                "year": year, "season": season, "quarter_str": f"{year}Q{season}",
                "eps": ytd, "eps_ytd": ytd, "eps_quarter": ytd if season == 1 else None,
                "eps_ttm": ytd if season == 4 else None,
                "eps_annualized": round(annual, 2) if annual is not None else None,
                "op_income": finite(op), "pre_tax_income": finite(pretax),
                "source": "income_statement" if ytd is not None else "annualized_only",
                "filing_deadline": deadline, "pit_compliant": True,
            }

        cache = folder / "eps_monthly.json"
        if cache.is_file():
            try:
                raw = json.loads(cache.read_text(encoding="utf-8"))
                rows = raw.get(clean) if isinstance(raw, dict) else None
                for record in rows if isinstance(rows, list) else []:
                    if not isinstance(record, list) or len(record) != 2:
                        continue
                    match = re.fullmatch(r"([1-9][0-9]{3})Q([1-4])", str(record[0]))
                    if match:
                        add(*map(int, match.groups()), None, record[1])
            except (OSError, ValueError) as exc:
                logger.warning("Cannot read annualized EPS cache: %s", exc)

        # Current statement rows supersede the overlapping legacy estimates.
        if os.path.isfile(database):
            try:
                with db_session(database, readonly=True) as con:
                    rows = con.execute(
                        "SELECT year, season, eps, eps_annualized, op_income, pre_tax_income "
                        "FROM eps_quarterly WHERE code = ? AND year <= ? "
                        "ORDER BY year DESC, season DESC",
                        (clean, int(as_of[:4])),
                    ).fetchall()
                for year, season, eps, annual, op, pretax in rows:
                    add(year, season, eps, annual, op, pretax)
            except (sqlite3.Error, OSError) as exc:
                logger.debug("EPS table unavailable for %s: %s", clean, exc)
        return [reports[k] for k in sorted(reports, reverse=True)[:quarters]]

    @classmethod
    def _dated_closes(cls, code: str, as_of_date: str, lookback: int) -> list[tuple[str, float]]:
        """Use local, dated observations only. Apply the cutoff before the window."""
        from core.data_provider import DataProvider

        if lookback <= 0:
            return []
        clean = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        cutoff = report_date(Path(BASE_DIR) / "data", as_of_date)
        observed = {}

        def validated(dates, closes):
            if len(dates) != len(closes):
                return {}
            prices = {}
            previous = ""
            for stamp, value in zip(dates, closes, strict=True):
                try:
                    day = datetime.date.fromisoformat(str(stamp)[:10]).isoformat()
                except ValueError:
                    return {}
                if day > cutoff:
                    continue
                px = finite(value)
                if day <= previous or px is None or px <= 0:
                    return {}
                previous = day
                prices[day] = px
            return prices

        # The cache may extend well beyond a historical request. Do not let
        # appending a new year evict the 260 observations before its cutoff.
        cached = DataProvider.get_cached_close_series(clean, days=sys.maxsize)
        if cached:
            observed.update(validated(*cached))
        if os.path.isfile(DB_PATH):
            try:
                with db_session(DB_PATH, readonly=True) as con:
                    rows = con.execute(
                        "SELECT date, close FROM daily_quotes "
                        "WHERE code = ? AND date <= ? AND close > 0 "
                        "ORDER BY date DESC LIMIT ?", (clean, cutoff, lookback),
                    ).fetchall()
                if rows:
                    dates, closes = zip(*reversed(rows))
                    observed.update(validated(dates, closes))
            except (sqlite3.Error, OSError) as exc:
                logger.debug("Daily closes unavailable for %s: %s", clean, exc)
        return sorted(observed.items())[-lookback:]

    @classmethod
    def _load_prices_until(cls, code: str, as_of_date: str, lookback: int = 260) -> list:
        """Return the eligible band input only when at least 20 closes are available."""
        history = cls._dated_closes(code, as_of_date, lookback)
        return [px for _, px in history] if len(history) >= 20 else []

    @classmethod
    def get_pit_valuation_profile(
        cls,
        code: str,
        as_of_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """Read-only P/E scenario with explicit assumptions and observation dates."""
        from core.valuation import PE_RANGES, calc_pe_pb_bands, forward_pe

        clean = str(code).strip().upper().removesuffix(".TWO").removesuffix(".TW")
        as_of = report_date(Path(BASE_DIR) / "data", as_of_date)
        quarters = cls.get_pit_quarterly_eps(clean, as_of_date=as_of)
        months = cls.get_pit_revenue_history(clean, as_of_date=as_of, months=12)
        latest = quarters[0] if quarters else None
        month = months[0] if months else None
        annual = latest["eps_annualized"] if latest else None
        history = cls._dated_closes(clean, as_of, 260)
        prices = [px for _, px in history]
        day, close = history[-1] if history else (None, None)
        bands = calc_pe_pb_bands(prices, annual)
        if bands:
            bands["basis"] = "constant_annualized_eps"
            bands["first_date"] = history[0][0]
            bands["last_date"] = day

        # The live multi-method model can consult today's sector, macro and
        # valuation tracker. A historical GET must neither read those assumptions
        # nor record a new prediction. Use the project's fixed multiple range.
        reason, scenario = None, None
        growth = month.get("yoy_pct") if month else None
        if not annual or annual <= 0:
            reason = "NO_POSITIVE_EPS"
        elif (latest["year"], latest["season"]) != PointInTimeCalendar.get_available_quarter(as_of):
            reason = "STALE_EPS"
        elif growth is None:
            reason = "NO_REVENUE_GROWTH"
        elif month["year_month"] != PointInTimeCalendar.get_available_revenue_month(as_of):
            reason = "STALE_REVENUE"
        elif not bands:
            reason = "INSUFFICIENT_PRICES"
        elif day < max(latest["filing_deadline"], month["filing_deadline"]):
            reason = "PRICE_BEFORE_INPUTS"
        else:
            scenario = forward_pe(annual, growth, "market_median", pe_override=PE_RANGES["market_median"])
        base = finite(scenario.get("fair")) if scenario else None
        if not base or base <= 0:
            scenario, base = None, None
            reason = reason or "NO_SCENARIO"
        low, high = scenario["range"] if scenario else (None, None)
        return {
            "code": clean, "as_of_date": as_of, "price_date": day,
            "status": "OK" if scenario else ("PARTIAL" if latest or month or history else "DATA_UNAVAILABLE"),
            "current_price": round(close, 2) if close is not None else None,
            "latest_pit_quarter": latest, "latest_pit_revenue": month,
            "pe_pb_bands": bands,
            "valuation": {
                "fair_base": base, "fair_bear": low, "fair_bull": high,
                "scenario_pe": scenario["pe"] if scenario else None,
                "pe_range": list(PE_RANGES["market_median"]) if scenario else None,
                "revenue_yoy_pct": growth, "reason": reason,
                "margin_of_safety_pct": round((base - close) / base * 100, 2) if scenario else None,
                "upside_pct": round((base / close - 1) * 100, 2) if scenario else None,
                "reliability_score": None, "reliability_label": None,
                "valuation_type": "fixed_range_pe" if scenario else "insufficient_data",
            },
            "recent_quarters": quarters[:4], "recent_months": months[:6],
            "pit_compliance": {
                "is_compliant": True, "lookahead_bias_free": None,
                "basis": "filing_deadline_proxy",
                "audit_note": "以申報期限近似可用日期。未驗證實際公告時刻、遲報或更正版本。",
            },
        }

    @classmethod
    def resolve_pit_fundamentals(
        cls,
        code: str,
        as_of_date: str,
        raw_snapshot: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Point-in-Time (PIT) 基本面快照強制對齊閘門（供實盤掃描與歷史回測橋接共用）：
        1. 若 raw_snapshot 帶有明確營收月份 (rev_ym / revenue_ym / year_month) 或財報季度 (eps_quarter / quarter)，
           依證交法第 36 條法定截止日檢驗；未達法定公告日者強制剝除 (設為 None)，杜絕前視洩漏。
        2. 若 PIT 資料庫 (institutional.db) 或歷史快取 (revenue_monthly.json / eps_monthly.json) 具備
           僅可補齊相同口徑欄位。單季 EPS 不得採用年度累計或年化估算。
        """
        as_of_str = report_date(Path(BASE_DIR) / "data", as_of_date)
        out: Dict[str, Any] = dict(raw_snapshot) if isinstance(raw_snapshot, dict) else {}

        # 1. 檢驗既有 snapshot 是否夾帶尚未公告之未來期別
        rev_ym = out.get("rev_ym") or out.get("revenue_ym") or out.get("year_month")
        if rev_ym and not PointInTimeCalendar.is_revenue_available(str(rev_ym), as_of_str):
            out["rev_yoy"] = None
            out["pit_stripped_future_revenue"] = str(rev_ym)

        q_tag = out.get("eps_quarter") or out.get("quarter")
        if q_tag:
            match = re.fullmatch(r"([1-9][0-9]{3})Q([1-4])", str(q_tag).strip().upper())
            if not match or not PointInTimeCalendar.is_quarterly_available(*map(int, match.groups()), as_of_str):
                for field in ("eps_q", "eps_ytd", "eps_annualized", "eps_ttm", "eps_qq"):
                    if field in out:
                        out[field] = None
                out["pit_stripped_future_quarter"] = str(q_tag)

        # 2. 快速檢查是否存在 PIT 權威資料源，避免無檔案時重複 I/O
        rev_json = os.path.join(BASE_DIR, "data", "revenue_monthly.json")
        eps_json = os.path.join(BASE_DIR, "data", "eps_monthly.json")
        has_pit_sources = os.path.exists(DB_PATH) or os.path.exists(rev_json) or os.path.exists(eps_json)

        if has_pit_sources:
            pit_rev = cls.get_pit_revenue_history(code, as_of_date=as_of_str, months=1)
            if pit_rev:
                out["rev_yoy"] = pit_rev[0].get("yoy_pct")
                out["pit_revenue_ym"] = pit_rev[0].get("year_month")
                out["pit_revenue_deadline"] = pit_rev[0].get("filing_deadline")

            pit_eps = cls.get_pit_quarterly_eps(code, as_of_date=as_of_str, quarters=1)
            if pit_eps:
                row = pit_eps[0]
                out["eps_ytd"] = row["eps_ytd"]
                out["eps_annualized"] = row["eps_annualized"]
                out["eps_ttm"] = row["eps_ttm"]
                if row["eps_quarter"] is not None or str(q_tag).upper() != row["quarter_str"]:
                    out["eps_q"] = row["eps_quarter"]
                out["pit_quarter"] = pit_eps[0].get("quarter_str")
                out["pit_quarter_deadline"] = pit_eps[0].get("filing_deadline")

        if not out:
            return None

        out["pit_compliant"] = True
        out["pit_as_of_date"] = as_of_str
        return out
