"""One observed next open after the 5/20 cross. No assumed win rates."""
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys

import pytest

from core import technical_replay as replay
from core.trading_calendar import next_trading_day
from pipelines import tw_technical as technical


def sample(tail=None):
    # Flat warmup followed by a signal on the first tested close.
    closes = [100.] * 20 + ([101., 102., 98., 102., 101., 103.] if tail is None else tail)
    dates = [date(2026, 6, 1)]
    for _ in closes[1:]:
        dates.append(next_trading_day(dates[-1]))
    opens = list(closes)
    if len(closes) > 21:
        opens[21] = 102.5
    return [d.isoformat() for d in dates], opens, closes, [100_000] * len(dates)


def run(bars=None, symbol="2330", **kwargs):
    dates, opens, closes, sizes = sample() if bars is None else bars
    return technical.backtest(closes, sizes, len(closes) - 20, dates=dates,
                              opens=opens, symbol=symbol, **kwargs)


def test_confirm_at_close_enter_at_next_open_exit_on_last_trial_close():
    dates, opens, closes, _ = sample()
    result = run()
    assert result["trades"] == 1 and result["wins"] == 0
    trade, = result["closed"]
    assert trade["signal_date"] == dates[20] and trade["entry_date"] == dates[21]
    assert trade["entry_price"] == opens[21] != closes[20]
    assert trade["exit_date"] == dates[-1] and trade["sessions"] == 5
    assert trade["gross_twd"] == 500 and trade["net_twd"] < 0
    assert trade["costs_twd"] == pytest.approx(trade["entry_cost_twd"] + trade["exit_cost_twd"])
    assert result["avg_ret"] == pytest.approx(100 * trade["net_twd"] / (102500 + trade["entry_cost_twd"]))
    assert result["net_twd"] == trade["net_twd"]
    assert result["cash_twd"] == result["equity_twd"] == pytest.approx(replay.DEFAULT_CAPITAL + result["net_twd"])
    assert not result["position"] and not result["pending_signal"]
    assert result["timeline"][0]["return_pct"] is None
    assert len(result["timeline"]) == 7


def test_open_and_pending_marks_are_prefix_invariant_and_mdd_is_daily():
    full = run()
    for cut in range(21, 26):
        partial = run([column[:cut] for column in sample()])
        assert partial["timeline"] == full["timeline"][:cut-19]
        assert partial["trades"] == 0 and partial["closed"] == []
        assert partial["avg_ret"] is partial["winrate"] is None
        if cut == 21:
            assert partial["position"] is None and partial["pending_signal"] == sample()[0][20]
            assert partial["total_ret"] is partial["max_drawdown"] is None
        else:
            assert partial["position"]["sessions"] == cut-21
            assert partial["position"]["unrealized_net_twd"] == partial["net_twd"]
            assert partial["realized_net_twd"] == 0 and partial["costs_twd"] > 0
    loss = 4500 + full["closed"][0]["entry_cost_twd"]
    assert full["max_drawdown"] == pytest.approx(100 * loss / replay.DEFAULT_CAPITAL)
    assert full["max_drawdown"] > abs(full["total_ret"])


@pytest.mark.parametrize("symbol,tax,half_tick", [("2603.TW", .003, .25), ("0050", .001, .025)])
def test_cost_model_uses_each_price_and_correct_instrument(symbol, tax, half_tick):
    result = run(symbol=symbol)
    assert result["sell_tax_rate"] == tax
    trade = result["closed"][0]
    assert trade["entry_cost_twd"] == pytest.approx(102500 * .001425 * .60 + 1000 * half_tick, abs=.00501)
    assert trade["exit_cost_twd"] == pytest.approx(103000 * (.001425 * .60 + tax) + 1000 * half_tick, abs=.00501)


def test_minimum_commission_and_unaffordable_buy():
    bars = sample()
    for col in (bars[1], bars[2]):
        col[:] = [round(v / 10, 2) for v in col]
    bars[1][21] = 10.25
    assert run(bars)["closed"][0]["entry_cost_twd"] == 45
    exact = run(bars, capital=10295)
    assert exact["trades"] == 1
    short = run(bars, capital=10294.99)
    assert short["cash_twd"] == 10294.99 and short["trades"] == 0 and short["costs_twd"] == 0
    assert short["skipped"][0]["reason"] == "INSUFFICIENT_CASH"


def test_upper_open_refused_and_lower_close_defers_without_forcing_a_fill():
    bars = sample()
    bars[1][21] = 111
    refused = run(bars)
    assert refused["trades"] == 0 and refused["skipped"][0]["reason"] == "AT_UPPER_BOUND"
    locked = [101., 102., 98., 102., 100., 90.]
    open_trade = run(sample(locked))
    assert open_trade["position"]["sessions"] == 5 and not open_trade["closed"]
    assert open_trade["deferred_exit_dates"] == [open_trade["end_date"]]
    extended = run(sample(locked + [91.]))
    assert extended["closed"][0]["sessions"] == 6
    assert extended["closed"][0]["exit_price"] == 91
    assert extended["timeline"][:-1] == open_trade["timeline"]


def test_no_crossover_has_no_empirical_win_rate_or_claim_of_a_signal():
    obj = run(sample([100.] * 6))
    assert not obj["closed"] and obj["winrate"] is None and obj["total_ret"] is None
    assert "無已平倉" in replay.describe(obj)
    assert obj["cash_twd"] == obj["initial_capital_twd"]
    for label in ("ema_cross", "sma_cross"):
        assert run(signal=label)["signal"] == label


@pytest.mark.parametrize("change", [
    lambda b: b[0].pop(), lambda b: b[1].pop(), lambda b: b[3].pop(),
    lambda b: b[0].__setitem__(-1, b[0][-2]), lambda b: b[0].__setitem__(-1, "2099-01-01"),
    lambda b: b[0].__setitem__(4, None), lambda b: b[1].__setitem__(21, 102.51),
    lambda b: b[2].__setitem__(-1, float("nan")), lambda b: b[3].__setitem__(-1, 0),
    lambda b: b[3].__setitem__(5, True), lambda b: b[1].__setitem__(5, None),
])
def test_no_forward_fill_or_synthetic_entry(change):
    bars = sample()
    change(bars)
    with pytest.raises(ValueError):
        run(bars)


@pytest.mark.parametrize("kwargs", [
    {"hold": 1}, {"hold": -1}, {"hold": True}, {"hold": 2.5}, {"capital": 0},
    {"signal": "whatever"}, {"capital": float("inf")}, {"capital": True}, {"capital": 10.234},
    {"symbol": "BTC-USD"}, {"symbol": "23301"}, {"symbol": "^TWII"}, {"symbol": "../2330"},
])
def test_invalid_requests_are_not_traded(kwargs):
    with pytest.raises(ValueError):
        run(**kwargs)


def test_missing_dates_or_local_store_cannot_reuse_sample_prices(monkeypatch):
    from core.data_router import DataRouter

    with pytest.raises(ValueError, match="DATED_BARS_REQUIRED"):
        technical.backtest([10] * 120, [1000] * 120)
    with pytest.raises(ValueError, match="MISSING_DEMO_SYMBOL"):
        replay.demo_bars("2603.TWO")
    with pytest.raises(ValueError, match="MISSING_DEMO_SYMBOL"):
        replay.demo_bars("9999")

    def missing(self, ticker, force_source):
        assert force_source == "TERTIARY" and ticker == "2603"
        return tuple([] for _ in range(6))

    monkeypatch.setattr(DataRouter, "get_ohlcv", missing)
    with pytest.raises(ValueError, match="NO_LOCAL_HISTORY"):
        replay.study("2603", source="local")


def test_old_and_new_cli_agree_with_real_snapshot(tmp_path):
    root = Path(__file__).resolve().parents[1]

    def cli(script, *args):
        return subprocess.run([sys.executable, str(root / script), *args], cwd=tmp_path,
                              text=True, encoding="utf-8", capture_output=True, timeout=35)

    current = cli("main.py", "crossover", "2603", "--source", "demo", "--json")
    assert current.returncode == 0, current.stderr
    report = json.loads(current.stdout)
    assert report["net_twd"] == 3559.14 and report["costs_twd"] == 3440.86
    assert sum(Decimal(str(t["net_twd"])) for t in report["closed"]) == Decimal("3559.14")
    assert [r["entry_price"] for r in report["closed"]] == [260., 252.5]
    assert report["winrate"] == 50
    legacy = cli("pipelines/tw_technical.py", "2603.TW", "backtest", "--source", "demo")
    assert legacy.returncode == 0 and replay.describe(report) in legacy.stdout
    assert not any(k in legacy.stdout for k in ["失敗", "Kelly", "勝率上限", "step_analysis"])
    bad = cli("main.py", "crossover", "2603.TWO", "--source", "demo", "--json")
    assert bad.returncode == 1 and json.loads(bad.stdout)["reason"] == "MISSING_DEMO_SYMBOL"


def test_crypto_spot_observations_are_neither_net_pnl_nor_taiwan_orders(monkeypatch, capsys):
    first = date(2024, 1, 1)
    dates = [(first + timedelta(days=i)).isoformat() for i in range(80)]
    closes = [100.] * 20 + [101.] * 60
    opens = closes.copy()
    opens[21] = 102.
    expected = (101 / 102 - 1) * 100
    assert technical._crypto_observations(dates, opens, closes) == pytest.approx([expected])
    dates[31] = dates[32]
    with pytest.raises(ValueError, match="INCOMPLETE_CRYPTO_HISTORY"):
        technical._crypto_observations(dates, opens, closes)
    monkeypatch.setattr(technical, "fetch_ohlcv", lambda *args: tuple([] for _ in range(6)))
    assert technical.main(["BTC-USD", "backtest"]) == 1
    assert "Traceback" not in capsys.readouterr().err


def test_half_cent_rounds_each_leg_before_adding_slippage_and_tax():
    assert replay._charges(107., "2330", False) == {
        "commission_twd": 91.49, "slippage_twd": 250., "tax_twd": 0.,
    }
    assert replay._charges(115., "2603", True) == {
        "commission_twd": 98.33, "slippage_twd": 250., "tax_twd": 345.,
    }
    for price in range(101, 500, 2):
        charges = replay._charges(price, "2603", True)
        assert Decimal(str(charges["commission_twd"])) == (
            Decimal(price * 1000) * Decimal(".000855")
        ).quantize(Decimal(".01"), rounding="ROUND_HALF_UP")
