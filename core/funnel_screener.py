"""Screen ordinary TW shares with dated inputs and explicit exclusions.

A missing mandatory input cannot qualify a security. Optional factors only
add points when observed. All price, filing and investor windows end on the
same completed exchange session, including when replaying a frozen snapshot.
"""

import csv
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional
import urllib.request

from core.data_router import DataRouter, DataSanitizer, _offline
from core.db_helper import db_session
from core.decision_policy import last_closed_session
from core.institutional_flows import five_day_totals
from core.macro_params import RISK_FREE_RATE
from core.paths import DATA_DIR, FROZEN_DEMO
from core.pit_engine import PointInTimeCalendar
from core.revenue_history import finite, normalize_series, prior_month, report_date
from core.signals import DecisionCard, MarketType
from core.scan_review import MOMENTUM_MIN, excluded_evidence, factor_totals
from core.trading_calendar import is_trading_day, previous_trading_day
from core.unified_engine import UnifiedAssetEngine

logger = logging.getLogger(__name__)


def ordinary_share(code):
    # ETFs, warrants, subscription rights and depositary receipts need different filters.
    return isinstance(code, str) and bool(re.fullmatch(r"[1-8][0-9]{3}", code))


def _traded_close(close, shares):
    return (type(close) in (int, float) and 0 < close <= 1e9
            and type(shares) in (int, float) and 0 < shares < 2**53 and int(shares) == shares)


def _number(value):
    if isinstance(value, str):
        value = value.strip().replace("−", "-")
        if "," in value and not re.fullmatch(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", value):
            return None
        value = value.replace(",", "")
    return finite(value)


def _load_map(path):
    if path.is_file():
        try:
            value = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(value, dict):
                return value
        except (ValueError, OSError) as exc:
            logger.warning("無法讀取 %s • %s", path.name, exc)
    return {}


def _dates_ending(day, size):
    tail = [date.fromisoformat(day)]
    if not is_trading_day(tail[0]):
        raise ValueError("非交易日")
    while len(tail) < size:
        tail.append(previous_trading_day(tail[-1]))
    return [d.isoformat() for d in reversed(tail)]


@dataclass
class FunnelCandidate:
    code: str
    name: str
    board: str
    close: float
    change_pct: Optional[float]
    shares: float
    trade_value: Optional[float]
    eps_latest: Optional[float] = None
    pe: Optional[float] = None
    ma20: Optional[float] = None
    ma60: Optional[float] = None
    vol_ratio_5d: Optional[float] = None
    rs_5d: Optional[float] = None
    rev_yoy: Optional[float] = None
    inst_5d_lots: Optional[float] = None
    alpha_score: float = 0.0
    tier_tag: str = "T1"
    rejection_reason: str = ""
    decision_card: Optional[DecisionCard] = None
    data_date: str = ""
    track_type: str = "ACTIVE"
    portfolio_weight_pct: Optional[float] = None
    trade_value_basis: str = "exchange"
    volume_verified: bool = True
    eps_period: str = ""
    eps_basis: str = ""
    revenue_month: str = ""
    measured_points: int = 0
    factor_points: tuple = field(default_factory=tuple, repr=False)
    returns: dict = field(default_factory=dict, repr=False)

    def reject(self, reason):
        self.rejection_reason = reason


class InstitutionalFunnelScreener:
    def __init__(self, data_dir: Optional[str] = None, min_price: float = 15.0,
                 min_shares: float = 500_000, min_trade_value: float = 30_000_000):
        if any(type(v) not in (float, int) or not math.isfinite(v) or v <= 0
               for v in (min_price, min_shares, min_trade_value)):
            raise ValueError("價格、股數、成交額下限必須為正數")
        self.root = Path(data_dir or DATA_DIR).resolve()
        self.data_dir = str(self.root)
        self.database = self.root / "institutional.db"
        self.min_price, self.min_shares, self.min_trade_value = min_price, min_shares, min_trade_value
        self.name_map = _load_map(self.root / "name_map.json")
        self.eps_data = _load_map(self.root / "eps_monthly.json")
        self.rev_data = _load_map(self.root / "revenue_monthly.json")
        self.session = report_date(self.root, last_closed_session())
        self.exclusions = {}
        self.warnings = []
        self.disputed = set()

    def _warn(self, message):
        self.warnings.append(message)
        logger.warning("%s", message)

    def _direct_quotes(self, board):
        if board == ".TW":
            url = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?response=open_data"
        else:
            url = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=12) as res:
            body = res.read().decode("utf-8-sig")
        if board == ".TW":
            rows = csv.reader(io.StringIO(body))
            next(rows, None)
            for row in rows:
                if len(row) >= 10:
                    yield (*row[:5], row[8], row[9])
        else:
            for record in json.loads(body):
                if isinstance(record, dict):
                    yield tuple(record.get(key) for key in (
                        "Date", "SecuritiesCompanyCode", "CompanyName", "TradingShares",
                        "TransactionAmount", "Close", "Change",
                    ))

    def _online(self):
        if _offline():
            return {}
        stocks, conflicts = {}, set()
        for board in (".TW", ".TWO"):
            try:
                raw = list(self._direct_quotes(board))
            except (OSError, ValueError, TypeError, csv.Error) as exc:
                self._warn(f"{board} 行情不可用 • {exc}")
                continue
            for day, symbol, name, quantity, amount, price, change in raw:
                code = str(symbol).strip().removeprefix("=").strip('"')
                close, shares = _number(price), _number(quantity)
                if not ordinary_share(code) or not _traded_close(close, shares):
                    continue
                key = str(day).strip().replace("/", "").replace("-", "")
                if re.fullmatch(r"[0-9]{7}", key):
                    key = f"{int(key[:3])+1911}{key[3:]}"
                try:
                    observed = date.fromisoformat(key)
                except ValueError:
                    observed = None
                if observed and (not is_trading_day(observed) or observed.isoformat() != self.session):
                    continue
                if code in stocks or code in conflicts:
                    stocks.pop(code, None)
                    conflicts.add(code)
                    continue
                delta, value = _number(change), _number(amount)
                pct = None if delta is None or close <= delta else round(100 * delta / (close - delta), 2)
                stocks[code] = FunnelCandidate(
                    code, str(name or code).strip(), board, close, pct, shares,
                    value if value is not None and value > 0 else None,
                    data_date=observed.isoformat() if observed else "",
                )
        self.disputed = conflicts
        if conflicts:
            self._warn(f"行情代號重複，已排除 {len(conflicts)} 檔")
        return stocks

    def _local_quotes(self):
        if not self.database.is_file():
            return {}
        with db_session(str(self.database), readonly=True) as db:
            db.execute("BEGIN")
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "daily_quotes" not in tables:
                return {}
            day = db.execute("SELECT MAX(date) FROM daily_quotes WHERE date<=?", (self.session,)).fetchone()[0]
            if not day or not is_trading_day(date.fromisoformat(day)):
                return {}
            verified = False
            if "daily_quote_sessions" in tables:
                receipt = db.execute(
                    "SELECT volume_unit, listed_count, otc_count FROM daily_quote_sessions WHERE date=?", (day,)
                ).fetchone()
                if receipt and receipt[0] == "shares" and all(type(n) is int and n > 0 for n in receipt[1:]):
                    count = db.execute("SELECT COUNT(*) FROM daily_quotes WHERE date=?", (day,)).fetchone()[0]
                    verified = sum(receipt[1:]) == count
            if FROZEN_DEMO:
                marker = _load_map(self.root / "DEMO_SNAPSHOT.json")
                verified = marker.get("daily_quote_volume_unit") == "shares" and marker.get("as_of_date") == day
            details = {}
            if verified and "daily_quote_details" in tables and "daily_quote_sessions" in tables:
                for code, board, name, amount in db.execute("""
                    SELECT q.code, d.board, d.name, d.amount FROM daily_quotes q
                    JOIN daily_quote_details d ON d.date=q.date AND d.code=q.code
                         AND d.close=q.close AND d.volume=q.volume
                    JOIN daily_quote_sessions s ON d.date=s.date AND d.observed_at=s.observed_at
                    WHERE q.date=? AND length(q.code)=4""", (day,)):
                    if (board in (".TW", ".TWO") and isinstance(name, str) and name.strip()
                            and type(amount) is int and 0 < amount <= 10**16):
                        details[code] = board, name, amount
            venues = {}
            if "margin_daily" in tables:
                columns = {col[1] for col in db.execute("PRAGMA table_info(margin_daily)")}
                if {"stock_id", "market", "date"} <= columns:
                    for code, market in db.execute("SELECT stock_id,market FROM margin_daily WHERE date=?", (day,)):
                        if market in ("TWSE", "TPEX", "TPEx"):
                            venues[code] = ".TW" if market == "TWSE" else ".TWO"
            rows = db.execute(
                "SELECT code,close,volume FROM daily_quotes WHERE date=? AND length(code)=4", (day,)
            ).fetchall()
        stocks, seen = {}, set()
        folder = self.root / "tw_cache"
        filenames = {p.name for p in folder.glob("*.json")} if folder.is_dir() else set()
        for symbol, cp, vol in rows:
            code = str(symbol).strip()
            if not ordinary_share(code):
                continue
            if code in seen:
                stocks.pop(code, None)
                continue
            seen.add(code)
            close, shares = finite(cp), finite(vol)
            if not _traded_close(close, shares):
                continue
            meta = self.name_map.get(code)
            meta = meta if isinstance(meta, dict) else {}
            venue, name, amount = details.get(code, (None, None, None))
            boards = {b for b in (meta.get("board"), venues.get(code), venue) if b in (".TW", ".TWO")}
            if not boards:
                boards = {"." + ext for ext in ("TW", "TWO") if f"{code}_{ext}.json" in filenames}
            stocks[code] = FunnelCandidate(
                code, str(name or meta.get("name") or code), boards.pop() if len(boards) == 1 else "",
                close, None, shares, amount if amount is not None else close * shares, tier_tag="T1_DB_REAL", data_date=day,
                trade_value_basis="exchange" if amount is not None else "close_x_shares", volume_verified=verified,
            )
        return stocks

    def tier1_full_market_universe(self) -> Dict[str, FunnelCandidate]:
        self.disputed.clear()
        online = self._online()
        try:
            local = self._local_quotes()
        except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
            self._warn(f"本地行情不可用 • {exc}")
            local = {}
        # Do not mix earlier sessions into a current report. Undated observations
        # are visible for diagnosis but can never pass the next stage.
        if online:
            local = {k: v for k, v in local.items() if v.data_date == self.session}
        for code in local.keys() & online.keys():
            left, right = local[code], online[code]
            if left.volume_verified and right.data_date == self.session and (
                (left.board and left.board != right.board) or not math.isclose(left.close, right.close, rel_tol=1e-7)
                or left.shares != right.shares
            ):
                self.disputed.add(code)
        stocks = {k: v for k, v in {**local, **online}.items() if k not in self.disputed}
        self.exclusions.update({code: "同日報價或掛牌市場衝突" for code in self.disputed})
        return stocks


    def _reports(self, query, params):
        if not self.database.is_file():
            return []
        try:
            with db_session(str(self.database), readonly=True) as db:
                return db.execute(query, params).fetchall()
        except (OSError, sqlite3.Error) as exc:
            logger.debug("本地財報不可用 • %s", exc)
            return []

    def _eps(self):
        year, quarter = PointInTimeCalendar.get_available_quarter(self.session)
        period = f"{year}Q{quarter}"
        records = {}
        for code, reports in self.eps_data.items():
            for pair in reports if isinstance(reports, list) else []:
                if isinstance(pair, list) and len(pair) == 2 and pair[0] == period:
                    records[code] = (finite(pair[1]), "annualized")
        # A reported fiscal YTD observation outranks a normalized estimate.
        seen = set()
        for code, ytd, annual in self._reports(
            "SELECT code, eps, eps_annualized FROM eps_quarterly WHERE year=? AND season=?", (year, quarter)
        ):
            if code in seen:
                records[code] = (None, "")
                continue
            seen.add(code)
            records[code] = ((finite(ytd), "ytd") if ytd is not None else (finite(annual), "annualized"))
        return period, records

    def tier2_liquidity_and_solvency_filter(self, universe: Dict[str, FunnelCandidate]) -> List[FunnelCandidate]:
        """Positive EPS measures profitability, not solvency or a probability of profit."""
        period, earnings = self._eps()
        passed, unavailable = [], 0
        for code, item in universe.items():
            item.rejection_reason = ""
            item.eps_period = period
            item.eps_latest, item.eps_basis = earnings.get(code, (None, ""))
            if (code != item.code or not ordinary_share(code) or item.data_date != self.session
                    or not _traded_close(item.close, item.shares)):
                item.reject("缺少同日有效報價")
            elif item.close < self.min_price:
                item.reject("低於最低股價")
                continue
            elif not item.volume_verified:
                item.reject("成交股數單位未核實")
            elif item.shares < self.min_shares and (
                item.trade_value_basis != "exchange" or finite(item.trade_value) is None or item.trade_value <= 0
            ):
                item.reject("股數不足且缺少實際成交額")
            elif item.shares < self.min_shares and item.trade_value < self.min_trade_value:
                item.reject("流動性未達門檻")
                continue
            elif item.eps_latest is None:
                item.reject(f"缺少 {period} EPS")
            elif item.eps_latest <= 0:
                item.reject(f"{period} EPS 不為正")
                continue
            elif item.board not in (".TW", ".TWO"):
                item.reject("上市櫃別不明")
            else:
                item.tier_tag = "T2"
                passed.append(item)
                continue
            unavailable += 1
        self.exclusions.update({k: v.rejection_reason for k, v in universe.items() if v.rejection_reason})
        print(f"[2 價格、流動性與獲利] {period} EPS > 0 • 通過 {len(passed)} 檔，"
              f"未達門檻 {len(universe)-len(passed)-unavailable} 檔，資料不足 {unavailable} 檔")
        if universe and unavailable == len(universe):
            reasons = list(dict.fromkeys(item.rejection_reason for item in universe.values()))
            raise RuntimeError(f"DATA_UNAVAILABLE • {self.session} • {'、'.join(reasons)}")
        return passed

    def _revenues(self, candidates):
        month = PointInTimeCalendar.get_available_revenue_month(self.session)
        history = {}
        for item in candidates:
            records = []
            for key in (item.code + item.board, item.code):
                rows = self.rev_data.get(key)
                if isinstance(rows, list):
                    records.extend(rows)
            history[item.code] = records
        for code, ym, sales, yoy in self._reports(
            "SELECT code,year_month,revenue,yoy_pct FROM monthly_revenue WHERE year_month IN (?,?)",
            (prior_month(month, 12), month),
        ):
            if code in history:
                history[code].append({"ym": ym, "revenue": sales, "yoy": yoy})
        for item in candidates:
            entries = normalize_series(history[item.code], self.session)
            item.revenue_month = month
            item.rev_yoy = entries[-1]["yoy"] if entries and entries[-1]["ym"] == month else None

    def _bars(self, symbol):
        if self.root == Path(DATA_DIR).resolve():
            from pipelines.tw_technical import fetch_ohlcv
            return fetch_ohlcv(symbol)
        # Never fall through from a selected dataset to a different workspace.
        from core.data_router import _route
        code, board, _, _ = _route(symbol)
        entry = DataRouter._read_cache(code, board, primary=True, directory=self.root / "tw_cache")
        return DataSanitizer.sanitize_ohlcv(*DataRouter._bars(entry))

    def _index_change(self, dates):
        try:
            observed, _, _, _, closes, _ = self._bars("^TWII")
            if (list(observed[-6:]) == dates and len(observed) == len(closes)
                    and all(finite(c) is not None and c > 0 for c in closes[-6:])):
                return 100 * (closes[-1] / closes[-6] - 1)
        except (RuntimeError, OSError, LookupError, TypeError, ValueError, ArithmeticError) as exc:
            logger.debug("大盤行情不足 • %s", exc)
        self._warn("大盤缺少相同的六個收盤日，五日超額報酬不計分")
        return None

    def _score_history(self, item, expected, benchmark):
        """Check sixty sessions, then retain dated prices for portfolio risk."""
        dates, op, high, low, closes, volumes = self._bars(item.code + item.board)
        if len(dates) and dates[-1] != self.session:
            raise ValueError(f"日線最後一日為 {dates[-1]}，需要 {self.session}")
        if (list(dates[-60:]) != expected
                or any(len(col) != len(dates) for col in (op, high, low, closes, volumes))):
            raise ValueError("缺少連續 60 個交易日的行情")
        for opening, h, low_price, price, volume in zip(
            op[-60:], high[-60:], low[-60:], closes[-60:], volumes[-60:], strict=True,
        ):
            if (not all(type(x) in (int, float) and math.isfinite(x) for x in (opening, h, low_price, price, volume))
                    or not 0 < low_price <= min(opening, price) <= max(opening, price) <= h
                    or not _traded_close(price, volume)):
                raise ValueError("日線量價無效")
        if item.data_date != expected[-1] or not math.isclose(item.close, closes[-1], rel_tol=1e-7):
            raise ValueError("日線收盤與行情快照不同")
        # Some providers report regular-session volume only. Compare five
        # same-provider sessions and never divide a snapshot by a provider mean.
        item.ma20 = sum(closes[-20:]) / 20
        item.ma60 = sum(closes[-60:]) / 60
        item.vol_ratio_5d = volumes[-1] * 5 / sum(volumes[-6:-1])
        ret = 100 * (closes[-1] / closes[-6] - 1)
        item.rs_5d = ret - benchmark if benchmark is not None else None
        item.returns = {dates[i]: closes[i] / closes[i-1] - 1 for i in range(-40, 0)}

        # Scale the 110 possible points to 100. Unknown inputs cannot improve the score.
        trend = (15 + 15 * (item.ma20 >= item.ma60)) if item.close >= item.ma20 else 0
        volume = min(max((item.vol_ratio_5d - .8) * 15, 0), 25)
        rs = min(max(item.rs_5d * 2, 0), 20) if item.rs_5d is not None else 0
        sales, flow = item.rev_yoy, item.inst_5d_lots
        growth = 0 if sales is None or sales <= 0 else 20 if sales >= 25 else 15 if sales >= 15 else 8
        demand = 0 if flow is None or flow <= 0 else 15 if flow > 500 else 8
        item.factor_points = (trend, volume, rs if benchmark is not None else None,
                              growth if sales is not None else None, demand if flow is not None else None)
        item.alpha_score, item.measured_points = factor_totals(item.factor_points)
        item.tier_tag = "T3"
        return item

    def tier3_alpha_momentum_trigger(self, candidates: List[FunnelCandidate],
                                     target_count: int = 40, max_workers: int = 12) -> List[FunnelCandidate]:
        try:
            flows = five_day_totals(self.database, self.session)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self._warn(f"法人資料不可用 • {exc}")
            flows = {}
        if not candidates:
            return []
        if type(target_count) is not int or target_count <= 0:
            raise ValueError("候選數必須為正整數")
        self._revenues(candidates)
        for item in candidates:
            item.inst_5d_lots = flows.get(item.code)
            item.rejection_reason = ""
            item.ma20 = item.ma60 = item.vol_ratio_5d = item.rs_5d = None
            item.returns = {}
            item.alpha_score = item.measured_points = 0
            item.factor_points = ()
        expected = _dates_ending(self.session, 60)
        index_change = self._index_change(expected[-6:])

        def evaluate(item):
            try:
                if not ordinary_share(item.code) or item.board not in (".TW", ".TWO"):
                    raise ValueError("代號或掛牌市場不明")
                return self._score_history(item, expected, index_change)
            except (OSError, RuntimeError, ValueError, LookupError, ArithmeticError, TypeError) as exc:
                item.reject(f"量價證據不足 • {exc}")
                return None

        # The two shortlists bound provider calls. Retain complete coverage
        # of a small requested universe, even if no change field was reported.
        def turnover(c):
            return c.trade_value / 1e8 if c.trade_value_basis == "exchange" and c.trade_value else 0

        def momentum(c):
            change = max(-5, min(10, c.change_pct)) * 4 if c.change_pct is not None else 0
            return change + min(turnover(c), 25) + (15 if c.rev_yoy is not None and c.rev_yoy >= 15 else 0)

        def fundamental(c):
            return (min(max(c.rev_yoy or 0, 0), 100) / 2
                    + min(max(c.inst_5d_lots or 0, 0) / 100, 30) + min(turnover(c), 20))

        shortlist = sorted(candidates, key=lambda x: (-momentum(x), -x.shares, x.code))[:max(target_count, 80)]
        shortlist += sorted(candidates, key=lambda x: (-fundamental(x), -x.shares, x.code))[:max(target_count, 40)]
        pool = {x.code: x for x in shortlist}
        if _offline():
            # Disk lookups have no remote cost. Do not preselect away the
            # only cached histories in a sparse or historical installation.
            pool = {x.code: x for x in candidates}
        else:
            self.exclusions.update({x.code: "未進入量價評估名單" for x in candidates if x.code not in pool})
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            evaluated = [x for x in executor.map(evaluate, pool.values()) if x is not None]
        self.exclusions.update({c.code: c.rejection_reason for c in pool.values() if c.rejection_reason})
        if not evaluated:
            reasons = "、".join(f"{item.code} {item.rejection_reason}" for item in list(pool.values())[:4])
            raise RuntimeError(f"DATA_UNAVAILABLE • {self.session} 無法核對日線 • {reasons}")
        eligible = sorted((x for x in evaluated if x.close >= x.ma20 and x.alpha_score >= MOMENTUM_MIN),
                          key=lambda x: (-x.alpha_score, x.code))
        lowbase = self._select_lowbase_reversal(evaluated)
        finalists = eligible[:target_count] + lowbase
        selected = {x.code for x in finalists}
        for item in evaluated:
            if item.code not in selected:
                if item.close < item.ma20:
                    item.reject(f"收盤 {item.close:,.2f} 低於 MA20 {item.ma20:,.2f}，未入選低基期觀察")
                elif item.alpha_score < MOMENTUM_MIN:
                    item.reject(f"動能 {item.alpha_score:.1f}/100 低於 {MOMENTUM_MIN:g} 分門檻")
                else:
                    item.reject("未進入動能排名")
                self.exclusions[item.code] = item.rejection_reason
        print(f"[3 動能] 評估 {len(evaluated)}/{len(pool)} 檔 • 候選 {len(finalists)} 檔，"
              f"含低基期觀察 {len(lowbase)} 檔")
        return finalists

    LOWBASE_MIN_ALPHA = 50.0

    def _select_lowbase_reversal(self, evaluated: List[FunnelCandidate]) -> List[FunnelCandidate]:
        """從已評估候選中選出低基期反轉觀察名單 (就地標記 track_type/tier_tag)。

        條件 (全部滿足):
          1. 收盤價嚴格低於 MA20 (在 MA20 上方者一律走常規 gate，不重複入選)
          2. alpha_score >= LOWBASE_MIN_ALPHA (預設 50)
          3. 月營收 YoY > 0
        開關: REVERSAL_CHANNEL (預設 1=開)；上限: REVERSAL_CHANNEL_CAP (預設 10)。
        """
        if str(os.environ.get("REVERSAL_CHANNEL", "1")).strip().lower() in ("0", "false", "off", "no"):
            return []
        try:
            cap = int(str(os.environ.get("REVERSAL_CHANNEL_CAP", "10")).strip())
        except (TypeError, ValueError):
            cap = 10
        if cap <= 0:
            return []

        picked: List[FunnelCandidate] = []
        for item in evaluated:
            if item.ma20 is None or item.close is None:
                continue
            if item.close >= item.ma20:
                continue
            if item.alpha_score < self.LOWBASE_MIN_ALPHA:
                continue
            if not (item.rev_yoy and item.rev_yoy > 0.0):
                continue
            item.track_type = "LOWBASE"
            item.tier_tag = "T3_LOWBASE"
            picked.append(item)
        picked.sort(key=lambda x: (-x.alpha_score, x.code))
        return picked[:cap]

    @staticmethod
    def _hold(item, reason):
        from core.decision_policy import withhold_scan_entry
        card = withhold_scan_entry(item.decision_card, reason)
        item.portfolio_weight_pct = None
        if item.track_type != "LOWBASE":
            item.track_type = card.raw_data["plan_status"]
        card.raw_data["track_type"] = item.track_type
        item.reject(reason)
        return item

    @staticmethod
    def _sort(item):
        score = finite(item.decision_card.confidence)
        return (item.track_type != "ACTIVE", -(score if score is not None else -1), -item.alpha_score, item.code)

    def _analyze(self, item):
        if self.root != Path(DATA_DIR).resolve():
            raise RuntimeError("決策引擎與選取的資料目錄不一致")
        return UnifiedAssetEngine(code=item.code + item.board, market=MarketType.TW_STOCK).analyze()

    def _drill_candidate(self, item):
        from core.decision_policy import scan_rejection
        from core.sanity_arbitration import SanityArbitrationGateway

        try:
            card = self._analyze(item)
            if card is None:
                raise ValueError("無法建立決策卡")
            raw = card.raw_data
            parts = card.symbol.split(maxsplit=1)
            if (not parts or parts[0] != item.code or card.market != MarketType.TW_STOCK
                    or raw.get("board") != item.board or raw.get("data_date") != item.data_date
                    or item.data_date != self.session or item.board not in (".TW", ".TWO")
                    or not math.isclose(card.price, item.close, rel_tol=1e-7)
                    or type(card.confidence) not in (float, int) or not 0 <= card.confidence <= 100):
                raise ValueError("代號、掛牌市場、行情日期、收盤價或研究分數未通過核對")
            item.decision_card = card
            item.portfolio_weight_pct = None
            item.name = raw.get("stock_name") or (parts[1] if len(parts) > 1 else item.name)
            item.tier_tag = "T4"
            raw["funnel"] = {
                "as_of": item.data_date, "momentum_score": item.alpha_score,
                "observed_points": item.measured_points, "possible_points": 110,
                "points": list(item.factor_points) if item.factor_points else None,
                "rs_vs_taiex_5d_pp": item.rs_5d, "volume_to_prior_5d": item.vol_ratio_5d,
                "ma20": item.ma20, "ma60": item.ma60, "inst_5d_lots": item.inst_5d_lots,
                "eps": item.eps_latest, "eps_period": item.eps_period, "eps_basis": item.eps_basis,
                "revenue_month": item.revenue_month, "revenue_yoy_pct": item.rev_yoy,
                "traded_shares": item.shares, "turnover_basis": item.trade_value_basis,
                "turnover_twd": item.trade_value if item.trade_value_basis == "exchange" else None,
            }
            if item.track_type == "LOWBASE":
                raw["lowbase_reversal"] = True
                return self._hold(item, "低基期反轉只供觀察")
            if FROZEN_DEMO:
                return self._hold(item, "歷史示範只供觀察")
            try:
                approved = SanityArbitrationGateway.arbitrate(card)
                if approved is not card:
                    return self._hold(item, "無法核對仲裁結果")
                refusal = scan_rejection(card, last_closed_session(), code=item.code)
            except Exception as exc:
                return self._hold(item, f"風險檢查失敗（{type(exc).__name__}）")
            if refusal:
                return self._hold(item, refusal)
            item.track_type = raw["track_type"] = "ACTIVE"
            return item
        except Exception as exc:
            # A broken observation must be distinguishable from a neutral verdict.
            item.decision_card = None
            item.reject(f"決策資料不可用 • {type(exc).__name__} • {exc}")
            logger.warning("%s %s", item.code, item.rejection_reason)
            return None

    def tier4_deep_unified_drilling(self, finalists: List[FunnelCandidate], top_k: int = 5,
                                    drill_limit: int = 35) -> List[FunnelCandidate]:
        from core.concentration_guard import enforce_twse_sector_limit

        if not finalists:
            return []
        if len({x.code for x in finalists}) != len(finalists):
            raise ValueError("重複的候選代號")
        pool = finalists[:max(top_k, drill_limit)]
        self.exclusions.update({x.code: "超過深度分析名額" for x in finalists[len(pool):]})
        with ThreadPoolExecutor(max_workers=4) as executor:
            assessed = [x for x in executor.map(self._drill_candidate, pool) if x is not None]
        self.exclusions.update({x.code: x.rejection_reason for x in pool if x.decision_card is None})
        if not assessed:
            raise RuntimeError(f"DATA_UNAVAILABLE • {len(pool)} 檔決策卡全數無法核對 • {pool[0].rejection_reason}")

        active = sorted((x for x in assessed if x.track_type == "ACTIVE"), key=self._sort)
        if active:
            try:
                allowed, _, _ = enforce_twse_sector_limit(active)
                for item in active:
                    if not any(x is item for x in allowed):
                        self._hold(item, "同產業名額已滿")
            except Exception as exc:
                for item in active:
                    self._hold(item, f"產業集中度無法核對（{type(exc).__name__}）")

        ranked = sorted(assessed, key=self._sort)
        chosen = ranked[:top_k]
        self.exclusions.update({x.code: "未進入最終排名" for x in ranked[top_k:]})
        permitted = [x for x in chosen if x.track_type == "ACTIVE"]
        if permitted:
            observations, scale = self._phase8_cvar_audit(permitted)
            if scale > 0:
                self._phase9_black_litterman(permitted, observations, cvar_scale_factor=scale)
            self._limit_positions(permitted, scale)
        print(f"[4 決策] 核對 {len(assessed)}/{len(pool)} 檔 • 輸出 {len(chosen)} 檔，"
              f"其中通過風控 {sum(x.track_type == 'ACTIVE' for x in chosen)} 檔")
        return sorted(chosen, key=self._sort)

    @staticmethod
    def _limit_positions(items, scale):
        """Never increase a limit to exhaust cash after risk or capacity checks."""
        from core.decision_policy import scan_rejection
        total = sum(x.decision_card.raw_data["plan"]["max_allocation_pct"] for x in items)
        factor = min(1., 100. / total) * scale if total > 0 else 0.
        for item in items:
            card = item.decision_card
            plan = card.raw_data["plan"]
            ceiling = plan["max_allocation_pct"] * factor
            if item.portfolio_weight_pct is not None:
                ceiling = min(ceiling, item.portfolio_weight_pct)
            ceiling = math.floor(ceiling * 100) / 100
            if not ceiling:
                InstitutionalFunnelScreener._hold(item, "組合風控未核准新增部位")
                continue
            plan["account_risk_pct"] *= ceiling / plan["max_allocation_pct"]
            plan["max_allocation_pct"] = ceiling
            card.position_advice = card.raw_data["position_sizing"] = f"模擬部位上限 {ceiling:.2f}%"
            if item.portfolio_weight_pct is not None:
                item.portfolio_weight_pct = card.raw_data["portfolio_weight_pct"] = ceiling
            refusal = scan_rejection(card, last_closed_session(), code=item.code)
            if refusal:
                InstitutionalFunnelScreener._hold(item, refusal)

    def _phase8_cvar_audit(self, top_picks):
        """Aligned, measured daily price returns. Audit at the plan limits."""
        from core.tail_risk_allocator import TailRiskAllocator

        try:
            days = _dates_ending(self.session, 40)
            observed, weights = {}, {}
            for item in top_picks:
                values = [item.returns[day] for day in days]
                if any(type(x) not in (float, int) or not math.isfinite(x) or x <= -1 for x in values):
                    raise ValueError("報酬資料不完整")
                observed[item.code] = values
                weights[item.code] = item.decision_card.raw_data["plan"]["max_allocation_pct"] / 100
            audit = TailRiskAllocator.audit_portfolio_tail_risk(observed, weights=weights, max_portfolio_cvar_daily=.025)
            scale = finite(audit.get("scale_factor"))
            loss = finite(audit.get("portfolio_cvar_95_pct"))
            if loss is None or loss < 0 or scale is None or not 0 <= scale <= 1:
                raise ValueError("尾部風險無法核對")
            if loss > 2.5:
                scale = min(scale, 2.5 / loss)
            for item in top_picks:
                card = item.decision_card
                card.cvar_scale = scale
                card.raw_data["portfolio_tail_risk"] = {
                    "basis": "normalized_plan_limits", "from": days[0], "to": days[-1],
                    "observations": len(days), "daily_cvar_95_pct": loss, "scale_factor": scale,
                }
            return observed, scale
        except Exception as exc:
            self._warn(f"無法確認組合風險，新增部位上限為零 • {exc}")
            return {}, 0.

    def _get_real_daily_rets(self, symbol, lookback=40):
        """Require the same dated observation grid as the rest of the portfolio."""
        try:
            dates, _, _, _, closes, _ = self._bars(symbol)
            if list(dates[-lookback-1:]) != _dates_ending(self.session, lookback+1):
                return None
            values = closes[-lookback-1:]
            if len(values) != lookback + 1 or any(finite(v) is None or v <= 0 for v in values):
                return None
            return [b / a - 1 for a, b in zip(values, values[1:])]
        except (OSError, LookupError, ValueError, TypeError, RuntimeError, ArithmeticError):
            return None

    def _phase9_black_litterman(self, top_picks, real_rets, cvar_scale_factor=1.0):
        """Optional model weights, never a substitute for the individual risk plan."""
        from core.institutional_cost_engine import get_total_shares_from_tdcc
        from core.portfolio_optimizer import BlackLittermanOptimizer
        from core.trading_constants import MAX_SINGLE_POSITION_PCT

        if len(top_picks) < 2 or not 0 <= cvar_scale_factor <= 1:
            return
        eligible, returns, caps, scores, bounds = [], [], [], [], []
        try:
            for item in top_picks:
                card = item.decision_card
                if card is None or item.track_type != "ACTIVE":
                    continue
                data = real_rets.get(item.code)
                if not data:
                    continue
                cutoff = getattr(item, "data_date", None)
                lots = get_total_shares_from_tdcc(item.code, **({"as_of": cutoff} if cutoff else {}))
                if (finite(lots) is None or lots <= 0 or finite(item.close) is None or item.close <= 0
                        or len(data) < 20 or finite(card.confidence) is None or not 0 <= card.confidence <= 100
                        or any(finite(r) is None or r <= -1 for r in data)):
                    continue
                cap = MAX_SINGLE_POSITION_PCT
                if isinstance(card.raw_data, dict):
                    plan = card.raw_data.get("plan") or {}
                    if plan.get("entry_allowed") is not True or finite(plan.get("max_allocation_pct")) is None:
                        continue
                    cap = min(cap, plan["max_allocation_pct"] / 100)
                if cap <= 0:
                    continue
                eligible.append(item)
                returns.append(data)
                caps.append(lots * 1000 * item.close)
                scores.append(card.confidence)
                bounds.append((0., cap))
            if len(eligible) < 2 or len({len(x) for x in returns}) != 1:
                return
            symbols = [x.code for x in eligible]
            optimizer = BlackLittermanOptimizer(
                symbols=symbols, historical_returns=returns, market_caps=caps,
                confidence_scores=scores, risk_free_rate=RISK_FREE_RATE, asset_bounds=bounds,
            )
            allocation = optimizer.optimize(objective="MAX_SHARPE", max_single_weight=MAX_SINGLE_POSITION_PCT)
            weights = allocation.weights
            if (allocation.symbols != symbols or len(weights) != len(eligible)
                    or any(finite(w) is None or w < 0 for w in weights) or sum(weights) > 1 + 1e-7):
                raise ValueError("最佳化結果無法核對")
            for item, w, (_, cap) in zip(eligible, weights, bounds, strict=True):
                item.portfolio_weight_pct = math.floor(min(w, cap) * cvar_scale_factor * 10000) / 100
        except Exception as exc:
            logger.warning("未產出 Black-Litterman 權重 • %s", exc)


    def run_funnel(self, target_tier3: int = 40, top_k: int = 5, drill_limit: int = 35,
                   *, codes=None) -> Dict[str, Any]:
        if any(type(n) is not int or n <= 0 for n in (target_tier3, top_k, drill_limit)):
            raise ValueError("各階段名額必須為正整數")
        start = time.monotonic()
        self.exclusions.clear()
        self.warnings.clear()
        requested = None
        if codes is not None:
            parts = codes.split(",") if isinstance(codes, str) else codes
            requested = list(dict.fromkeys(str(c).strip() for c in parts))
            if not requested or not all(ordinary_share(c) for c in requested):
                raise ValueError("漏斗模式限四位普通股代號（1 至 8 開頭），ETF 請用 analyze")
        print("台股普通股篩選 • " + ("指定 " + "、".join(requested) if requested else "可取得的上市櫃行情"))
        quotes = self.tier1_full_market_universe()
        if requested is not None:
            self.exclusions = {k: v for k, v in self.exclusions.items() if k in requested}
            for code in requested:
                if code not in quotes:
                    self.exclusions.setdefault(code, "缺少有效報價")
            quotes = {code: quotes[code] for code in requested if code in quotes}
        if not quotes:
            raise RuntimeError(f"DATA_UNAVAILABLE • {self.session} 查無可用普通股報價")
        print(f"[1 行情] {self.session} • 範圍內有 {len(quotes)} 檔普通股，"
              f"符合日期 {sum(c.data_date == self.session for c in quotes.values())} 檔")
        screened = self.tier2_liquidity_and_solvency_filter(quotes)
        momentum = self.tier3_alpha_momentum_trigger(screened, target_count=max(target_tier3, top_k))
        picks = self.tier4_deep_unified_drilling(momentum, top_k=top_k, drill_limit=drill_limit)
        if requested is not None:
            for code in requested:
                if code in self.exclusions:
                    print(f"  {code}  {self.exclusions[code]}")
        print(f"{self.session} • 報價 {len(quotes)} → 財務與流動性 {len(screened)}"
              f" → 動能 {len(momentum)} → 決策卡 {len(picks)}")
        return {
            "as_of": self.session, "requested": requested, "tier1_total": len(quotes),
            "excluded_evidence": excluded_evidence(quotes, self.exclusions, requested),
            "momentum_min": MOMENTUM_MIN,
            "tier2_total": len(screened), "tier3_total": len(momentum), "tier4_total": len(picks),
            "lowbase_total": sum(p.track_type == "LOWBASE" for p in picks),
            "active_total": sum(p.track_type == "ACTIVE" for p in picks),
            "total_elapsed_s": round(time.monotonic() - start, 2), "top_picks": picks,
            "exclusions": dict(self.exclusions), "warnings": self.warnings.copy(),
        }


if __name__ == "__main__":
    InstitutionalFunnelScreener().run_funnel()
