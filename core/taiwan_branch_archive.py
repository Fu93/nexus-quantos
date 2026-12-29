"""Display-only daily branch lots. Never infer branch IDs, percentages or published ranks."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
import zlib
from collections import Counter, defaultdict
from pathlib import Path

from core.exchange_quotes import quote_day
from core.taiwan_board import BAD_REPORT, dates, frozen, offline, root

REVISION = "1833ecd18423f0a1c85d2485cb6fab62cbfa2fe9"
SOURCE = "https://codeload.github.com/sky721001-afk/srar01/zip/" + REVISION
SHA256 = "c14eb1ae9ce7fcaf567356ce1d8ed574d7556eea24e301d3a73173884ad5ec56"
LAST = "2026-12-24"
INDEX = "branch-names-v1.zip"
PREFIX = f"srar01-{REVISION}/data/branch/"
MAX_BYTES = 640 * 1024**2


def _read(z, key, limit=2_000_000):
    info = z.getinfo(key)
    if info.file_size > limit:
        raise ValueError("ARCHIVE_MEMBER_TOO_LARGE")
    return z.read(info)


def _table(z, key):
    return csv.reader(io.StringIO(_read(z, key).decode("utf-8-sig")), strict=True)


def _parse_day(z, files, expected):
    entries = defaultdict(list)
    for key in files:
        reader = _table(z, key)
        if next(reader, None) != ["代號", "分點", "買進", "賣出"]:
            raise ValueError("BRANCH_SCHEMA")
        prefix = Path(key).stem
        for code, name, buy, sell in reader:
            if (
                not re.fullmatch("[0-9]{4}", code)
                or code[:2] != prefix
                or not re.fullmatch("[0-9]{1,10}", buy)
                or not re.fullmatch("[0-9]{1,10}", sell)
            ):
                raise ValueError("BRANCH_IDENTITY")
            entries[code].append([name, int(buy), int(sell)])
    if not expected or len(entries) != expected:
        raise ValueError("BRANCH_COUNT_MISMATCH")
    return entries


def _valid(rows, volume):
    if not (type(volume) is int and volume > 0 and 1 <= len(rows) <= 30):
        return False
    names = set()
    positive = negative = buy_floor = sell_floor = 0
    for name, buy, sell in rows:
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 120
            or not name.isprintable()
            or name.strip() in names
            or type(buy) is not int
            or type(sell) is not int
            or not 0 <= min(buy, sell) <= max(buy, sell) <= 10**10
        ):
            return False
        names.add(name.strip())
        positive += buy > sell
        negative += sell > buy
        # These are rounded board lots. Test each side's minimum feasible share
        # volume, without claiming an exact match or imputing any residual shares.
        buy_floor += max(0, 1000 * buy - 500)
        sell_floor += max(0, 1000 * sell - 500)
    return max(positive, negative) <= 15 and 0 < max(buy_floor, sell_floor) <= volume


def _pack(src, prices, out, days, progress):
    index = _table(src, PREFIX + "index.csv")
    if next(index, None) != ["日期", "檔數"]:
        raise ValueError("BRANCH_INDEX")
    counts = {}
    for stamp, count in index:
        day = stamp.replace("/", "-")
        if day in counts:
            raise ValueError("DUPLICATE_SESSION")
        counts[day] = int(count)
    by_day = defaultdict(list)
    for key in src.namelist():
        if key.startswith(PREFIX) and re.fullmatch(
            r"\d{4}/\d{4}/\d{2}\.csv", key[len(PREFIX) :]
        ):
            by_day[key[len(PREFIX) :][:9]].append(key)
    if len(days) != len(set(days)) or not 1 <= len(days) <= 250:
        raise ValueError("BAD_WINDOW")
    # Read price and volume evidence once. Prices are never written to the archive.
    instruments = {}
    for code in prices.namelist():
        if re.fullmatch("[0-9]{4}", code):
            instruments[code] = json.loads(_read(prices, code))
    stats = Counter()
    book = defaultdict(dict)
    names = defaultdict(dict)
    for i, day in enumerate(days, 1):
        entries = _parse_day(
            src, by_day[day[:4] + "/" + day[5:].replace("-", "")], counts[day]
        )
        proof = {}
        stats["source"] += len(entries)
        for code, rows in entries.items():
            bar = instruments.get(code, {}).get(day)
            if not bar or bar[0] not in ("TSE", "OTC") or bar[4] is None:
                stats["noPrice"] += 1
                continue
            if not _valid(rows, bar[5]):
                stats["rejected"] += 1
                continue
            lookup = names[code]
            lots = [[lookup.setdefault(n, len(lookup)), b, s] for n, b, s in rows]
            book[code][day] = [bar[0], bar[5], lots]
            proof[code] = [bar[0], bar[5]]
            stats["saved"] += 1
        out.writestr(
            "sessions/" + day,
            json.dumps(proof, separators=(",", ":")),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        if progress:
            progress(i, day, stats["saved"])
    if not book:
        raise ValueError("NO_DATED_VOLUME_MATCH")
    for code, records in book.items():
        doc = [REVISION, code, list(names[code]), records]
        raw = json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
        out.writestr(code, gzip.compress(raw, compresslevel=5, mtime=0))
    out.writestr(
        "summary",
        json.dumps(
            dict(stats, start=days[-1], end=days[0], days=len(days), revision=REVISION)
        ),
    )
    return dict(stats)


def _copy_verified(source, dest, check):
    import requests

    digest = hashlib.sha256()

    def copy(chunks):
        for chunk in chunks:
            check()
            if not chunk:
                continue
            if dest.tell() + len(chunk) > MAX_BYTES:
                raise ValueError("ARCHIVE_TOO_LARGE")
            dest.write(chunk)
            digest.update(chunk)

    if source:
        path = Path(source)
        if path.is_symlink() or not path.is_file():
            raise ValueError("BAD_ARCHIVE")
        with path.open("rb") as stream:
            copy(iter(lambda: stream.read(1024**2), b""))
    else:
        if offline():
            raise ValueError("OFFLINE")
        with requests.get(
            SOURCE, stream=True, timeout=(10, 120), allow_redirects=False
        ) as response:
            if response.status_code != 200:
                raise ValueError("ARCHIVE_UNAVAILABLE")
            copy(response.iter_content(1024**2))
    if digest.hexdigest() != SHA256:
        raise ValueError("UNVERIFIED_ARCHIVE")
    dest.seek(0)


def import_archive(source=None, *, progress=None, stop=None):
    """Build a new generation from a pinned public ZIP and the local 250-session index."""
    directory = root()
    path = directory / "history-v1.zip"
    if (
        frozen()
        or not path.is_file()
        or path.is_symlink()
        or path.stat().st_size > 64 * 1024**2
    ):
        raise ValueError("LOAD_DAILY_HISTORY_FIRST")

    def check():
        if (
            (stop and stop.is_set())
            or root() != directory
            or frozen()
            or (not source and offline())
        ):
            raise InterruptedError("STOPPED")

    if offline() and not source:
        raise ValueError("OFFLINE")
    check()
    revision = path.stat().st_mtime_ns
    with zipfile.ZipFile(path) as prices:
        indexed = set(json.loads(_read(prices, "days"))["regular"])
    window = list(dates(LAST, 250))
    latest = quote_day()
    days = [day for day in window if day in indexed and day <= latest]
    if not days or len(window) != 250:
        raise ValueError("NO_OVERLAPPING_SESSIONS")
    with tempfile.TemporaryFile() as download:
        _copy_verified(source, download, check)
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as dst:
            pending = Path(dst.name)
        try:
            with (
                zipfile.ZipFile(download) as src,
                zipfile.ZipFile(path) as prices,
                zipfile.ZipFile(pending, "w") as out,
            ):

                def update(i, day, saved):
                    check()
                    if progress:
                        progress(i, day, saved)

                result = _pack(src, prices, out, days, update)
            check()
            if path.stat().st_mtime_ns != revision:
                raise ValueError("WORKSPACE_CHANGED")
            os.replace(pending, directory / INDEX)
            return result
        finally:
            pending.unlink(missing_ok=True)


def _reports(symbol, history, occupied):
    """Recheck the current issuer/venue, volume and price window on every read."""
    path = root() / INDEX
    if (
        frozen()
        or not re.fullmatch("[0-9]{4}", symbol)
        or not path.is_file()
        or path.is_symlink()
    ):
        return []
    result = []
    try:
        with zipfile.ZipFile(path) as src:
            payload = _read(src, symbol, 512 * 1024)
        stream = zlib.decompressobj(31)
        raw = stream.decompress(payload, 2_000_000)
        if not stream.eof or stream.unused_data:
            return []
        revision, code, names, records = json.loads(raw)
        if (
            revision != REVISION
            or symbol != code
            or not isinstance(names, list)
            or len(records) > 250
        ):
            return []
        cutoff = quote_day()
        for bar in history.get("bars", []) + history.get("previous", []):
            day = bar["date"]
            if (
                day > cutoff
                or day in occupied
                or day not in records
                or not bar.get("price")
            ):
                continue
            board, volume, entries = records[day]
            if (
                board not in ("TSE", "OTC")
                or board != bar.get("board")
                or volume != bar.get("volume")
            ):
                continue
            rows = []
            for ident, buy, sell in entries:
                if type(ident) is not int or not 0 <= ident < len(names):
                    return []
                rows.append([names[ident], buy, sell])
            if _valid(rows, volume):
                result.append({"date": day, "board": board, "rows": rows})
    except BAD_REPORT + (zipfile.BadZipFile,):
        return []
    return sorted(result, key=lambda r: r["date"], reverse=True)


def _covered(day, items):
    """Dated coverage for resume. Recheck the venue and published volume after a correction."""
    path = root() / INDEX
    if (
        not items
        or frozen()
        or not path.is_file()
        or path.is_symlink()
        or day > quote_day()
    ):
        return set()
    try:
        with zipfile.ZipFile(path) as z:
            if json.loads(_read(z, "summary", 2048)).get("revision") != REVISION:
                return set()
            proof = json.loads(_read(z, "sessions/" + day, 256 * 1024))
            return {
                c
                for c, row in items.items()
                if c in z.NameToInfo
                and row.get("price")
                and row.get("board") in {"TSE", "OTC"}
                and row.get("volume")
                and proof.get(c) == [row["board"], row["volume"]]
            }
    except BAD_REPORT + (zipfile.BadZipFile,):
        return set()


def reports(symbol, history, occupied):
    from core.taiwan_branch_supplement import checked, manifest

    result = _reports(symbol, history, occupied)
    if frozen() or symbol not in manifest():
        return result
    taken = set(occupied).union(r["date"] for r in result)
    limit = quote_day()
    for bar in history.get("bars", []) + history.get("previous", []):
        day = bar["date"]
        if day <= limit and day not in taken:
            record = checked(root(), symbol, day, bar)
            if record:
                result.append(record)
                taken.add(day)
    return sorted(result, key=lambda r: r["date"], reverse=True)


def covered(day, items):
    from core.taiwan_branch_supplement import checked, manifest

    result = _covered(day, items)
    if not items or frozen() or day > quote_day():
        return result
    for code in (manifest().keys() & items.keys()) - result:
        if checked(root(), code, day, items[code]):
            result.add(code)
    return result
