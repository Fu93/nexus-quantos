"""Publish only receipts and common closes that a fresh offline run reproduces."""
from __future__ import annotations

from collections import Counter
import csv
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.export_demo_case import PUBLISHED, SYMBOL, order_examples

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "docs" / "site"


def _published():
    data = (SITE / "case.js").read_text(encoding="utf-8")
    return json.loads(data.split("window.QUANTOS_CASE = ", 1)[1].strip().removesuffix(";"))


def test_publication_matches_a_new_run(tmp_path):
    # Isolation matters: CI can have a real or synthetic test DB in the root.
    # Run the user-facing command in a separate interpreter, in an empty cwd.
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/export_demo_case.py"), "--check"],
        cwd=tmp_path, check=True, timeout=180,
    )
    assert not list(tmp_path.iterdir())


def test_publication_distinguishes_the_signal_day_from_the_later_close():
    data = _published()
    run, bars, decision = data["run"], data["bars"], data["decision"]
    assert decision["stock_id"] == SYMBOL and decision["entry_date"] is None
    assert decision["breaker_active"] and decision["trade_sharpe"] < 0
    assert decision["sample_size"] == 20 and decision["period"] == "mid"
    assert run["entries"] + run["risk"] + run["duplicates"] + run["borrow_blocked"] == run["candidates"]
    assert run["borrow_blocked"] == 4 and run["entries"] == 79
    e = run["execution"]
    assert (e["outside_entries"], e["outside_exits"], e["outside_targets"], e["favorable_gaps"]) == (15, 23, 11, 24)
    assert round(e["reference_gross_twd"] - e["foregone_gap_twd"] - e["entry_drag_twd"] - e["exit_drag_twd"]
                 - run["charges"], 2) == run["net"]
    assert round(e["entry_costs_twd"] + e["exit_costs_twd"], 2) == run["charges"]
    assert run["latest"] == 0 and 0 < run["eligible"] < run["universe"]
    assert all(b[-1] > 0 and 0 < b[3] <= b[4] <= b[2] for b in bars)
    assert [b[4] for b in bars if b[0] == decision["signal_date"]] == [decision["close"]]
    assert decision["signal_date"] < bars[-2][0] < bars[-1][0] == run["end"] < run["as_of"]
    curve = data["curve"]
    dates = [row[0] for row in curve]
    assert dates == sorted(set(dates)) and len(dates) == 120
    assert dates[-1] < run["end"]
    for _, equity, index, positions, cash, value in curve:
        assert equity > 0 and index > 0 and cash >= 0 and value >= 0
        assert equity == pytest.approx(cash + value, abs=.005)
        assert (positions == 0) == (value == 0)
    for size, empty, mean_weight in ((30, 30, 0), (60, 52, 1.65), (120, 87, 5.65)):
        window = curve[-size:]
        assert sum(r[3] == 0 for r in window) == empty
        assert 100 * sum(r[5] / r[1] for r in window) / size == pytest.approx(mean_weight, abs=.005)
    for size, strategy, taiex in ((30, 0, -7.7393), (60, .9184, -19.4503), (120, -1.4975, -13.7629)):
        for column, expected in ((1, strategy), (2, taiex)):
            actual = 100 * (curve[-1][column] / curve[-size][column] - 1)
            assert actual == pytest.approx(expected, abs=.0001)


def test_every_public_ticket_is_an_actual_paper_outcome():
    data = _published()
    previous, close = data["bars"][-2:]
    ticket = data["paper"]
    assert ticket == order_examples(previous[4], close[4])
    assert len({(row["lots"], row["limit"]) for row in ticket["orders"]}) == 15
    for row in ticket["orders"]:
        limit = row["limit"]
        if not ticket["low"] <= limit <= ticket["high"]:
            assert row["reason"] == "PRICE_BAND" and "price" not in row
        elif limit < close[4]:
            assert row["reason"] == "LIMIT_NOT_MARKETABLE" and "price" not in row
        else:
            assert row["price"] == close[4] and row["status"] == "FILLED"
            assert ticket["cash"] - row["cash_after_sale"] == pytest.approx(
                row["buy_fee"] + row["sell_fee"] + row["tax"], abs=.005
            )


def test_public_bundle_needs_no_remote_scripts_or_private_identifiers():
    for name in (*PUBLISHED, "index.html", "site.js"):
        source = (SITE / name).read_text(encoding="utf-8")
        assert '<script src="http' not in source
        assert "TW-OMS-" not in source and "QUANTOS_API_TOKEN" not in source
    for screen in ("overview", "decisions", "ticket"):
        for lang in ("en", "zh"):
            image = ROOT / "docs/assets" / f"replay_{screen}_{lang}.png"
            assert image.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_public_files_alone_reproduce_daily_cash_and_the_entire_decision_funnel():
    def read(name):
        with (SITE / f"case-{name}.csv").open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    orders, exits, daily = map(read, ("decisions", "exits", "daily"))
    assert (len(orders), len(exits), len(daily)) == (329, 132, 219)
    assert Counter(d["reason"] for d in orders) == {
        "entered": 79, "circuit_breaker_long": 146, "bear_long": 2,
        "dup_stock": 98, "short_inventory_unavailable": 4,
    }
    keys = ("stock_id", "signal_date", "entry_date")
    entered = {tuple(d[k] for k in keys) for d in orders if d["reason"] == "entered"}
    assert entered == {tuple(x[k] for k in keys) for x in exits}
    assert all(not x["entry_date"] and x["direction"] == "-1" for x in orders if x["reason"].startswith("short_"))
    flow = Counter()
    for x in exits:
        assert x["direction"] == "1"
        assert x["signal_date"] < x["entry_date"] <= x["exit_date"]
        count = int(x["quantity"])
        gross = count * (Decimal(x["exit_price"]) - Decimal(x["entry_price"]))
        assert gross == Decimal(x["gross_twd"]) == Decimal(x["costs_twd"]) + Decimal(x["net_twd"])
        assert gross == Decimal(x["reference_gross_twd"]) - sum(
            Decimal(x[k]) for k in ("foregone_gap_twd", "entry_drag_twd", "exit_drag_twd")
        )
        flow[x["entry_date"]] -= count * Decimal(x["entry_price"]) + Decimal(x["entry_costs_twd"])
        flow[x["exit_date"]] += count * Decimal(x["exit_price"]) - Decimal(x["exit_costs_twd"])
    cash = Decimal(1000000)
    for row in daily:
        cash += flow[row["date"]]
        assert cash == Decimal(row["cash_twd"])
        assert cash + Decimal(row["market_value_twd"]) == Decimal(row["equity_twd"])
    assert cash == Decimal("1001999.63")
    assert sum(int(r["borrow_blocked"] or 0) for r in daily) == 4
