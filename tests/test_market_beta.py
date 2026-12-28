"""Date overlap, separate directional intercepts and signed market exposure."""
import json

import pytest

from core.market_beta import directional_beta, fit_returns, paired_closes
from core.regime_sizing_engine import MarketRegimeState, RegimeSizingEngine, SizingInputUnavailable
from core.trading_calendar import get_trading_days

M = [-.015, .015, -.01, .01, -.02, .02] * 8
A = [0.5*r + .01 if r > 0 else 1.75*r - .005 for r in M]
estimate = RegimeSizingEngine.calculate_stock_beta_and_hedge


def prices(returns):
    out = [100.]
    for change in returns:
        out.append(out[-1] * (1 + change))
    return out


def days():
    return [str(day) for day in get_trading_days("2026-01-02", "2026-11-25")]


def test_directional_fits_use_their_own_intercept_and_omit_flat_days():
    calc = estimate(prices(A + [.02]), prices(M + [0]))
    assert calc["beta_down_raw"] == pytest.approx(1.75)
    assert calc["beta_up_raw"] == pytest.approx(.50)
    assert calc["up_observations"] == calc["down_observations"] == 24
    assert calc["return_count"] == 49
    for sign, expected in ((-1, "DOWNSIDE"), (1, "UPSIDE")):
        result, status, count = directional_beta(A, [sign*.01] * len(A), downside=sign < 0)
        assert result is None and status == f"{expected}_VARIANCE_ZERO" and count == len(A)


def test_negative_beta_never_requests_an_additional_short():
    result = estimate(prices([-r for r in M]), prices(M), regime_name="PANIC_MELTDOWN")
    assert result["beta_raw"] == pytest.approx(-1)
    assert result["effective_beta"] == -1 and result["hedge_exposure_twd"] == 0
    assert result["micro_contracts"] == result["mtx_contracts"] == result["txf_contracts"] == 0


def test_alpha_and_statistical_uncertainty_use_the_unbounded_measured_slope():
    returns = [4.5*r+.0004 for r in M]
    result = estimate(prices(returns), prices(M), regime_name="UNKNOWN_REGIME")
    assert result["beta_raw"] == pytest.approx(4.5) and result["beta"] == 3.5
    assert result["alpha_ann_pct"] == 10.1 and result["beta_se"] < 1e-10
    assert result["hedge_size_available"] is False
    assert result["txf_contracts"] == 0
    fit = fit_returns([0.001] * len(M), M)
    assert fit.r_squared is None and fit.beta == 0 and fit.intercept == .001


def test_no_overlap_or_too_few_dates_never_reverts_to_tail_pairing(tmp_path):
    sessions = days()
    path = tmp_path / "index.json"
    path.write_text(json.dumps({"dates": sessions[-49:], "c": prices(M)}))
    with pytest.raises(SizingInputUnavailable, match="STALE_BENCHMARK_OR_ASSET"):
        estimate(prices(A), stock_dates=sessions[:49], twii_path=path)
    with pytest.raises(SizingInputUnavailable, match="INSUFFICIENT_ALIGNED"):
        estimate(prices(A), stock_dates=sessions[:40] + sessions[-9:], twii_path=path)
    with pytest.raises(SizingInputUnavailable, match="UNALIGNED"):
        estimate(prices(A), twii_closes=prices(M)[:-1])
    with pytest.raises(SizingInputUnavailable, match="UNALIGNED"):
        estimate(prices(A), twii_closes=prices(M), stock_dates=sessions[:49])
    # A small supplied sample must never be replaced with unrelated on-disk data.
    with pytest.raises(SizingInputUnavailable):
        estimate(prices(A), twii_closes=prices(M[:3]), stock_dates=sessions[-49:], twii_path=path)


def test_missing_observation_truncates_history_without_carry_or_date_shift():
    sessions = days()[:49]
    market = prices(M)
    market[0] = market[20] = None
    calc = estimate(prices(A), market, stock_dates=sessions, twii_dates=sessions)
    assert calc["first_close_date"] == sessions[21] and calc["observations"] == 28
    assert calc["beta_raw"] == pytest.approx(fit_returns(A[21:], M[21:]).beta)
    market[-1] = None
    with pytest.raises(SizingInputUnavailable, match="MISSING_FINAL_CLOSE"):
        estimate(prices(A), market, stock_dates=sessions, twii_dates=sessions)


def test_foreign_tail_cannot_change_a_dated_estimate():
    sessions = days()[:49]
    calc = estimate(prices(A), prices(M), stock_dates=sessions, twii_dates=sessions, as_of_date=sessions[25])
    late = estimate(prices(A)[:26] + [None] * 23, prices(M)[:26] + [-2] * 23, stock_dates=sessions,
                    twii_dates=sessions, as_of_date=sessions[25])
    assert calc == late and calc["last_close_date"] == sessions[25]
    with pytest.raises(SizingInputUnavailable, match="UNSORTED_OR_DUPLICATE_DATES"):
        estimate(prices(A), prices(M), stock_dates=sessions, twii_dates=sessions[:-1] + [sessions[-2]])


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), False, "0.5", None, -1., 10 ** 400])
def test_malformed_input_is_never_neutral(bad):
    with pytest.raises(ValueError):
        fit_returns([bad, *A[1:]], M)
    with pytest.raises(ValueError):
        paired_closes(prices(A), prices(M)[:-1] + [bad])
    with pytest.raises(SizingInputUnavailable):
        estimate(prices(A), prices(M), position_value_twd=bad)


def test_zero_value_row_neither_requires_a_beta_nor_blocks_the_funded_position(monkeypatch):
    mock = MarketRegimeState("2026-10-20", 20000, 19900, 19800, 180, .5, "RANGE_CHOP", .66, False, "fixture")
    monkeypatch.setattr(RegimeSizingEngine, "detect_regime", lambda *a, **k: mock)
    macro = RegimeSizingEngine.calculate_portfolio_macro_hedge
    base = {"symbol": "2603", "capital": 1_000_000, "beta": -.75}
    answer = macro([base, {"symbol": "2330", "capital": 0}], total_equity=2_000_000)
    assert answer["portfolio_beta"] == -.75 and answer["mtx_contracts"] == 0
    for invalid in [{"symbol": ""}, {"capital": -1}, {"capital": True}, {"beta": float("nan")}]:
        with pytest.raises(SizingInputUnavailable):
            macro([{**base, **invalid}], total_equity=2_000_000)
