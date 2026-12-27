"""A factor diagnostic must not certify missing or linearly dependent observations."""
import json
from datetime import date

import numpy as np
import pandas as pd
import pytest

from api.routers.terminal import get_terminal_factor_orthogonalization_route as api
from core import factor_orthogonalization as ortho
from core import paths, sector_sessions
from core.risk_inputs import DEMO
from taiwan_strategy.facade import _cross_section_inputs, _valuation_from_snapshot

Engine = ortho.FactorOrthogonalizationEngine


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", DEMO / "price_cache")
    monkeypatch.setattr(ortho, "settled_session", lambda: date(2026, 12, 24))


@pytest.mark.parametrize("broken", [False, True])
def test_missing_reports_have_no_vif_or_stability_judgment(monkeypatch, tmp_path, broken):
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(ortho, "last_closed_session", lambda: "2026-12-24")
    db = tmp_path / "institutional.db"
    if broken:
        db.write_bytes(b"incomplete")
    response = api()
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert json.loads(response.body) == {
        "status": "DATA_UNAVAILABLE", "available": False, "reason": "MISSING_MARKET_SESSIONS", "data": None,
    }
    assert db.is_file() is broken


def test_dated_cross_section_reproduces_all_five_factors_and_diagnostics(frozen):
    result = json.loads(api(20).body)
    assert result["available"]
    data = result["data"]
    assert data["start"] == "2026-09-21" and data["end"] == "2026-10-22" and data["source"] == "demo_csv"
    assert data["requested_size"] == 20 and data["universe_size"] == data["eligible_count"] == 9
    assert len(data["dates"]) == 21 and data["dates"] == sector_sessions.window(data["end"])[::-1]
    assert data["tickers"][:3] == ["2317", "2330", "2881"]
    assert not data["decay_reports"] and not data["crowding_reports"]
    evidence = data["evidence"]
    benchmark = np.array(evidence["taiex"])
    index = np.diff(benchmark) / benchmark[:-1]
    rows = []
    for code in data["tickers"]:
        levels = np.array(evidence["equities"][code]["closes"])
        volumes = evidence["equities"][code]["shares"]
        rets = np.diff(levels) / levels[:-1]
        row = [
            (np.prod(1 + rets[-5:]) - 1) * 100,
            (np.prod(1 + rets[:-5]) - 1) * 100,
            np.std(rets, ddof=1) * np.sqrt(252) * 100,
            np.polyfit(index, rets, 1)[0],
            np.mean(volumes[-5:]) / np.mean(volumes[-20:-5]),
        ]
        rows.append(row)
        assert [data["raw_values"][code][key] for key in data["factor_names"]] == pytest.approx(row)
    corr = np.corrcoef(rows, rowvar=False)
    assert np.allclose(data["raw_correlation_matrix"], corr)
    assert [r["vif"] for r in data["vif_reports"]] == pytest.approx(np.diag(np.linalg.inv(corr)))
    assert data["condition_number"] == pytest.approx(np.linalg.cond(corr))
    assert data["is_system_stable"] is False and data["vif_reports"][3]["status"] == "SEVERE"
    for field in ("lowdin_scores", "gram_schmidt_scores"):
        scores = np.array([[data[field][code][k] for k in data["factor_names"]] for code in data["tickers"]])
        assert np.allclose(scores.T @ scores / len(rows), np.eye(5)) and np.allclose(scores.mean(axis=0), 0)
    assert Engine().extract_empirical_cross_section(6)[0] == data["tickers"][:6]


def test_current_reports_must_match_source_dates_and_benchmark(frozen, monkeypatch, tmp_path):
    days, history = ortho._demo_history()
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    (tmp_path / "institutional.db").touch()
    monkeypatch.setattr(ortho, "last_closed_session", lambda: days[0])
    monkeypatch.setattr(sector_sessions, "read_panel", lambda *args: (days[:], history, {}))
    del history["2317"][days[1]]
    history["2330"][days[2]] = (100., 1.2)
    history["2603"][days[3]] = (1., 0)
    data = json.loads(api(6).body)["data"]
    assert data["source"] == "exchange_reports" and data["eligible_count"] == 6
    assert not {"2317", "2330", "2603"}.intersection(data["tickers"])
    history["2881"].clear()
    assert json.loads(api(25).body)["reason"] == "INSUFFICIENT_UNIVERSE"
    history["^TWII"].pop(days[-1])
    assert json.loads(api(25).body)["reason"] == "MISSING_BENCHMARK"
    days.pop()
    assert json.loads(api(25).body)["reason"] == "MISSING_MARKET_SESSIONS"


@pytest.mark.parametrize("bad", [0, 5, True, 6.2, 101, None])
def test_reject_impossible_sample_size_before_loading(bad, monkeypatch):
    monkeypatch.setattr(Engine, "_market_history", lambda e: pytest.fail("no read"))
    assert json.loads(api(bad).body)["reason"] == "INVALID_SAMPLE_SIZE"


@pytest.mark.parametrize("corr", [np.eye(0), np.ones((2, 2)), np.diag([.5, .5]),
                                  [[1., .5], [.6, 1.]], [[1., np.nan], [np.nan, 1.]]])
def test_invalid_or_singular_correlation_never_receives_pseudoinverse_pass(corr):
    with pytest.raises(ValueError):
        Engine.calculate_vif_and_condition_number(corr)


def test_high_collinearity_is_not_clipped_at_one_hundred():
    vif, condition = Engine.calculate_vif_and_condition_number([[1., .999], [.999, 1.]])
    assert vif == pytest.approx([1 / (1 - .999**2)] * 2)
    assert condition == pytest.approx(1999)


@pytest.mark.parametrize("method", ["lowdin", "gram_schmidt", "pca"])
def test_strategy_scores_require_a_complete_full_rank_sample(method):
    records = [{"a": i, "b": i * i} for i in range(1, 7)]
    cols = ["a", "b"]
    rows, diag = Engine.orthogonalize_cross_section(records, cols, method)
    assert diag["is_orthogonalized"] and diag["max_vif"] > 10
    assert "pure_alpha_score" not in records[0] and all("pure_alpha_score" in r for r in rows)
    assert abs(np.corrcoef([r["a_ortho"] for r in rows], [r["b_ortho"] for r in rows])[0, 1]) < 1e-9
    for bad in (None, float("inf"), float("nan"), "1", False):
        data = [*rows[:-1], dict(rows[-1], a=bad)]
        clean, diag = Engine.orthogonalize_cross_section(data, cols, method)
        assert not diag["is_orthogonalized"] and "pure_alpha_score" not in clean[0] and "b_ortho" not in clean[-1]
    for broken in (records[:3], [dict(r, a=r["b"]) for r in records], [dict(r, a=1) for r in records]):
        assert not Engine.orthogonalize_cross_section(broken, cols)[1]["is_orthogonalized"]
    with pytest.raises(ValueError):
        Engine.orthogonalize_cross_section(records, cols, method, weights={"a": False, "b": 0})


def test_half_life_needs_positive_stationary_decay():
    x = np.array([1., .25, .0625, .015625, .00390625, .0009765625])
    before = x.copy()
    assert Engine.calculate_factor_half_life(x).half_life_days == pytest.approx(.5)
    assert np.array_equal(before, x)
    for series in ([7] * 7, [1, -1] * 5, [1, 2, 4, 8, 16], [1, 2, 4, 8, np.nan]):
        assert Engine.calculate_factor_half_life(series).regime == "DATA_UNAVAILABLE"


def test_strategy_uses_twenty_returns_and_leaves_unobserved_inputs_missing():
    day = "2026-12-24"
    frame = pd.DataFrame({"date": sector_sessions.window(day)[::-1], "close": range(100, 121)})
    missing = _cross_section_inputs(None, frame, day)
    assert missing == dict(growth=None, quality=None, momentum=pytest.approx(20.), value=None, volatility=None)
    raw = {"rev_yoy": 0., "eps_q": -1., "pe_percentile": 88.}
    assert _cross_section_inputs(raw, frame.assign(atr_percentile=0), day) == dict(
        growth=0., quality=-1., value=12., volatility=0., momentum=pytest.approx(20.),
    )
    frame.loc[8, "date"] = frame.loc[7, "date"]
    assert _cross_section_inputs(raw, frame, day)["momentum"] is None
    assert _valuation_from_snapshot({"pe_percentile": True, "pb_percentile": 850}) == (None, None)
