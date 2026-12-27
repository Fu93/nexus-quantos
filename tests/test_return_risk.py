"""Historical portfolio risk must reconcile to the same dated closes at the supplied weights."""
import csv
from datetime import date
import json
from pathlib import Path

import numpy as np
import pytest

from api.routers.terminal import get_terminal_barra_decomposition_route as api
from core import paths, return_risk as risk
from core.barra_risk_model import BarraRiskModel
from core.factor_risk_model import FactorRiskEngine
from core.portfolio_review import review
from core.risk_inputs import DEMO


@pytest.fixture
def example(monkeypatch, tmp_path):
    from scripts.seed_demo_snapshot import stage_inputs
    stage_inputs(tmp_path, bars_only=True, complete=True)
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", tmp_path / "price_cache")
    return paths.PRICE_CACHE_DIR


def test_blank_server_never_returns_default_volatility(tmp_path, monkeypatch):
    from core import data_provider
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(risk, "last_closed_session", lambda: "2026-12-24")
    monkeypatch.setattr("core.risk_inputs.settled_session", lambda: date(2026, 12, 24))
    monkeypatch.setattr(data_provider.DataProvider, "get_cached_close_series", lambda *a, **kw: None)
    monkeypatch.setattr(data_provider.DataProvider, "get_kline", lambda *a, **kw: pytest.fail("no fallback"))
    response = api()
    result = json.loads(response.body)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert result["status"] == "DATA_UNAVAILABLE" and result["reason"] == "MISSING_PRICE_HISTORY"
    assert result["risk_decomposition"] is None and "total_volatility_pct" not in result
    assert "14.2" not in response.body.decode()
    assert result["affected"] == ["2330"] and not result["frozen"]
    assert not FactorRiskEngine.decompose_with_barra([{"symbol": "2330", "weight": 1}])["data_ok"]


@pytest.mark.parametrize("width", [20, 60, 120])
def test_equal_weight_fit_matches_independent_daily_window(example, width):
    data = json.loads(api(days=width).body)
    assert data["status"] == "success" and data["model"] == "market"
    assert data["weights"] == [.2] * 5 and data["end"] == "2026-12-21"
    assert data["last_observations"]["TAIEX"] == "2026-12-21"
    assert data["last_observations"]["2330"] == "2026-12-21"
    closes = []
    for symbol in [*risk.DEFAULT, "TAIEX"]:
        with (example / (symbol + ".csv")).open(encoding="utf-8-sig") as f:
            closes.append({r["date"]: float(r["close"]) for r in csv.DictReader(f) if float(r.get("volume", 1)) > 0})
    days = sorted(set.intersection(*(set(c) for c in closes)))[-width - 1:]
    levels = np.array([[s[d] for s in closes] for d in days])
    returns = np.diff(levels, axis=0) / levels[:-1]
    market = returns[:, -1]
    basket = np.mean(returns[:, :-1], axis=1)
    beta, intercept = np.polyfit(market, basket, 1)
    r2 = np.corrcoef(market, basket)[0, 1] ** 2
    residual = basket - beta * market - intercept
    estimates = data["risk_decomposition"]
    assert estimates["market_beta"] == pytest.approx(beta)
    assert estimates["daily_intercept_pct"] == pytest.approx(intercept * 100)
    assert estimates["total_volatility_pct"] == pytest.approx(np.std(basket, ddof=1) * np.sqrt(252) * 100)
    assert estimates["factor_risk_pct"] == pytest.approx(r2 * 100)
    assert estimates["residual_risk_pct"] == pytest.approx((1 - r2) * 100)
    assert estimates["active_risk_pct"] == pytest.approx(np.std(basket - market, ddof=1) * np.sqrt(252) * 100)
    assert data["start"] == days[0] and data["end"] == days[-1]
    assert [row["end"] for row in data["observations"]] == days[1:]
    assert [row["portfolio_pct"] for row in data["observations"]] == pytest.approx(basket * 100)
    assert [row["residual_pct"] for row in data["observations"]] == pytest.approx(residual * 100)
    assert sum(h["risk_contribution_pp"] for h in data["holdings"]) == pytest.approx(estimates["total_volatility_pct"])
    if width == 60:
        assert round(estimates["total_volatility_pct"], 2) == 42.87
        assert round(estimates["factor_risk_pct"], 2) == 91.11


def test_cash_and_explicit_weights_match_cli_and_adapter(example):
    specification = "2330:30%,2603:.1"
    data = json.loads(api(specification).body)
    assert data["end"] == "2026-12-21" and data["cash_weight"] == pytest.approx(.6)
    results = review(specification, source="demo")["metrics"]
    report = data["risk_decomposition"]
    assert report["market_beta"] == pytest.approx(results["beta"])
    assert report["total_volatility_pct"] == pytest.approx(results["annual_volatility_pct"])
    adapted = FactorRiskEngine.decompose_with_barra([{"symbol": "2330", "weight": .3}, {"symbol": "2603", "weight": .1}])
    assert adapted["data_ok"] and adapted["specific_risk_pct"] is None
    assert adapted["total_portfolio_vol_ann_pct"] == pytest.approx(report["total_volatility_pct"])
    double = BarraRiskModel().evaluate_live_portfolio_risk(["2330", "2603.TW"], [.6, .2])
    assert double["risk_decomposition"]["total_volatility_pct"] == pytest.approx(2 * report["total_volatility_pct"])
    assert double["risk_decomposition"]["factor_risk_pct"] == pytest.approx(report["factor_risk_pct"])


def test_market_plus_etf_spreads_separate_shared_variance_without_double_counting(example):
    result = json.loads(api(model="spreads").body)
    assert result["status"] == "success" and result["factors_count"] == 3
    observations = result["observations"]
    y = np.array([r["portfolio_pct"] for r in observations])
    x = np.array([r["moves_pct"] for r in observations])
    residual = np.array([r["residual_pct"] for r in observations])
    estimates = result["risk_decomposition"]
    assert y == pytest.approx(estimates["daily_intercept_pct"] + x @ [f["beta"] for f in result["factors"]] + residual)
    assert x.T @ residual == pytest.approx([0.] * 3, abs=1.e-9)
    assert sum(residual) == pytest.approx(0., abs=1.e-9)

    def explained(*columns):
        # Independent projection via the normal equations with an explicit intercept.
        mat = np.column_stack((np.ones(len(y)), x[:, columns]))
        pred = mat @ np.linalg.solve(mat.T @ mat, mat.T @ y)
        return 100 * (1 - np.var(y - pred) / np.var(y))

    market, mid, tech, total = explained(0), explained(0, 1), explained(0, 2), explained(0, 1, 2)
    assert [f["variance_share_pct"] for f in result["factors"]] == pytest.approx([
        market, (mid - market + total - tech) / 2, (tech - market + total - mid) / 2,
    ])
    assert round(total, 2) == 91.13 and round(market, 2) == 91.11
    assert total + estimates["residual_risk_pct"] == pytest.approx(100.)


@pytest.mark.parametrize("symbols", ["", " ", "../data", "2330,2330", "2603,2603.TW", "2330.TWO",
                                     "00687C", "2330,", "2330:10%,2603", "2330:0%", "2317:1,2603:.2"])
def test_no_default_or_rescaling_for_bad_inputs(symbols, monkeypatch):
    monkeypatch.setattr(risk, "panel", lambda *a, **kw: pytest.fail("invalid request must not read prices"))
    report = json.loads(api(symbols).body)
    assert not report["available"] and report["risk_decomposition"] is None


@pytest.mark.parametrize("bad", [[1], [True, .1], [0, 0], [-.05, .1], [.6, .41], [.1, float("inf")]])
def test_bad_weight_vector_never_becomes_equal_weight(bad):
    result = risk.evaluate(["2330", "2603"], bad)
    assert result["reason"] == "INVALID_WEIGHTS" and not result["available"]


def test_zero_variance_collinear_spreads_gaps_and_mixed_dates_fail_closed(tmp_path, monkeypatch):
    from core.risk_inputs import panel
    sample = panel(["2330", "0050", "0051", "0052"], source="demo", days=60)
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(risk, "panel", lambda *a, **kw: sample)
    assert risk.evaluate(days=30)["reason"] == "INVALID_WINDOW"
    assert risk.evaluate(model="guess")["reason"] == "INVALID_MODEL"
    assert risk.evaluate(["0050"], model="spreads")["reason"] == "PROXY_IN_PORTFOLIO"
    assert not FactorRiskEngine.decompose_with_barra([])["data_ok"]
    sample.returns["0051"] = sample.returns["0052"]
    assert risk.evaluate(["2330"], model="spreads")["reason"] == "UNIDENTIFIED_FACTORS"
    sample.returns["2330"] = [0.] * 60
    assert risk.evaluate(["2330"])["reason"] == "ASSET_VARIANCE_ZERO"
    sample.returns["TAIEX"] = [0.] * 60
    assert risk.evaluate(["2330"])["reason"] == "BENCHMARK_VARIANCE_ZERO"
    sample.dates.pop()
    assert risk.evaluate(["2330"])["reason"] == "INCOMPLETE_PANEL"


def test_same_process_file_removal_and_missing_session_invalidate_the_result(tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", tmp_path)
    for filename in ("2330.csv", "TAIEX.csv"):
        shutil.copy2(DEMO / "price_cache" / filename, tmp_path / filename)
    assert json.loads(api("2330").body)["available"]
    p = tmp_path / "2330.csv"
    lines = p.read_text().splitlines()
    p.write_text("\n".join(lines[:-4] + lines[-3:]))
    assert json.loads(api("2330").body)["reason"] == "PRICE_HISTORY_GAP"
    p.unlink()
    assert not json.loads(api("2330").body)["available"]


def test_only_explicit_cache_venues_are_comparable(monkeypatch, tmp_path):
    from core import data_provider

    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(risk, "last_closed_session", lambda: "2026-10-22")
    monkeypatch.setattr("core.risk_inputs.settled_session", lambda: date(2026, 10, 22))
    seen = []

    def read(symbol, days):
        seen.append(symbol)
        return ["2026-10-22"], [100.]

    monkeypatch.setattr(data_provider.DataProvider, "get_cached_close_series", staticmethod(read))
    assert risk.evaluate(["6488", "2330"])["status"] == "DATA_UNAVAILABLE"
    assert seen == ["6488.TWO", "2330.TW", "^TWII"]
    missing = risk.evaluate(["6488", "2330"])
    assert missing["needed_closes"] == 61 and missing["common_closes"] == 1
    assert missing["affected"] == ["6488", "2330", "TAIEX"]
