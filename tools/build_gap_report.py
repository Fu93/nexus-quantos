"""Export just the historical opening gaps, without account data or a stale forecast."""
from __future__ import annotations

from datetime import date
import math
from pathlib import Path
from statistics import fmean

from core.taiex_gap import FEATURES, TRAIN, TEST
from tools.offline_report import publish, render

ROOT = Path(__file__).with_name("gap_report")
MARKER = b"<!doctype html>\n<!-- QuantOS opening gap review 1 -->\n"
DATES = ("first_training_open", "last_training_open", "feature_date", "target_date")
MEASURES = ("index_close", "index_open", "estimate_bps", "actual_bps", "absolute_error_bps", "unchanged_error_bps")


def _validate(report):
    rows = report["observations"]
    if (not isinstance(rows, list) or len(rows) != TEST or report["holdouts"] != TEST
            or report["training"] != TRAIN or report["features"] != list(FEATURES)):
        raise ValueError("INCOMPLETE_GAP_REVIEW")
    previous = ""
    for row in rows:
        start, end, day, target = [date.fromisoformat(row[k]).isoformat() for k in DATES]
        if (not start < end <= day < target or previous > day
                or not all(row[k] == date.fromisoformat(row[k]).isoformat() for k in DATES)
                or not all(type(row[k]) in (int, float) and math.isfinite(row[k]) for k in MEASURES)
                or min(row["index_close"], row["index_open"]) <= 0):
            raise ValueError("INVALID_GAP_OBSERVATION")
        previous = target
        actual = (row["index_open"] / row["index_close"] - 1) * 10000
        error = abs(row["estimate_bps"] - actual)
        if not all(math.isclose(a, b, abs_tol=1e-8) for a,b in (
            (actual, row["actual_bps"]), (error, row["absolute_error_bps"]),
            (abs(actual), row["unchanged_error_bps"]),
        )):
            raise ValueError("GAP_ERROR_MISMATCH")
    for key, field in (("mae_bps", "absolute_error_bps"), ("unchanged_mae_bps", "unchanged_error_bps")):
        if not math.isclose(report[key], fmean(r[field] for r in rows), abs_tol=1e-8):
            raise ValueError("GAP_TOTAL_MISMATCH")
    return {
        "training": TRAIN, "features": list(FEATURES),
        "observations": [{k: r[k] for k in (*DATES, *MEASURES)} for r in rows],
    }


def generate(audit: dict):
    try:
        data = _validate(audit)
    except (KeyError, TypeError, ArithmeticError) as exc:
        raise ValueError("INCOMPLETE_GAP_REVIEW") from exc
    return render(ROOT, "gap", data)


def export(audit: dict, destination):
    publish(destination, MARKER, generate(audit))
