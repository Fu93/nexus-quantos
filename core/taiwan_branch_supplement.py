"""Pinned display-only broker lots for dated gaps in the four-digit stock archive."""
from __future__ import annotations

import csv
import hashlib
import io
import json
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from core.broker_branch_pipeline import _accepted, _cross_check, _dated_ranking, _publication_rows, _ranking
from core.taiwan_board import BAD_REPORT

INDEX = Path(__file__).resolve().parents[1] / "config" / "branch_supplement.json"
DIRECTORY = "branch-supplement-v1"
REVISION = "30d56ab30b249e69b4219016021bd00685d0b127"
CSV_HOST = "goodinfo3583/tw-broker-data"
BOTH = "SinoPac + Yuanta"
HOSTS = ("stockchannelnew.sinotrade.com.tw", "jdata.yuanta.com.tw")


@lru_cache(maxsize=1)
def manifest():
    return json.loads(INDEX.read_bytes())


def address(source, code, day):
    if source == CSV_HOST:
        return (f"https://raw.githubusercontent.com/{CSV_HOST}/{REVISION}/data/broker/"
                f"broker_trades_{day}.csv")
    if source == BOTH:
        source = HOSTS[0]
    if source not in HOSTS:
        raise ValueError("UNKNOWN_BRANCH_SOURCE")
    return f"https://{source}/z/zc/zco/zco.djhtm?a={code}&e={day}&f={day}"


def _lots(report):
    return [[r.name, r.buy_lots, r.sell_lots] for r in report.top_buyers + report.top_sellers]


def direct(raw, code, day, other=None):
    if other is not None:
        pair = [_publication_rows(code, day, page.decode("cp950")) for page in (raw, other)]
        return _lots(_cross_check(code, day, *pair))
    return _lots(_dated_ranking(code, raw.decode("cp950"), day))


def daily(raw, day, selected):
    """CSV snapshots lack short-report boundaries. Only take complete 15 + 15 pairs."""
    grouped = defaultdict(list)
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), strict=True):
        code = row["stock_code"]
        if code in selected:
            grouped[code].append(row)
    result = {}
    for code, rows in grouped.items():
        if len(rows) != 30 or any(r["trade_date"] != day or r["date"].zfill(5) != day[5:].replace("-", "/") for r in rows):
            continue
        try:
            report = _ranking(code, day, [
                (r["side"].upper(), int(r["rank"]), r["broker_id"], r["broker_name"],
                 int(r["buy_vol"]), int(r["sell_vol"]), int(r["net_vol"]), float(r["pct"]))
                for r in rows
            ])
            if _accepted(report, {}):
                result[code] = _lots(report)
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return result


def encode(code, day, source, venue, volume, rows):
    return json.dumps([code, day, source, venue, volume, rows], ensure_ascii=False, separators=(",", ":")).encode()


def checked(directory, code, day, bar):
    from core.taiwan_branch_archive import _valid

    if not bar.get("price") or bar.get("board") not in ("TSE", "OTC"):
        return None
    try:
        info = manifest().get(code, {}).get(day)
        if not info:
            return None
        source, digest = info
        path = directory / DIRECTORY / f"{code}-{day}.json"
        if path.parent.is_symlink() or path.is_symlink() or path.stat().st_size > 16384:
            return None
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            return None
        symbol, stamp, publisher, venue, volume, rows = json.loads(raw)
        if ((symbol, stamp, publisher, venue, volume) == (code, day, source, bar["board"], bar["volume"])
                and _valid(rows, volume)):
            return {"date": day, "board": venue, "rows": rows, "publisher": source}
    except BAD_REPORT:
        return None
    return None


def _fetch(url):
    import requests

    with requests.get(url, stream=True, timeout=(5, 15), allow_redirects=False) as response:
        if response.status_code in (403, 429):
            raise PermissionError("BRANCH_RATE_LIMIT")
        if response.status_code != 200:
            raise ValueError("BRANCH_UNAVAILABLE")
        raw = bytearray()
        for block in response.iter_content(65536):
            raw.extend(block)
            if len(raw) > 6_000_000:
                raise ValueError("BRANCH_OVERSIZE")
        return raw


def sync(*, stop=None, progress=None):
    """Resume only pinned pairs that agree with local dated price evidence."""
    import tempfile
    import threading
    import zipfile

    from core.exchange_quotes import quote_day
    from core.taiwan_board import offline, root
    from core.taiwan_branch_archive import _read, _valid

    directory = root()
    index = directory / "history-v1.zip"
    target = directory / DIRECTORY
    if offline() or not index.is_file() or index.is_symlink() or target.is_symlink():
        raise ValueError("ONLINE_HISTORY_REQUIRED")
    target.mkdir(mode=0o700, exist_ok=True)
    stop = stop or threading.Event()
    cutoff = quote_day()
    jobs = defaultdict(list)
    state = dict(total=0, done=0, saved=0, reused=0, failed=0, noPrice=0)

    def check():
        if stop.is_set() or root() != directory or offline():
            raise InterruptedError("STOPPED")

    with zipfile.ZipFile(index) as prices:
        for code, dates in manifest().items():
            check()
            bars = json.loads(_read(prices, code)) if code in prices.NameToInfo else {}
            for day, (source, digest) in dates.items():
                state["total"] += 1
                bar = bars.get(day)
                if not bar or day > cutoff or bar[0] not in ("TSE", "OTC") or not bar[4] or not bar[5]:
                    state["noPrice"] += 1
                    state["failed"] += 1
                elif checked(directory, code, day, {"price": bar[4], "board": bar[0], "volume": bar[5]}):
                    state["reused"] += 1
                else:
                    jobs[address(source, code, day)].append((code, day, source, digest, bar))
    state["done"] = state["failed"] + state["reused"]
    if progress:
        progress(state.copy())
    for i, (url, pending) in enumerate(jobs.items()):
        check()
        if i and stop.wait(3):
            raise InterruptedError("STOPPED")
        check()
        code, day, source, _, _ = pending[0]
        state["current"] = day
        try:
            raw = _fetch(url)
            if source == CSV_HOST:
                rows = daily(raw, day, {job[0] for job in pending})
            else:
                check()
                other = _fetch(address(HOSTS[1], code, day)) if source == BOTH else None
                rows = {code: direct(raw, code, day, other)}
        except PermissionError:
            state.update(rateLimited=True, failed=state["failed"] + state["total"] - state["done"])
            break
        except BAD_REPORT + (csv.Error,):
            rows = {}
        for code, day, source, digest, bar in pending:
            check()
            lots = rows.get(code, [])
            encoded = encode(code, day, source, bar[0], bar[5], lots)
            if hashlib.sha256(encoded).hexdigest() == digest and _valid(lots, bar[5]):
                with tempfile.NamedTemporaryFile(dir=target, delete=False) as tmp:
                    tmp.write(encoded)
                Path(tmp.name).replace(target / f"{code}-{day}.json")
                state["saved"] += 1
            else:
                state["failed"] += 1
            state["done"] += 1
        if progress:
            progress(state.copy())
    return state
