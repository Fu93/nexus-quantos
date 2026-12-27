"""Observation is not an instruction to trade."""
import pandas as pd
import pytest

from taiwan_strategy import facade
from taiwan_strategy.backtest import bridge, engine
from taiwan_strategy.contracts import entry_intent

DAY = "2026-05-07"


def candidate(**changes):
    row = dict(stock_id="2603", entry_price=100., as_of_date=DAY, mid=1,
               confidence_effective=80., industry="航運業", signal_details={"atr_at_entry": 2.})
    return {**row, **changes}


def replay(monkeypatch, rows, prices=None, universe=("2603",), regime="bull"):
    monkeypatch.setattr(facade, "generate_signals", lambda **kwargs: rows)
    monkeypatch.setattr(facade, "get_market_regime_info", lambda **kwargs: (regime, {}))
    fetched = []

    def get_prices(ids, offline):
        assert offline
        fetched.extend(ids)
        return prices or {}

    monkeypatch.setattr(bridge, "fetch_price_data", get_prices)
    signals, _ = bridge.generate_backtest_signals(DAY, DAY, universe=universe, offline=True, pit_filter=True)
    return signals, fetched


@pytest.mark.parametrize("changes", [
    {"short": 0, "mid": 0, "long": 0}, {"mid": None},
    {"long": -1}, {"short": -1}, {"short": "0"}, {"mid": True},
    {"mid": float("nan")}, {"mid": pd.NA}, {"long": float("inf")},
    {"as_of_date": "2026-05-08"}, {"as_of_date": pd.NA}, {"signal_date": "2026-05-06"},
    {"signal_details": {"mid": -1, "atr_at_entry": 2.}}, {"signal_details": []},
    {"stock_id": "2330"}, {"stock_id": None},
])
def test_neutral_ambiguous_stale_or_unrequested_rows_do_not_reach_price_lookup(monkeypatch, changes):
    signals, fetched = replay(monkeypatch, [candidate(**changes)])
    assert signals.empty and not fetched


def test_longest_consistent_horizon_and_universe_normalization(monkeypatch):
    rows = [candidate(mid=1, long=1), candidate(stock_id="0050", mid=-.3, short=-1)]
    signals, fetched = replay(monkeypatch, rows, universe=[2603, "0050", "2603"])
    assert fetched == ["0050", "2603"]
    assert list(zip(signals.stock_id, signals.period, signals.direction)) == [
        ("2603", "long", 1), ("0050", "mid", -1)
    ]
    assert signals.stop_price[0] < 100 < signals.stop_price[1]


def test_missing_direction_cannot_create_a_position_even_without_the_bridge():
    prices = pd.DataFrame([dict(date=d, open=100., high=101., low=99., close=100., volume=5000000)
                           for d in [DAY, "2026-05-08"]])
    signals = pd.DataFrame([dict(signal_date=DAY, stock_id="2603", entry_price=100., period="mid",
                                 atr=2., confidence=90, industry="航運業")])
    with pytest.raises(ValueError, match="direction"):
        engine.run_backtest(engine.BacktestConfig(DAY, "2026-05-08"), signals, {"2603": prices})


def test_existing_record_with_opposite_signs_cannot_turn_into_a_new_trade():
    row = dict(stock_id="2603", date=DAY, entry_price=100., long=1, mid=-1,
               atr_at_entry=2., confidence_effective=75., industry="航運業")
    assert bridge.trade_records_to_signals(pd.DataFrame([row])).empty
    assert entry_intent({}) is None
    assert entry_intent({"long": 1, "short": -1}) is None
    assert entry_intent({"mid": None, "short": -0.2}) == ("short", -1)
