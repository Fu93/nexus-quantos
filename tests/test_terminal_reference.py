"""Keep supplementary observations out of user data and mismatched sessions."""
import json
from pathlib import Path

import pytest

from api.services import terminal_reference as reference


@pytest.fixture
def marker(monkeypatch, tmp_path):
    monkeypatch.setattr(reference.paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(reference.paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(reference.paths, "PRICE_CACHE_DIR", tmp_path)
    day = {"mode": "FROZEN_HISTORICAL_DEMO_SNAPSHOT", "source": "examples/demo_snapshot/",
           "as_of_date": "2026-12-22", "scan_date": "2026-12-21", "bars_only": False}
    (tmp_path / "DEMO_SNAPSHOT.json").write_text(json.dumps(day))
    return day


def test_matches_instrument_day_and_unadjusted_close(marker):
    match = reference.closing_valuation
    assert match("2603", marker["scan_date"], 262)["pe"] == 7.14
    assert match("1104", "2026-10-22", 27)["pb"] == 0.75
    assert not match("0050", marker["scan_date"], 262)
    assert not match("2603", marker["scan_date"], 261)
    assert not match("2603", marker["as_of_date"], 262)
    assert not reference.market_context("2026-10-22")


def test_snapshot_identity_and_reference_integrity(monkeypatch, tmp_path, marker):
    meta = tmp_path / "DEMO_SNAPSHOT.json"
    for patch in ({"source": "user"}, {"scan_date": "2026-12-18"}, {"as_of_date": "2026-12-21"},
                  {"bars_only": True}, {"mode": "normal"}):
        meta.write_text(json.dumps({**marker, **patch}))
        assert reference.tape_closes() is None
    meta.write_text("{")
    assert reference.tape_closes() is None
    meta.write_text(json.dumps(marker))
    monkeypatch.setattr(reference.paths, "FROZEN_DEMO", False)
    assert reference.tape_closes() is None
    monkeypatch.setattr(reference.paths, "FROZEN_DEMO", True)
    assert reference.tape_closes()["taiex"] == 39520.69
    modified = tmp_path / "altered.json"
    modified.write_bytes(reference._FILE.read_bytes().replace(b"39520.69", b"12345.67"))
    monkeypatch.setattr(reference, "_FILE", modified)
    assert reference.tape_closes() is None
    assert not reference.closing_valuation("2603", marker["scan_date"], 262)


def test_benchmark_extension_is_read_only_and_requires_exact_history(tmp_path, marker):
    path = tmp_path / "TAIEX.csv"
    day = marker["scan_date"]
    assert not reference.benchmark_closes(day)
    original = (Path(__file__).resolve().parents[1] / "examples/demo_snapshot/price_cache/TAIEX.csv").read_bytes()
    path.write_bytes(original)
    assert not reference.benchmark_closes("2026-12-18")
    result = reference.benchmark_closes(day)
    assert result[day] == 39520.69 and result["2026-12-18"] == 38437.38
    assert path.read_bytes() == original
    path.write_bytes(original + b"2026-12-21,9999\n")
    assert not reference.benchmark_closes(day)


@pytest.mark.parametrize("patch", [
    {"year_month": "2026-10"}, {"year_month": "2026-12"}, {"filing_deadline": "2026-12-22"},
    {"pit_compliant": False}, {"yoy_pct": None}, {"yoy_pct": float("nan")}, {"yoy_pct": False}, {},
])
def test_monthly_growth_is_independent_of_eps_and_requires_eligible_period(monkeypatch, patch):
    from core.pit_engine import PITFinancialService
    from tools.build_decision_dashboard import _reported_revenue

    def records(code, *, as_of_date, months):
        assert (code, as_of_date, months) == ("2881", "2026-12-21", 1)
        return [{"year_month": "2026-11", "filing_deadline": "2026-12-10",
                 "pit_compliant": True, "yoy_pct": 0, **patch}]

    monkeypatch.setattr(PITFinancialService, "get_pit_revenue_history", records)
    value = _reported_revenue("2881", "2026-12-21")
    assert value == (None if patch else {"revenue_month": "2026-11", "revenue_yoy_pct": 0})
