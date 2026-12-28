"""Shared gap-only storage for the public quarterly statement importers.

Fetch outside the lock. Read both histories again inside the lock, check the
entire batch, and publish changed files by replacement before checkpointing.
An interrupted write can be retried without erasing a successful publication.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import time

from core.atomic_storage import atomic_write, exclusive_lock
from core.quarterly_quality import cache_rows


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("DUPLICATE_QUARTERLY_KEY")
    return data


def _finite_number(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("NONFINITE_QUARTERLY_VALUE")
    return number


def read_object(path):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("UNSAFE_QUARTERLY_CACHE")
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream, object_pairs_hook=_object, parse_constant=_finite_number, parse_float=_finite_number)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("INVALID_QUARTERLY_CACHE")
    return data


def write_object(path, data):
    path = Path(path)
    if path.is_symlink():
        raise ValueError("UNSAFE_QUARTERLY_CACHE")
    atomic_write(path, json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _checked_rows(records, score):
    valid = cache_rows(records, fscore=score)
    if not isinstance(records, (list, tuple)) or len(valid) != len(records):
        raise ValueError("INVALID_QUARTERLY_SERIES")
    return dict(valid)


def _add_gaps(table, code, incoming, score):
    current = _checked_rows(table.get(code, []), score)
    observed = _checked_rows(incoming, score)
    gaps = observed.keys() - current.keys()
    conflicts = sum(current[k] != observed[k] for k in observed.keys() & current.keys())
    if gaps:
        current.update({month: observed[month] for month in gaps})
        table[code] = sorted(current.items())
    return len(gaps), conflicts


def merge_missing(roe_path, score_path, rows, *, dry_run=False):
    """Return per-issuer addition and disagreement counts. Never revise an earlier observation."""
    paths = Path(roe_path), Path(score_path)
    if paths[0].resolve() == paths[1].resolve():
        raise ValueError("DUPLICATE_QUARTERLY_PATH")
    guard = nullcontext() if dry_run else exclusive_lock(paths[0].with_name(".quality.lock"))
    with guard:
        roes, scores = map(read_object, paths)
        changes = {}
        for row in rows:
            code = row["code"]
            if not isinstance(code, str) or not re.fullmatch(r"[1-9][0-9]{3}", code) or code in changes:
                raise ValueError("INVALID_QUARTERLY_ISSUER")
            try:
                r, kept_r = _add_gaps(roes, code, row["roe"], False)
                f, kept_f = _add_gaps(scores, code, row["fscore"], True)
            except ValueError as exc:
                raise ValueError(f"INVALID_QUARTERLY_SERIES {code}") from exc
            changes[code] = dict(roe_added=r, fscore_added=f, kept_existing=kept_r + kept_f)
        if not dry_run:
            if any(x["roe_added"] for x in changes.values()):
                write_object(paths[0], roes)
            if any(x["fscore_added"] for x in changes.values()):
                write_object(paths[1], scores)
        return changes


def _state(path):
    state = read_object(path)
    if state and (state.get("version") not in (1, 2)
                  or not all(isinstance(state.get(k), dict) for k in ("done", "failed"))):
        raise ValueError("INVALID_QUARTERLY_CHECKPOINT")
    return state


def _checkpoint(path, scope, done, failed, seconds):
    """Merge other runs' progress under the same lock as the data files."""
    state = _state(path)
    if state.get("scope") != scope:
        state = {"version": 2, "scope": scope, "done": {}, "failed": {}}
    for key, entries in (("done", done), ("failed", failed)):
        other = "failed" if key == "done" else "done"
        state[key].update(entries)
        for code in entries:
            state[other].pop(code, None)
    state.update(updated_at=datetime.now().isoformat(timespec="seconds"), elapsed_seconds=seconds)
    write_object(path, state)
    return len(state["done"]), len(state["failed"])


def _can_resume(item, roes, scores, code, month):
    if not isinstance(item, dict) or item.get("status") != "ok":
        return False
    for name, data, score in (("roe", roes, False), ("fscore", scores, True)):
        months = item.get(name + "_months")
        observed = dict(cache_rows(data.get(code), fscore=score))
        if (not isinstance(months, list) or not all(isinstance(m, str) for m in months)
                or month not in months or not set(months) <= observed.keys()):
            return False
    return True


def _results(codes, fetch, workers):
    def request(code):
        try:
            row = fetch(code)
            if not isinstance(row, dict) or row.get("code") != code:
                return {"code": code, "error": "ISSUER_MISMATCH"}
            return row
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            # Request exceptions can include a provider URL or a credential.
            return {"code": code, "error": type(exc).__name__}

    if workers == 1:
        yield from map(request, codes)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for job in as_completed([pool.submit(request, code) for code in codes]):
                yield job.result()


def backfill_batch(codes, *, source, fetch, roe_path, score_path, month, scope, resume_path,
                   retry=False, workers=4, flush_every=25, dry_run=False, progress=True):
    if any(os.getenv(k) == "1" for k in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO")):
        raise ValueError("QUARTERLY_IMPORT_OFFLINE")
    if not isinstance(flush_every, int) or flush_every < 1:
        raise ValueError("INVALID_CHECKPOINT_INTERVAL")
    workers = max(1, min(int(workers), 8))
    codes = list(dict.fromkeys(str(c).strip() for c in codes))
    if not all(re.fullmatch(r"[1-9][0-9]{3}", c) for c in codes):
        raise ValueError("INVALID_QUARTERLY_ISSUER")
    paths = tuple(map(Path, (roe_path, score_path, resume_path)))
    if len({p.resolve() for p in paths}) != 3:
        raise ValueError("DUPLICATE_QUARTERLY_PATH")
    roes, scores = map(read_object, paths[:2])
    state = _state(paths[2])
    scope = dict(scope, source=source, month=month)
    if state.get("scope") != scope:
        state = {}
    done = state.get("done", {})
    todo = [c for c in codes if retry or not _can_resume(done.get(c), roes, scores, c, month)]
    stats = dict(source=source, requested=len(codes), todo=len(todo), processed=0, with_data=0, partial=0,
                 no_data=0, errors=0, roe_added=0, fscore_added=0, kept_existing=0, quarters_fetched=0,
                 done_total=len(done), failed_total=len(state.get("failed", {})))
    started = time.monotonic()
    batch, errors = [], {}
    for count, row in enumerate(_results(todo, fetch, workers), 1):
        if row.get("error"):
            errors[row["code"]] = "REQUEST_FAILED"
            stats["errors"] += 1
        else:
            batch.append(row)
        if count % flush_every and count < len(todo):
            continue
        changes = merge_missing(roe_path, score_path, batch, dry_run=dry_run) if batch else {}
        completed = {}
        for result in batch:
            code = result["code"]
            added = changes[code]
            stats["processed"] += 1
            for field, n in added.items():
                stats[field] += n
            stats["quarters_fetched"] += result.get("quarters", 0)
            r, f = result["roe"], result["fscore"]
            status = "ok" if r and f else "partial" if r or f else "no_data"
            stats["with_data" if status == "ok" else status] += 1
            completed[code] = dict(added, status=status, roe_months=[pair[0] for pair in r],
                                   fscore_months=[pair[0] for pair in f])
        if not dry_run:
            with exclusive_lock(paths[0].with_name(".quality.lock")):
                stats["done_total"], stats["failed_total"] = _checkpoint(
                    paths[2], scope, completed, errors, round(time.monotonic() - started, 1))
        if progress:
            print(f"  {source} {count}/{len(todo)} · ROE +{stats['roe_added']} · "
                  f"F-Score +{stats['fscore_added']} · 保留原值 {stats['kept_existing']} · "
                  f"失敗 {stats['errors']}", flush=True)
        batch.clear()
        errors.clear()
    stats["elapsed_seconds"] = round(time.monotonic() - started, 1)
    return stats
