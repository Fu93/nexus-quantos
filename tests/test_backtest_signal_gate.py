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


def idea(code="2603", **changes):
    return {"stock_id": code, "signal_date": DAY, "direction": 1, "period": "mid",
            "entry_price": 100., "stop_price": 96., "atr": 2., "stop_mult": 2.,
            "confidence": 75., "industry": "航運業", **changes}


def bars():
    return pd.DataFrame([dict(date=d, open=100., high=101., low=99., close=100., volume=5000000)
                         for d in [DAY, "2026-05-08"]])


@pytest.mark.parametrize("key,bad,reason", [
    ("atr", 0, "bad_atr"), ("atr", -2., "bad_atr"), ("atr", True, "bad_atr"),
    ("atr", float("nan"), "bad_atr"), ("atr", float("inf"), "bad_atr"),
    ("atr", "broken", "bad_atr"), ("atr", None, "bad_atr"),
    ("entry_price", 0, "bad_signal_price"), ("entry_price", pd.NA, "bad_signal_price"),
    ("entry_price", True, "bad_signal_price"), ("entry_price", float("inf"), "bad_signal_price"),
    ("confidence", 101., "bad_confidence"), ("confidence", None, "bad_confidence"),
    ("confidence", -1, "bad_confidence"), ("confidence", float("nan"), "bad_confidence"),
    ("confidence", False, "bad_confidence"), ("confidence", 0, "bad_confidence"),
    ("stop_mult", 0., "bad_stop_multiplier"), ("stop_mult", "bogus", "bad_stop_multiplier"),
    ("stop_mult", float("inf"), "bad_stop_multiplier"), ("stop_mult", None, "bad_stop_multiplier"),
    ("stop_price", 0., "bad_stop"), ("stop_price", 101., "bad_stop"),
    ("stop_price", float("nan"), "bad_stop"), ("atr", 51., "bad_stop"),
    ("industry", None, "unknown_industry"), ("industry", "  ", "unknown_industry"),
    ("period", "ultra", "bad_period"),
])
def test_corrupt_order_neither_enters_nor_aborts_a_valid_sibling(key, bad, reason):
    signals = pd.DataFrame([idea(**{key: bad}), idea("2615")], dtype=object)
    cfg = engine.BacktestConfig(DAY, "2026-05-08")
    result = engine.run_backtest(cfg, signals, {"2603": bars(), "2615": bars()})
    assert {d["stock_id"]: d["reason"] for d in result.decisions} == {"2603": reason, "2615": "entered"}
    assert {t.stock_id for t in result.trades} == {"2615"}


@pytest.mark.parametrize("field,expected", [
    ("entry_price", "bad_signal_price"), ("confidence", "bad_confidence"),
    ("atr", "bad_atr"), ("industry", "unknown_industry"), ("period", "bad_period"),
])
def test_missing_signal_fields_are_not_replaced_by_an_inferred_trade(field, expected):
    sig = idea()
    del sig[field]
    result = engine.run_backtest(engine.BacktestConfig(DAY, "2026-05-08"), pd.DataFrame([sig]), {"2603": bars()})
    assert result.decisions[0]["reason"] == expected
    assert not result.trades and result.equity_curve.cash.eq(1_000_000.).all()


@pytest.mark.parametrize("mode", ["T1_open", "T_close", "T1_open_slippage", "T1_pullback_limit"])
@pytest.mark.parametrize("missing", [True, False])
def test_untraded_signal_session_is_not_an_entry_reference(mode, missing):
    market = bars()
    market.loc[0, "volume"] = 0
    data = {"2603": market.iloc[1:] if missing else market, "2615": bars()}
    cfg = engine.BacktestConfig(DAY, "2026-05-08", entry_mode=mode)
    result = engine.run_backtest(cfg, pd.DataFrame([idea()]), data)
    assert not result.trades and result.decisions[0]["reason"] == "invalid_decision_bar"


def test_adverse_gap_cannot_turn_a_stop_negative_or_switch_to_an_invented_distance():
    market = bars()
    market.loc[1] = ["2026-05-08", 94., 95., 93., 94., 5_000_000]
    cfg = engine.BacktestConfig(DAY, "2026-05-08")
    result = engine.run_backtest(cfg, pd.DataFrame([idea(atr=48., stop_price=4.)]), {"2603": market})
    assert not result.trades and result.decisions[0]["reason"] == "bad_stop"
    assert result.equity_curve.cash.eq(1_000_000.).all()


def test_an_unknown_confidence_cannot_win_a_tie_and_bad_override_cannot_enable_defaults():
    market = {"2603": bars()}
    cfg = engine.BacktestConfig(DAY, "2026-05-08")
    result = engine.run_backtest(cfg, pd.DataFrame([idea(confidence_effective=float("inf"))]), market)
    assert result.decisions[0]["reason"] == "bad_confidence"
    cfg.override_stop_mult = -2.
    result = engine.run_backtest(cfg, pd.DataFrame([idea()]), market)
    assert result.decisions[0]["reason"] == "bad_stop_multiplier"
