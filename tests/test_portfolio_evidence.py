"""The allocator must account for every requested asset, interval and cash dollar."""
from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from api.services import terminal_portfolio_service as service
from core.hrp_optimizer import HierarchicalRiskParityOptimizer
from core.portfolio_history import aligned_returns
from core.portfolio_optimizer import InstitutionalPortfolioOptimizer

ROOT = Path(__file__).resolve().parents[1]


def test_difference_only_after_aligning_closes():
    dates, returns = aligned_returns(
        {"a": (["2025-03-03", "2025-03-04", "2025-03-05"], [10, 100, 15]),
         "b": (["2025-03-05", "2025-03-03"], [36, 30])},
        min_returns=1,
    )
    assert dates == ["2025-03-03", "2025-03-05"]
    assert returns[0] == pytest.approx([0.5])
    assert returns[1] == pytest.approx([0.2])


@pytest.mark.parametrize("fault", [None, (["2025-01-02"], [23]), (["2025-01-02"] * 2, [2, 4]),
                                   (["2025-01-01", "2025-01-02"], [2, float("inf")]),
                                   (["2025-01-01", "2025-01-02"], [0, 12])])
def test_unusable_asset_identified_by_name(fault):
    history = (["2025-01-01", "2025-01-02"], [2, 3])
    with pytest.raises(ValueError, match="2882"):
        aligned_returns({"2330": history, "2454": history, "2882": fault}, min_returns=1)


@pytest.fixture
def data(monkeypatch, tmp_path):
    dates = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(40)]

    def cached(s, days):
        if s == "2882":
            return None
        return dates, [100 + (i % (5 if s == "2330" else 3)) + i / 3 for i in range(len(dates))]
    master = SimpleNamespace(lookup=lambda sym: SimpleNamespace(sector="24"))
    monkeypatch.setattr(service, "DATA_DIR", tmp_path)
    monkeypatch.setattr(service.DataProvider, "get_cached_close_series", staticmethod(cached))
    monkeypatch.setattr(service.SecuritiesMaster, "get", staticmethod(lambda: master))
    return service.TerminalPortfolioService.optimize_portfolio


def test_two_valid_symbols_do_not_mask_a_missing_one(data):
    with pytest.raises(ValueError, match="2882"):
        data(["2330", "2454", "2882"], 0.45, "MAX_SHARPE", 0.015)


@pytest.mark.parametrize("objective", ["HRP", "MAX_SHARPE", "MIN_VARIANCE", "RISK_PARITY"])
def test_comparison_explicitly_accounts_for_sector_and_cash(data, objective):
    primary = data(["2330", "2454"], 0.45, objective, 0.015, max_single_weight=0.3)
    reference = primary["hrp_comparison"]
    assert primary["overlapping_bars"] == 39
    assert primary["sample_start"] == "2025-01-01" and primary["sample_end"] == "2025-02-09"
    assert primary["cash_weight"] == pytest.approx(0.55)
    assert reference["max_sector_weight_limit"] is None
    assert reference["cash_weight"] == pytest.approx(0.40)
    assert reference["herfindahl_index"] == pytest.approx(0.34)
    for result in [primary, reference]:
        shares = list(result["weights"].values()) + [result["cash_weight"]]
        assert sum(shares) == pytest.approx(1)
        assert result["effective_n"] == pytest.approx(1 / sum(w ** 2 for w in shares), abs=0.005)


def test_cash_earns_the_same_risk_free_rate_as_the_sharpe_objective():
    opt = InstitutionalPortfolioOptimizer(
        symbols=["A", "B"], historical_returns=[[0.01, -0.01] * 20, [0.02, -0.01] * 20],
        risk_free_rate=0.02,
    )
    annual, _, sharpe = opt._portfolio_stats([0.3, 0.3], [0.02 / 252] * 2)
    assert annual == 2.0 and sharpe == 0.0


def test_hrp_applies_individual_sector_limits_even_when_total_capacity_exceeds_one():
    symbols = list("ABCDE")
    series = [[(i % (index + 3) - 2) * (0.0001 if index < 2 else 0.02)
               for i in range(100)] for index in range(len(symbols))]
    opt = InstitutionalPortfolioOptimizer(
        symbols=symbols, historical_returns=series, risk_free_rate=0.015,
        sector_map=dict(zip(symbols, ["semis", "semis", "travel", "travel", "bank"])),
        max_sector_weight=0.35, asset_bounds=[(0, 0.40)] * 5,
    )
    result = opt.optimize(objective="HRP", max_single_weight=0.4)
    assert sum(result.weights) == pytest.approx(1, abs=2e-6)
    assert sum(result.weights[:2]) <= 0.35 + 1e-6
    assert sum(result.weights[2:4]) <= 0.35 + 1e-6
    assert result.weights[-1] <= 0.35 + 1e-6


@pytest.mark.parametrize("weight", [0, -0.1, 1.01, float("nan")])
def test_reject_invalid_weight_instead_of_silently_relaxing(weight):
    hrp = HierarchicalRiskParityOptimizer(["A", "B"], [[1, 0], [0, 1]])
    with pytest.raises(ValueError):
        hrp.optimize(max_single_weight=weight)


def run_hrp(*args):
    return subprocess.run(
        [sys.executable, "main.py", "hrp", *args], cwd=ROOT,
        text=True, capture_output=True, timeout=30,
    )


def test_documented_hrp_window_and_source():
    run = run_hrp("--source", "demo", "--symbols", "2330,2454,2317,2382", "--days", "120", "--max-weight", "0.30")
    assert run.returncode == 0, run.stderr
    info = json.loads(run.stdout)
    assert info["overlapping_bars"] == 120 and info["source"] == "demo"
    assert info["sample_start"] < info["sample_end"]
    assert max(info["weights"].values()) <= 0.3
    assert sum(info["weights"].values()) + info["cash_weight"] == pytest.approx(1)


@pytest.mark.parametrize("args", [("--days", "0"), ("--days", "999999"),
                                  ("--symbols", "2330,2330"), ("--symbols", "2330,../2454")])
def test_reject_incomplete_or_ambiguous_hrp_panel(args):
    run = run_hrp("--source", "demo", *args)
    assert run.returncode == 2


def test_adv_spillover_cannot_buy_back_a_full_sector():
    opt = InstitutionalPortfolioOptimizer(
        symbols=list("ABCD"), historical_returns=[[0.01, -0.02, 0.02] * 15] * 4,
        sector_map={"A": "tech", "B": "tech", "C": "bank", "D": "bank"},
        max_sector_weight=0.45, risk_free_rate=0.015,
    )
    result = opt.optimize(
        objective="HRP", max_single_weight=0.4,
        prices=[100] * 4, adv_20_shares=[1_000_000, 1_000_000, 500, 500],
        portfolio_capital=1_000_000,
    )
    assert result.weights[2:] == pytest.approx([0.001, 0.001])
    assert sum(result.weights[:2]) <= 0.45 + 1e-9
    assert result.cash_weight == pytest.approx(0.548)


def test_bundled_hrp_applies_only_the_verified_0052_split():
    result = run_hrp("--symbols", "0052,0051,1104", "--source", "demo", "--max-weight", "1")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["sample_start"] == "2025-10-23" and data["overlapping_bars"] == 276
    assert data["sample_end"] == "2026-12-21"
    adjustment, = data["split_adjustments"]
    assert adjustment["symbol"] == "0052" and adjustment["new_per_old"] == 7
    # The 40 new sessions are already in post-split units.
    assert data["weights"] == pytest.approx({"0052": .123275141, "0051": .144541137, "1104": .732183722})
    short = run_hrp("--source", "demo", "--symbols", "0052,0051,1104", "--days", "60")
    assert json.loads(short.stdout)["split_adjustments"] == []


def test_split_is_specific_to_frozen_rows_and_never_chosen_by_symbol_alone(tmp_path):
    import csv
    from core.frozen_prices import split_history
    from core.risk_inputs import DEMO, _csv

    original = DEMO / "price_cache/0052.csv"
    contents = original.read_bytes()
    cutoff = date(2025, 11, 26)
    regular = _csv(original, cutoff)
    demo = _csv(original, cutoff, demo=True)
    assert regular["2025-11-14"] == (248.5, 5021929)
    assert demo["2025-11-14"] == (35.5, 5893574 * 7)
    assert regular["2025-11-17"] == (35.57, 27624828)
    assert demo["2025-11-17"] == (35.57, 4415657 * 7)
    assert not any("2025-11-18" < day < "2025-11-26" for day in demo)
    with original.open(encoding="utf-8-sig") as handle:
        history = list(csv.DictReader(handle))
    history[0]["close"] = "240"
    with pytest.raises(ValueError, match="differ"):
        split_history(original, history)
    other = tmp_path / "0052.csv"
    other.write_bytes(contents.replace(b"248.5,", b"240.5,"))
    with pytest.raises(ValueError, match="Unknown 0052"):
        _csv(other, cutoff, demo=True)
    assert _csv(other, cutoff)["2025-11-14"][0] == 240.5
    assert original.read_bytes() == contents
