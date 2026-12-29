"""Keep contribution arithmetic distinct from a full rerun of the scanner."""
import sys
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest

from scripts import audit_demo_universe as audit
from scripts import seed_demo_snapshot as demo


def test_exclusion_preserves_warmup_and_does_not_change_the_caller():
    dates = pd.bdate_range("2025-01-01", periods=70).strftime("%Y-%m-%d").tolist()
    data = {"2317": pd.DataFrame({"date": dates}), "2330": pd.DataFrame({"date": dates[2:]})}
    original, all_codes = demo._replay_inputs(data)
    calendar, investable = demo._replay_inputs(data, "2317")
    assert original == calendar == dates
    assert calendar[65::3] == dates[65::3]
    assert set(investable) == {"2330"}
    assert set(all_codes) == set(data) == {"2317", "2330"}
    with pytest.raises(demo.DemoError, match="known symbol"):
        demo._replay_inputs(data, "2881")
    with pytest.raises(demo.DemoError, match="known symbol"):
        demo._replay_inputs(investable, "2330")
    with pytest.raises(demo.DemoError, match="Insufficient"):
        demo._replay_inputs({"2330": data["2330"].head(65)})
    missing = {"2317": data["2317"], "2330": data["2330"].drop(66)}
    with pytest.raises(demo.DemoError, match="measured trading calendar"):
        demo._replay_inputs(missing, "2317")


def ledgers():
    first = {"date": "2026-05-07", "equity_twd": "1000", "scanned_symbols": "1", "drawdown_pct": "0"}
    close = {"date": "2026-05-08", "equity_twd": "1010", "scanned_symbols": "", "drawdown_pct": "0"}
    base = ({("2026-05-07", "2330"): "entered", ("2026-05-07", "2317"): "entered"},
            [{"stock_id": "2330", "net_twd": "13.23"}, {"stock_id": "2317", "net_twd": "-3.23"}],
            [first, close])
    trial = ({("2026-05-07", "2881"): "entered", ("2026-05-07", "2317"): "circuit_breaker_long"},
             [{"stock_id": "2881", "gross_twd": "9.48", "costs_twd": "2.06", "net_twd": "7.42"}],
             [first.copy(), {**close, "equity_twd": "1007.42"}])
    return base, trial


def test_the_omitted_name_is_removed_before_comparing_signal_keys():
    row = audit.compare(*ledgers(), "2330")
    assert row["static_remainder_twd"] == "-3.23"
    assert row["rerun_net_twd"] == "7.42"
    assert row["rerun_minus_static_twd"] == "10.65"
    assert row["added_candidates"] == row["changed_reasons"] == 1
    assert row["removed_candidates"] == 0


@pytest.mark.parametrize("change", [
    "order", "fill", "date", "schedule", "initial", "equity", "gross", "costs", "name",
])
def test_inconsistent_trial_is_rejected(change):
    base, (orders, fills, days) = ledgers()
    if change == "order":
        orders[("2026-05-07", "2330")] = "dup_stock"
    elif change == "fill":
        fills[0]["stock_id"] = "2330"
    elif change == "date":
        days[-1]["date"] = "2026-05-11"
    elif change == "schedule":
        days[0]["scanned_symbols"] = ""
    elif change == "initial":
        days[0]["equity_twd"] = "999"
    elif change == "equity":
        days[-1]["equity_twd"] = "1007.43"
    elif change in ("costs", "gross"):
        fills[0][change + "_twd"] = "0.00"
    with pytest.raises(ValueError):
        audit.compare(base, (orders, fills, days), "ZZZZ" if change == "name" else "2330")


def test_published_comparison_reconciles_with_original_fills_and_every_changed_path():
    rows = audit._read(audit.PUBLISHED / audit.SUMMARY)
    assert tuple(row["omitted_symbol"] for row in rows) == audit.SYMBOLS
    reasons, fills, days = audit._ledger(audit.PUBLISHED)
    for row in rows:
        code = row["omitted_symbol"]
        rest = [leg for leg in fills if leg["stock_id"] != code]
        assert Decimal(row["static_remainder_twd"]) == audit._sum(rest, "net_twd")
        assert Decimal(row["contribution_twd"]) + Decimal(row["static_remainder_twd"]) == Decimal("8346.70")
        net = Decimal(row["rerun_net_twd"])
        assert Decimal(row["gross_twd"]) - Decimal(row["costs_twd"]) == net
        assert net - Decimal(row["static_remainder_twd"]) == Decimal(row["rerun_minus_static_twd"])
        assert int(row["sessions"]) == len(days) == 219 and int(row["scans"]) == 74
        before = sum(symbol != code for _, symbol in reasons)
        assert int(row["candidates"]) == before + int(row["added_candidates"]) - int(row["removed_candidates"])
        assert 0 <= int(row["changed_reasons"]) <= before - int(row["removed_candidates"])
        assert 0 < int(row["entries"]) <= int(row["exit_fills"])
        assert Decimal(-100) < Decimal(row["max_drawdown_pct"]) <= 0
    assert [r["omitted_symbol"] for r in rows if Decimal(r["rerun_net_twd"]) < 0] == ["0050", "2330"]
    assert [r["omitted_symbol"] for r in rows
            if Decimal(r["rerun_net_twd"]) * Decimal(r["static_remainder_twd"]) < 0] == ["2454"]


def test_cli_never_replaces_existing_files_or_accepts_unknown_names(tmp_path, monkeypatch):
    private = tmp_path / "research.csv"
    private.write_text("do not replace")
    for flags in (["--omit", "ABC"], ["--output-dir", str(tmp_path)], ["--jobs", "0"]):
        monkeypatch.setattr(sys, "argv", ["audit", *flags])
        with pytest.raises(SystemExit) as error:
            audit.main()
        assert error.value.code == 2
    assert private.read_text() == "do not replace"


def test_changed_reference_ledger_is_refused(tmp_path):
    original = tmp_path / "ALL"
    original.mkdir()
    Path(original, audit.export.TABLES[0]).write_text("changed data")
    with pytest.raises(ValueError, match="Baseline differs"):
        audit.summarize(tmp_path, ["2330"])


def test_offline_selector_matches_all_twelve_replays():
    from html.parser import HTMLParser

    options = {}

    class Selector(HTMLParser):
        def handle_starttag(self, tag, attrs):
            fields = dict(attrs)
            if tag == "option" and "data-fixed" in fields:
                options[fields["value"]] = fields

    Selector().feed((audit.PUBLISHED / "index.html").read_text(encoding="utf-8"))
    assert set(options) == set(audit.SYMBOLS)
    for row in audit._read(audit.PUBLISHED / audit.SUMMARY):
        option = options[row["omitted_symbol"]]
        for key, column in (("fixed", "static_remainder_twd"), ("net", "rerun_net_twd"),
                            ("entries", "entries"), ("changes", "changed_reasons"),
                            ("added", "added_candidates"), ("removed", "removed_candidates")):
            assert option["data-" + key] == row[column]
