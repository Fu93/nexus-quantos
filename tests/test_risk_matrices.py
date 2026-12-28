"""Explicit-matrix methods must reject unknown inputs and preserve units."""
import numpy as np
import pandas as pd
import pytest

from core.barra_risk_model import BarraRiskModel


@pytest.fixture
def model():
    return BarraRiskModel(["market", "sector"])


@pytest.mark.parametrize("bad", [[[]], [[1, 2]], [[1, 2]] * 8, [[1, np.nan]] * 8, [[True, False]] * 10])
def test_covariance_needs_real_variation(model, bad):
    with pytest.raises(ValueError):
        model.compute_shrunk_covariance(np.array(bad))


def test_single_series_decay_and_units(model):
    history = np.arange(7).reshape(-1, 1) / 100000
    w = np.exp2(np.arange(-6, 1) / 2)
    w /= w.sum()
    assert model.compute_exponential_weights(7, 2) == pytest.approx(w)
    sample = np.cov(history.T, aweights=w).item()
    assert abs(sample - model.compute_shrunk_covariance(history, half_life=2)[0, 0]) < 1e-18
    for full in (True, False):
        a = np.column_stack([history, history ** 2 * 10000])
        cov = model.compute_shrunk_covariance(a, enable_eigenfactor_adj=full)
        scaled = model.compute_shrunk_covariance(100 * a, enable_eigenfactor_adj=full)
        assert np.allclose(cov * 10000, scaled, rtol=1e-10, atol=0)
        assert np.linalg.eigvalsh(cov).min() > 0


@pytest.mark.parametrize("length,life", [(0, 1), (-4, 0), (True, 5), (4, -1), (7, np.nan), (1, False), (7, np.inf)])
def test_invalid_decay(model, length, life):
    with pytest.raises(ValueError):
        model.compute_exponential_weights(length, life)


def test_exposures_require_all_factors_and_full_observations(model):
    df = pd.DataFrame({"market": [1, 3, 7], "sector": [3, 6, 1]})
    out = model.standardize_factor_exposures(df)
    assert np.allclose(out.std(ddof=0), 1) and np.allclose(out.mean(), 0)
    for bad in (df[["market"]], df.assign(sector=2), df.assign(sector=[3, 5, np.nan])):
        with pytest.raises(ValueError):
            model.standardize_factor_exposures(bad)
    assert list(df.sector) == [3, 6, 1]


def test_wls_uses_sqrt_cap_as_weight_not_as_residual_multiplier(model):
    x = np.array([[1, -1], [1, 0], [1, 2], [1, .5]])
    y = np.array([.01, .03, .015, -.01])
    caps = np.array([1., 16., 9., .36])
    beta, resid = model.estimate_factor_returns_wls(y, x, caps)
    assert np.allclose(y, x @ beta + resid)
    assert np.allclose(x.T @ (np.sqrt(caps) * resid), 0)
    for inputs in ((y, x, caps - 2), (y, x * 0, caps), (y[1:], x, caps), (y, x, caps[:, None])):
        with pytest.raises(ValueError):
            model.estimate_factor_returns_wls(*inputs)


def test_hac_includes_the_requested_lags_without_an_absolute_variance_floor(model):
    series = np.array([1, -1, 3, 4, -2, -3.]) / 100000
    centered = series - series.mean()
    expected = np.mean(centered ** 2)
    for j in range(1, 6):
        expected += 2 * (1 - j / 6) * centered[j:].dot(centered[:-j]) / 6
    assert model.compute_newey_west_specific_risk(series, 5) == pytest.approx(expected, abs=1e-19)
    assert model.compute_newey_west_specific_risk(series * 0) == 0
    for args in ((series[:1], 0), (series, 6), (series, -1), ([1, 2, np.inf], 1)):
        with pytest.raises(ValueError):
            model.compute_newey_west_specific_risk(*args)


def test_variance_reconciles_on_supplied_daily_units_and_optional_tracking_error(model):
    x = np.array([[.3, .7], [2, -.1], [0., -1.]])
    spec = np.array([.003, .002, .004]) ** 2
    f = np.array([[3., 1.], [1., 2.]]) / 10000
    w, b = np.array([.5, .15, .35]), np.array([.8, .1, .1])
    covariance = x @ f @ x.T + np.diag(spec)
    report = model.decompose_portfolio_risk(w, x, f, spec, b, annualize=True)
    assert report["active_risk_pct"] == pytest.approx(100 * np.sqrt(252 * (w - b) @ covariance @ (w - b)))
    assert report["total_volatility_pct"] == pytest.approx(100 * np.sqrt(252 * w @ covariance @ w))
    assert report["specific_risk_variance"] == pytest.approx((w ** 2) @ spec)
    assert sum(report["factor_percentage_risk_contributions"].values()) == pytest.approx(report["factor_risk_pct"])
    assert sum(report[k] for k in ["factor_risk_pct", "specific_risk_pct"]) == pytest.approx(100)
    assert model.decompose_portfolio_risk(w, x, f, spec)["active_risk_pct"] is None
    assert model.decompose_portfolio_risk(w, x, f, spec, w)["active_risk_pct"] == 0
    for bad in (
        (w[:, None], x, f, spec), (w, x, f, spec[:, None]), (w, x, f, -spec), (w * 0, x, f, spec),
        (w, x, f, spec, b[:2]), (w, x, f * -1., spec), (w, x, np.tril(f), spec), (w, x, f, spec * np.nan),
    ):
        with pytest.raises(ValueError):
            model.decompose_portfolio_risk(*bad)


def test_brinson_partition_includes_every_instrument_once(model):
    w = np.array([.5, .5, 0.])
    b = np.array([.25, .25, .5])
    returns = np.array([.05, -.1, .02])
    out = model.compute_brinson_fachler_attribution(w, b, returns, [[0, 1], [2]], ["A", "B"])
    assert sum(out[k + "_effect_pct"] for k in ("allocation", "selection", "interaction")) == pytest.approx(
        100 * ((w - b) @ returns)
    )
    assert out["sectors_breakdown"][1]["selection_effect_pct"] == 0.
    assert out["sectors_breakdown"][1]["portfolio_return_pct"] is None
    for groups in ([[0, 1], [1, 2]], [[0], [2]], [[0], [1, -1]], [[0, 1], [True]], [[0, 1, 2]]):
        with pytest.raises(ValueError):
            model.compute_brinson_fachler_attribution(w, b, returns, groups, ["A", "B"])
    for bad in ((w * .9, b, returns), (w, b, returns * np.inf), (w, w, returns), (b, w, returns)):
        with pytest.raises(ValueError):
            model.compute_brinson_fachler_attribution(*bad, [[0, 1], [2]], ["A", "B"])
