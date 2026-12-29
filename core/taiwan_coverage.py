"""Local market downloads and indexed data coverage, separate from account state."""

from __future__ import annotations

import csv
import json
import logging
import sqlite3
import threading
import time
import zipfile

from core import taiwan_branches as branches
from core import taiwan_statements as filings
from core.exchange_quotes import quote_day
from core.market_time import market_now
from core.taiwan_board import BAD_REPORT, dates, frozen, offline, root
from core.taiwan_history import sync_days

LOG = logging.getLogger(__name__)
JOBS = {"recent": 21, "history": 250, "statements": 8, "branches": 5, "branch-day": 1, "branch-week": 5, "branch-esb": 5,
        "branch-supplement": 250, "branch-archive": 250, "branch-gaps": 250, "branch-year": 250, "branch-esb-year": 250, "branch-symbol-year": 250}


def replay_coverage():
    """Only the isolated demo can supply historical rows. Never probe user caches."""
    from core.paths import FROZEN_DEMO, PRICE_CACHE_DIR
    import math
    from datetime import date

    if not FROZEN_DEMO:
        return []
    samples = []
    for path in sorted(PRICE_CACHE_DIR.glob("[0-9][0-9][0-9][0-9].csv")):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8-sig", newline="") as stream:
                bars = [(date.fromisoformat(row["date"]), float(row["close"]))
                        for row in csv.DictReader(stream) if float(row["volume"]) > 0]
            if (not bars or any(not math.isfinite(price) or price <= 0 for _, price in bars)
                    or any(a[0] >= b[0] for a, b in zip(bars, bars[1:]))):
                continue
            samples.append({"code": path.stem, "sessions": len(bars), "last": bars[-1][0].isoformat(),
                            "close": bars[-1][1]})
        except (OSError, KeyError, ValueError, TypeError, csv.Error):
            continue
    return samples


def coverage():
    if frozen():
        samples = replay_coverage()
        return {"locked": True, "replay": samples} if samples else {"locked": True}
    today = market_now().date()
    target = quote_day()
    days = list(dates(target, 250))
    path = root() / "history-v1.zip"
    indexed = {}
    try:
        if not path.is_symlink():
            with zipfile.ZipFile(path) as archive:
                indexed = json.loads(archive.read("days"))
    except BAD_REPORT + (zipfile.BadZipFile,):
        indexed = {}
    summary = {}
    for group in ("regular", "ESB"):
        known = indexed.get(group, []) if isinstance(indexed, dict) else []
        accepted = {d for d in known if isinstance(d, str)} if isinstance(known, list) else set()
        matches = [d for d in days if d in accepted]
        summary[group] = {
            "count": len(matches),
            "through": matches[0] if matches else None,
            "missing": [d for d in days if d not in accepted],
        }
    quarters = []
    for period in filings.periods(today):
        counts = {}
        for venue in filings.BOARDS:
            sets = []
            for form in filings.FORMS:
                doc = filings._get(f"{venue}-{period}-{form}")
                if (
                    isinstance(doc, dict)
                    and doc.get("venue") == venue
                    and doc.get("period") == period
                    and doc.get("form") == form
                    and isinstance(doc.get("rows"), dict)
                ):
                    sets.append(set(doc["rows"]))
            counts[venue] = len(set.intersection(*sets)) if len(sets) == 3 else None
        quarters.append({"period": period, **counts})
    months = {}
    for venue in filings.MONTHLY:
        report = filings._get(venue + "-monthly")
        if isinstance(report, dict):
            valid = [
                r["month"]
                for r in report.values()
                if isinstance(r, dict)
                and isinstance(r.get("month"), str)
                and r["month"] <= today.isoformat()[:7]
            ]
            if valid:
                latest = max(valid)
                months[venue] = {"month": latest, "count": valid.count(latest)}
    return {
        "locked": offline(),
        "target": target,
        "days": len(days),
        "history": summary,
        "quarters": quarters,
        "months": months,
        "branchHistory": branches.coverage(target),
    }


class Stopped(Exception):
    """Stop at a report boundary, preserving all validated files."""


class Downloads:
    def __init__(self):
        self.lock = threading.Lock()
        self.cancel = threading.Event()
        self.state = {"status": "idle"}
        self.next = 0

    def read(self):
        with self.lock:
            return dict(self.state)

    def start(self, kind, symbol=None):
        if kind in ("branches", "branch-symbol-year"):
            from core.institutional_flows import clean_symbol
            symbol = clean_symbol(symbol)
        if offline() or kind not in JOBS:
            raise ValueError("UNAVAILABLE")
        with self.lock:
            if self.state["status"] in ("running", "stopping") or time.monotonic() < self.next:
                raise RuntimeError("BUSY")
            count = JOBS[kind]
            total = (
                1 + len(filings.MONTHLY) + count * len(filings.BOARDS) * len(filings.FORMS)
                if kind == "statements"
                else count if kind == "branches" else 0 if kind.startswith("branch-") else count * 2 + 1
            )
            self.state = {"kind": kind, "status": "running", "done": 0, "total": total, "failed": 0}
            if symbol:
                self.state["symbol"] = symbol
            self.cancel.clear()
            worker = threading.Thread(target=self._run, args=(kind, root(), symbol), daemon=True)
            try:
                worker.start()
            except RuntimeError:
                self.state = {"status": "idle"}
                raise
            return dict(self.state)

    def stop(self):
        with self.lock:
            if self.state["status"] == "running":
                self.state["status"] = "stopping"
                self.cancel.set()
            return dict(self.state)

    def _run(self, kind, directory, symbol=None):
        def progress(label, errors):
            if self.cancel.is_set() or offline() or root() != directory:
                raise Stopped
            with self.lock:
                self.state.update(
                    done=self.state["done"] + int("current" in self.state), failed=errors, current=label
                )

        status = "partial"
        try:
            if kind == "branch-archive":
                from core.taiwan_branch_archive import import_archive

                def show(index, day, count):
                    if self.cancel.is_set() or root() != directory:
                        raise Stopped
                    with self.lock:
                        self.state.update(done=index, current=day, archived=count)

                result = import_archive(progress=show, stop=self.cancel)
                with self.lock:
                    self.state.update(archived=result["saved"], total=self.state["done"])
            elif kind.startswith("branch-"):
                def update(info):
                    if self.cancel.is_set() or root() != directory:
                        raise Stopped
                    with self.lock:
                        self.state.update(info)

                if kind == "branch-supplement":
                    from core.taiwan_branch_supplement import sync

                    info = sync(progress=update, stop=self.cancel)
                else:
                    info = branches.sync_market(
                        quote_day(), JOBS[kind], progress=update, stop=self.cancel,
                        emerging_only=kind in ("branch-esb", "branch-esb-year"),
                        symbols=[symbol] if kind == "branch-symbol-year" else None,
                        **({"gaps_only": True} if kind == "branch-gaps" else {}),
                    )
                update(info)
                if info["failed"]:
                    raise ValueError("PARTIAL_BRANCH_HISTORY")
            elif kind == "branches":
                from core.broker_branch_pipeline import BrokerBranchPipeline

                pipeline = BrokerBranchPipeline()
                days = list(dates(quote_day(), JOBS[kind]))
                if len(days) != JOBS[kind]:
                    raise ValueError("CALENDAR_UNAVAILABLE")
                pending = []
                for i, day in enumerate(days):
                    if i and self.cancel.wait(5):
                        raise Stopped
                    progress(day, len(pending))
                    try:
                        pipeline.sync_ranking(symbol, day)
                    except branches.RankingRateLimit:
                        with self.lock:
                            self.state.update(rateLimited=True)
                        raise
                    except BAD_REPORT + (sqlite3.Error,):
                        pending.append(day)
                    with self.lock:
                        self.state.update(pending=pending.copy(), failed=len(pending))
                if pending:
                    with self.lock:
                        self.state["done"] = len(days)
                    raise ValueError("PARTIAL_RANKINGS")
            elif kind == "statements":
                filings.sync(JOBS[kind], progress=progress)
            else:
                days = list(dates(quote_day(), JOBS[kind]))
                if len(days) != JOBS[kind]:
                    raise ValueError("CALENDAR_UNAVAILABLE")
                sync_days(days, progress=progress)
            status = "stopped" if self.cancel.is_set() else "complete"
        except (Stopped, InterruptedError):
            status = "stopped"
        except BAD_REPORT + (sqlite3.Error, csv.Error, zipfile.BadZipFile) as exc:
            LOG.warning("Market download incomplete (%s)", type(exc).__name__)
        finally:
            with self.lock:
                if status == "complete":
                    self.state["done"] = self.state["total"]
                if status == "partial":
                    self.state["failed"] = max(1, self.state["failed"])
                self.state.pop("current", None)
                self.state["status"] = status
                self.next = time.monotonic() + 5


downloads = Downloads()
