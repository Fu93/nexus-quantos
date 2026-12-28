"""Financial identities for attribution, net forecasts and empirically measured risk."""
import csv
import json
from types import SimpleNamespace

import pytest

from core import portfolio_attribution as reports, replay_attribution as engine


def run():
    days = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"]
    daily = [
        dict(run_id="A", date=day, total_equity=v, cash=v-mark, market_value=mark,
             open_positions=int(mark > 0), scanned_symbols=5, universe_size=5)
        for day, v, mark in zip(days, (1000, 1000, 1097, 1014), (0, 500, 240, 0), strict=True)
    ]
    decisions = [
        dict(run_id="A", stock_id="2603", name="長榮", signal_date=days[0], entry_date=days[1],
             reason="entered", direction=1, period="short"),
        dict(run_id="A", stock_id="2603", name="長榮", signal_date=days[1], entry_date=None,
             reason="already_open", direction=1, period="short"),
    ]
    exits = [
        dict(run_id="A", trade_id=i, stock_id="2603", signal_date=days[0], entry_date=days[1],
             entry_price=100., exit_date=days[i], quantity=q, exit_price=p, exit_reason="close",
             pnl_net=net, costs=3., short=1, mid=0, long=0)
        for i, q, p, net in ((3, 2, 80., -43.), (2, 3, 120., 57.))
    ]
    return daily, decisions, exits


def test_different_exit_sizes_reconcile_to_one_entry_and_one_win():
    data = engine.replay_summary(*run())
    assert data["basis"] == "CLOSED_REPLAY"
    assert data["initial_capital_twd"] == 1000 and data["closing_equity_twd"] == 1014
    assert data["gross_twd"] == 20 and data["net_twd"] == 14 and data["cost_share_gross_pct"] == 30
    assert data["total_cumulative_return_pct"] == 1.4
    assert (data["candidates"], data["total_settled_trades"], data["exit_count"]) == (2, 1, 2)
    assert data["win_rate_pct"] == 100 and data["win_count"] == 1
    assert data["profit_factor"] is data["profit_loss_ratio"] is data["brinson_attribution"] is None
    t, = data["trades"]
    assert t["quantity"] == 5 and t["net_return_pct"] == 2.8
    assert [f["id"] for f in t["fills"]] == [2, 3]
    for field in ("symbol_breakdown", "period_breakdown"):
        group, = data[field]
        assert group["contribution_pp"] == 1.4
        assert group["net_twd"] == 14 and group["costs_twd"] == 6
    risk = data["risk"]
    assert risk["observations"] == 3 and risk["historical_var_95_pct"] is None
    assert risk["peak_date"] == "2026-12-16" and risk["trough_date"] == "2026-12-17"
    assert risk["recovery_date"] is None
    assert risk["max_drawdown_pct"] == pytest.approx(83 / 1097 * 100)
    assert "完整部位" in reports.describe(data)


@pytest.mark.parametrize("table,index,field,value", [
    (0, 2, "run_id", "B"), (0, 1, "date", "2026-12-16"), (0, 1, "open_positions", 0),
    (0, 3, "open_positions", 1), (0, 2, "cash", 840), (0, 1, "total_equity", float("inf")),
    (0, 1, "date", "2026-12-19"), (0, 0, "scanned_symbols", 0), (0, 2, "total_equity", 1097.001),
    (1, 1, "entry_date", "2026-12-16"), (1, 0, "stock_id", "bad"), (1, 0, "signal_date", "2026-12-15"),
    (1, 0, "period", "long"), (1, 0, "entry_date", "2026-12-16"), (1, 0, "direction", -1),
    (2, 0, "trade_id", 2), (2, 0, "entry_price", 105), (2, 0, "exit_date", "2026-12-18"),
    (2, 1, "quantity", True), (2, 1, "quantity", 0), (2, 0, "costs", -3), (2, 0, "costs", 3.01),
    (2, 1, "pnl_net", 57.01), (2, 0, "exit_reason", ""), (2, 1, "run_id", "B"),
    (2, 0, "long", 1), (2, 1, "stock_id", "2330"), (2, 1, "short", 0),
])
def test_each_mismatch_invalidates_the_whole_story(table, index, field, value):
    data = run()
    data[table][index][field] = value
    with pytest.raises(ValueError):
        engine.replay_summary(*data)


def test_arithmetic_checks_do_not_let_corrupt_fills_cancel_out():
    daily, decisions, exits = run()
    exits[0]["pnl_net"] += .01
    exits[1]["pnl_net"] -= .01
    with pytest.raises(ValueError, match="FILL_NOT_RECONCILED"):
        engine.replay_summary(daily, decisions, exits)
    with pytest.raises(ValueError, match="UNMATCHED_FILL_COUNT"):
        engine.replay_summary(*run(), fill_count=3)
    daily, decisions, exits = run()
    daily[-1].update(total_equity=1015, cash=1015)
    with pytest.raises(ValueError, match="UNRECONCILED_FLAT_DAY"):
        engine.replay_summary(daily, decisions, exits)


def test_tail_counts_and_drawdown_keep_their_original_horizon():
    # An exact 5% empirical tail uses two observations here, never three.
    returns = [-5, -3, -1] + [1] * 37
    data = engine.tail_risk(returns)
    assert data["historical_var_95_pct"] == 3 and data["conditional_var_95_cvar"] == 4
    assert data["tail_count"] == 2 and returns[:3] == [-5, -3, -1]
    assert engine.tail_risk([2] * 20)["conditional_var_95_cvar"] == 0
    assert engine.tail_risk([2] * 19)["historical_var_95_pct"] is None
    assert engine.tail_risk([1] * 20)["parametric_var_95_pct"] is None
    with pytest.raises(ValueError, match="INVALID_RETURNS"):
        engine.tail_risk([float("nan")])
    daily = run()[0]
    daily[1]["total_equity"] = 920
    daily[2]["total_equity"] = 990
    data = engine.measured_risk(daily)
    assert data["max_drawdown_pct"] == 8 and data["recovery_date"] == "2026-12-17"


def forecast(symbol, net, **patch):
    return {
        "symbol": symbol, "date": "2026-12-07", "timestamp": "2026-12-07 16:20:00",
        "entry_mode": "next_bar_open", "fill_date": "2026-12-08", "exit_date": "2026-12-15",
        "plan_status": "ACTIVE", "settled": True, "confidence": 85, "cost_pct": .585,
        "t5_return_pct": net + .585, "t5_net_return_pct": net, **patch,
    }


def test_ledger_cannot_synthesize_portfolio_weights_drawdown_or_excess_return(tmp_path, monkeypatch):
    path = tmp_path / "f.json"
    rows = [
        forecast("2330", 1), forecast("2603", -.5), forecast("2317", 0, t1_return_pct=99),
        forecast("2345", 9, t5_net_return_pct=None), forecast("2308", 4, settled=False),
        forecast("3037", 9), forecast("3037.TW", 9), forecast("CRYPTO:BTCUSDT", 21, settled=False),
    ]
    monkeypatch.setattr("core.decision_policy.last_closed_session", lambda: "2026-12-21")
    path.write_text(json.dumps(rows))
    obj = reports.PortfolioAttributionEngine(path)
    result = obj.run_attribution()
    assert result["basis"] == "TW_FORECASTS" and result["total_settled_trades"] == 3
    assert result["avg_return_pct"] == pytest.approx(.5 / 3)
    assert result["profit_factor"] == 2 and result["profit_loss_ratio"] == 2
    assert result["flat_count"] == 1 and result["pending_count"] == 1 and result["excluded_count"] == 3
    assert result["avg_alpha_pct"] is result["total_cumulative_return_pct"] is None
    assert result["brinson_attribution"] is result["information_ratio"] is None
    assert obj._get_benchmark_date_map() == {}
    risk = obj.calculate_risk_metrics()
    assert risk["max_drawdown_pct"] is risk["annualized_volatility_pct"] is None
    assert risk["observations"] == 3 and not risk["portfolio_nav_available"]
    assert "持有期可能重疊" in obj.format_cli_report()
    assert list(tmp_path.iterdir()) == [path]


def test_missing_ledger_damaged_db_and_missing_prices_never_return_zero_risk(tmp_path, monkeypatch):
    from api.routers import terminal

    path = tmp_path / "absent"
    monkeypatch.setattr(reports, "LEDGER_FILE", str(path))
    monkeypatch.setattr(reports.paths, "FROZEN_DEMO", False)
    for route in (terminal.get_terminal_portfolio_attribution_route, terminal.get_terminal_risk_analytics_route):
        reply = route()
        assert reply.headers["cache-control"] == "no-store"
        data = json.loads(reply.body)
        assert data["status"] == "DATA_UNAVAILABLE" and data["reason"] == "NO_PREDICTION_LEDGER"
        assert "var_95_pct" not in data and "cvar_95_pct" not in data
    monkeypatch.setattr(reports.paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(reports.paths, "STRATEGY_DB_PATH", path)
    assert reports.get_portfolio_attribution_summary()["reason"] == "UNVERIFIED_REPLAY"
    assert not path.exists()
    path.write_text("broken")
    assert reports.PortfolioAttributionEngine(replay_path=path).run_attribution()["reason"] == "UNVERIFIED_REPLAY"
    assert reports.PortfolioAttributionEngine(path).calculate_risk_metrics()["reason"] == "INVALID_PREDICTION_LEDGER"
    path.write_text(json.dumps([forecast("2330", 2, settled=False)]))
    assert reports.PortfolioAttributionEngine(path).run_attribution()["reason"] == "NO_SETTLED_TW_FORECASTS"


def sectors():
    return [
        dict(zip(reports.SECTOR_FIELDS, ["2026-12-01", "2026-12-21", name, w, b, r, bench], strict=True))
        for name, w, b, r, bench in (("航運", .6, .4, 5, 3), ("電子", .4, .6, -1, 2))
    ]


def test_true_single_period_brinson_effects_and_cli_csv(tmp_path, monkeypatch, capsys):
    import main

    monkeypatch.setattr("core.decision_policy.last_closed_session", lambda: "2026-12-21")
    path = tmp_path / "sample.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=reports.SECTOR_FIELDS)
        writer.writeheader()
        writer.writerows(sectors())
    result = reports.from_sector_file(path)
    assert result["portfolio_return_pct"] == pytest.approx(2.6)
    assert result["benchmark_return_pct"] == pytest.approx(2.4)
    assert result["brinson_attribution"] == pytest.approx({
        "allocation_pp": .2, "selection_pp": -1., "interaction_pp": 1.,
    })
    assert result["active_return_pp"] == pytest.approx(.2)
    assert sum(r["active_pp"] for r in result["sector_breakdown"]) == pytest.approx(.2)
    assert "交互" in reports.describe(result)
    args = SimpleNamespace(source="local", sectors=path, ledger=None, json=True)
    main.cmd_attribution(args)
    assert json.loads(capsys.readouterr().out) == result
    path.write_text("sector,weight\nA,1\n")
    with pytest.raises(SystemExit):
        main.cmd_attribution(args)
    assert json.loads(capsys.readouterr().out)["reason"] == "INVALID_SECTOR_COLUMNS"


@pytest.mark.parametrize("field,value", [
    ("portfolio_weight", 0), ("benchmark_weight", 0), ("portfolio_return_pct", None),
    ("sector", " 航運"), ("sector", ""), ("benchmark_return_pct", -101),
    ("portfolio_return_pct", float("nan")), ("portfolio_weight", False),
    ("start_date", "2026-12-02"), ("end_date", "2026-12-22"),
])
def test_no_implicit_market_weights_or_sector_substitution(field, value, monkeypatch):
    monkeypatch.setattr("core.decision_policy.last_closed_session", lambda: "2026-12-21")
    data = sectors()
    data[-1][field] = value
    with pytest.raises(ValueError):
        reports.sector_attribution(data)


def test_no_future_or_same_day_comparison(monkeypatch):
    monkeypatch.setattr("core.decision_policy.last_closed_session", lambda: "2026-12-18")
    with pytest.raises(ValueError, match="INVALID_SECTOR_PERIOD"):
        reports.sector_attribution(sectors())
    with pytest.raises(ValueError, match="INVALID_SECTOR_COLUMNS"):
        reports.sector_attribution([])


def with_execution():
    daily, decisions, exits = run()
    for row, cash in zip(daily, (1000, 498, 856, 1014), strict=True):
        row.update(cash=cash, total_equity=cash + row["market_value"],
                   short_proceeds=0, locked_margin=0, gross_market_value=row["market_value"])
    for f in exits:
        f.update(entry_reference=99, entry_low=98, entry_high=99.99, entry_costs=1)
    exits[0].update(exit_reference=81, exit_low=80, exit_high=83, exit_open=82)
    exits[1].update(exit_reference=120, exit_low=123, exit_high=128, exit_open=125, exit_reason="TP1 partial")
    return daily, decisions, exits


def test_cash_movements_and_outside_prices_are_separate_from_the_reference_bar():
    result = engine.replay_summary(*with_execution())
    assert result["execution"] == {
        "reference_gross_twd": 42, "foregone_gap_twd": 15, "entry_drag_twd": 5, "exit_drag_twd": 2,
        "entry_costs_twd": 2, "exit_costs_twd": 4, "outside_entries": 1, "outside_exits": 1,
        "favorable_gaps": 1, "outside_targets": 1,
    }
    assert result["trades"][0]["fills"][0]["comparison_exit"] == 125
    assert result["gross_twd"] == 20 and result["net_twd"] == 14
    assert [v["cash_twd"] for v in result["risk"]["timeline"]] == [1000, 498, 856, 1014]
    assert "15.00" in reports.describe(result)


@pytest.mark.parametrize(("table", "i", "change"), [
    (0, 1, dict(cash=500, market_value=498, gross_market_value=498)),  # same total equity
    (0, 2, dict(gross_market_value=239)), (0, 2, dict(short_proceeds=5)),
    (2, 0, dict(entry_reference=99.01)), (2, 0, dict(exit_open=79)),
    (2, 0, dict(entry_costs=2)), (2, 1, dict(entry_costs=4)),
    (2, 0, dict(exit_reference=79)), (2, 0, dict(exit_reference=84)),
    (2, 1, dict(exit_reason="stop")), (2, 0, dict(entry_low=100)),
    (2, 0, dict(exit_low=float("nan"))), (2, 1, dict(exit_high=None)),
])
def test_balanced_totals_alone_do_not_verify_price_evidence(table, i, change):
    data = with_execution()
    data[table][i].update(change)
    with pytest.raises(ValueError):
        engine.replay_summary(*data)


def test_missing_reference_or_margin_column_fails_closed():
    for table, key in [(2, "exit_open"), (2, "entry_costs"), (0, "locked_margin")]:
        data = with_execution()
        del data[table][0][key]
        with pytest.raises(ValueError, match="INCOMPLETE"):
            engine.replay_summary(*data)


def test_short_sale_proceeds_and_collateral_are_unavailable_until_each_cover():
    daily, decisions, exits = with_execution()
    decisions[0].update(direction=-1)
    for row, cash, value, held in zip(
        daily, (1000000, 819998, 929996, 999994), (0, -200000, -80000, 0), (0, 200000, 100000, 0), strict=True
    ):
        row.update(cash=cash, market_value=value, short_proceeds=held, locked_margin=held * .90,
                   gross_market_value=-value, total_equity=cash + value + held * 1.9)
    for f, price, net in zip(exits, (120, 80), (-20003, 19997), strict=True):
        f.update(entry_reference=100, entry_high=101, exit_price=price, short=-1, exit_reference=price,
                 exit_low=price-1, exit_high=price+1, exit_open=price, quantity=1000, pnl_net=net)
    report = engine.replay_summary(daily, decisions, exits)
    assert report["net_twd"] == -6
    assert report["risk"]["timeline"][2]["locked_margin_twd"] == 90000
    daily[2].update(cash=1019996, locked_margin=0)
    with pytest.raises(ValueError, match="BAD_RESTRICTED_BALANCES"):
        engine.replay_summary(daily, decisions, exits)
    exits[1].update(quantity=999, pnl_net=19977)
    with pytest.raises(ValueError, match="ODD_LOT_SHORT"):
        engine.replay_summary(daily, decisions, exits)
