"""Reconcile the current TWSE AGM export with the suspension history.

Compare annual meeting and closure dates, preserving revisions and omitted
end dates. The current export is unsuitable for historical signal generation.
Downloads require --fetch. The cache contains only the fields needed here.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, timedelta
import json
from pathlib import Path

from core.margin_history import _download
from core.market_time import market_today
from core.recall_notices import TWSE_FIELDS, parse_event, roc_date
from core.tw_mandatory_recall_engine import TaiwanMandatoryRecallEngine, scheduled_session

MEETINGS = "https://openapi.twse.com.tw/v1/opendata/t187ap38_L"
HISTORY = "https://www.twse.com.tw/rwd/zh/marginTrading/BFI84U2"
COLUMNS = ("公司代號", "股東常(臨時)會日期-常或臨時", "股東常(臨時)會日期-日期",
           "停止過戶起訖日期-起", "停止過戶起訖日期-訖", "公告日期")


def _collect(through):
    period = f"startDate={through.year}0101&endDate={through:%Y%m%d}&stockNo=&response=json"
    export = _download(MEETINGS)
    if not isinstance(export, list) or not export:
        raise ValueError("Empty shareholder meeting report")
    dates = [[row[k] for k in COLUMNS] for row in export]
    return {"meetings": dates, "history": _download(f"{HISTORY}?{period}")}


def compare(data, through):
    history, meetings = data["history"], data["meetings"]
    if (history["stat"] != "OK" or history["fields"] != TWSE_FIELDS or not history["data"]
            or history["total"] != len(history["data"])
            or history["params"]["startDate"] != f"{through.year}0101"
            or history["params"]["endDate"] != through.strftime("%Y%m%d")
            or history["params"]["stockNo"] != ""):
        raise ValueError("Suspension report does not cover the requested period")
    by_issuer = defaultdict(set)
    deferred = missing_end = 0
    wrong_spans = []
    for row in history["data"]:
        event = parse_event("TWSE", row)
        symbol = event["symbol"]
        start, end = event["scheduled_recall_date"], event["halt_short_selling_end_date"]
        if event["reason"] == "股東常會":
            by_issuer[symbol].add(start)
        deferred += int(event["emergency_deferral"])
        if not end:
            missing_end += 1
            continue
        planned = date.fromisoformat(start)
        for _ in range(3):
            planned += timedelta(days=1)
            while not scheduled_session(planned):
                planned += timedelta(days=1)
        if planned.isoformat() != end:
            wrong_spans.append([symbol, start, end, planned.isoformat()])

    annual = excluded = 0
    closures = []
    deadlines = []
    compared = set()
    for symbol, kind, meeting, first, last, _ in meetings:
        agm = roc_date(meeting)
        if agm.year != through.year:
            continue
        if kind == "臨時會":
            excluded += 1
            continue
        if kind != "常會":
            raise ValueError("Unknown meeting type")
        annual += 1
        calc = TaiwanMandatoryRecallEngine.derive_agm_recall_schedule(agm.isoformat())
        if roc_date(first).isoformat() != calc["book_closure_start_date"] or roc_date(last) != agm:
            closures.append([symbol, meeting, first, last])
        if symbol in by_issuer:
            compared.add(symbol)
            if calc["scheduled_recall_date"] not in by_issuer[symbol]:
                deadlines.append([symbol, calc["scheduled_recall_date"], sorted(by_issuer[symbol])])
    if not annual or not compared:
        raise ValueError("No matching AGM export. Use a saved export from the requested year.")
    return {
        "through": through.isoformat(), "suspensions": history["total"],
        "unknown_ends": missing_end, "emergency_deferrals": deferred,
        "agm_rows": annual, "excluded_extraordinary": excluded,
        "matched_issuers": len(compared),
        "multiple_agm_starts": sorted(s for s in compared if len(by_issuer[s]) > 1),
        "span_differences": wrong_spans, "closure_differences": closures,
        "no_matching_announcement": deadlines,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path, help="Local JSON cache (never overwritten)")
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--fetch", action="store_true", help="Retrieve uncached public reports")
    args = parser.parse_args(argv)
    if args.through >= market_today():
        parser.error("Select a completed period ending before today in Taiwan")
    try:
        create = args.fetch and not args.file.exists()
        raw = _collect(args.through) if create else json.loads(args.file.read_text(encoding="utf-8"))
        result = compare(raw, args.through)
        if create:
            with args.file.open("x", encoding="utf-8") as output:
                json.dump(raw, output, ensure_ascii=False, allow_nan=False)
    except (OSError, TypeError, KeyError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))
    return int(bool(result["span_differences"] or result["closure_differences"]
                    or result["no_matching_announcement"]))


if __name__ == "__main__":
    raise SystemExit(main())
