"""Daily price assumptions must follow the instrument and the chosen gap policy."""
from dataclasses import replace

import pandas as pd
import pytest

from taiwan_strategy.backtest import engine as bt


@pytest.mark.parametrize("code,raw,up,down", [
    ("0052", 44.511, 44.52, 44.51),
    ("0051", 104.711, 104.75, 104.70),
    ("0050", 50.001, 50.05, 50),
    ("2330", 104.711, 105., 104.5),
    ("2317", 44.511, 44.55, 44.50),
])
def test_entries_targets_and_stops_use_instrument_ticks(code, raw, up, down):
    assert bt._tick_align_tp(raw, 100., 1, code) == bt._tick_align_stop(raw, 100., -1, code) == up
    assert bt._tick_align_tp(raw, 100., -1, code) == bt._tick_align_stop(raw, 100., 1, code) == down


def test_0051_preserves_the_quoted_five_cent_step_through_final_liquidation():
    signals = pd.DataFrame([dict(stock_id="0051", signal_date="2026-04-13", period="mid", direction=1,
                                 entry_price=115.85, atr=3.2, stop_mult=2., confidence=85, industry="ETF")])
    prices = pd.DataFrame([
        dict(date=day, open=115.85, high=116., low=115.75, close=115.95, volume=200000)
        for day in ("2026-04-13", "2026-04-14")
    ])
    cfg = bt.BacktestConfig("2026-04-13", "2026-04-14", slippage=0., initial_capital=10_000_000)
    sim = bt.run_backtest(cfg, signals, {"0051": prices})
    exit_leg, = sim.trades
    assert exit_leg.entry_reference == 115.85
    assert exit_leg.exit_price == exit_leg.exit_reference == 115.95
    with pytest.raises(ValueError, match="gap policy"):
        bt.run_backtest(replace(cfg, target_gap_policy="unknown"), signals, {"0051": prices})


@pytest.mark.parametrize("direction", [1, -1])
@pytest.mark.parametrize("model", ["cap", "opening"])
def test_gap_sensitivity_applies_to_both_targets_and_reconciles_cash(direction, model):
    cfg = bt.BacktestConfig("2026-04-13", "2026-04-14", slippage=0., target_gap_policy=model)
    pf = bt.Portfolio(cfg)
    first, final = 100 + direction*3, 100 + direction*6
    pos = bt.Position(stock_id="0051", entry_date=cfg.start_date, entry_price=100., shares=2000,
                      entry_value=200000., stop_price=100-direction*6., trailing_stop=0., position_sizing_mult=1.,
                      industry="ETF", direction=direction, tp1_price=first, tp2_price=final, period="mid",
                      peak_close=100., atr=3., max_hold_days=30, _orig_shares=2000)
    pf.add_position(pos)
    opening = 100 + direction * 7.5
    assert bt._target_basis(pos, first, pos.entry_date, opening, cfg) == first
    fills = []
    bar = dict(date=cfg.end_date, open=opening, high=opening+1., low=opening-1., close=opening, volume=1e7)
    exit_px, day, _ = bt._check_exit(pos, bar, cfg, pf, fills, current_date=cfg.end_date)
    assert day == cfg.end_date
    assert fills[0].exit_price == fills[0].exit_reference == (opening if model == "opening" else first)
    assert exit_px == (opening if model == "opening" else final)
    net, _, _ = pf.remove_position(pos, exit_px, day, "TP2")
    assert pf.total_equity == pytest.approx(cfg.initial_capital + fills[0].pnl_net + net)
