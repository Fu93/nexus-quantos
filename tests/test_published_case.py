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

from scripts.export_demo_case import CHART_IMAGES, PUBLISHED, SYMBOL, order_examples, verify_charts, verify_window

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
    assert (e["outside_entries"], e["outside_exits"], e["outside_targets"], e["favorable_gaps"]) == (15, 22, 10, 23)
    assert round(e["reference_gross_twd"] - e["foregone_gap_twd"] - e["entry_drag_twd"] - e["exit_drag_twd"]
                 - run["charges"], 2) == run["net"]
    assert round(e["entry_costs_twd"] + e["exit_costs_twd"], 2) == run["charges"]
    assert run["latest"] == 0 and run["eligible"] == run["universe"] == 12
    assert all(b[-1] > 0 and 0 < b[3] <= b[4] <= b[2] for b in bars)
    assert [b[4] for b in bars if b[0] == decision["signal_date"]] == [decision["close"]]
    assert decision["signal_date"] < bars[-2][0] < bars[-1][0] == run["end"] < run["as_of"]
    curve = data["curve"]
    dates = [row[0] for row in curve]
    assert dates == sorted(set(dates)) and len(dates) == 120
    assert dates[-1] == run["end"] == "2026-12-21"
    assert dates[0] == "2026-06-29"
    for _, equity, index, positions, cash, value in curve:
        assert equity > 0 and index > 0 and cash >= 0 and value >= 0
        assert equity == pytest.approx(cash + value, abs=.005)
        assert (positions == 0) == (value == 0)
    for size, empty, mean_weight in ((30, 30, 0), (60, 52, 1.65), (120, 88, 5.30)):
        window = curve[-size:]
        assert sum(r[3] == 0 for r in window) == empty
        assert 100 * sum(r[5] / r[1] for r in window) / size == pytest.approx(mean_weight, abs=.005)
    for size, strategy, taiex in ((30, 0, -7.4715), (60, .9169, -17.3210), (120, -1.6254, -12.1760)):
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


def test_chart_publication_is_complete_and_matches_the_replay():
    from scripts.build_offline_case import CHARTS, REPORTS
    assert set(CHART_IMAGES) == set(CHARTS)
    assert {name for name in PUBLISHED if name.endswith(".html")} == set(REPORTS) - {"portfolio.html"}
    verify_charts(SITE, _published()["run"]["end"])
    with pytest.raises(ValueError, match="Chart Studio"):
        verify_charts(SITE, "2000-01-01")


def test_public_files_alone_reproduce_daily_cash_and_the_entire_decision_funnel():
    def read(name):
        with (SITE / f"case-{name}.csv").open(encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))

    orders, exits, daily = map(read, ("decisions", "exits", "daily"))
    assert (len(orders), len(exits), len(daily)) == (333, 131, 219)
    assert Counter(d["reason"] for d in orders) == {
        "entered": 79, "circuit_breaker_long": 150, "bear_long": 2,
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
    assert cash == Decimal("1008346.70")
    assert sum(int(r["borrow_blocked"] or 0) for r in daily) == 4

    run = _published()["run"]
    assert run["candidates"] == len(orders) == sum(int(r["candidates"] or 0) for r in daily)
    assert run["risk"] == 152 == sum(int(r["risk_blocked"] or 0) for r in daily)
    assert daily[-1]["date"] == run["end"]
    reasons = {(r["stock_id"], r["signal_date"]): r["reason"] for r in orders}
    assert reasons["1104", "2026-10-28"] == "circuit_breaker_long"
    assert reasons["2881", "2026-06-05"] == "dup_stock"


def test_export_rejects_stale_benchmark_or_partial_universe():
    case = _published()
    verify_window(case)
    with pytest.raises(ValueError, match="coverage"):
        verify_window({**case, "run": {**case["run"], "eligible": 7}})
    with pytest.raises(ValueError, match="closing dates"):
        verify_window({**case, "curve": case["curve"][:-1] + [case["curve"][-2]]})
    with pytest.raises(ValueError, match="closing dates"):
        verify_window({**case, "bars": case["bars"][:-1]})


@pytest.mark.parametrize("column,value", [(0, "2020-01-01"), (1, 0), (2, None), (2, float("nan")),
                                           (3, -1), (4, -1), (5, 1.23)])
def test_publication_requires_valid_daily_exposure(column, value):
    case = _published()
    case["curve"][1][column] = value
    with pytest.raises(ValueError, match="exposure"):
        verify_window(case)


def test_command_center_and_downloads_share_the_same_replay(paper_origin):
    from urllib.request import urlopen

    with urlopen(f"{paper_origin}/api/performance", timeout=30) as response:
        report = json.load(response)["data"]
    case = _published()
    fields = ("date", "total_equity", "benchmark_close", "open_positions", "cash", "market_value")
    assert [[p[k] for k in fields] for p in report["equity_curve"]] == case["curve"]
    with (SITE / "case-decisions.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    keys = ("stock_id", "signal_date", "reason", "entry_date")
    assert [tuple(d[k] or "" for k in keys) for d in report["review"]["decisions"]] == [
        tuple(d[k] for k in keys) for d in reversed(rows)
    ]
    assert report["review"]["net_pnl"] == case["run"]["net"]


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_readme_metrics_follow_the_public_chart_and_ledgers(lang):
    readme = (ROOT / ("README.md" if lang == "en" else "README.zh-TW.md")).read_text(encoding="utf-8")
    data = _published()
    curve, run = data["curve"], data["run"]
    peak = curve[0][1]
    drawdown = 0.0
    for row in curve:
        peak = max(peak, row[1])
        drawdown = min(drawdown, row[1] / peak - 1)
    returns = [curve[-1][i] / curve[0][i] - 1 for i in (1, 2)]
    comparison = next(line for line in readme.splitlines() if line.startswith("| 120 "))
    assert curve[0][0] in comparison and curve[-1][0] in comparison
    assert [v.strip() for v in comparison.split("|")[2:5]] == [
        f"{metric:.2%}".replace("-", "−") for metric in (*returns, drawdown)
    ]
    average = sum(row[5] / row[1] for row in curve) / len(curve)
    empty = sum(row[3] == 0 for row in curve)
    wealth = 1.0
    for prior, current in zip(curve, curve[1:]):
        wealth *= 1 + (1 - prior[4] / prior[1]) * (current[2] / prior[2] - 1)
    assert f"{wealth - 1:.2%}".replace("-", "−") in readme
    assert f"{(returns[0] - returns[1])*100:.2f}" in readme
    assert f"{(wealth - 1 - returns[0])*100:.2f}" in readme
    assert f"{average:.2%}" in readme
    assert (f"on {empty} closes" if lang == "en" else f"{empty} 天收盤") in readme
    for table, key in (("decisions", "candidates"), ("exits", "exits"), ("daily", "sessions")):
        assert any(f"[{run[key]} " in line and f"](docs/site/case-{table}.csv)" in line
                   for line in readme.splitlines())


def test_offline_comparison_uses_only_prior_close_weights():
    from scripts.compare_replay import compare, load_case

    short, medium, full = compare(*load_case())
    assert [row["cash_only"] for row in (short, medium, full)] == [30, 52, 88]
    assert short["matched"] == 0
    assert medium["matched"] * 100 == pytest.approx(.4473, abs=.00005)
    assert full["matched"] * 100 == pytest.approx(-.4638, abs=.00005)
    assert full["gap_pp"] == pytest.approx(-1.1616, abs=.00005)
    assert full["portfolio"] > full["taiex"] and full["portfolio"] < full["matched"]


@pytest.mark.parametrize("field", ["date", "cash_twd", "open_positions", "equity_twd",
                                   "market_value_twd", "gross_market_value_twd",
                                   "short_proceeds_twd", "locked_margin_twd"])
def test_comparison_rejects_drift_in_daily_ledger(field):
    from scripts.compare_replay import compare, load_case

    case, daily = load_case()
    daily[-1][field] = daily[-2]["date"] if field == "date" else "1"
    with pytest.raises(ValueError):
        compare(case, daily)


def test_comparison_cannot_drop_a_close_or_substitute_an_index():
    from scripts.compare_replay import compare, load_case

    case, daily = load_case()
    with pytest.raises(ValueError, match="ledger"):
        compare(case, daily[1:])
    case["curve"][80][2] = None
    with pytest.raises(ValueError, match="exposure"):
        compare(case, daily)
