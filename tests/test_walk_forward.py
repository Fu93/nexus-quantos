"""The fit sees training sessions only. Empty test windows remain in the denominator."""
from dataclasses import replace
import json
from pathlib import Path

import pandas as pd
import pytest

from taiwan_strategy.backtest import walkforward as wf
from taiwan_strategy.backtest.engine import BacktestConfig, run_backtest


SOURCE = Path(__file__).parents[1] / "examples/demo_snapshot/price_cache/2330.csv"


def _bars():
    frame = pd.read_csv(SOURCE, parse_dates=["date"])
    return frame[frame.volume > 0].reset_index(drop=True)


def _signals(frame, days):
    return pd.DataFrame([{
        "stock_id": "2330", "signal_date": frame.date[i], "period": "short",
        "entry_price": frame.close[i], "direction": 1, "confidence": 78.0,
        "atr": 21.0, "stop_mult": 2.0, "industry": "semiconductors", "regime": "bull",
    } for i in days])


def _date(frame, i):
    return frame.date[i].date().isoformat()


def _config(frame, last=43):
    return BacktestConfig(start_date=_date(frame, 20), end_date=_date(frame, last),
                          enable_circuit_breaker=False, initial_capital=50_000_000)


@pytest.mark.parametrize("periods", [(2, 3, 0), (2, 3, -1), (0, 3, 3), (3, 1, 1), (4, 3, 1.5)])
def test_invalid_windows_cannot_hang_or_create_one_point_sharpes(periods):
    with pytest.raises(ValueError):
        wf._generate_date_windows([], *periods)


def test_walk_forward_keeps_quiet_tail_and_fits_without_seeing_the_test(monkeypatch):
    prices = _bars()
    signals = _signals(prices, [20, 23, 28, 30, 34])
    original = signals.copy()
    config = _config(prices)
    calls = []

    def observe(cfg, rows, frames, regimes):
        assert all(frame.date.max() <= cfg.end_date for frame in frames.values())
        assert cfg.start_date <= rows.signal_date.min() <= rows.signal_date.max() <= cfg.end_date
        assert cfg.initial_capital == config.initial_capital
        assert not cfg.enable_circuit_breaker
        assert set(regimes) == set(rows.signal_date)
        calls.append((cfg.start_date, cfg.end_date))
        return run_backtest(cfg, rows, frames, regimes)

    monkeypatch.setattr(wf, "run_backtest", observe)
    result = wf.run_walk_forward(signals, {"2330": prices}, config, 9, 5, 5)
    assert result.total_windows == 3
    first, second, third = result.windows
    assert first.is_start == _date(prices, 20) and first.is_end == _date(prices, 28)
    assert first.oos_start == _date(prices, 29) and first.oos_trades > 0
    assert second.oos_start == _date(prices, 34)
    assert third.oos_end == _date(prices, 43) and third.oos_trades == 0
    assert third.oos_return == 0 and third.oos_metrics["total_trades"] == 0
    assert result.oos_avg_return == pytest.approx((first.oos_return + second.oos_return) / 3)
    assert result.oos_positive_ratio == sum(w.oos_return > 0 for w in result.windows) / 3
    assert calls[:16] == [(first.is_start, first.is_end)] * 16
    assert calls[16] == (first.oos_start, first.oos_end)
    pd.testing.assert_frame_equal(signals, original)
    assert pd.api.types.is_datetime64_any_dtype(prices.date)
    summary = wf.walkforward_summary_to_dict(result)
    assert summary["windows"][-1]["status"] == "FLAT"
    assert summary["cash_windows"] == 1
    json.dumps(summary, allow_nan=False)


def test_no_fit_cannot_masquerade_as_a_successful_model():
    prices = _bars()
    signals = _signals(prices, [20, 29, 37])
    signals["regime"] = "bear"
    result = wf.run_walk_forward(signals, {"2330": prices}, _config(prices), 9, 5, 5)
    assert len(result.windows) == 3
    assert result.oos_avg_sharpe is None and result.avg_overfit_ratio is None
    assert result.is_overfitted is None and result.consistency_score is None
    assert result.oos_avg_return == 0.0
    for window in result.windows:
        assert window.best_stop_mult is None and window.best_max_hold is None
        assert window.overfit_ratio is None and window.status == "NO_FIT"
        assert not window.oos_trades
    assert "實盤" not in result.recommendation


def test_unavailable_is_distinct_from_flat_and_never_fabricates_a_ratio():
    frame = _bars()
    for inputs, size in [(pd.DataFrame(), 43), (_signals(frame, [20]), 23), (_signals(frame, [20]), 42)]:
        result = wf.run_walk_forward(inputs, {"2330": frame}, _config(frame, size), 9, 5, 5)
        summary = wf.walkforward_summary_to_dict(result)
        assert summary["total_windows"] == 0
        assert summary["oos_avg_return"] is None and summary["oos_positive_ratio"] is None
        assert summary["avg_overfit_ratio"] is None and summary["is_overfitted"] is None
        assert summary["recommendation"]


def test_reject_bad_calendar_missing_quotes_and_unspecified_regimes():
    prices = _bars()
    rows = _signals(prices, [20, 29])
    config = _config(prices)
    with pytest.raises(ValueError, match="Duplicate"):
        wf.run_walk_forward(rows, {"2330": pd.concat([prices, prices.iloc[[21]]])}, config)
    with pytest.raises(ValueError, match="quote"):
        wf.run_walk_forward(rows, {"2330": prices.drop(20)}, config)
    with pytest.raises(ValueError, match="regime"):
        wf.run_walk_forward(rows, {"2330": prices}, config, regime_at_date={config.start_date: "bull"})
    with pytest.raises(ValueError, match="regime"):
        wf.run_walk_forward(pd.concat([rows, rows.iloc[:1].assign(regime="bear")]), {"2330": prices}, config)
    with pytest.raises(ValueError, match="T_close"):
        wf.run_walk_forward(rows, {"2330": prices}, replace(config, entry_mode="T_close"))


def test_sensitivity_handles_flat_sharpe_without_zero_filling():
    prices = _bars()
    rows = _signals(prices, [43])
    result = wf.run_parameter_sensitivity_analysis(rows, {"2330": prices}, _config(prices))
    assert len(result["sensitivity_grid"]) == 5
    assert result["is_stable"] is None and result["coefficient_of_variation"] is None
    assert result["sharpe_mean"] is None and result["sharpe_std"] is None
    assert all(row["sharpe"] is None for row in result["sensitivity_grid"])
    json.dumps(result, allow_nan=False)


def test_endpoint_counts_sessions_once_and_invalidates_on_data_change(tmp_path, monkeypatch):
    from api.routers import signals as router

    monkeypatch.chdir(tmp_path)
    assert router.get_walkforward()["data"]["reason"] == "WALKFORWARD_CACHE_MISSING"
    root = tmp_path / "data/results/walkforward"
    (root / "prices").mkdir(parents=True)
    bars = _bars().iloc[:191].copy()
    bars.to_parquet(root / "prices/2330.parquet", index=False)
    _signals(bars, [20, 31]).to_parquet(root / "signals.parquet", index=False)
    # Add other bundled stocks on the same dates. 171 sessions fit 3 short windows.
    for symbol in ("2317", "2382"):
        other = pd.read_csv(SOURCE.with_name(symbol + ".csv"), parse_dates=["date"])
        other[other.date.isin(bars.date)].to_parquet(root / f"prices/{symbol}.parquet", index=False)

    response = router.get_walkforward()
    assert response["status"] == "success"
    data = response["data"]
    assert data["precommitted_open"] is True and data["initial_capital_twd"] == 10_000_000
    assert (data["train_days"], data["test_days"], data["total_windows"]) == (80, 30, 3)
    assert data["unused_sessions"] == 1
    assert data["cash_windows"] == 3
    assert data["windows"][-1]["status"] == "NO_FIT"
    assert data["oos_positive_ratio"] == 0 and data["oos_avg_sharpe"] is None
    json.dumps(response, allow_nan=False)
    assert router.get_walkforward() == response

    pd.DataFrame().to_parquet(root / "signals.parquet")
    assert router.get_walkforward()["data"]["reason"] == "WALKFORWARD_INPUT_EMPTY"
    (root / "signals.parquet").unlink()
    assert router.get_walkforward()["data"]["reason"] == "WALKFORWARD_CACHE_MISSING"


def test_api_training_grid_locks_sizes_without_the_next_open(tmp_path, monkeypatch):
    from api.routers import signals as router

    monkeypatch.chdir(tmp_path)
    root = tmp_path / "data/results/walkforward"
    (root / "prices").mkdir(parents=True)
    # Hold all terms of each trial fixed except the first execution price.
    bars = _bars().iloc[:191][["date"]].copy()
    bars = bars.assign(open=100., high=101., low=99., close=100., volume=2_000_000)
    _signals(bars, [20]).assign(atr=2.).to_parquet(root / "signals.parquet", index=False)
    submitted = {}

    def observe(cfg, rows, frames, regimes):
        result = run_backtest(cfg, rows, frames, regimes)
        for order in result.decisions:
            assert order["signal_date"] == _date(bars, 20) and order["entry_date"] == _date(bars, 21)
            assert order["order_shares"] == order["filled_shares"] > 0
            submitted[cfg.override_stop_mult, cfg.override_max_hold] = (
                order["order_shares"], order["reserve_price"], order["reserved_cash"])
        return result

    monkeypatch.setattr(wf, "run_backtest", observe)
    grids = []
    for opening in (96., 104.):
        submitted.clear()
        bars.loc[21, ["open", "low", "high"]] = [opening, 95., 105.]
        bars.to_parquet(root / "prices/2330.parquet", index=False)
        response = router.get_walkforward()
        assert response["status"] == "success", response.get("message")
        grids.append(dict(submitted))
    assert len(grids[0]) == 16 and grids[0] == grids[1]


def test_ratio_is_undefined_on_a_training_loss_and_a_tiny_sample_never_gets_a_pass():
    result = wf.WalkForwardResult()
    for i, ratio in enumerate([None, 0.8, 1.2]):
        result.windows.append(wf.WindowResult(
            i, "a", "b", "c", "d", best_stop_mult=2.0, oos_return=1.0, oos_trades=2,
            is_return=-1.0 if i == 0 else 2.0, overfit_ratio=ratio, oos_metrics={"sharpe": i + 1},
        ))
    wf._summarize(result)
    assert result.windows[0].status == "NONPOSITIVE_IS"
    assert result.avg_overfit_ratio == 1 and result.is_overfitted is None
    assert result.recommendation == "INSUFFICIENT_COMPARABLE_WINDOWS"
    result.windows.append(wf.WindowResult(
        3, "a", "b", "c", "d", best_stop_mult=3.0, is_return=2, oos_trades=3,
        overfit_ratio=-1, oos_return=-2.0, oos_metrics={"sharpe": -1},
    ))
    wf._summarize(result)
    assert result.is_overfitted and result.recommendation == "LOW_RETENTION"
    assert result.windows[-1].status == "OVERFIT"
    assert 0 <= result.consistency_score <= 100
    result.windows[-1].overfit_ratio = 0.5
    wf._summarize(result)
    assert result.is_overfitted is False and result.recommendation == "DESCRIPTIVE_ONLY"
    assert result.windows[-1].status == "OK"


def test_fit_fails_closed_on_future_input():
    frame = _bars()
    cfg = _config(frame)
    with pytest.raises(ValueError, match="boundary"):
        wf.fit_parameters(cfg, _signals(frame, [22]).assign(signal_date=_date(frame, 22)),
                          {"2330": frame.assign(date=frame.date.dt.strftime("%Y-%m-%d"))})


def test_endpoint_rejects_inconsistent_or_corrupt_inputs(tmp_path, monkeypatch):
    from api.routers import signals as router

    monkeypatch.chdir(tmp_path)
    root = tmp_path / "data/results/walkforward"
    (root / "prices").mkdir(parents=True)
    path = root / "signals.parquet"
    path.write_bytes(b"malformed")
    error = router.get_walkforward()
    assert error["status"] == "error" and error["data"]["reason"] == "WALKFORWARD_INTERNAL_ERROR"
    assert str(tmp_path) not in json.dumps(error)
    frame = _bars()
    _signals(frame, [20]).to_parquet(path, index=False)
    frame.to_parquet(root / "prices/2330.parquet", index=False)

    def replace_inputs(*args, **kwargs):
        pd.DataFrame().to_parquet(path, index=False)
        return wf.WalkForwardResult()

    monkeypatch.setattr(wf, "run_walk_forward", replace_inputs)
    assert router.get_walkforward()["data"]["reason"] == "WALKFORWARD_INPUT_CHANGED"


def _observations(frame):
    return {_date(frame, i): {"regime": "bull", "symbol": "TAIEX", "close": 20000.} for i in range(20, 44)}


def test_closed_trade_cohort_cannot_be_used_to_select_parameters():
    prices = _bars()
    cfg = _config(prices)
    signals = _signals(prices, [20, 25, 29, 37]).assign(recorded_entry_date="2026-02-12")
    with pytest.raises(ValueError, match="selected"):
        wf.run_walk_forward(signals, {"2330": prices}, cfg, 9, 5, 5)
    with pytest.raises(ValueError, match="selected"):
        wf.run_parameter_sensitivity_analysis(signals, {"2330": prices}, cfg)
    with pytest.raises(ValueError, match="selected"):
        wf.fit_parameters(cfg, signals, {"2330": prices})


@pytest.mark.parametrize("case", ["gap", "unknown", "disagree"])
def test_incomplete_scanner_dates_cannot_score_a_fit(case):
    prices = _bars()
    cfg = _config(prices)
    signals = _signals(prices, [20, 25, 29, 37])
    signals.attrs["market_sessions"] = _observations(prices)
    if case == "gap":
        prices = prices.drop(21)
    elif case == "unknown":
        signals.attrs["market_sessions"][_date(prices, 27)]["regime"] = None
    else:
        signals.attrs["market_sessions"][_date(prices, 25)]["regime"] = "bear"
    with pytest.raises(ValueError, match="session|regime"):
        wf.run_walk_forward(signals, {"2330": prices}, cfg, 9, 5, 5)


def test_market_metadata_is_sliced_at_the_same_boundary_as_the_quotes():
    prices = _bars()
    signals = _signals(prices, [20, 29, 37])
    signals.attrs["market_sessions"] = _observations(prices)
    inputs = wf._prepare_inputs(signals, {"2330": prices}, _config(prices), None)
    train, _, _ = wf._slice(inputs[0], inputs[1], inputs[3], _date(prices, 20), _date(prices, 28))
    assert list(train.attrs["market_sessions"]) == [_date(prices, i) for i in range(20, 29)]
    assert len(signals.attrs["market_sessions"]) == 24


def test_known_cash_only_scan_is_included_as_no_fit_without_a_score():
    prices = _bars()
    empty = _signals(prices, [20]).iloc[:0].copy()
    empty.attrs["market_sessions"] = _observations(prices)
    result = wf.run_walk_forward(empty, {"2330": prices}, _config(prices), 9, 5, 5)
    assert result.total_windows == 3 and result.oos_avg_return == 0.
    assert all(window.status == "NO_FIT" for window in result.windows)
    assert result.consistency_score is result.oos_avg_sharpe is None


@pytest.mark.parametrize("bad_input", ["same_close", "different_state", "missing_session", "bad_state"])
def test_direct_parameter_fit_cannot_bypass_the_observation_contract(bad_input):
    prices = _bars()
    signals = _signals(prices, [20, 29, 37])
    signals.attrs["market_sessions"] = _observations(prices)
    config = _config(prices)
    rows, frames, _, regimes = wf._prepare_inputs(signals, {"2330": prices}, config, None)
    rows, frames, regimes = wf._slice(rows, frames, regimes, config.start_date, config.end_date)
    if bad_input == "same_close":
        config = replace(config, entry_mode="T_close")
    elif bad_input == "different_state":
        regimes[config.start_date] = "caution"
    elif bad_input == "missing_session":
        rows.attrs["market_sessions"].pop(config.start_date)
    else:
        rows.attrs["market_sessions"][config.start_date]["regime"] = []
    with pytest.raises(ValueError, match="T_close|session|regime"):
        wf.fit_parameters(config, rows, frames, regimes)
