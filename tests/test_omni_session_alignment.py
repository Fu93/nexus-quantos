"""An historical card cannot see later prices, regimes, classifications or positions."""
from datetime import date, datetime
from types import SimpleNamespace

import pytest

from core import market_breadth_engine as breadth
from core import paths, taifex_macro_engine as tx
from core.market_time import parse_as_of_date
from core.omni_feature_bus import OmniFeatureBus
from core.omni_intelligence_brain import OmniIntelligenceCIOBrain as Brain

DAY = "2026-09-15"
PREV = "2026-09-14"
LATER = "2026-10-05"


@pytest.fixture
def market(tmp_path, monkeypatch, frozen_omni_market):
    cache = tmp_path / "market/price_cache"
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", cache)
    monkeypatch.setattr(paths, "DATA_DIR", tmp_path / "market/data")
    index = cache / "TAIEX.csv"
    index.write_text("date,close\n2026-09-14,100\n2026-09-15,96\n2026-10-02,102\n2026-10-05,105\n")
    state = SimpleNamespace(
        index=index, calls=[], early={"date": DAY, "adr_pct": 32, "tsmc_change_pct": 0.1},
        later={"date": LATER, "adr_pct": 87, "tsmc_change_pct": 1.9},
        macro={"date": LATER, "foreign_tx_net_oi": -51000},
    )

    def read_breadth(*, db_path, target_date):
        assert db_path == str(paths.DATA_DIR / "institutional.db")
        state.calls.append(target_date)
        return state.early if target_date == DAY else state.later

    monkeypatch.setattr(breadth, "get_latest_market_breadth", read_breadth)
    monkeypatch.setattr(tx, "get_latest_taifex_macro", lambda **kwargs: state.macro)
    return state


def test_dated_card_is_immune_to_a_current_quote_and_a_later_bull_market(market):
    bus = OmniFeatureBus()
    bus.health.record("earlier_symbol", True)
    raw, px = bus.harvest_symbol_features("2330.tw", current_price=9999, as_of_date=DAY)
    report = Brain.evaluate_omni_intelligence("2330", px, raw)
    assert px == raw["_closes"][-1] == 2385
    assert raw["_close_dates"][-1] == DAY and len(raw["_close_dates"]) == len(raw["_closes"]) == 31
    assert "earlier_symbol" not in raw["_engine_health"]["succeeded_engines"]
    assert raw["foreign_tx_net_oi"] is raw["macro_bias"] is None
    assert "taifex_macro_engine" in raw["_failed_engines"]
    assert "sector_engine" in raw["_pit_excluded_engines"]
    assert market.calls == [DAY]
    assert report.regime_name == "SYSTEMIC_MELTDOWN"
    assert report.pit_context["regime_as_of"] == DAY
    assert report.pit_context["regime_inputs"]["taiex_change_pct"] == pytest.approx(-4)
    assert report.risk_multiplier == report.target_position_pct == 0
    assert Brain.detect_market_regime(as_of_date=LATER)["regime"] == "BULL_EXPANSION"
    market.index.write_text("date,close\n2026-09-14,100\n2026-09-15,96\n2026-10-05,5000\n")
    rerun = Brain.evaluate_omni_intelligence("2330", px, raw)
    assert rerun.pit_context == report.pit_context and rerun.regime_name == report.regime_name
    assert market.calls == [DAY, LATER, DAY]


@pytest.mark.parametrize("bad", [
    "2026-09-15junk", "2026-09-15T23:59:59Z", "20260915", "2026-02-29",
    "2026-9-5", "", " ", "2026-W38-2", True, 0, datetime(2026, 9, 15),
])
def test_cutoff_must_be_a_date_before_any_read(bad):
    with pytest.raises(ValueError, match="INVALID_AS_OF_DATE"):
        OmniFeatureBus().harvest_symbol_features("2330", as_of_date=bad)
    assert parse_as_of_date(date(2026, 9, 15)).isoformat() == DAY


@pytest.mark.parametrize("rows", [
    [(PREV, 100)], [(DAY, 96)], [(DAY, 96), (PREV, 100)],
    [("2026-09-11", 100), (DAY, 96)], [(PREV, 100), (DAY, 96), (DAY, 96)],
    [(PREV, 100), (PREV, 99), (DAY, 96)], [(PREV, "nan"), (DAY, 96)],
    [(PREV, 100), (DAY, "inf")], [(PREV, 0), (DAY, 96)],
])
def test_index_must_have_two_distinct_consecutive_completed_closes(market, rows):
    market.index.write_text("date,close\n" + "".join(f"{day},{value}\n" for day, value in rows))
    regime = Brain.detect_market_regime(as_of_date=DAY)
    assert regime["regime"] == "DATA_UNAVAILABLE"
    assert regime["risk_multiplier"] == 0
    assert "taiex_change_pct" in regime["missing_inputs"]


@pytest.mark.parametrize("bad", [
    {"date": LATER}, {"date": PREV}, {"date": DAY + "T12:00"}, {"adr_pct": True},
    {"adr_pct": 101}, {"adr_pct": -1}, {"adr_pct": "nan"},
    {"total_advance": 100, "total_decline": 1}, {"total_advance": 32},
    {"total_advance": 0, "total_decline": 0},
])
def test_unverified_breadth_cannot_supply_a_regime(market, bad):
    market.early.update(bad)
    assert Brain.detect_market_regime(as_of_date=DAY)["regime"] == "DATA_UNAVAILABLE"


def test_manual_scenarios_cannot_silently_read_optional_observations(market):
    assert Brain.detect_market_regime(0.5, 32)["regime"] == "RANGE_CHOP"
    assert Brain.detect_market_regime(0.5, 32, 1.3)["regime"] == "TSMC_CAMOUFLAGE"
    assert Brain.detect_market_regime(2, True)["regime"] == "DATA_UNAVAILABLE"
    assert Brain.detect_market_regime(2, 101)["regime"] == "DATA_UNAVAILABLE"
    assert Brain.detect_market_regime(float("nan"), 87)["regime"] == "DATA_UNAVAILABLE"
    assert Brain.detect_market_regime(2)["regime"] == "DATA_UNAVAILABLE"
    assert not market.calls


@pytest.mark.parametrize("change", [
    {"date": PREV}, {"date": LATER}, {"foreign_tx_net_oi": True}, {"foreign_tx_long_oi": 1.2},
    {"foreign_tx_net_oi": 1}, {"foreign_tx_long_oi": -1}, {"foreign_tx_short_oi": None},
    {"foreign_tx_net_oi": float("nan")}, {"foreign_tx_short_oi": 0, "foreign_tx_long_oi": 0},
    {},
])
def test_same_session_positions_must_reconcile_in_contracts(market, change):
    market.macro = {"date": DAY, "foreign_tx_net_oi": 0, "foreign_tx_long_oi": 5200,
                    "foreign_tx_short_oi": 5200, "macro_bias": "NEUTRAL", **change}
    raw, _ = OmniFeatureBus().harvest_symbol_features("2330", as_of_date=DAY)
    if change:
        assert raw["foreign_tx_net_oi"] is raw["macro_bias"] is None
        assert "taifex_macro_engine" in raw["_failed_engines"]
    else:
        assert raw["foreign_tx_net_oi"] == 0 and raw["taifex_date"] == DAY
        assert raw["macro_bias"] == "NEUTRAL"


@pytest.mark.parametrize("mutation", ["future", "zero", "empty", "missing_close", "unknown", "out_of_order", "misaligned"])
def test_no_historical_quote_fallback_without_a_dated_close(monkeypatch, mutation):
    from core.data_router import DataRouter
    bars = [[PREV, DAY], [100, 110], [100, 111], [100, 109], [100, 110], [1000, 1100]]
    if mutation == "future":
        bars[0] = [LATER, "2026-10-06"]
    elif mutation == "zero":
        bars[5][-1] = 0
    elif mutation == "missing_close":
        bars[4][-1] = None
    elif mutation == "empty":
        bars = [[]] * 6
    elif mutation == "unknown":
        bars[0][-1] = DAY + "?"
    elif mutation == "out_of_order":
        bars[0].reverse()
    elif mutation == "misaligned":
        bars[3].pop()
    calls = []

    def local(self, symbol, **kwargs):
        calls.append((symbol, kwargs.get("force_source")))
        return bars

    monkeypatch.setattr(DataRouter, "get_ohlcv", local)
    raw, px = OmniFeatureBus().harvest_symbol_features("6488.two", current_price=888, as_of_date=DAY)
    assert calls == [("6488.TWO", "TERTIARY")]
    assert raw["_data_unavailable"] and px == 0
    assert raw["_failed_engines"] == ["data_router_ohlcv"]
    assert raw["_engine_health"]["succeeded_engines"] == []
    assert not raw["_closes"] and not raw["_close_dates"]


@pytest.mark.parametrize("change", [
    {"_pit": {"applied": True}}, {"_pit": {"latest_bar": LATER, "requested_as_of": DAY}},
    {"_pit": {"latest_bar": PREV, "requested_as_of": DAY}}, {"_pit": "corrupted"},
    {"_closes": [2384]},
])
def test_regime_override_cannot_override_a_damaged_price_history(market, change):
    data = {"_pit": {"latest_bar": DAY, "requested_as_of": DAY}, "_closes": [2385], **change}
    report = Brain.evaluate_omni_intelligence("2330", 2385, data, "BULL_EXPANSION")
    assert report.regime_name == "DATA_UNAVAILABLE" and report.target_position_pct == 0
    assert report.is_hard_veto_triggered and any("PIT_" in why for why in report.veto_reasons)
    assert not market.calls


@pytest.mark.parametrize("histogram,cross", [
    ([0.1, 0.2], False), ([-0.1, 0], False), ([0.0, 0.1], True), ([-0.1, 0.1], True),
    ([0.1, -0.1], False), ([None, 0.1], None),
])
def test_indicators_describe_only_the_named_events(monkeypatch, market, histogram, cross):
    from core.macd_strategy_engine import compute_standard_macd
    from core.volume_cost_anchor import VolumeCostAnchorEngine
    from core.wyckoff_fsm import WyckoffFSM

    assert callable(compute_standard_macd)
    monkeypatch.setattr("core.macd_strategy_engine.compute_standard_macd", lambda closes: ([], [], histogram))
    monkeypatch.setattr(WyckoffFSM, "analyze", lambda **k: SimpleNamespace(
        spring_detected=False, sos_detected=True, current_phase="ACCUMULATION"))
    monkeypatch.setattr(VolumeCostAnchorEngine, "find_structural_cost_anchor",
                        lambda **k: {"support_anchor": 2400.0})
    raw, price = OmniFeatureBus().harvest_symbol_features("2330", as_of_date=DAY)
    assert price == 2385
    assert raw["volume_anchor_hold"] is False and raw["wyckoff_spring"] is False
    assert raw["macd_golden_cross"] is cross


def test_real_breadth_query_ranks_the_observed_session_not_the_latest(tmp_path, monkeypatch):
    from core.db_helper import db_session

    db = tmp_path / "institutional.db"
    with db_session(db) as conn:
        breadth._init_breadth_db(conn)
        conn.execute("CREATE TABLE tdcc_distribution(date TEXT, stock_id TEXT, total_shares INT)")
        conn.execute("CREATE TABLE daily_quotes(date TEXT, code TEXT, close REAL)")
        for key, first in ((DAY, 2300), (LATER, 2500)):
            for n in range(5):
                conn.execute("INSERT INTO tdcc_distribution VALUES (?,?,?)", (key, str(first + n), 50 + n))
                conn.execute("INSERT INTO daily_quotes VALUES (?,?,?)", (key, str(first + n), 100.0))
    # Publish both reports after both price sessions exist. A historical lookup
    # must use the original rank even if later prices enter the database.
    for key in (DAY, LATER):
        mega = breadth.get_mega_cap_contribution(db, trade_date=key)
        with db_session(db) as conn:
            breadth._write_breadth_row(
                conn, key, dict(date=key, advance=40, decline=25, flat=0, limit_up=2, limit_down=0),
                dict(date=key, advance=25, decline=10, flat=1), mega,
            )
    with db_session(db) as conn:
        conn.execute("UPDATE daily_quotes SET close=900 WHERE code='2300'")
    result = breadth.get_latest_market_breadth(str(db), target_date="2026-09-16")
    assert result["date"] == result["market_cap_as_of"] == DAY
    assert result["mega_cap_symbols"] == ["2304", "2303", "2302", "2301", "2300"]
    assert breadth.get_latest_market_breadth(str(db))["market_cap_as_of"] == LATER


def test_historical_request_retains_a_real_up_only_session(market):
    market.early.update(total_advance=100, total_decline=0, adr_pct=100)
    assert Brain.detect_market_regime(as_of_date=DAY)["inputs"]["adr_breadth_pct"] == 100


def test_terminal_uses_the_requested_close_and_refuses_conflicting_overrides(market, monkeypatch):
    from fastapi.testclient import TestClient
    from api.services.terminal_chip_service import TerminalChipService
    from app import app

    path = "/api/terminal/omni_war_room/2330"
    monkeypatch.setattr(TerminalChipService, "get_adr_parity_context",
                        lambda *args: pytest.fail("no live ADR request during replay"))
    monkeypatch.setattr("core.sector_engine.SectorEngine.get_stock_profile",
                        lambda *args, **kw: pytest.fail("no current peers during replay"))
    with TestClient(app) as client:
        for params in ({"as_of_date": "2026-09-15xx"}, {"as_of_date": "2999-01-01"},
                       {"price": -1}, {"price": "inf"}, {"price": "nan"},
                       {"as_of_date": DAY, "price": 9000}, {"regime": "garbage"}):
            assert client.get(path, params=params).status_code == 422
        response = client.get(path, params={"as_of_date": DAY})
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["price"] == 2385 and body["price_source"] == "DAILY_CLOSE"
        assert body["pit_context"]["regime_as_of"] == body["pit_context"]["latest_bar"] == DAY
        assert body["regime_name"] == "SYSTEMIC_MELTDOWN" and body["regime_override"] is None
        assert body["is_hard_veto_triggered"] and body["target_position_pct"] == 0
        scenario = client.get(path, params={"price": 3000, "regime": "RANGE_CHOP"}).json()
        assert scenario["price_source"] == "SCENARIO" and scenario["price"] == 3000
        assert scenario["regime_override"] == "RANGE_CHOP"
        assert scenario["pit_context"]["regime_quality"] == "SCENARIO"
        missing = client.get(path, params={"as_of_date": "2024-09-02"}).json()
        assert missing["price"] is None and missing["price_source"] == "UNAVAILABLE"
        assert missing["status"] == "DATA_UNAVAILABLE" and missing["target_position_pct"] == 0
