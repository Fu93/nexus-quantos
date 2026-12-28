"""Terminal hedge scenarios need a dated proxy and contemporaneous positioning."""
import json
from types import SimpleNamespace
from datetime import date

import pytest

from api.routers.terminal import get_terminal_macro_hedge_plan_route
from core import derivatives_engine, paths, risk_inputs, taifex_macro_engine
from core.data_provider import UnifiedDataProvider


@pytest.fixture
def hedge_session(monkeypatch):
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", risk_inputs.DEMO / "price_cache")
    monkeypatch.setattr(risk_inputs, "settled_session", lambda: date(2026, 12, 22))
    monkeypatch.setattr(derivatives_engine, "DB_PATH", risk_inputs.DEMO / "institutional_demo.db")
    monkeypatch.setattr(derivatives_engine.DerivativesEngine, "get_latest_index_price",
                        lambda *args: pytest.fail("Undated index fallback"))


def request(capital=10_000_000., beta=1.15, regime=None):
    reply = get_terminal_macro_hedge_plan_route(capital, beta, regime)
    assert reply.headers["cache-control"] == "no-store"
    return json.loads(reply.body)


def test_no_future_positioning_and_no_rounding_of_the_index_proxy(hedge_session):
    data = request()
    assert data["scenario_only"] and data["status"] == "success"
    assert data["as_of"] == data["macro_date"] == "2026-12-18"
    assert data["index_close"] == data["txf_price"] == 38_437.38
    assert data["price_source"] == "TAIEX_CLOSE_PROXY"
    assert data["foreign_tx_net_oi"] == -104631 and data["pc_ratio"] == 38.01
    assert data["target_hedge_notional"] == 11_500_000
    assert data["txf_contracts"] == 1 and data["mtx_contracts"] == 2
    assert data["effective_hedge_notional"] == 11_531_214
    assert data["est_margin_required"] == 450_000 and data["margin_source"] == "PAPER_ASSUMPTIONS"
    assert data["residual_unhedged_notional"] == -31_214
    assert data["post_hedge_net_beta"] == pytest.approx(-.0031214)


@pytest.mark.parametrize("beta", [-1., 0., 1.])
def test_no_executable_short_leaves_original_beta(hedge_session, beta):
    data = request(500_000, beta)
    assert data["post_hedge_net_beta"] == beta and not data["is_hedging_active"]
    assert data["txf_contracts"] == data["mtx_contracts"] == 0


@pytest.mark.parametrize("day", ["2026-12-17", "2026-12-21", None])
def test_a_misaligned_or_missing_row_cannot_size_the_scenario(hedge_session, monkeypatch, day):
    def wrong(db, target_date):
        assert target_date == "2026-12-18"
        return {"date": day, "macro_bias": "PANIC", "pc_ratio": 99., "foreign_tx_net_oi": 100} if day else None

    monkeypatch.setattr(taifex_macro_engine, "get_latest_taifex_macro", wrong)
    data = request()
    assert data["reason"] == "MISSING_SAME_DAY_TAIFEX"
    assert data["status"] == "DATA_UNAVAILABLE" and "txf_contracts" not in data


@pytest.mark.parametrize("params, reason", [
    ({"beta": float("nan")}, "INVALID_HEDGE_INPUTS"),
    ({"capital": 0.}, "INVALID_HEDGE_INPUTS"),
    ({"capital": float("inf")}, "INVALID_HEDGE_INPUTS"),
    ({"regime": "N/A"}, "UNKNOWN_MARKET_REGIME"),
])
def test_invalid_scenarios_return_a_reason(hedge_session, params, reason):
    data = request(**params)
    assert data["reason"] == reason and data["available"] is False


def test_only_a_settled_index_from_the_requested_provider_is_used(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    monkeypatch.setattr(paths, "PRICE_CACHE_DIR", tmp_path)
    monkeypatch.setattr(risk_inputs, "settled_session", lambda: date(2026, 12, 18))
    (tmp_path / "TAIEX.csv").write_text("date,close\n2026-12-18,12345\n")
    series = SimpleNamespace(code="TWII", board=".index", dates=["2026-12-18", "2026-12-21"],
                             closes=[38_437.38, 40_000.])
    monkeypatch.setattr(UnifiedDataProvider, "get_kline", lambda symbol: series)
    assert risk_inputs.dated_index_close() == ("2026-12-18", 38_437.38)
    series.board = ".TW"
    assert request()["reason"] == "MISSING_INDEX_CLOSE"
    series.board = ".index"
    series.dates = ["2026-12-18", "2026-12-18"]
    assert request()["reason"] == "MISSING_INDEX_CLOSE"
