# -*- coding: utf-8 -*-
"""迴歸測試：trade_records → signals replay 轉換的髒輸入 robustness。

taiwan_strategy/backtest/bridge.py trade_records_to_signals
（2026-10-10 修復對應）：
- 未進場單（entry_price NULL）曾在 astype(float) 直接炸。
- NULL 方向欄曾讓 int(None/NaN) 拋錯，中斷整批 replay。
- 小數方向分數（如 -0.5）曾被 int() 截斷成 0 靜默丟棄；
  現按符號判定，與本檔 generate_backtest_signals 同口徑。
"""
import pandas as pd

from taiwan_strategy.backtest.bridge import trade_records_to_signals


def _row(sid, short, mid, long, entry):
    return {
        "stock_id": sid, "date": "2026-10-06", "short": short, "mid": mid,
        "long": long, "entry_price": entry, "stop_multiplier": 2.0,
        "atr_at_entry": 2.0, "confidence_effective": 70.0, "industry": "X",
    }


def test_pending_and_null_rows_skipped_not_crash():
    df = pd.DataFrame([
        _row("A", 0, 0, 1, None),       # 未進場 → 跳過（修前 astype 炸）
        _row("B", None, None, None, 100.0),  # 無方向 → direction 0 過濾（修前 int(nan) 炸）
        _row("C", 0, 0, 1, 100.0),
    ])
    out = trade_records_to_signals(df)
    assert out["stock_id"].tolist() == ["C"]
    assert out.iloc[0]["direction"] == 1


def test_fractional_scores_use_sign():
    df = pd.DataFrame([
        _row("E", 0, -0.5, 0, 100.0),   # 修前 int(-0.5)=0 被靜默丟棄
        _row("F", 0, 0.3, 0, 100.0),
    ])
    out = trade_records_to_signals(df)
    got = {r["stock_id"]: (r["period"], r["direction"]) for _, r in out.iterrows()}
    assert got == {"E": ("mid", -1), "F": ("mid", 1)}


def test_all_pending_returns_empty_frame():
    df = pd.DataFrame([_row("A", 0, 0, 1, None)])
    out = trade_records_to_signals(df)
    assert out.empty


def _quotes():
    return pd.DataFrame([
        {"date": date, "open": opening, "low": opening - 1, "high": opening + 1,
         "close": close, "volume": 10000000}
        for date, opening, close in [
            ("2026-01-23", 100., 100.), ("2026-01-26", 103., 104.), ("2026-01-27", 108., 108.),
        ]
    ])


def _fill(**changes):
    return {**_row("2603", 0, 1, 0, 103.5), "date": "2026-01-26",
            "industry": "航運業", "regime_at_entry": "caution", **changes}


def test_partial_exits_are_one_prior_friday_decision_and_repricing_uses_no_future_fill():
    from taiwan_strategy.backtest.bridge import run_v5_backtest_from_records
    from taiwan_strategy.backtest.engine import BacktestConfig

    records = pd.DataFrame([_fill(quantity=5, exit_price=106.), _fill(quantity=6, exit_price=99.)])
    cfg = BacktestConfig("2026-01-23", "2026-01-27", initial_capital=10_000_000)
    original = records.copy()
    data = {"2603": _quotes()}
    unpriced = trade_records_to_signals(records)
    assert unpriced.signal_date.tolist() == ["2026-01-23"]
    assert unpriced.entry_price.isna().all() and unpriced.stop_price.isna().all()
    priced = trade_records_to_signals(records, price_data=data)
    assert priced.entry_price.tolist() == [100.] and priced.stop_price.tolist() == [96.]
    assert priced.recorded_entry_date.tolist() == ["2026-01-26"]
    assert priced.equals(trade_records_to_signals(records.assign(
        signal_date="2026-01-23", entry_price=107., exit_price=110., quantity=429), price_data=data))
    result = run_v5_backtest_from_records(records, config=cfg, price_data=data)
    decision, = result.decisions
    assert decision["signal_date"] == "2026-01-23" and decision["entry_date"] == "2026-01-26"
    assert decision["regime"] == "caution" and result.trades[0].entry_reference == 103.
    assert result.metrics["replay_basis"] == "recorded_entries_only"
    assert not result.metrics["statistical_gate"]["gate_passed"]
    pd.testing.assert_frame_equal(records, original)
    default = run_v5_backtest_from_records(records, price_data=data)
    assert default.config.start_date == "2026-01-23" and default.config.end_date >= "2026-01-26"
    assert default.decisions[0]["entry_date"] == "2026-01-26"


def test_recorded_replay_reserves_the_same_lots_before_either_open():
    from taiwan_strategy.backtest.bridge import run_v5_backtest_from_records

    results = []
    for opening in (96., 104.):
        quotes = _quotes()
        quotes.loc[1, ["open", "low", "high"]] = [opening, 95., 105.]
        result = run_v5_backtest_from_records(pd.DataFrame([_fill()]), price_data={"2603": quotes})
        order, = result.decisions
        assert result.config.locks_open and result.config.initial_capital == 10_000_000
        assert order["order_shares"] == order["filled_shares"] > 0
        assert order["filled_shares"] % 1000 == 0
        results.append((order["signal_date"], order["order_shares"], order["reserved_cash"]))
    assert results[0] == results[1]


def test_no_synthetic_confidence_industry_atr_or_percent_stop_in_ledger_replay():
    import numpy as np
    bad = [
        {"entry_price": -1}, {"entry_price": True}, {"entry_price": np.inf}, {"entry_price": "NA"},
        {"atr_at_entry": np.bool_(True)}, {"atr_at_entry": -3}, {"atr_at_entry": np.nan},
        {"confidence_effective": 102.}, {"confidence_effective": False},
        {"industry": None}, {"stop_multiplier": -1}, {"stop_multiplier": "bad"},
        {"stop_multiplier": None}, {"stock_id": "   "}, {"date": "2026-01-25"},
        {"date": "2026-02-31"}, {"signal_date": "2026-01-26"},
        {"signal_date": "2026-01-22"}, {"date": pd.NaT},
    ]
    for update in bad:
        assert trade_records_to_signals(pd.DataFrame([_fill(**update)], dtype=object)).empty, update
    one = pd.DataFrame([_fill()])
    for key in ("date", "entry_price", "stock_id", "industry", "atr_at_entry", "confidence_effective"):
        assert trade_records_to_signals(one.drop(columns=key)).empty
    signals = trade_records_to_signals(one.drop(columns="stop_multiplier"), price_data={"2603": _quotes()})
    assert signals.stop_mult.tolist() == [2.] and signals.stop_price.tolist() == [96.]


def test_conflicting_legs_cannot_be_resolved_by_input_order():
    df = pd.DataFrame([_fill(), _fill(mid=-1), _fill(stock_id="2615")])
    for source in (df, df.iloc[::-1]):
        assert trade_records_to_signals(source).stock_id.tolist() == ["2615"]


def test_missing_trade_date_quote_never_slips_one_day_forward():
    from taiwan_strategy.backtest.bridge import run_v5_backtest_from_records
    from taiwan_strategy.backtest.engine import BacktestConfig
    records = pd.DataFrame([_fill()])
    cfg = BacktestConfig("2026-01-23", "2026-01-27", initial_capital=10_000_000)
    for omit in ["2026-01-23", "2026-01-26"]:
        data = {"2603": _quotes().query("date != @omit")}
        result = run_v5_backtest_from_records(records, config=cfg, price_data=data)
        assert not result.trades
        assert result.equity_curve.cash.eq(cfg.initial_capital).all()
    missing = run_v5_backtest_from_records(records, fetch_prices=False)
    assert missing.metrics["error"] == "No price data" and not missing.trades


def test_only_the_recorded_session_regime_can_authorize_a_replay():
    import pytest
    from taiwan_strategy.backtest import bridge, engine
    market = {"2603": _quotes(), "2615": _quotes()}
    records = pd.DataFrame([_fill(exit_date="2026-01-27"), _fill(stock_id="2615", regime_at_entry="bull")])
    for frame in (records, records.drop(columns="regime_at_entry")):
        result = bridge.run_v5_backtest_from_records(frame, price_data=market)
        assert not result.trades and len(result.decisions) == 2
        assert result.config.end_date == "2026-01-27"
        assert all(d["reason"] == "missing_or_conflicting_regime" for d in result.decisions)
    one = trade_records_to_signals(records.head(1), price_data=market)
    cfg = engine.BacktestConfig("2026-01-23", "2026-01-27", initial_capital=10_000_000)
    standalone = engine.run_backtest(cfg, one, market)
    assert standalone.trades[0].regime_at_entry == "caution"
    assert standalone.metrics["statistical_gate"]["verdict"] == "GATE_SELECTED_ENTRY_COHORT"
    cfg.entry_mode = "T_close"
    with pytest.raises(ValueError, match="Recorded"):
        engine.run_backtest(cfg, one, market)
