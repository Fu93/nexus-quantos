"""A fresh install may contain public market reports and no trades or bar cache."""
from datetime import date, timedelta

from fastapi.testclient import TestClient
import pytest

from api.services.terminal_chip_service import TerminalChipService
from core import exchange_quotes as reports
from core.db_helper import db_session


@pytest.fixture
def client():
    from app import app
    return TestClient(app)


@pytest.fixture
def reports_db(tmp_path, monkeypatch):
    from core import paths
    from core.data_router import DataRouter

    def no_history(*args, **kwargs):
        raise RuntimeError("no bar cache")

    monkeypatch.setattr(paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(DataRouter, "get_ohlcv", no_history)
    monkeypatch.setattr(reports, "quote_day", lambda: "2026-12-24")
    path = tmp_path / "institutional.db"
    with db_session(path) as db:
        db.execute("""CREATE TABLE daily_quotes (
            code TEXT, date TEXT, open REAL, high REAL, low REAL, close REAL, volume INTEGER,
            PRIMARY KEY (code,date))""")
    for day, close in [("2026-12-22", 104), ("2026-12-24", 102), ("2026-12-28", 105)]:
        bar = dict(o=100, h=106, l=97, c=close, v=7712)
        reports.publish(path, day, {"2330": dict(bar, board=".TW")}, {"8155": dict(bar, board=".TWO")})
    return path


def test_standalone_reports_can_span_gaps_but_models_stop_at_the_gap(reports_db):
    rows = reports.session_quotes("2330")
    assert [row[0] for row in rows] == ["2026-12-22", "2026-12-24"]
    assert reports.session_quotes("8155", limit=1) == reports.continuous_tail(rows) == rows[-1:]
    dates, _, _, _, closes, volume = TerminalChipService.history("8155")
    assert (dates, closes, volume) == (["2026-12-24"], [102], [7712])
    assert reports.continuous_tail([]) == []
    assert len(reports.continuous_tail([("2026-12-24",), ("2026-12-28",)])) == 2


@pytest.mark.parametrize("code", ["2330.TW", "8155.TWO", "TWII", "TW0000", "", None, "2330 ", "２３３０"])
def test_an_unqualified_report_does_not_identify_the_exchange(reports_db, code):
    assert reports.session_quotes(code) == []


def test_reports_are_readonly_and_respect_demo_boundary(tmp_path, reports_db, monkeypatch):
    from core import revenue_history
    missing = tmp_path / "absent.db"
    assert reports.session_quotes("2330", database=missing) == []
    assert not missing.exists()
    monkeypatch.setattr(revenue_history, "FROZEN_DEMO", True)
    marker = tmp_path / "DEMO_SNAPSHOT.json"
    marker.write_text('{"as_of_date":"2026-12-22"}', encoding="utf-8")
    assert reports.session_quotes("2330") == [("2026-12-22", 100, 106, 97, 104, 7712)]
    marker.write_text("{}", encoding="utf-8")
    assert reports.session_quotes("2330") == []


@pytest.mark.parametrize("fault", [
    "UPDATE daily_quotes SET close=107", "UPDATE daily_quotes SET volume=0.5",
    "UPDATE daily_quote_sessions SET otc_count=0", "UPDATE daily_quote_sessions SET volume_unit='lots'",
    "DROP TABLE daily_quote_sessions", "DELETE FROM daily_quote_sessions",
])
def test_corrupt_or_uncertified_sessions_never_become_bars(reports_db, fault):
    with db_session(reports_db) as db:
        db.execute(fault)
    assert reports.session_quotes("2330") == []
    assert not any(TerminalChipService.history("2330"))


def test_chart_exposes_only_individual_reports_without_plan_or_series(client, reports_db, monkeypatch):
    from core.chart_data_service import ChartDataService
    monkeypatch.setattr(ChartDataService, "get_symbol_chart_data", staticmethod(lambda *a, **kw: None))
    path = "/api/terminal/chart_data/"
    r = client.get(path + "2330?include_plan=false")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "PARTIAL" and body["basis"] == "SESSION_QUOTES"
    assert body["data_date"] == "2026-12-24" and body["current_price"] == 102
    assert body["contiguous_count"] == 1
    assert [row["time"] for row in body["observations"]] == ["2026-12-22", "2026-12-24"]
    assert body["volume_unit"] == "shares" and body["observations"][0]["volume"] == 7712
    assert not {"plan", "daily", "board", "order", "prev_close"} & body.keys()
    for target in ["2330", "2330.TW?include_plan=false", "TWII?include_plan=false", "9999?include_plan=false"]:
        assert client.get(path + target).status_code == 404
    cost = client.get("/api/terminal/cost_resonance/2330")
    assert cost.status_code == 200
    assert cost.json()["winner_trapped"]["observations"] == 1
    assert cost.json()["decay_cost"]["decayed_vwap"] is None


def test_absent_bars_preserve_credit_statement_but_no_scenario(reports_db, monkeypatch):
    from core import margin_chip_engine
    with db_session(reports_db) as db:
        db.execute("DELETE FROM daily_quotes")
    profile = {"date": "2026-12-22", "margin_balance": 1300}
    monkeypatch.setattr(margin_chip_engine, "get_stock_margin_profile", lambda _: profile)
    response = TerminalChipService.get_margin_profile("2330")
    assert response["price_date"] is response["current_price"] is response["ladder"] is None
    assert response["profile"] == profile and response["same_session"] is False
    monkeypatch.setattr(margin_chip_engine, "get_stock_margin_profile", lambda _: {})
    with pytest.raises(ValueError):
        TerminalChipService.get_margin_profile("2330")


def test_empty_trade_history_needs_no_nav_table(client, tmp_path, monkeypatch):
    from api.routers import health
    from core import paths

    def empty(sql, *args, **kwargs):
        assert "trade_records" in sql
        return []

    monkeypatch.setattr(paths, "TRADE_RECORDS", tmp_path / "missing.csv")
    monkeypatch.setattr(health, "FROZEN_DEMO", True)
    monkeypatch.setattr(health, "db_query", empty)
    status = client.get("/api/strategy_health").json()["data"]
    assert status["status"] == "INSUFFICIENT_DATA"
    assert status["health_score"] is status["can_open_new"] is status["drawdown_pct"] is None


def test_missing_or_disjoint_universe_includes_all_counts_without_optimization(client, monkeypatch):
    from api.services.terminal_portfolio_service import DataProvider
    from core.portfolio_history import aligned_returns, InsufficientCoverage

    first = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(60)]
    with pytest.raises(InsufficientCoverage, match="overlapping") as exc:
        aligned_returns({"2330": (first[:30], [19] * 30), "2317": (first[30:], [21] * 30)}, min_returns=29)
    assert exc.value.counts == {"2330": 30, "2317": 30} and exc.value.common == 0

    def data(s, days):
        return (first[:3], [27, 28, 29]) if s == "2330" else None

    monkeypatch.setattr(DataProvider, "get_cached_close_series", staticmethod(data))
    body = {"symbols": ["2330", "2317"]}
    url = "/api/terminal/optimize_portfolio"
    assert client.post(url, json=body).status_code == 400
    res = client.post(url + "?coverage=true", json=body)
    assert res.status_code == 200, res.text
    assert res.json() == {"status": "DATA_UNAVAILABLE", "reason": "INSUFFICIENT_SHARED_CLOSES",
                          "per_symbol": {"2330": 3, "2317": 0}, "common_closes": 0, "required_closes": 30}
    assert client.post(url + "?coverage=true", json={"symbols": ["2330", "9999"]}).status_code == 404


def test_a_cached_solve_cannot_hide_a_correction_or_disappearing_history(client, monkeypatch, tmp_path):
    from api.services import terminal_portfolio_service as service
    monkeypatch.setattr(service, "DATA_DIR", tmp_path)
    dates = [(date(2026, 1, 2) + timedelta(days=i)).isoformat() for i in range(40)]
    series = {s: (dates, [105 + i % r + .1 * i for i in range(40)]) for s, r in [("2330", 5), ("2317", 3)]}

    def data(s, days):
        return series.get(s)

    monkeypatch.setattr(service.DataProvider, "get_cached_close_series", staticmethod(data))
    body = {"symbols": ["2330", "2317"], "risk_free_rate": .012861, "objective": "HRP", "max_sector_weight": 1.0}
    url = "/api/terminal/optimize_portfolio?coverage=true"
    first = client.post(url, json=body)
    assert first.status_code == 200 and first.json()["overlapping_bars"] == 39, first.text
    assert client.post(url, json=body).json() == first.json()
    series["2330"][1][-1] += 7
    revised = client.post(url, json=body).json()
    assert revised["annual_volatility_pct"] != first.json()["annual_volatility_pct"]
    del series["2330"]
    missing = client.post(url, json=body).json()
    assert missing["status"] == "DATA_UNAVAILABLE" and "weights" not in missing
    assert missing["per_symbol"] == {"2330": 0, "2317": 40}


@pytest.mark.parametrize("requested,code,board,kind,source", [
    ("2603", "2603", ".TW", "STOCK", "history"),
    ("6488.TWO", "6488", ".TWO", "STOCK", "history"),
    ("0050", "0050", ".TW", "ETF", "history"),
    ("TWII", "TWII", ".index", "INDEX", "index"),
    ("^TWII", "TWII", ".index", "INDEX", "index"),
    ("TAIEX", "TWII", ".index", "INDEX", "index"),
])
def test_chart_can_distinguish_known_symbols_without_history(
        client, reports_db, monkeypatch, requested, code, board, kind, source):
    from core.chart_data_service import ChartDataService

    monkeypatch.setattr(ChartDataService, "get_symbol_chart_data", staticmethod(lambda *a, **kw: None))
    path = f"/api/terminal/chart_data/{requested}"
    assert client.get(path + "?include_plan=false").status_code == 404
    assert client.get(path + "?coverage=true").status_code == 404
    reply = client.get(path + "?include_plan=false&coverage=true")
    assert reply.status_code == 200
    body = reply.json()
    assert body["status"] == "DATA_UNAVAILABLE" and body["available"] is False
    assert body["reason"] == "PRICE_HISTORY_UNAVAILABLE" and body["code"] == code
    assert body["coverage"] == {
        "code": code, "kind": kind, "board": board, "frozen": False, "offline": True,
        "minimum_bars": 20, "import_type": source,
    }
    assert not {"current_price", "prev_close", "daily", "trade_plan", "observations"} & body.keys()


def test_recovery_is_not_a_master_or_demo_bypass(client, reports_db, monkeypatch):
    from core import paths
    from core.chart_data_service import ChartDataService

    monkeypatch.setattr(ChartDataService, "get_symbol_chart_data", staticmethod(lambda *a, **kw: None))
    path = "/api/terminal/chart_data/{}?include_plan=false&coverage=true"
    assert client.get(path.format("9999")).status_code == 404
    assert client.get(path.format("2330.TWO")).status_code == 409
    sparse = client.get(path.format("2330")).json()
    assert sparse["basis"] == "SESSION_QUOTES" and sparse["coverage"]["import_type"] == "history"
    monkeypatch.setattr(paths, "FROZEN_DEMO", True)
    frozen = client.get(path.format("2603")).json()["coverage"]
    assert frozen["frozen"] and frozen["import_type"] is None
