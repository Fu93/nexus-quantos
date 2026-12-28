"""Rebuild every MACD daily balance from the tickets, independently of the simulator."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

import pytest

from core.macd_strategy_engine import MACDEventDrivenBacktester
from core.technical_replay import demo_bars
from core.trading_constants import STATUTORY_COMMISSION_RATE, sell_tax_rate


def cents(twd):
    return int((Decimal(str(twd)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def charge(value_in_cents, rate):
    return int((value_in_cents * Decimal(str(rate))).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def reconcile(report, dates, opens, closes):
    # A completed position and an open remainder can both have partial sales.
    events = defaultdict(list)
    positions = report.trades + ([report.open_position] if report.open_position else [])
    for pos in positions:
        entry = pos["entry_bar"]
        assert dates[entry - 1] == pos["confirmation_time"] < pos["entry_time"] == dates[entry]
        assert pos["entry_price"] >= opens[entry] and pos["stop_price"] > 0
        size = pos.get("initial_size", pos["position_size"])
        value = size * cents(pos["entry_price"])
        fee = charge(value, STATUTORY_COMMISSION_RATE)
        assert fee == cents(pos["entry_commission"])
        events[entry].append((size, -value, fee))
        net = -value - fee
        for fill in pos["exit_fills"]:
            qty = fill["shares"]
            assert entry <= fill["bar"] and dates[fill["bar"]] == fill["time"]
            assert 0 < qty <= size and 0 < fill["price"] <= fill["reference"]
            proceeds = qty * cents(fill["price"])
            commission = charge(proceeds, STATUTORY_COMMISSION_RATE)
            tax = charge(proceeds, sell_tax_rate(code=report.symbol))
            assert (commission, tax) == (cents(fill["commission"]), cents(fill["tax"]))
            events[fill["bar"]].append((-qty, proceeds, commission + tax))
            net += proceeds - commission - tax
            size -= qty
        if pos is report.open_position:
            assert size == pos["position_size"] > 0
        else:
            assert size == 0 and net == cents(pos["pnl"])
    cash = peak = 100_000_000
    shares = costs = turnover = 0
    worst = 0.
    assert [r["date"] for r in report.equity_curve] == dates[50:]
    for i, row in enumerate(report.equity_curve, 50):
        for quantity, amount, fees in events[i]:
            cash += amount - fees
            shares += quantity
            costs += fees
            turnover += abs(amount)
            assert shares >= 0 and cash >= 0
        nav = cash + cents(closes[i]) * shares
        peak = max(peak, nav)
        worst = max(worst, 1 - nav / peak)
        assert (cash, shares, costs) == (cents(row["cash"]), row["shares"], cents(row["paid_costs"]))
        assert nav == cents(row["total_equity"]) == cash + cents(row["market_value"])
    assert round(worst * 100, 2) == report.max_drawdown_pct
    assert round(turnover / 100_000_000, 8) == report.turnover
    assert round((nav / 100_000_000 - 1) * 100, 2) == report.total_return_pct


@pytest.mark.parametrize("symbol", [
    "0050", "0051", "0052", "1104", "2308", "2317", "2330", "2382", "2412", "2454", "2603", "2881",
])
def test_replay_all_five_rules_from_frozen_exchange_bars(symbol):
    bars = demo_bars(symbol)
    for rule in "abcde":
        run = MACDEventDrivenBacktester.run_backtest
        report = run(*bars, symbol=symbol, strategy_name="strategy_" + rule)
        reconcile(report, bars[0], bars[1], bars[4])
        tiny = run(*bars, symbol=symbol, strategy_name="strategy_" + rule, initial_capital=10.)
        assert not tiny.trades and tiny.open_position is None
        assert tiny.total_return_pct == tiny.turnover == tiny.max_drawdown_pct == 0
