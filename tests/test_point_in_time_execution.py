"""Entry information set and reproducible allocation in the daily engine."""
from pathlib import Path

import pandas as pd
import pytest

from taiwan_strategy.backtest.engine import BacktestConfig, run_backtest

PRICES = Path(__file__).resolve().parents[1] / "examples" / "demo_snapshot" / "price_cache"


def _signal(code="2382", confidence=58.3):
    return {
        "stock_id": code, "signal_date": "2026-03-31", "period": "mid", "direction": 1,
        "entry_price": 254.60819462227911, "stop_price": 231.65, "atr": 6.56, "stop_mult": 3.5,
        "confidence": confidence, "confidence_effective": confidence + 3, "industry": "電腦及週邊設備業",
    }


def _config(**kwargs):
    return BacktestConfig(start_date="2026-03-31", end_date="2026-04-16",
                          initial_capital=10_000_000, intrabar_policy="sl_first", **kwargs)


@pytest.mark.parametrize("mode", ["T1_open", "T1_open_slippage"])
def test_fill_and_quantity_do_not_use_next_sessions_final_volume(mode):
    history = pd.read_csv(PRICES / "2382.csv")
    entry = history.date == "2026-04-01"
    assert history.loc[entry, "open"].item() == 287.0
    fills = []
    for volume in (18_174_983, 6_049_096):
        bars = history.copy()
        bars.loc[entry, "volume"] = volume
        sim = run_backtest(_config(entry_mode=mode), pd.DataFrame([_signal()]), {"2382": bars})
        first = sim.trades[0]
        assert first.entry_date == "2026-04-01"
        assert all(t.signal_date == "2026-03-31" and t.regime_at_entry == "bull" for t in sim.trades)
        fills.append((first.entry_price, first.shares))
    assert fills[0] == fills[1]


def test_same_day_priority_independent_of_row_order_and_pandas_storage():
    # One available slot makes the tie visible. Highest effective confidence
    # is considered first. Reject both unresolved ties, then offer the slot to the third.
    history = pd.read_csv(PRICES / "2382.csv")
    signals = pd.DataFrame([_signal("3000", 80), _signal("2000", 80), _signal("1000", 78)])
    prices = {code: history for code in signals.stock_id}
    results = []
    for frame in (signals, signals.iloc[::-1], signals.sample(frac=1, random_state=3)):
        for dtype in (object, "string"):
            case = frame.astype({"signal_date": dtype})
            original = case.copy()
            sim = run_backtest(_config(max_positions=1), case, prices)
            pd.testing.assert_frame_equal(original, case)
            assert {trade.stock_id for trade in sim.trades} == {"1000"}
            assert [d["reason"] for d in sim.decisions] == ["unresolved_tie"] * 2 + ["entered"]
            results.append(sim.equity_curve)
    for frame in results[1:]:
        pd.testing.assert_frame_equal(frame, results[0])


def test_no_fills_after_end_or_on_a_missing_next_session():
    history = pd.read_csv(PRICES / "2382.csv")
    cfg = _config()
    cfg.end_date = "2026-03-31"
    result = run_backtest(cfg, pd.DataFrame([_signal()]), {"2382": history})
    assert not result.trades
    assert [d["reason"] for d in result.decisions] == ["no_next_bar"]


def test_ordered_decisions_record_the_actual_binding_gate_and_t1_rejections(monkeypatch):
    from taiwan_strategy.risk.decay_monitor import DecayMonitor

    prices = {"2382": pd.read_csv(PRICES / "2382.csv")}
    signals = pd.DataFrame([_signal(), _signal(confidence=50)])
    sim = run_backtest(_config(), signals, prices)
    assert [d["reason"] for d in sim.decisions] == ["entered", "dup_stock"]
    assert [d["entry_date"] for d in sim.decisions] == ["2026-04-01", None]
    bear = {"2026-03-31": "bear"}
    halted = run_backtest(_config(), signals, prices, bear)
    assert all(d["reason"] == "bear_long" for d in halted.decisions)
    monkeypatch.setattr(DecayMonitor, "evaluate_circuit_breaker", lambda *a: {
        "is_triggered": True, "win_rate": .45, "sharpe": -1.14, "sample_size": 20,
    })
    blocked = run_backtest(_config(), signals, prices, bear)
    assert all(d["reason"] == "circuit_breaker_long" and d["regime"] == "bear"
               and d["sample_size"] == 20 for d in blocked.decisions)
    assert not blocked.trades
    assert sim.decisions[0]["reason"] == "entered"


def test_enabled_breaker_never_silently_authorizes_an_entry_on_failure(monkeypatch):
    from taiwan_strategy.risk.decay_monitor import DecayMonitor

    prices = {"2382": pd.read_csv(PRICES / "2382.csv")}
    signals = pd.DataFrame([_signal()])

    def unavailable(*args):
        raise RuntimeError("Cannot evaluate risk")

    monkeypatch.setattr(DecayMonitor, "evaluate_circuit_breaker", unavailable)
    with pytest.raises(RuntimeError, match="Cannot evaluate risk"):
        run_backtest(_config(), signals, prices)
    result = run_backtest(_config(enable_circuit_breaker=False), signals, prices)
    assert result.decisions[0]["reason"] == "entered"


@pytest.mark.parametrize("initial", [10_000_000, 10_050_000, 10_090_000])
@pytest.mark.parametrize("direction", [1, -1])
def test_every_exit_reconciles_in_cents_with_no_duplicate_open_fee(initial, direction):
    prices = pd.read_csv(PRICES / "2382.csv")
    cfg = _config()
    if direction == -1:
        # One full lot must fit the position and risk caps.
        cfg.short_inventory = {"2026-04-01": {"2382": 1000}}
    cfg.initial_capital = initial
    signal = _signal() | {"direction": direction, "stop_price": 287 - 18 * direction,
                          "entry_price": prices.loc[prices.date == cfg.start_date, "close"].item(),
                          "stop_mult": 2.0}
    sim = run_backtest(cfg, pd.DataFrame([signal]), {"2382": prices})
    assert len(sim.trades) == (2 if direction == 1 else 1)
    for trade in sim.trades:
        gross = direction * (trade.exit_price - trade.entry_price) * trade.shares
        assert round(100 * gross) - round(100 * trade.costs) == round(100 * trade.pnl_net)
    curve = sim.equity_curve
    assert round(100 * (curve.total_equity.iloc[-1] - initial)) == sum(
        round(100 * trade.pnl_net) for trade in sim.trades
    )
    assert (curve.loc[curve.total_equity.diff() == 0, "daily_return"] == 0).all()


def test_odd_fraction_retains_remainder_and_half_cent_uses_decimal_rounding():
    from taiwan_strategy.backtest.engine import _cash_amount, _pro_rata

    assert _cash_amount(100, .00005) == .01
    assert _cash_amount(100, .00005, .001) == .11
    assert _pro_rata(.03, 1, 2) == .02
    assert _cash_amount(.03 - _pro_rata(.03, 1, 2)) == .01


def test_regime_proxy_cannot_see_bars_after_cutoff(monkeypatch):
    from taiwan_strategy import facade
    from core import data_loader

    dates = pd.DataFrame({"date": ["2026-04-01", "2026-04-02"], "close": [100, 101]})
    monkeypatch.setattr(data_loader, "get_price_cached",
                        lambda code, offline: dates if code == "0050" else pd.DataFrame())
    monkeypatch.setattr(facade, "detect_market_regime", lambda df: ("bull", {"observed": list(df.date)}))
    regime, observed = facade.get_market_regime_info("2026-04-01", offline=True)
    assert regime == "bull" and observed["observed"] == ["2026-04-01"]
    assert observed["source_symbol"] == "0050" and observed["source_date"] == "2026-04-01"
    assert facade.get_market_regime_info("2026-03-31", offline=True)[0] == "caution"

def test_bear_signal_cannot_open_a_long():
    history = pd.read_csv(PRICES / "2382.csv")
    result = run_backtest(_config(), pd.DataFrame([_signal()]), {"2382": history},
                          regime_at_date={"2026-03-31": "bear"})
    assert not result.trades
    assert result.equity_curve["open_positions"].sum() == 0


def test_index_is_reusable_without_carrying_positions_or_future_liquidity():
    from taiwan_strategy.backtest.engine import BacktestPrices, _prior_liquidity

    frame = pd.read_csv(PRICES / "2382.csv", parse_dates=["date"])
    frame = frame[frame.volume > 0]
    original = frame.copy()
    book = BacktestPrices({"2382": frame.iloc[::-1]})
    series = book.bars["2382"]
    assert series.liquidity("2026-04-01", include_close=False) == _prior_liquidity(
        frame[frame.date < "2026-04-01"])
    assert series.liquidity("2026-04-01", include_close=True) == _prior_liquidity(
        frame[frame.date <= "2026-04-01"])
    assert series.holding_sessions("2026-03-31", "2026-04-07") == len(
        frame[(frame.date > "2026-03-31") & (frame.date <= "2026-04-07")])
    signals = pd.DataFrame([_signal()])
    first = run_backtest(_config(), signals, book)
    run_backtest(_config(max_positions=0), signals, book)
    again = run_backtest(_config(), signals, book)
    assert again.trades == first.trades and again.decisions == first.decisions
    pd.testing.assert_frame_equal(first.equity_curve, again.equity_curve)
    pd.testing.assert_frame_equal(frame, original)


def test_index_rejects_two_quotes_for_the_same_daily_session():
    history = pd.read_csv(PRICES / "2382.csv")
    with pytest.raises(ValueError, match="duplicate"):
        run_backtest(_config(), pd.DataFrame([_signal()]), {"2382": pd.concat([history, history.iloc[[0]]])})


def test_only_an_explicit_next_stock_bar_policy_waits_for_a_suspended_instrument():
    history = pd.read_csv(PRICES / "2382.csv")
    history = history[history.volume > 0]
    future = history[history.date > _config().start_date]
    partial = history.drop(future.index[:2])
    book = {"2382": partial, "clock": history}
    default = run_backtest(_config(), pd.DataFrame([_signal()]), book)
    assert not default.trades and not default.open_positions
    assert default.decisions[0]["reason"] == "missing_next_session_quote"
    result = run_backtest(_config(skip_suspended=False), pd.DataFrame([_signal()]), book)
    assert result.trades
    assert result.decisions[0]["entry_date"] == future.iloc[2].date
    assert all(t.entry_date == future.iloc[2].date for t in result.trades)


@pytest.mark.parametrize("mode", ["T1_open", "T1_open_slippage"])
@pytest.mark.parametrize("bad", [None, "missing", float("inf"), -1.0])
def test_corrupt_open_is_rejected_without_advancing_to_a_better_fill(mode, bad):
    frame = pd.read_csv(PRICES / "2382.csv").astype({"open": object})
    frame.loc[frame.date == "2026-04-01", "open"] = bad
    result = run_backtest(_config(entry_mode=mode), pd.DataFrame([_signal()]), {"2382": frame})
    assert not result.trades and not result.open_positions
    assert [d["reason"] for d in result.decisions] == ["bad_entry_price"]
    assert result.equity_curve["total_equity"].eq(_config().initial_capital).all()
