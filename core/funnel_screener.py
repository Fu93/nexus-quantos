"""Screen ordinary TW shares with dated inputs and explicit exclusions.

A missing mandatory input cannot qualify a security. Optional factors only
add points when observed. All price, filing and investor windows end on the
same completed exchange session, including when replaying a frozen snapshot.
"""

import csv
from concurrent.futures import ThreadPoolExecutor, as_completed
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
from typing import Any, Dict, List, Optional, Tuple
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
            day = db.execute("SELECT MAX(date) FROM daily_quotes WHERE date<=?", (self.session,)).fetchone()[0]
            if not day or not is_trading_day(date.fromisoformat(day)):
                return {}
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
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
            boards = {b for b in (meta.get("board"), venues.get(code)) if b in (".TW", ".TWO")}
            if not boards:
                boards = {"." + ext for ext in ("TW", "TWO") if f"{code}_{ext}.json" in filenames}
            stocks[code] = FunnelCandidate(
                code, str(meta.get("name") or code), boards.pop() if len(boards) == 1 else "",
                close, None, shares, close * shares, tier_tag="T1_DB_REAL", data_date=day,
                trade_value_basis="close_x_shares", volume_verified=verified,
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
        print(f"[1 行情] {self.session} • 可讀取 {len(stocks)} 檔普通股，"
              f"當日有日期的報價 {sum(c.data_date == self.session for c in stocks.values())} 檔")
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
        item.measured_points = 55 + 20 * (benchmark is not None) + 20 * (sales is not None) + 15 * (flow is not None)
        item.alpha_score = round((trend + volume + rs + growth + demand) * 100 / 110, 1)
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
            reason = next(iter(pool.values())).rejection_reason
            raise RuntimeError(f"DATA_UNAVAILABLE • {self.session} 無法核對日線 • {reason}")
        eligible = sorted((x for x in evaluated if x.close >= x.ma20 and x.alpha_score >= 40),
                          key=lambda x: (-x.alpha_score, x.code))
        lowbase = self._select_lowbase_reversal(evaluated)
        finalists = eligible[:target_count] + lowbase
        selected = {x.code for x in finalists}
        for item in evaluated:
            if item.code not in selected:
                item.reject("量價分數、趨勢或排名未達門檻")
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
          3. 月營收 YoY > 0 (實證唯一穩定正 edge 的必要條件)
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

    # ==========================================
    # Tier 4: UnifiedAssetEngine 深度微觀決策 (最終 3~8 檔雙軌配置)
    # ==========================================
    def tier4_deep_unified_drilling(
        self,
        finalists: List[FunnelCandidate],
        top_k: int = 5,
        drill_limit: int = 35
    ) -> List[FunnelCandidate]:
        # 深度鑽探候選池規模擴展至 drill_limit (預設 35 檔，確保雙軌有足夠標的收斂)
        drill_count = min(len(finalists), max(top_k * 7, drill_limit))
        drill_pool = finalists[:drill_count]
        # 低基期反轉候選位於 finalists 尾段，明確併入鑽探池 (不受 drill_count 截斷影響)
        _drilled_codes = {c.code for c in drill_pool}
        for _cand in finalists:
            if getattr(_cand, 'track_type', 'ACTIVE') == "LOWBASE" and _cand.code not in _drilled_codes:
                drill_pool.append(_cand)
                _drilled_codes.add(_cand.code)
        print(f"[Tier 4 深度決策鑽探] 對前 {len(drill_pool)} 檔核心候選 (母池 {len(finalists)} 檔) 啟動多執行緒五大支柱與微觀結構審計...")
        t0 = time.time()
        actionable_setups: List[FunnelCandidate] = []

        # 校準版部位建議 (POSITION_ADVICE 總開關，預設開): 依 data/prediction_ledger.json
        # 已結算 T+5 樣本把信心分校準為 P(win) 後填入 card.position_advice；
        # 樣本 n < 100 時誠實輸出「樣本不足，維持基礎倉位 0.75%」。
        advisor = None
        if str(os.environ.get("POSITION_ADVICE", "1")).strip().lower() not in ("0", "false", "off", "no"):
            try:
                from core.position_advice import get_advisor
                advisor = get_advisor()
            except Exception as e_pa:
                print(f"  [WARN] 部位建議校準器載入失敗: {e_pa}")

        def _drill_candidate(candidate: FunnelCandidate) -> Optional[FunnelCandidate]:
            try:
                engine = UnifiedAssetEngine(code=candidate.code, market=MarketType.TW_STOCK)
                card = engine.analyze()
                if card:
                    candidate.decision_card = card
                    if getattr(card, 'price', None) and card.price > 0:
                        candidate.close = card.price
                    if getattr(card, 'symbol', None) and " " in card.symbol:
                        sym_parts = card.symbol.split(" ", 1)
                        if len(sym_parts) > 1 and sym_parts[1].strip():
                            candidate.name = sym_parts[1].strip()
                    # 低基期反轉觀察標記: 行動語句明確標示「低基期反轉觀察」，
                    # 後續分類不參與 ACTIVE/DEFENSIVE 常規名額競爭
                    if getattr(candidate, 'track_type', 'ACTIVE') == "LOWBASE" and "低基期反轉觀察" not in card.action:
                        card.action = f"低基期反轉觀察｜{card.action}"
                        if not getattr(card, 'raw_data', None):
                            card.raw_data = {}
                        card.raw_data['lowbase_reversal'] = True

                    # Ⓜ MACD 規格策略評估與掛載 (依據《MACD 技術分析與交易策略規格》)
                    try:
                        from core.macd_strategy_engine import MACDStrategyEngine
                        from core.data_provider import UnifiedDataProvider
                        kl = UnifiedDataProvider.get_kline(candidate.code, days=90)
                        if kl and len(kl.closes) >= 45:
                            ms = MACDStrategyEngine.scan_symbol(
                                kl.dates, list(kl.opens), list(kl.highs), list(kl.lows), list(kl.closes), list(kl.volumes)
                            )
                            if not getattr(card, 'raw_data', None):
                                card.raw_data = {}
                            card.raw_data['macd_strategy'] = ms
                    except Exception as e:
                        # 2026-10-18 (靜默失敗可觀測化): MACD 規格策略失敗不得靜默，
                        #   否則卡片缺少 macd_strategy 時與「未觸發」無法區分。
                        logger.warning(
                            "_drill_candidate MACD_STRATEGY_FAILED symbol=%s error=%s: %s",
                            getattr(candidate, "code", "?"), type(e).__name__, e
                        )

                    # 校準版部位建議填值 (全專案唯一寫入點；校準器異常時靜默保留空值)
                    if advisor is not None:
                        try:
                            card.position_advice = advisor.advise(card.confidence)
                        except Exception as e:
                            # 2026-10-18 (靜默失敗可觀測化): 校準器失敗時仍保留空值，
                            #   但留下 symbol 與原因 (過去註解承認靜默，無法追查)。
                            logger.warning(
                                "_drill_candidate POSITION_ADVICE_FAILED symbol=%s error=%s: %s",
                                getattr(candidate, "code", "?"), type(e).__name__, e
                            )
                    # 判斷是否為多方有效操作標的 (排除作廢過期、利多出盡主力派發、微觀毒性砸盤、融資斷頭與嚴禁追高標的)
                    plan_status = str(getattr(card, 'plan_status', '') or (card.raw_data.get('plan_status', '') if getattr(card, 'raw_data', None) else ''))
                    is_on_hold = ("ON-HOLD" in plan_status) or ("暫緩掛單" in plan_status)

                    # Fail-Closed 硬門禁: 任何過期、破位、作廢、觀望信號強制阻絕
                    is_void = any(w in card.action or w in plan_status for w in ["作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "觀望"])
                    if is_void:
                        candidate.tier_tag = "T4_VOID"
                        candidate.rejection_reason = f"[Fail-Closed] 信號作廢/過期/結構破位: {card.action}"
                        return None

                    is_rejected = is_on_hold or any(k in card.action for k in [
                        "嚴禁接盤", "嚴禁追高", "嚴防補跌", "融資全面斷頭警戒", 
                        "利多出盡防倒貨", "微觀知情高毒性砸盤", "嚴防盤口假單誘多出貨", "暫緩進場", "嚴禁逆勢摸底"
                    ])
                    # 檢查 OFI / VPIN 毒性熔斷
                    if card.order_flow_toxicity and card.order_flow_toxicity.get('is_flow_veto_triggered'):
                        is_rejected = True
                    
                    if not is_rejected and card.confidence >= 50.0:
                        candidate.tier_tag = "T4_QUALIFIED"
                        return candidate
                    elif not is_rejected:
                        # 備選觀察池
                        candidate.tier_tag = "T4_WATCH"
                        return candidate
            except Exception as e:
                print(f"  {candidate.code} 引擎分析異常: {e}")
            return None

        # 啟動多執行緒併行分析 (由4線程提速至最高12線程)
        workers = min(len(drill_pool), min(12, (os.cpu_count() or 4) * 2)) if drill_pool else 1
        with ThreadPoolExecutor(max_workers=workers) as executor:
            future_to_cand = {executor.submit(_drill_candidate, cand): cand for cand in drill_pool}
            for fut in as_completed(future_to_cand):
                res = fut.result()
                if res is not None:
                    actionable_setups.append(res)

        # 排序權重：有進場區間、Phase 7 爆發評級與高信心分優先
        def tier4_rank_key(c: FunnelCandidate):
            card = c.decision_card
            if not card:
                return (0, 0, 50.0, 1.0)
            has_entry = 1 if (card.entry_range and card.entry_range[0] > 0) else 0

            # Phase 7 優先級加權:
            sq = getattr(card, 'ttm_squeeze', None)
            sq_status = sq.get("squeeze_status") if sq else ""
            sq_bonus = 3 if sq_status == "FIRED_BULL" else (1 if sq_status == "SQUEEZE_ON" else 0)

            rm = getattr(card, 'residual_momentum', None)
            rm_bonus = 2 if (rm and rm.get("is_true_alpha")) else (1 if (rm and rm.get("residual_momentum_score", 0) > 0) else 0)

            vp = getattr(card, 'virgin_poc', None)
            vp_bonus = 1 if (vp and vp.get("magnet_target")) else 0

            wy = getattr(card, 'wyckoff', None)
            wy_phase = wy.get("current_phase") if wy else ""
            wy_bonus = 2 if wy_phase in ("PHASE_C_SPRING", "PHASE_D_SOS") else (1 if wy_phase == "PHASE_E_MARKUP" else 0)

            p8_tier = sq_bonus + rm_bonus + vp_bonus + wy_bonus
            conf = float(card.confidence or 50.0)
            rr = float(card.rr_limit or card.rr_ratio or 1.0)
            return (has_entry, p8_tier, conf, rr)

        # 實施雙軌分類 (ACTIVE 主攻標的 vs DEFENSIVE 逢低防禦標的)
        active_candidates: List[FunnelCandidate] = []
        defensive_candidates: List[FunnelCandidate] = []
        lowbase_candidates: List[FunnelCandidate] = []  # 低基期反轉觀察軌 (不占常規名額)

        from core.decision_policy import entry_blocked

        for c in actionable_setups:
            card = c.decision_card
            if not card:
                continue
            if entry_blocked(card):
                c.track_type = "INVALIDATED"
                c.tier_tag = "T4_VOID"
                continue

            # 低基期反轉觀察軌: 僅標記輸出，絕不參與 ACTIVE/DEFENSIVE 常規名額競爭
            if getattr(c, 'track_type', 'ACTIVE') == "LOWBASE":
                _plan_lb = str(getattr(card, 'plan_status', '') or (card.raw_data.get('plan_status', '') if getattr(card, 'raw_data', None) else ''))
                _void_lb = any(w in card.action or w in _plan_lb for w in ["作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "觀望"])
                if _void_lb:
                    c.track_type = "INVALIDATED"
                    c.tier_tag = "T4_VOID"
                else:
                    c.tier_tag = "T4_LOWBASE"
                    lowbase_candidates.append(c)
                continue

            # 判斷是否符合 ACTIVE (主攻核心):
            # 1. 信心分 >= 75.0
            # 2. 推薦動作為強勢買進 / 積極做多 / ACTIVE
            # 3. 無「防隔日沖開高倒貨」、「重大事件前夕觀望」、「逼近融資斷頭警戒」
            # 4. 具備明確進場區間且盈虧比 >= 1.5
            is_action_active = any(k in card.action for k in ["強勢共振買進", "積極做多", "強力買進"]) or (
                isinstance(card.raw_data, dict) and "ACTIVE" in card.raw_data.get("plan_status", "")
            )
            has_warning_action = any(k in card.action for k in [
                "防隔日沖開高倒貨", "逼近融資斷頭警戒", "重大事件前夕觀望", "暫緩進場"
            ])
            has_valid_entry = bool(card.entry_range and card.entry_range[0] > 0)
            rr_val = float(card.rr_limit or card.rr_ratio or 1.0)

            # Fail-Closed 門禁：信號作廢或無有效進場區間者，絕對禁止排入候選名單
            plan_status_str = str(getattr(card, 'plan_status', '') or (card.raw_data.get('plan_status', '') if getattr(card, 'raw_data', None) else ''))
            is_void_signal = any(w in card.action or w in plan_status_str for w in ["作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "觀望"])
            if is_void_signal or not has_valid_entry:
                c.track_type = "INVALIDATED"
                c.tier_tag = "T4_VOID"
                continue

            if card.confidence >= 75.0 and is_action_active and not has_warning_action and rr_val >= 1.5:
                c.track_type = "ACTIVE"
                c.tier_tag = "T4_ACTIVE"
                active_candidates.append(c)
            elif card.confidence >= 55.0 and has_valid_entry:
                c.track_type = "DEFENSIVE"
                c.tier_tag = "T4_DEFENSIVE"
                defensive_candidates.append(c)

        active_candidates.sort(key=tier4_rank_key, reverse=True)
        defensive_candidates.sort(key=tier4_rank_key, reverse=True)

        # 雙軌智慧平衡補齊 (Top-K Portfolio Sizing)
        # 優先排入 ACTIVE 主攻標的；若不足 top_k，由 DEFENSIVE 逢低防禦標的補齊
        combined_pool = active_candidates + defensive_candidates

        # 實施族群集中度硬性約束 (同一二級產業族群上限 max_per_sector=2)
        try:
            from core.concentration_guard import enforce_twse_sector_limit
            allowed, blocked, sector_stats = enforce_twse_sector_limit(combined_pool, max_per_sector=2)
            top_picks = allowed[:top_k]
            if blocked:
                blocked_codes = [b['code'] for b in blocked]
                print(f"  [族群集中度風控生效] 已自動熔斷轉入觀察池 {len(blocked)} 檔過度集中同業標的: {blocked_codes}")
        except Exception as e_guard:
            print(f"  [WARN] 族群集中度防禦檢驗異常: {e_guard}，回退至基礎排序")
            top_picks = combined_pool[:top_k]

        n_active = sum(1 for p in top_picks if getattr(p, 'track_type', 'ACTIVE') == "ACTIVE")
        n_defensive = sum(1 for p in top_picks if getattr(p, 'track_type', 'ACTIVE') == "DEFENSIVE")
        print(f"  [雙軌平衡配置確立] [優選] 主攻核心 (ACTIVE): {n_active} 檔 ｜ [防守][警告] 逢低防禦 (DEFENSIVE): {n_defensive} 檔 (總計入選 {len(top_picks)}/{top_k} 檔)")

        # 實施 Phase 7 Ledoit-Wolf 投資組合風險拆解
        try:
            from core.factor_risk_model import FactorRiskEngine
            asset_models = []
            eq_w = 1.0 / len(top_picks) if top_picks else 1.0
            for item in top_picks:
                asset_models.append({
                    "symbol": item.code,
                    "weight": eq_w,
                    "exposures": FactorRiskEngine.compute_asset_factor_exposures(
                        beta=1.1,
                        momentum_return_pct=item.change_pct,
                        volatility_ann_pct=25.0
                    )
                })
            port_risk = FactorRiskEngine.decompose_portfolio_risk(asset_models)
            print(f"  [Phase 7 投資組合風險審計] 預期年化總波動: {port_risk['total_portfolio_vol_ann_pct']:.1f}% "
                  f"(因子風險: {port_risk['factor_risk_pct']:.1f}% ｜ 特異Alpha: {port_risk['specific_risk_pct']:.1f}%)")
        except Exception as e:
            print(f"  [WARN] Phase 7 投資組合風險審計失敗: {e}")

        # 實施 Phase 8 CVaR (Expected Shortfall) 與組合尾部風險預算審計
        # 2026-09-27 修復: 原實作以合成週期序列 (0.001 - 0.012×(i%3==0)) 造假報酬餵入
        # 審計，改為餵「真實歷史日報酬」(K 線收盤 → 日報酬序列)；拿不到資料者明確
        # 標示「無資料」跳過，絕不造假。real_rets 快取由 Phase 9 共用 (避免重複抓 K 線)；
        # scale_factor < 1 時於 Phase 9 權重寫回時逐檔真正套用縮減。
        real_rets, cvar_scale_factor = self._phase8_cvar_audit(top_picks)

        # 實施 Phase 9 Black-Litterman 投資組合最優資產配置審計
        # 2026-09-29 修復(debug-deep8): 舊碼連呼兩次 — 目前冪等(純浪費一次優化+重抓K線),
        #   但縮放一旦改成累加式即 double-shrink, 刪除重複呼叫。
        self._phase9_black_litterman(top_picks, real_rets, cvar_scale_factor)

        # 低基期反轉觀察名單併入最終輸出尾段 (位於常規 top_k 之後，
        # 不占名額、不進行 BL 配置權重；卡片行動語句已標示「低基期反轉觀察」)
        if lowbase_candidates:
            lowbase_candidates.sort(key=tier4_rank_key, reverse=True)
            top_picks.extend(lowbase_candidates)
            print(f"  [低基期反轉觀察通道] {len(lowbase_candidates)} 檔 LOWBASE 併入輸出尾段 "
                  f"(不占常規 top_k 名額): {[c.code for c in lowbase_candidates]}")

        elapsed = time.time() - t0
        n_regular = len(top_picks) - len(lowbase_candidates)
        print(f"[Tier 4 決策收斂完成] 最終獲選 {n_regular} 檔常規高確信標的 "
              f"+ {len(lowbase_candidates)} 檔低基期反轉觀察 (耗時 {elapsed:.2f}s)")
        return top_picks

    # ==========================================
    # Phase 8/9 輔助方法 (真實資料 CVaR 審計與 BL 配置)
    # ==========================================
    def _get_real_daily_rets(self, symbol: str, lookback: int = 40) -> Optional[List[float]]:
        """由真實 K 線收盤價計算日報酬序列 (供 CVaR 審計與 BL 共變異矩陣使用)。

        資料來源: tw_technical 三級路由 (官方端點 → Yahoo 退避 → 本地快取)。
        不足 11 根 (無法支撐 95% CVaR 尾部統計最低樣本) 或抓取失敗一律回傳 None，
        由呼叫端誠實標示「無資料」，絕不以合成序列替代。
        """
        try:
            import tw_technical as ta
            _d, _o, _h, _l, c_hist, _v = ta.fetch_ohlcv(symbol, range_="3mo")
            c_clean = ta.clean(c_hist)
            if len(c_clean) < 11:
                return None
            return [(c_clean[i] - c_clean[i - 1]) / (c_clean[i - 1] + 1e-9)
                    for i in range(1, len(c_clean))][-lookback:]
        except Exception:
            return None

    def _phase8_cvar_audit(self, top_picks: List[FunnelCandidate]) -> Tuple[Dict[str, List[float]], float]:
        """Phase 8: 以真實歷史日報酬執行組合尾部 CVaR 硬約束審計。

        回傳 (真實日報酬快取 {code: [日報酬...]} 供 Phase 9 共用, 組合層縮放乘數)。
        乘數 < 1.0 表示組合 CVaR 擊穿 2.5% 日預算，Phase 9 寫回權重時將
        逐檔乘上該乘數真正縮減曝險 (差額留存現金緩衝)，並寫入 DecisionCard。
        """
        real_rets: Dict[str, List[float]] = {}
        for item in top_picks:
            rets = self._get_real_daily_rets(item.code + item.board)
            if rets:
                real_rets[item.code] = rets

        scale_factor = 1.0
        try:
            from core.tail_risk_allocator import TailRiskAllocator
            if not real_rets:
                print("  [WARN] Phase 8 組合尾部 CVaR 審計: 全部標的皆無真實歷史日報酬資料，"
                      "審計跳過 (標示『無資料』，不使用合成報酬造假)")
            else:
                tail_audit = TailRiskAllocator.audit_portfolio_tail_risk(real_rets, max_portfolio_cvar_daily=0.025)
                scale_factor = float(tail_audit.get('scale_factor', 1.0) or 1.0)
                n_no_data = len(top_picks) - len(real_rets)
                print(f"  [Phase 8 組合極端尾部 CVaR 審計] 組合單日 95% CVaR: {tail_audit['portfolio_cvar_95_pct']:.2f}% "
                      f"(上限 2.50% ｜ 合規: {tail_audit['is_compliant']} ｜ 縮放乘數: {scale_factor:.2f}x ｜ "
                      f"真實資料標的: {len(real_rets)}/{len(top_picks)})"
                      + (f" ｜ 無資料跳過: {n_no_data} 檔" if n_no_data > 0 else ""))
        except Exception as e:
            print(f"  [WARN] Phase 8 CVaR 尾部風險審計異常 ({type(e).__name__}): {e}")

        # 寫回每檔 DecisionCard: 有真實資料者記錄審計結果與乘數；無資料者誠實標示 NO_DATA
        for item in top_picks:
            card = item.decision_card
            if not card:
                continue
            if item.code in real_rets:
                card.cvar_scale = scale_factor if scale_factor < 1.0 else 1.0
                card.cvar_risk = {
                    "status": "OK",
                    "source": "real_daily_returns",
                    "observations": len(real_rets[item.code]),
                    "portfolio_scale_factor": scale_factor,
                    "applied": bool(scale_factor < 1.0),
                    "verdict": (f"真實日報酬 CVaR 審計擊穿預算，曝險按乘數 {scale_factor:.2f}x 縮減"
                                if scale_factor < 1.0 else "真實日報酬 CVaR 審計合規，無需縮減")
                }
            else:
                card.cvar_scale = None
                card.cvar_risk = {
                    "status": "NO_DATA",
                    "source": "real_daily_returns",
                    "observations": 0,
                    "verdict": "無真實歷史日報酬資料，CVaR 審計跳過 (未使用合成資料)"
                }
        return real_rets, scale_factor

    def _phase9_black_litterman(
        self,
        top_picks: List[FunnelCandidate],
        real_rets: Dict[str, List[float]],
        cvar_scale_factor: float = 1.0
    ) -> None:
        """Phase 9: Black-Litterman 投資組合最優資產配置 (含權重寫回)。

        2026-09-27 修復:
        1. optimize() 呼叫對齊 core/portfolio_optimizer.py 真實簽名
           (objective='MAX_SHARPE', max_single_weight=0.60, **kwargs)；
           舊呼叫傳入的 portfolio_capital / benchmark_returns / regime_str
           均為不存在而被靜默忽略的參數 (含為此抓取 0050.TW 與 regime 判定的
           死碼)，一併移除。
        2. 例外 WARN 升級為含異常型別與內容的具體 log。
        3. 權重寫回真正生效 (原 :683-690 死碼接活)，並套用 Phase 8 CVaR
           縮減乘數 (card.cvar_scale < 1 時逐檔縮減，差額留存現金)。
        """
        if len(top_picks) < 2:
            return
        try:
            from core.portfolio_optimizer import BlackLittermanOptimizer
            from core.institutional_cost_engine import get_total_shares_from_tdcc

            # 2026-10-11 修復(不變量 5 — 數據真實性 / 合成冒充實證): 舊碼對「無真實日報酬」的
            #   標的灌入常數序列 [0.001]*20，並對「無真實市值」者偽造 10 元價格 × 1 億股。
            #   常數序列變異數為 0 → 共變異矩陣退化、BL 權重失真；偽造市值直接扭曲市場均衡先驗。
            #   這些權重會寫回 decision card 供實盤部位大小使用，屬「合成值驅動實盤」。
            #   改為：缺任一真實輸入的標的一律自優化中剔除（誠實降級），絕不以人造值灌入矩陣。
            eligible: List[FunnelCandidate] = []
            rets_matrix: List[List[float]] = []
            caps: List[float] = []
            excluded: List[str] = []
            for item in top_picks:
                r_series = real_rets.get(item.code) or self._get_real_daily_rets(item.code + item.board)
                s_tot = get_total_shares_from_tdcc(item.code)
                px = float(item.close) if item.close and item.close > 0 else 0.0
                if not r_series or not s_tot or s_tot <= 0 or px <= 0:
                    excluded.append(item.code)
                    continue
                real_shares = s_tot * 1000  # get_total_shares_from_tdcc always returns lots
                eligible.append(item)
                rets_matrix.append(list(r_series))
                caps.append(float(px * real_shares))

            if excluded:
                print(f"  [WARN] BL 投組優化: {', '.join(excluded)} 缺真實日報酬或真實市值 → 已剔除"
                      f"(不以人造中性序列/偽造市值灌入共變異矩陣)")
            if len(eligible) < 2:
                print("  [WARN] BL 有效標的不足 2 檔 → 跳過投組優化，權重維持原值(不偽造)")
                return

            symbols = [item.code for item in eligible]
            conf_scores = [float(item.decision_card.confidence) if (item.decision_card and item.decision_card.confidence) else 65.0 for item in eligible]

            bl_opt = BlackLittermanOptimizer(
                symbols=symbols,
                historical_returns=rets_matrix,
                market_caps=caps,
                confidence_scores=conf_scores,
                track_types=[getattr(item, 'track_type', 'ACTIVE') for item in eligible],
                risk_free_rate=RISK_FREE_RATE  # 與 core.macro_params 同源（可經 MACRO_RF 環境變數覆寫）
            )
            bl_res = bl_opt.optimize(objective='MAX_SHARPE')

            print(f"  [Phase 9 Black-Litterman 最優資產配置] 預期年化回報: {bl_res.expected_portfolio_return:.1f}% ｜ "
                  f"組合夏普: {bl_res.expected_sharpe_ratio:.2f} ｜ HHI集中度: {bl_res.herfindahl_index:.3f}")
            alloc_strs = [f"{s} ({getattr(item, 'track_type', 'ACTIVE')}): {w*100:.1f}%" for s, item, w in zip(symbols, eligible, bl_res.weights)]
            if getattr(bl_res, 'cash_weight', 0.0) > 0.001:
                alloc_strs.append(f"CASH (無風險現金緩衝): {bl_res.cash_weight*100:.1f}%")
            print(f"    ↳ 建議開倉資金權重分配: {' ｜ '.join(alloc_strs)}")

            # 宏觀避險 Overlay (真實欄位 PortfolioOptimizationResult.hedging_overlay，
            # 未傳入時為 None；以 isinstance 防禦非預期型別)
            hdg = getattr(bl_res, 'hedging_overlay', None)
            if isinstance(hdg, dict) and hdg.get('is_hedging_active'):
                print(f"    [防守]【系統性宏觀期貨避險 Overlay】{hdg.get('verdict')}")
                taifex = hdg.get('taifex_overlay')
                if taifex:
                    print(f"       ↳ {taifex.get('narrative')}")

            # 權重寫回 (原死碼接活): 逐檔套用 CVaR 縮減乘數後寫回 candidate 與 decision card
            # 2026-10-11: 僅對實際納入優化的 eligible 標的寫回，避免索引錯位。
            for idx_item, item in enumerate(eligible):
                card = item.decision_card
                cvar_scale = float(getattr(card, 'cvar_scale', None) or 1.0) if card else 1.0
                w_raw_pct = round(bl_res.weights[idx_item] * 100.0, 1)
                w_final_pct = round(w_raw_pct * cvar_scale, 1)
                item.portfolio_weight_pct = w_final_pct
                if card:
                    if not getattr(card, 'raw_data', None):
                        card.raw_data = {}
                    card.raw_data['bl_weight_raw_pct'] = w_raw_pct
                    card.raw_data['portfolio_weight_pct'] = w_final_pct
                    card.raw_data['cvar_scale'] = cvar_scale
                    card.raw_data['track_type'] = getattr(item, 'track_type', 'ACTIVE')

            if cvar_scale_factor < 1.0:
                print(f"    ↳ [Phase 8 聯動] CVaR 尾部風險預算縮減已套用: 各檔權重 ×{cvar_scale_factor:.2f} "
                      f"(總曝險 {cvar_scale_factor*100:.1f}%，餘額留存現金緩衝)")
        except Exception as e_bl:
            # WARN 升級: 含異常型別與內容的具體 log，不再靜默吞掉
            print(f"  [WARN] Black-Litterman 投組優化異常 ({type(e_bl).__name__}): {e_bl}")


    # ==========================================
    # 全流程執行器
    # ==========================================
    def run_funnel(self, target_tier3: int = 40, top_k: int = 5, drill_limit: int = 35) -> Dict[str, Any]:
        start_time = time.time()
        print("═" * 70)
        print("  [機構級全市場漏斗式篩選系統] (Institutional Funnel Screener v1.0)")
        print("  全市場 1,900+ 檔上市櫃 -> 流動性體質濾網 -> 核心 Alpha 觸發 -> 微觀結構決策")
        print("═" * 70)

        # 1. Tier 1 全市場海選
        u = self.tier1_full_market_universe()
        t1_count = len(u)

        # 2. Tier 2 流動性與償債能力
        t2_candidates = self.tier2_liquidity_and_solvency_filter(u)
        t2_count = len(t2_candidates)

        # 3. Tier 3 核心 Alpha 觸發
        t3_finalists = self.tier3_alpha_momentum_trigger(t2_candidates, target_count=target_tier3)
        t3_count = len(t3_finalists)

        # 4. Tier 4 深度微觀決策 (雙軌配置)
        t4_picks = self.tier4_deep_unified_drilling(t3_finalists, top_k=top_k, drill_limit=drill_limit)
        t4_count = len(t4_picks)
        lowbase_total = sum(1 for p in t4_picks if getattr(p, 'track_type', 'ACTIVE') == "LOWBASE")

        total_elapsed = time.time() - start_time
        print("═" * 70)
        print(f"[漏斗收斂成果總結] (總耗時: {total_elapsed:.2f}s):")
        print(f"   [Tier 1 全市場母池]:  {t1_count:5d} 檔 (上市櫃全覆蓋)")
        # 2026-09-18 修復: t1_count/t2_count 為 0(網路失敗或空母池)時不再 ZeroDivisionError
        print(f"   [Tier 2 流動性體質]:  {t2_count:5d} 檔 (淘汰殭屍股/虧損股, 淘汰率 {(1 - t2_count/max(1, t1_count))*100:.1f}%)")
        print(f"   [Tier 3 核心 Alpha]:  {t3_count:5d} 檔 (均線多頭/量能倍增/營收加成, 精鍊率 {(t3_count/max(1, t2_count))*100:.1f}%)")
        print(f"   [Tier 4 最終決策卡]:  {t4_count:5d} 檔 (微觀分點/SMC/逆向選擇/風控分配)")
        print(f"   [低基期反轉觀察]:     {lowbase_total:5d} 檔 (REVERSAL_CHANNEL 側通道, 不占常規名額)")
        print("═" * 70)

        return {
            "tier1_total": t1_count,
            "tier2_total": t2_count,
            "tier3_total": t3_count,
            "tier4_total": t4_count,
            "lowbase_total": lowbase_total,
            "total_elapsed_s": round(total_elapsed, 2),
            "top_picks": t4_picks
        }


if __name__ == "__main__":
    screener = InstitutionalFunnelScreener()
    res = screener.run_funnel(top_k=5)
    print(f"Done. Screened {len(res.get('top_picks', []))} top picks.")
