"""Import raw TWSE or TPEx bars into the same cache the research terminal reads.

TWSE publishes whole shares in STOCK_DAY. TPEx tradingStock publishes lots,
so use the dated dailyQuotes report once per session for all selected OTC codes.
No forward fills, volume estimates, or adjusted-provider splices.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import gzip
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
import zlib

from core.exchange_quotes import _integer, _valid_bar, parse_tpex, quote_day
from core.market_time import market_now
from core.trading_constants import is_foreign_currency_etf
from core.securities_master import SecuritiesMaster
from core.trading_calendar import get_trading_days, has_calendar_coverage, previous_trading_day

FIELDS = "日期 成交股數 成交金額 開盤價 最高價 最低價 收盤價 漲跌價差 成交筆數 註記".split()
STOCK_DAY = "https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
_COLUMNS = ("o", "h", "l", "c", "v")


def supports_history(security):
    """The terminal currently prices securities in NT dollars only."""
    return bool(
        security and security.board in (".TW", ".TWO")
        and re.fullmatch(r"[0-9]{4,6}[A-Z]?", security.code)
        and security.kind in ("STOCK", "ETF", "PREFERRED", "TDR")
        and not is_foreign_currency_etf(security.code)
    )


def resolve_codes(codes):
    if not isinstance(codes, str) or not codes.strip():
        raise ValueError("請以 --codes 指定台股代號。")
    result = {}
    registry = SecuritiesMaster.get()
    for raw in codes.split(","):
        match = re.fullmatch(r"([0-9]{4,6}[A-Z]?)(\.TWO?)?", raw.strip().upper())
        sec = registry.lookup(match[1]) if match else None
        if not supports_history(sec) or (match[2] and match[2] != sec.board):
            raise ValueError(f"請核對代號、市場別與計價幣別。僅支援新台幣證券。{raw!r}")
        if sec.code in result:
            raise ValueError(f"重複的證券代號 {sec.code}")
        result[sec.code] = sec
    return result


def parse_month(doc, symbol, month, *, through=None):
    """Verify the security and units before yielding exact decimal prices."""
    year, m = int(month[:4]) - 1911, int(month[4:])
    if (not isinstance(doc, dict) or doc.get("stat") != "OK" or doc.get("date") != month + "01"
            or not re.match(rf"^{year}年0?{m}月\s+{re.escape(symbol)}\s+", str(doc.get("title")))
            or doc.get("fields") != FIELDS or not isinstance(doc.get("data"), list)
            or type(doc.get("total")) is not int or not doc["data"] or doc["total"] != len(doc["data"])):
        raise ValueError(f"Invalid monthly report {symbol}/{month}")
    values = {}
    for fields in doc["data"]:
        if not isinstance(fields, list) or len(fields) != len(FIELDS):
            raise ValueError("Truncated stock history")
        tag = fields[0]
        if not isinstance(tag, str) or not re.fullmatch(rf"{year}/{m:02}/[0-9]{{2}}", tag):
            raise ValueError("Observation in a different month")
        day = date(year + 1911, m, int(tag[-2:])).isoformat()
        if through and day > through:
            continue
        numbers = [str(value).strip() for value in fields[3:7]]
        if any(not re.fullmatch(r"(?:[0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+)(?:\.[0-9]+)?", n)
               for n in numbers):
            raise ValueError(f"Invalid number for {symbol} on {day}")
        o, h, low, c = [Decimal(n.replace(",", "")) for n in numbers]
        v = _integer(fields[1])
        if (not 0 < low <= min(o, c) <= max(o, c) <= h <= 10**9
                or not 0 < _integer(fields[8]) <= v < 2**53 or day in values):
            raise ValueError(f"Invalid or duplicate bar for {symbol} on {day}")
        values[day] = (o, h, low, c, v)
    return values


def _sessions(through, months):
    if type(months) is not int or not 1 <= months <= 14:
        raise ValueError("請指定 1 至 14 個曆月。")
    cursor = date.fromisoformat(quote_day(through))
    result = {}
    for i in range(months):
        if not has_calendar_coverage(cursor):
            raise ValueError(f"交易日曆無法核對 {cursor.year} 年。")
        first = cursor.replace(day=1)
        days = get_trading_days(first.isoformat(), cursor.isoformat())
        if not days or days[-1] != cursor:
            raise ValueError(f"交易日曆無法核對 {cursor}。")
        result[first.strftime("%Y%m")] = [day.isoformat() for day in days]
        if i + 1 < months:
            cursor = previous_trading_day(first)
    return result


class _PendingReports:
    """Resume an interrupted import on the same Taipei day.

    Keep the full exchange document, including turnover totals, outside the
    per-symbol JSON files. Every resumed report goes through the same parser.
    A successful request discards its staging files so corrections can arrive.
    """

    def __init__(self, root):
        self.folder = root / ".history-pending"
        if self.folder.is_symlink():
            raise ValueError("拒絕讀寫暫存報表的符號連結。")
        self.today = market_now().date().isoformat()
        self.completed = set()

    def read(self, name):
        path = self.folder / (name + ".json.gz")
        if not path.is_file() or path.is_symlink():
            return None
        try:
            with gzip.open(path, "rb") as stream:
                # A full TPEx trading day is about 2 MB uncompressed.
                data = stream.read(16_000_001)
                if len(data) > 16_000_000:
                    return None
                record = json.loads(data)
            if isinstance(record, dict) and record.get("saved") == self.today:
                return record.get("report")
        except (ValueError, OSError, EOFError, zlib.error) as exc:
            logging.getLogger(__name__).warning("Unreadable import checkpoint %s (%s)", name, type(exc).__name__)
        return None

    def keep(self, name, doc, *, reused):
        path = self.folder / (name + ".json.gz")
        if not reused:
            self.folder.mkdir(parents=True, exist_ok=True)
            if self.folder.is_symlink() or path.is_symlink():
                raise ValueError("拒絕寫入報表符號連結。")
            data = json.dumps({"saved": self.today, "report": doc}, ensure_ascii=False, allow_nan=False)
            target = tempfile.NamedTemporaryFile(dir=self.folder, delete=False)
            tmp = Path(target.name)
            try:
                with target:
                    target.write(gzip.compress(data.encode("utf-8"), compresslevel=1))
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        self.completed.add(path)

    def finish(self):
        if self.folder.is_symlink():
            return
        for path in self.completed:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logging.getLogger(__name__).warning("Retained checkpoint %s (%s)", path.name, type(exc).__name__)


def _local_otc_days(database, codes, periods):
    """Reuse a day in a screen only when every requested TPEx bar reconciles.

    A sector import and the daily close refresh have already validated the
    exchange reports. Read one consistent snapshot. Missing receipts, older
    schemas, changed prices, and partial batches require a fresh daily report.
    """
    from core.db_helper import db_session
    from core.sector_sessions import receipts

    if not codes or not database:
        return {}
    path = Path(database)
    if not path.is_file() or path.is_symlink():
        return {}
    days = sorted((day for sessions in periods.values() for day in sessions), reverse=True)
    result = {}
    try:
        with db_session(str(path), readonly=True) as db:
            db.execute("BEGIN")
            fields = {r[1] for r in db.execute("PRAGMA table_info(daily_quote_details)")}
            if not {"open", "high", "low"} <= fields:
                return {}
            complete = receipts(db, days)
            if not complete:
                return {}
            for code in codes:
                for day, *bar in db.execute("""
                    SELECT q.date, q.open, q.high, q.low, q.close, q.volume
                      FROM daily_quotes q
                      JOIN daily_quote_sessions s ON q.date=s.date
                      JOIN daily_quote_details d ON d.date=q.date AND d.code=q.code
                     WHERE q.code=? AND q.date BETWEEN ? AND ?
                       AND d.board='.TWO' AND d.observed_at=s.observed_at
                       AND q.open=d.open AND q.high=d.high AND q.low=d.low
                       AND q.close=d.close AND q.volume=d.volume
                """, (code, days[-1], days[0])):
                    if day in complete and _valid_bar(bar) and bar[-1] < 2**53:
                        result.setdefault(day, {})[code] = (*bar[:4], int(bar[-1]))
    except (sqlite3.Error, OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("Cannot verify local TPEx reports (%s)", type(exc).__name__)
        return {}
    return {d: bars for d, bars in result.items() if len(bars) == len(codes)}


def _download(securities, periods, progress, pending, *, screen_database=None):
    from core.market_data_sync import _TPEX_URLS, _http_json

    reports = {sym: {} for sym in securities}
    otc = [key for key, sec in securities.items() if sec.board == ".TWO"]
    listed = [key for key, sec in securities.items() if sec.board == ".TW"]
    count = len(listed) * len(periods) + (sum(map(len, periods.values())) if otc else 0)
    local = _local_otc_days(screen_database, otc, periods)
    done = 0

    requested = False

    def get(label, url, parse, *, tpex=False):
        nonlocal done, requested
        done += 1
        name = label.replace(" ", "-")
        saved = pending.read(name)
        if saved:
            try:
                rows = parse(saved)
            except (ValueError, TypeError, KeyError, IndexError):
                logging.getLogger(__name__).warning("Rechecking invalid import checkpoint %s", label)
            else:
                if progress:
                    progress(done, count, f"{label} · 重新核對暫存報表")
                pending.keep(name, saved, reused=True)
                return rows
        if requested:
            time.sleep(3.5)
        requested = True
        if progress:
            progress(done, count, label)
        doc = _http_json(url, tpex=tpex, timeout=75 if tpex else 45)
        if not doc:
            raise ValueError(f"無法取得 {label}。當日重跑可接續核對，請稍後再試。")
        rows = parse(doc)
        pending.keep(name, doc, reused=False)
        return rows

    for month, days in periods.items():
        for code in listed:
            url = f"{STOCK_DAY}?date={month}01&stockNo={code}&response=json"

            def listed_prices(doc, symbol=code, period=month, sessions=days):
                bars = parse_month(doc, symbol, period, through=sessions[-1])
                if list(bars) != sessions:
                    raise ValueError(f"{symbol} {period} 成交日不完整。請檢查掛牌日、停牌或休市紀錄。")
                return bars

            bars = get(f"TWSE {code} {month} {days[-1]}", url, listed_prices)
            for d in days:
                *ohlc, shares = bars[d]
                reports[code][d] = (*map(float, ohlc), shares)
        if otc:
            for d in reversed(days):
                if d in local:
                    done += 1
                    if progress:
                        progress(done, count, f"TPEx {d} · 已核對本機兩市場日報")
                    for code in otc:
                        reports[code][d] = local[d][code]
                    continue
                url = f"{_TPEX_URLS['quotes']}?response=json&date={d.replace('-', '/')}"
                quotes = get(f"TPEx {d}", url, lambda doc, day=d: parse_tpex(doc, day), tpex=True)
                for code in otc:
                    if code not in quotes:
                        raise ValueError(f"{code} {d} 沒有完整的上櫃成交紀錄。")
                    reports[code][d] = tuple(quotes[code][k] for k in _COLUMNS)
    return reports


def _existing(path, sec):
    from core.data_router import validate_cache_identity

    if path.is_symlink():
        raise ValueError(f"{sec.code} 拒絕寫入符號連結。")
    if not path.exists():
        return {}
    entry = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(entry, dict):
        raise ValueError(f"{sec.code} 快取格式無法核對。")
    validate_cache_identity(entry, sec.code, sec.board)
    days = entry.get("dates")
    if (entry.get("price_basis", "raw") != "raw" or entry.get("adjusted", False)
            or entry.get("volume_unit", "shares") != "shares" or entry.get("volume_basis") != "exchange"
            or entry.get("adj_factor") not in (None, 1.0) or "split" in entry
            or any(isinstance(v, (list, dict)) and k not in (*_COLUMNS, "dates") for k, v in entry.items())):
        raise ValueError(f"{sec.code} 既有檔案含其他來源、單位或調整序列。請先另存原檔。")
    if (not isinstance(days, list) or not days or not all(isinstance(d, str) for d in days)
            or days != sorted(set(days)) or entry.get("n", len(days)) != len(days)
            or not all(isinstance(entry.get(k), list) and len(entry[k]) == len(days) for k in _COLUMNS)):
        raise ValueError(f"{sec.code} 既有檔案欄位或日期錯位。")
    return dict(zip(days, zip(*(entry[k] for k in _COLUMNS), strict=True), strict=True))


def _payload(sec, previous, incoming):
    bars = {**previous, **incoming}
    days = sorted(bars)
    for day in days:
        if (date.fromisoformat(day).isoformat() != day or not _valid_bar(bars[day])
                or bars[day][-1] >= 2**53):
            raise ValueError(f"{sec.code} {day} 日線格式無法核對。")
    if (not days or not all(has_calendar_coverage(date.fromisoformat(d)) for d in days)
            or days != [d.isoformat() for d in get_trading_days(days[0], days[-1])]):
        raise ValueError(f"{sec.code} 與既有日線不連續。請調整 --months 涵蓋缺口。")
    payload = {
        "sym": sec.code + sec.board, "board": sec.board, "price_basis": "raw",
        "volume_basis": "exchange", "volume_unit": "shares", "dates": days, "n": len(days),
        "updated_at": market_now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    payload.update({key: [bars[d][i] for d in days] for i, key in enumerate(_COLUMNS)})
    return payload


def update(codes, through=None, *, months=3, progress=None, screen_database=None):
    """Validate the entire request first. Replace each individual file atomically."""
    from core.data_router import DataRouter, _DEFAULT_PROD_CACHE_DIR, _offline, _running_under_test
    from core.market_data_sync import TW_CACHE_DIR, _atomic_write_json

    if _offline():
        raise ValueError("離線或示範模式不會下載日線。請在一般工作區執行。")
    root = Path(TW_CACHE_DIR)
    if root.is_symlink() or (_running_under_test() and root.resolve() == Path(_DEFAULT_PROD_CACHE_DIR).resolve()):
        raise ValueError("拒絕寫入未隔離的快取目錄。")
    securities = resolve_codes(codes)
    periods = _sessions(through, months)
    paths = {key: root / f"{key}_{sec.board[1:]}.json" for key, sec in securities.items()}
    # Detect incompatible histories before requesting any reports. Read again
    # just before merging so that a daily refresh during download is preserved.
    for key, sec in securities.items():
        _existing(paths[key], sec)
    pending = _PendingReports(root)
    incoming = _download(securities, periods, progress, pending, screen_database=screen_database)
    results = []
    with DataRouter._cache_lock:
        payloads = {
            key: _payload(sec, _existing(paths[key], sec), incoming[key])
            for key, sec in securities.items()
        }
        for code, payload in payloads.items():
            if not _atomic_write_json(str(paths[code]), payload, indent=None):
                saved = ", ".join(item["symbol"] for item in results) or "無"
                raise OSError(f"{code} 寫入失敗。已更新的標的有 {saved}。")
            bars = incoming[code]
            results.append({
                "symbol": payload["sym"], "sessions": len(bars), "start": min(bars), "end": max(bars),
                "last_close": bars[max(bars)][3], "last_shares": bars[max(bars)][4],
                "total": payload["n"], "latest": payload["dates"][-1],
            })
    pending.finish()
    return results
