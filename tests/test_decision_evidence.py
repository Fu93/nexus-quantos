"""Exercise the unchanged demo inputs, both CLI views and downstream card consumers."""
from datetime import datetime
from functools import partial
import json
from types import SimpleNamespace

import pytest

from core import decision_policy as policy
from core import unified_engine as engine
from core.novice_formatter import NoviceViewFormatter
from core.signal_lifecycle import SignalLifecycleEngine
from core.signals import DecisionCard, MarketType, MarketRegime, SignalDirection
from core.staged_entry import apply_staged_entry


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Point every dependency at private copies. Never touch a user's account or quotes."""
    import socket
    import fetch_piotroski
    import main
    from scripts.seed_demo_snapshot import stage_inputs
    from scripts.demo_runtime import demo_environment
    from core import (
        broker_chip, data_provider, data_router, institutional_cost_engine, margin_chip_engine,
        market_breadth_engine, pit_engine, regime_sizing_engine, regulatory_guardrail,
        revenue_engine, revenue_history, sector_engine, taifex_macro_engine, tdcc_shareholder_engine,
    )

    monkeypatch.chdir(tmp_path)
    for key, value in demo_environment(tmp_path).items():
        monkeypatch.setenv(key, value)
    stage_inputs(tmp_path, bars_only=False)
    folder = tmp_path / "data"
    (folder / "DEMO_SNAPSHOT.json").write_text('{"as_of_date":"2026-12-22"}')
    db = folder / "institutional.db"
    monkeypatch.setattr(main, "PWD", str(tmp_path))
    monkeypatch.setattr(engine, "_taipei_now", lambda: datetime(2026, 12, 26, 14, 30))
    monkeypatch.setattr(engine, "__file__", str(tmp_path / "core/unified_engine.py"))
    monkeypatch.setattr(fetch_piotroski, "__file__", str(tmp_path / "pipelines/fetch_piotroski.py"))
    monkeypatch.setattr(pit_engine, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(pit_engine, "DB_PATH", str(db))
    monkeypatch.setattr(data_router, "TW_CACHE_DIR", str(folder / "tw_cache"))
    monkeypatch.setattr(data_provider, "TW_CACHE_DIR", str(folder / "tw_cache"))
    monkeypatch.setattr(data_provider, "DATA_DIR", str(folder))
    monkeypatch.setattr(regime_sizing_engine, "DEFAULT_TWII_PATH", str(folder / "tw_cache/TWII_index.json"))
    for module in (broker_chip, data_router, data_provider, revenue_engine, revenue_history):
        monkeypatch.setattr(module, "FROZEN_DEMO", True)
    for module in (broker_chip, sector_engine):
        monkeypatch.setattr(module, "DATA_DIR", folder)
    monkeypatch.setattr(institutional_cost_engine, "DB_PATH", db)
    for module, name in (
        (institutional_cost_engine, "analyze_institutional_cost_profile"),
        (regulatory_guardrail, "check_regulatory_risk"),
        (market_breadth_engine, "get_latest_market_breadth"),
        (taifex_macro_engine, "get_latest_taifex_macro"),
        (tdcc_shareholder_engine, "get_stock_tdcc_profile"),
        (margin_chip_engine, "get_stock_margin_profile"),
        (margin_chip_engine, "calc_short_squeeze_model"),
        (margin_chip_engine, "calc_margin_stress_model"),
    ):
        monkeypatch.setattr(module, name, partial(getattr(module, name), db_path=str(db)))

    def offline(*args, **kwargs):
        pytest.fail("Historical analysis attempted an external lookup")

    monkeypatch.setattr(socket, "getaddrinfo", offline)
    return tmp_path


@pytest.mark.parametrize(("symbol", "day", "mass"), [
    ("2603", "2026-12-21", .30), ("2330", "2026-12-21", .30), ("0050", "2026-12-18", .10),
])
def test_frozen_cli_keeps_incomplete_cards_out_of_entries(isolated, capsys, symbol, day, mass):
    import main
    from api.routers.signals import _card_signal

    main.cmd_analyze(SimpleNamespace(code=symbol, view="both"))
    output = capsys.readouterr().out
    assert "未估計勝率" in output and "新增部位預算 0%" in output
    for prohibited in ("強勢共振買進", "可分批佈局", "建議配置", "主力鎖碼", "Kelly(", "事後走勢審計"):
        assert prohibited not in output
    report = isolated / "reports"
    assert not (report / "latest_cards.json").exists()
    row, = json.loads((report / f"inspected_{symbol}.json").read_text(encoding="utf-8"))
    assert row["data_date"] == day
    assert row["track_type"] == "ON-HOLD"
    assert row["portfolio_weight_pct"] == row["max_allocation_pct"] == 0
    card = row["decision_card"]
    raw = card["raw_data"]
    assert card["direction"] == _card_signal(row)["direction"] == "NEUTRAL"
    assert card["regime"] == "UNKNOWN"
    assert raw["regulatory_risk"]["status"] == "DATA_UNAVAILABLE"
    assert "法規狀態不可用" in raw["plan"]["reasons"]
    assert not raw["plan"]["entry_allowed"] and raw["execution_masked"]
    assert raw["regime_multiplier"] == 0 and raw["kelly"] is None
    for field in ("entry_range", "staged_entry", "staged_ladder", "staged_exit",
                  "stop_loss", "take_profit", "rr_limit", "rr_market"):
        assert card[field] is None and raw.get(field) is None
    assert raw["evidence"]["win_probability"] is None
    assert raw["evidence"]["observed_weight"] == pytest.approx(mass)
    assert raw["pillar_weights"]["chips"] == raw["pillar_weights"]["revenue"] == raw["pillar_weights"]["sector"] == 0
    assert sum(raw["pillar_weights"].values()) == pytest.approx(1)
    assert raw["lifecycle"]["state"] == "DATE_MISMATCH"
    assert "atr" in raw["engine_health"]["succeeded_engines"]
    assert raw["engine_health"]["market_scope"]["applicable"] < raw["engine_health"]["total_engines"]
    for field in ("taifex_macro", "market_breadth", "margin_chip", "tdcc_profile"):
        if raw.get(field):
            assert raw[field]["date"] <= day
    brief = NoviceViewFormatter.extract_novice_data(card)
    assert brief["target1_px"] is brief["target2_px"] is None
    assert brief["entry_range_str"] == "未提供"
    if symbol == "0050":
        assert raw["fair_price"] is raw["margin_pct"] is raw["fscore"] is None
        assert "ETF 不適用" in brief["val_insight"]
    else:
        assert "14 至 18 倍" in brief["val_insight"]
    json.dumps(row, allow_nan=False)


@pytest.mark.parametrize("defect", ["mismatch", "missing_close", "inverted", "bad_date", "duplicate", "no_bars"])
def test_unusable_price_never_becomes_a_card(monkeypatch, defect):
    import tw_technical

    dates = [f"2025-01-{i:02d}" for i in range(1, 32)]
    bars = [dates, *[[100.] * 31 for _ in range(5)]]
    if defect == "mismatch":
        bars[-1].pop()
    elif defect == "missing_close":
        bars[-2][-1] = None
    elif defect == "inverted":
        bars[2][-1] = 90.
    elif defect == "bad_date":
        dates[-1] = "?"
    elif defect == "duplicate":
        dates[-1] = dates[-2]
    else:
        bars = [[]] * 6
    monkeypatch.setattr(tw_technical, "fetch_ohlcv", lambda *a: bars)
    assert engine.UnifiedAssetEngine("2330.TW").analyze() is None


def valid_plan(**kw):
    args = dict(score=88, penalties=0, evidence={"missing": []}, as_of="2026-12-21",
                last_closed="2026-12-21", is_etf=False, regime_ok=True, regulatory="UNRESTRICTED",
                circuit_breaker=False, risk_multiplier=.33, entry_measured=True, valid_prices=True,
                net_rr=1.8, net_risk_pct=18.2)
    return policy.card_plan(**{**args, **kw})


@pytest.mark.parametrize("changes", [
    dict(score=55), dict(penalties=1), dict(score=74.9), dict(evidence={"missing": ["technicals"]}),
    dict(evidence={"missing": ["fundamental", "revenue"]}), dict(evidence={"missing": ["chips"]}),
    dict(as_of="2026-12-20"), dict(is_etf=True), dict(regime_ok=False), dict(circuit_breaker=True),
    dict(regulatory="WARNING"), dict(regulatory="DISPOSITION"), dict(regulatory="NOT_CHECKED"),
    dict(regulatory="DATA_UNAVAILABLE"), dict(risk_multiplier=0), dict(risk_multiplier=float("nan")),
    dict(entry_measured=False), dict(valid_prices=False), dict(net_rr=1.49), dict(net_risk_pct=None),
    dict(net_risk_pct=-5), dict(risk_flags=["volume missing"]), dict(risk_multiplier=.00001),
])
def test_one_denial_prevents_allocation_and_ladder_reentry(changes):
    from core.sanity_arbitration import SanityArbitrationGateway
    from api.routers.signals import _card_signal

    plan = valid_plan(**changes)
    assert not plan["entry_allowed"] and plan["reasons"]
    assert plan["status"] in ("DEFENSIVE", "ON-HOLD")
    assert plan["account_risk_pct"] == plan["max_allocation_pct"] == 0
    # A stale, bullish label must not overrule a structured denial.
    card = DecisionCard("2330", MarketType.TW_STOCK, MarketRegime.BULL, "積極做多", 97, 120.,
                        direction=SignalDirection.LONG, entry_range=(95, 100), stop_loss=80, take_profit=150,
                        raw_data={"plan": plan, "plan_status": "ACTIVE", "staged_exit": {"enabled": True}})
    assert _card_signal({"code": "2330", "decision_card": card.to_dict()})["direction"] == "NEUTRAL"
    assert not NoviceViewFormatter.extract_novice_data(card)["entry_allowed"]
    for process in (apply_staged_entry, SanityArbitrationGateway.arbitrate):
        assert process(card).entry_range is None and card.direction == SignalDirection.NEUTRAL
        assert card.raw_data["execution_masked"] and "staged_exit" not in card.raw_data
        assert card.staged_entry is card.staged_ladder is None


def test_risk_budget_is_an_upper_bound_not_a_target_or_minimum():
    plan = valid_plan()
    assert plan["status"] == "ACTIVE" and plan["entry_allowed"]
    assert plan["max_allocation_pct"] == 1.81
    assert plan["max_allocation_pct"] * 18.2 / 100 <= plan["account_risk_pct"]
    assert valid_plan(net_risk_pct=.01)["max_allocation_pct"] == 20
    assert valid_plan(net_rr=1.5)["entry_allowed"]
    assert valid_plan(evidence={"missing": ["sector"]})["entry_allowed"]


def test_subscore_normalizes_observed_weight_only_and_keeps_flat_zero():
    scores = {"a": 0, "b": 75, "c": float("nan"), "d": None}
    result = policy.observed_score(scores, dict(a=.1, b=.4, c=.2, d=.3))
    assert result["score"] == 60 and result["observed_weight"] == .5
    assert result["weights"] == {"a": .2, "b": .8, "c": 0, "d": 0}
    assert policy.observed_score({"a": None}, {"a": 1})["score"] is None
    for bad in ({}, {"a": 2}, {"a": float("nan")}, {"a": -1}):
        with pytest.raises(ValueError):
            policy.observed_score({"a": 0}, bad)


def test_dated_weight_model_rejects_future_or_invalid_fits():
    weights = dict(institutional_chip=.25, sector_industry=.25, smc_structure=.2, revenue_valuation=.3)
    data = dict(status="success", updated_at="2026-12-20 20:00:00", factor_weights=weights)
    assert policy.valid_regime_weights(data, "2026-12-21") == weights
    for patch in (dict(status="empty"), dict(updated_at=None), dict(updated_at="2026-12-22"),
                  dict(factor_weights={}), dict(factor_weights={**weights, "revenue_valuation": -1})):
        with pytest.raises(ValueError):
            policy.valid_regime_weights({**data, **patch}, "2026-12-21")


def test_publication_month_is_not_permission_on_day_one():
    series = [["2026-03", 3], ["2026-05", 8], ["2026-08", 0], ["2026-11", 6],
              ["2026-11", 15], ["2026-11", None], [], ["bad", 4], ["2026-04", 1]]
    assert policy.dated_quarter_series(series, "2026-05-14", fscore=True) == [((2025, 4), 3)]
    assert policy.dated_quarter_series(series, "2026-05-15", fscore=True)[-1] == ((2026, 1), 8)
    assert policy.dated_quarter_series(series, "2026-11-13", fscore=True)[-1] == ((2026, 2), 0)
    assert policy.dated_quarter_series(series, "2026-11-14", fscore=True)[-1] == ((2026, 3), 6)
    assert policy.dated_quarter_series(series, "2027-03-31", fscore=True) == []
    assert policy.dated_quarter_series(series[:2] + series[3:4], "2026-12-11") == [((2026, 3), 6)]
    assert SignalLifecycleEngine.last_closed_session(datetime(2026, 12, 21, 12, 0)) == "2026-12-18"
    assert SignalLifecycleEngine.last_closed_session(datetime(2026, 12, 21, 14, 0)) == "2026-12-21"


def test_complete_inputs_admit_a_cost_checked_long_then_disable_on_guard_failure(isolated, monkeypatch):
    """Counterfactual control on the same stock, with each missing input supplied explicitly."""
    from core import broker_chip, regulatory_guardrail
    from api.routers.signals import _card_signal
    from core.sanity_arbitration import SanityArbitrationGateway
    from core.tick_mesh import is_valid_tick_price
    import market_regime

    as_of = "2026-12-21"
    monkeypatch.setattr(engine, "_taipei_now", lambda: datetime(2026, 12, 21, 17, 0))
    monkeypatch.setattr(market_regime, "market_regime", lambda as_of_date: {"regime": "多頭"})
    monkeypatch.setattr(engine, "evaluate_regime_sizing", lambda *a, **kw: dict(
        ok=True, risk_multiplier=.33, label="test", is_circuit_breaker=False,
        regime_name="BULL_NORMAL", kelly=None,
    ))
    observed = broker_chip.BrokerChipEngine.analyze_chips

    def include_chip_sample(*args, **kwargs):
        data = observed(*args, **kwargs)
        data.chip_score = 90.
        data.score_coverage_pct = 100.
        return data

    monkeypatch.setattr(broker_chip.BrokerChipEngine, "analyze_chips", include_chip_sample)
    monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", lambda *a, **kw: {"status": "NORMAL"})
    instance = engine.UnifiedAssetEngine("2603")
    active = instance.analyze()
    plan = active.raw_data["plan"]
    assert plan["entry_allowed"], plan
    assert plan["as_of"] == as_of
    assert 0 < plan["max_allocation_pct"] <= 20
    assert active.direction == SignalDirection.LONG
    assert policy.scan_rejection(active, as_of, code="2603") is None
    assert policy.scan_rejection(active, "2026-12-22")
    assert _card_signal({"code":"2603", "decision_card":active.to_dict()})["direction"] == "LONG"
    assert active.rr_limit >= 1.5 and active.staged_ladder is None
    if active.staged_entry["enabled"]:
        first = active.staged_entry["tier1"]
        assert first["rr"] >= 1.8
        assert all(is_valid_tick_price(first[key]) for key in ("target_price", "stop_loss", "take_profit"))
    assert "模擬停損" in NoviceViewFormatter.format_cli_novice_card(active)
    assert SanityArbitrationGateway.arbitrate(active).entry_range is not None
    for status in ("WARNING", "DISPOSITION", "DATA_UNAVAILABLE"):
        monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", lambda *a, **kw: {"status": status})
        observed_card = instance.analyze()
        assert observed_card.raw_data["plan"]["account_risk_pct"] == 0
        assert observed_card.raw_data["execution_masked"]
        assert observed_card.direction == SignalDirection.NEUTRAL and observed_card.staged_entry is None
        assert observed_card.raw_data["data_status"]["regulatory_guardrail"] == status
    assert SanityArbitrationGateway.arbitrate(active).entry_range is None
    assert active.raw_data["plan"]["max_allocation_pct"] == 0


def test_incomplete_position_never_invites_a_trade_or_guesses_fair_value():
    result = NoviceViewFormatter.extract_novice_data(dict(
        price=1200, action="觀望", staged_entry={"enabled": True}, raw_data={"execution_masked": True},
    ))
    assert not result["entry_allowed"]
    assert result["entry_range_str"] == result["stop_loss_str"] == "未提供"
    assert "1200" not in result["val_insight"]
    assert not result["target1_px"] and not result["target2_px"]


@pytest.mark.parametrize("values", [[], [0], [float("nan")], [None]])
def test_atr_failure_is_reported_and_cannot_create_an_entry(isolated, monkeypatch, values):
    import advanced_indicators

    monkeypatch.setattr(advanced_indicators, "ATR", lambda *args, **kwargs: values)
    subject = engine.UnifiedAssetEngine("2603.TW")
    assert subject.analyze() is None
    health = subject._health_snapshot()
    assert "atr" in health["failed_engines"] and "atr" not in health["succeeded_engines"]


def test_explicit_market_cannot_be_replaced_by_a_better_populated_cache(isolated, monkeypatch):
    import tw_technical

    original = tw_technical.fetch_ohlcv
    seen = []

    def tracked(symbol, *args, **kwargs):
        seen.append(symbol)
        return original(symbol, *args, **kwargs)

    monkeypatch.setattr(tw_technical, "fetch_ohlcv", tracked)
    assert engine.UnifiedAssetEngine("2603.TWO").analyze() is None
    assert seen == ["2603.TWO"]
    (isolated / "data/name_map.json").write_text('{"2603":{"board":".TW"}}')
    assert engine.UnifiedAssetEngine("2603.two").analyze() is None
    assert engine.UnifiedAssetEngine("2603.TW.TWO").analyze() is None
    assert seen == ["2603.TWO"]
    card = engine.UnifiedAssetEngine("2603.tw").analyze()
    assert card.raw_data["board"] == ".TW"
    assert card.raw_data["data_status"]["adjustment_gap_check"]["status"] == "UNAVAILABLE"


@pytest.mark.parametrize(("column", "bad"), [(1, 0), (2, 1), (3, 150), (4, None), (5, 0), (5, 123.5)])
def test_internal_missing_observations_cannot_be_carried_forward(column, bad, monkeypatch):
    import tw_technical

    dates = [f"2026-01-{i:02}" for i in range(1, 32)]
    history = [dates] + [[100.] * len(dates) for _ in range(5)]
    history[column][5] = bad
    monkeypatch.setattr(tw_technical, "fetch_ohlcv", lambda *a: history)
    assert engine.UnifiedAssetEngine("2330.TW").analyze() is None


@pytest.mark.parametrize("ratio", [.5, 2., .99])
def test_price_gaps_straddling_changes_in_basis_are_excluded_in_both_directions(ratio):
    days = [f"2026-01-{d:02}" for d in range(5, 16)]
    prices = [100.] * len(days)
    adjusted = [100. * ratio] * 7 + [100.] * 4
    zones = [{"formed_idx": i, "side": "bull"} for i in range(2, 7)]
    kept, status = engine._screen_adjustment_gaps(zones, days, prices, days, adjusted, lookback=7)
    assert [z["formed_idx"] for z in kept] == [2, 5, 6]
    assert status == {"status": "CHECKED", "factor_changes": [days[7]], "excluded_gaps": 2}
    with pytest.raises(KeyError):
        engine._screen_adjustment_gaps(zones, days, prices, days[:-1], adjusted[:-1], lookback=7)


def test_novice_report_saves_by_symbol_and_merges_only_on_request(isolated, monkeypatch):
    import main
    from core import card_publication as pub

    monkeypatch.setattr("tools.build_decision_dashboard.build_snapshot", lambda s: False)
    folder = isolated / "reports"
    args = SimpleNamespace(code="2603.TW", view="novice")
    main.cmd_analyze(args)
    assert (folder / "inspected_2603.json").is_file()
    assert not (folder / pub.SOURCE).exists()
    args.add_to_dashboard = True
    main.cmd_analyze(args)
    args.code = "2330"
    main.cmd_analyze(args)
    assert [row["code"] for row in pub.CardSnapshot.read(folder).cards] == ["2330", "2603"]
    (folder / pub.SOURCE).write_text("truncated")
    with pytest.raises(SystemExit) as caught:
        main.cmd_analyze(args)
    assert caught.value.code == 1 and (folder / pub.SOURCE).read_text() == "truncated"


@pytest.mark.parametrize(("breadth", "macro", "expected"), [
    (1.1, 1.15, .33), (1.1, 1.05, .33), (1., 1., .33), (.4, 1.15, .132),
    (.7, .75, .17325), (1.1, .85, .2805), (.5, .85, .14025), (0, 1.15, 0), (1.1, 0, 0),
])
def test_positive_market_readings_survive_the_card_without_raising_risk(
        isolated, monkeypatch, breadth, macro, expected):
    from core import market_breadth_engine as mb, taifex_macro_engine as tx, regulatory_guardrail
    day = "2026-12-21"
    monkeypatch.setattr(engine, "_taipei_now", lambda: datetime(2026, 12, 21, 17, 0))
    monkeypatch.setattr(regulatory_guardrail, "check_regulatory_risk", lambda *a, **kw: {"status": "NORMAL"})
    monkeypatch.setattr(engine, "evaluate_regime_sizing", lambda *a, **kw: dict(
        ok=True, risk_multiplier=.33, label="test", is_circuit_breaker=False,
        regime_name="BULL_NORMAL", kelly=None,
    ))
    broad = dict(date=day, risk_multiplier=breadth, adr_pct=70., mega_cap_symbols=[])
    options = dict(date=day, macro_risk_multiplier=macro, pc_ratio=110, foreign_tx_net_oi=5_100)
    observed = []
    gate = engine.card_plan

    def record_budget(**kwargs):
        observed.append(kwargs["risk_multiplier"])
        return gate(**kwargs)

    monkeypatch.setattr(engine, "card_plan", record_budget)
    monkeypatch.setattr(mb, "get_latest_market_breadth", lambda **kw: broad)
    monkeypatch.setattr(tx, "get_latest_taifex_macro", lambda **kw: options)
    card = engine.UnifiedAssetEngine("2603").analyze()
    raw = card.raw_data
    assert observed == pytest.approx([expected])
    # Incomplete independent evidence still zeros the final budget.
    assert not raw["plan"]["entry_allowed"]
    assert raw["regime_multiplier"] == 0
    assert raw["market_breadth"]["applied_risk_multiplier"] == min(1., breadth)
    assert raw["taifex_macro"]["applied_risk_multiplier"] == min(1., macro)
    assert {"market_breadth", "taifex_macro"}.issubset(raw["engine_health"]["succeeded_engines"])
    assert "applied_risk_multiplier" not in broad and "applied_risk_multiplier" not in options


@pytest.mark.parametrize("invalid", [-1, 1.2, 9, float("nan"), True, "1.1"])
def test_invalid_market_multipliers_stay_unavailable(isolated, monkeypatch, invalid):
    from core import market_breadth_engine as mb, taifex_macro_engine as tx
    day = "2026-12-21"
    monkeypatch.setattr(mb, "get_latest_market_breadth", lambda **kw: dict(date=day, risk_multiplier=invalid))
    monkeypatch.setattr(tx, "get_latest_taifex_macro", lambda **kw: dict(date=day, macro_risk_multiplier=invalid))
    raw = engine.UnifiedAssetEngine("2603").analyze().raw_data
    assert raw["market_breadth"] is raw["taifex_macro"] is None
    assert {"market_breadth", "taifex_macro"}.issubset(raw["engine_health"]["failed_engines"])
