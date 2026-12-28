"""A new research workspace can verify data before publishing any scan."""
import json
import sys
from types import SimpleNamespace
from io import BytesIO
from urllib.error import HTTPError

import pandas as pd
import pytest

import main
from api.routers import health
from core import decision_policy, exchange_quotes, funnel_screener as fs, market_data_sync as sync
from core import scan_inputs as inputs, stock_history
from core.db_helper import db_session
from scripts import demo_runtime

DAY = "2026-12-24"


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "PWD", str(tmp_path))
    monkeypatch.setattr(health, "FROZEN_DEMO", False)
    monkeypatch.setattr(fs, "last_closed_session", lambda: DAY)
    engine = fs.InstitutionalFunnelScreener(str(tmp_path / "data"))
    monkeypatch.setattr(inputs, "InstitutionalFunnelScreener", lambda: engine)
    monkeypatch.setattr(inputs, "read_exchange_history", lambda code: None)
    monkeypatch.setattr(sync, "_http_json", lambda *a, **kw: pytest.fail("unexpected request"))
    monkeypatch.setattr(fs.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("unexpected request"))
    return engine


def history(n, *, last=100., shares=1_000_000, day=DAY):
    return pd.DataFrame({"date": pd.to_datetime(fs._dates_ending(day, n)), "close": [last] * n, "volume": [shares] * n})


@pytest.fixture
def ready(local, monkeypatch):
    local.root.mkdir()
    sync.MarketDataSync(str(local.database), str(local.root / "other.db"))
    quotes = {"2330": {"o": 100, "h": 101, "l": 99, "c": 100, "v": 1_000_000, "board": ".TW",
                        "name": "Stock", "amount": 100_000_000}}
    exchange_quotes.publish(str(local.database), DAY, quotes, {"6488": dict(quotes["2330"], board=".TWO")})
    local.eps_data = {"2330": [["2026Q3", 0.0]]}
    local.rev_data = {"2330": [{"ym": "2026-11", "revenue": 120., "yoy": 0.}]}
    monkeypatch.setattr(inputs, "five_day_totals", lambda *a: {"2330": 0})
    monkeypatch.setattr(inputs, "read_exchange_history", lambda code: history(65 if code == "TAIEX" else 60))
    monkeypatch.setattr(inputs.guard, "regulatory_snapshot",
                        lambda *a, **kw: {"as_of_date": DAY, "coverage": "COMPLETE"})
    return local


def test_check_is_read_only_even_without_a_database(local, tmp_path):
    assert not local.database.exists()
    result = inputs.examine("2330,6488")
    assert result["as_of"] == DAY and result["eps_period"] == "2026Q3"
    assert not any(x["ready"] for x in result["items"])
    assert not local.database.exists() and not (tmp_path / "reports").exists()
    local.root.mkdir()
    with db_session(local.database) as db:
        db.execute("CREATE TABLE unrelated (id INTEGER)")
    assert not inputs.examine("2330")["items"][0]["ready"]


def test_zero_eps_and_neutral_optional_inputs_are_observations(ready):
    response = health.screen_inputs("2330")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    report = json.loads(response.body)["data"]
    assert report["items"][0]["complete"] and inputs.describe(report)
    assert not ready.exclusions


@pytest.mark.parametrize("close,shares,n,day", [
    (100, 1_000_000, 59, DAY), (101, 1_000_000, 60, DAY), (100, 1000, 60, DAY),
    (100, 1_000_000, 60, "2026-12-23"),
])
def test_chartable_inputs_cannot_imply_scannable_history(ready, monkeypatch, close, shares, n, day):
    monkeypatch.setattr(inputs, "read_exchange_history", lambda code: history(n, last=close, shares=shares, day=day))
    item = inputs.examine("2330")["items"][0]
    assert not item["ready"] and not item["complete"]
    assert item["sessions"] == n and item["last"] == day


def test_missing_optional_points_do_not_invalidate_verified_history(ready, monkeypatch):
    monkeypatch.setattr(inputs, "five_day_totals", lambda *a: {})
    monkeypatch.setattr(inputs, "read_exchange_history", lambda code: history(60) if code == "2330" else None)
    ready.rev_data.clear()
    item = inputs.examine("2330")["items"][0]
    assert item["ready"] and not item["complete"] and not any(item["optional"].values())
    ready.eps_data["2330"] = [["2026Q2", 1], ["2026Q4", 1]]
    assert not inputs.examine("2330")["items"][0]["ready"]


@pytest.mark.parametrize("symbol", ["0050", "2330.TW", "2330,2454", "2330\n", "9999", "2330;pwd", "8000", ""])
def test_check_endpoint_never_accepts_a_command_or_an_unknown_code(symbol, monkeypatch):
    monkeypatch.setattr(health, "FROZEN_DEMO", False)
    monkeypatch.setattr(inputs, "examine", lambda *a: pytest.fail("invalid symbol"))
    assert health.screen_inputs(symbol).status_code == 400


def test_server_cannot_read_from_a_demo_or_leak_a_database_error(monkeypatch):
    monkeypatch.setattr(health, "FROZEN_DEMO", True)
    assert health.screen_inputs("2330").status_code == 409
    monkeypatch.setattr(health, "FROZEN_DEMO", False)
    def missing(*args):
        raise OSError("/some/private/file")
    monkeypatch.setattr(inputs, "examine", missing)
    failed = health.screen_inputs("2330")
    assert failed.status_code == 503 and b"private" not in failed.body


@pytest.fixture
def service(ready, monkeypatch):
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setattr(decision_policy, "last_closed_session", lambda: DAY)
    monkeypatch.setattr(exchange_quotes, "quote_day", lambda: DAY)
    calls = []
    valid = dict(twse_count=1, tpex_count=1, total_updated=2, json_merged=True)

    def quotes(day, **kw):
        assert kw["index_months"] == 5 and not kw["refresh_cache"]
        calls.append(day)
        return dict(valid, trade_date=day, index_updated=True)

    def flows(day):
        calls.append(day)
        return dict(valid, trade_date=day)

    def stocks(code, day, months, progress, screen_database):
        assert screen_database == ready.database
        progress(1, 1, "stock")
        calls.append((code, day, months))

    service = SimpleNamespace(
        calls=calls, db_path=ready.database, sync_daily_quotes=quotes, sync_institutional_chips=flows,
        sync_official_eps=lambda: dict(valid, latest_period="2026Q3"),
        sync_revenue_history=lambda day, months, **kw: dict(valid, latest_ym="2026-11") if (
            day == DAY and months == 3 and kw.get("progress")) else pytest.fail("incorrect history request"),
    )
    monkeypatch.setattr(sync, "MarketDataSync", lambda: service)
    monkeypatch.setattr(inputs.guard, "sync_regulatory_status", lambda: calls.append("regulatory") or 0)
    monkeypatch.setattr(stock_history, "update", stocks)
    return service


def test_preparation_follows_actual_market_days_and_does_not_publish(service, tmp_path, capsys):
    main.cmd_sync(SimpleNamespace(type="screen", codes="2330", limit=None, date=None))
    assert service.calls == [DAY, "2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", DAY,
                             "regulatory", ("2330", DAY, 5)]
    assert "quantos scan --offline --codes 2330" in capsys.readouterr().out
    assert not (tmp_path / "reports").exists()


@pytest.mark.parametrize("problem", [
    "index", "quote", "revenue", "eps", "flow", "session", "offline", "late", "missing", "stock",
    "regulatory", "stale_regulatory", "short_benchmark",
])
def test_incomplete_preparation_never_claims_success_or_replaces_a_selection(
        service, ready, tmp_path, monkeypatch, capsys, problem):
    if problem == "index":
        service.sync_daily_quotes = lambda *a, **kw: dict(twse_count=1, tpex_count=1, total_updated=2,
                                                         trade_date=DAY, index_issue="mismatch")
    if problem == "quote":
        service.sync_daily_quotes = lambda *a, **kw: {}
    if problem == "eps":
        service.sync_official_eps = lambda: dict(twse_count=1, tpex_count=1, total_updated=2, json_merged=False)
    if problem == "revenue":
        service.sync_revenue_history = lambda *a, **kw: {}
    if problem == "flow":
        service.sync_institutional_chips = lambda d: dict(twse_count=1, tpex_count=1, total_updated=2, trade_date=DAY)
    if problem == "session":
        monkeypatch.setattr(exchange_quotes, "quote_day", lambda: "2026-12-23")
    if problem == "offline":
        monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    if problem == "late":
        days = iter([DAY, "2026-12-28"])
        monkeypatch.setattr(decision_policy, "last_closed_session", lambda: next(days))
    if problem == "missing":
        ready.eps_data.clear()
    if problem == "regulatory":
        def failed_notices():
            raise ValueError("unexpected response")
        monkeypatch.setattr(inputs.guard, "sync_regulatory_status", failed_notices)
    if problem == "stale_regulatory":
        monkeypatch.setattr(inputs.guard, "regulatory_snapshot",
                            lambda *a, **kw: {"as_of_date": "2026-12-23", "coverage": "COMPLETE"})
    if problem == "short_benchmark":
        monkeypatch.setattr(inputs, "read_exchange_history", lambda code: history(64))
    if problem == "stock":
        def interrupt(*a, **kw):
            raise OSError("network interrupted")
        monkeypatch.setattr(stock_history, "update", interrupt)
    previous = tmp_path / "reports" / "latest_cards.json"
    previous.parent.mkdir()
    previous.write_bytes(b'[{"code":"2454"}]')
    with pytest.raises(SystemExit) as failed:
        main.cmd_sync(SimpleNamespace(type="screen", codes="2330", limit=None, date=None))
    out = capsys.readouterr()
    if problem in {"regulatory", "revenue", "flow"}:
        assert service.calls[-1] == ("2330", DAY, 5)
        retry = "chip --date 2026-12-18" if problem == "flow" else problem
        assert f"quantos sync --type {retry}" in out.out
    assert failed.value.code == 1 and "scan --check" in out.err
    assert "quantos scan --offline" not in out.out and previous.read_bytes() == b'[{"code":"2454"}]'
    if problem == "stock":
        assert "quantos sync --type history --codes 2330 --months 5" in out.out


@pytest.mark.parametrize("args", [
    {"codes": None}, {"codes": "0050"}, {"codes": "2330.TWO"}, {"codes": "2330,2330"},
    {"codes": "2330,./1234"}, {"date": DAY}, {"limit": 5}, {"months": 5},
])
def test_bad_options_fail_before_a_download(service, args):
    options = {"type": "screen", "codes": "2330", "date": None, "limit": None, **args}
    with pytest.raises(SystemExit) as failed:
        main.cmd_sync(SimpleNamespace(**options))
    assert failed.value.code == 2 and not service.calls


@pytest.mark.parametrize("args", [
    ["--check"], ["--offline", "--mode", "legacy"], ["--check", "--codes", "2330", "--force"],
    ["--check", "--codes", "2330", "--export", "result.json"],
])
def test_ambiguous_scan_modes_do_not_start_a_pipeline(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["quantos", "scan", *args])
    monkeypatch.setattr(main, "cmd_scan", lambda a: pytest.fail("scan started"))
    with pytest.raises(SystemExit) as failed:
        main.main()
    assert failed.value.code == 2


def test_check_and_offline_install_guard_before_any_automatic_download(ready, monkeypatch, tmp_path):
    from pipelines import funnel_cli

    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(sync, "MarketDataSync", lambda: pytest.fail("automatic download"))
    guards, scans = [], []
    monkeypatch.setattr(demo_runtime, "offline_only", lambda: guards.append(True))
    monkeypatch.setattr(funnel_cli, "execute", lambda *args: scans.append(args))
    monkeypatch.setattr(sys, "argv", ["quantos", "scan", "--codes", "2330", "--check"])
    main.main()
    assert guards == [True] and scans == [] and not (tmp_path / "reports").exists()
    monkeypatch.setenv("QUANTOS_OFFLINE", "0")
    monkeypatch.setattr(sys, "argv", ["quantos", "scan", "--codes", "2330", "--offline"])
    main.main()
    assert len(guards) == 2 and len(scans) == 1 and scans[0][0].offline


@pytest.mark.parametrize("status,hint,delay", [
    (403, None, None), (404, None, None), (429, "13", 13), (429, "600", None),
    (503, "Sun, 27 Dec 2026 22:00:00 GMT", None), (500, None, 2), (502, None, 2), (504, "1", 2),
])
def test_only_retry_transient_errors_with_bounded_backoff(monkeypatch, status, hint, delay):
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    sleeps, calls = [], []
    def read(url, **kw):
        calls.append(url)
        if len(calls) == 1:
            headers = {"Retry-After": hint} if hint else {}
            raise HTTPError("https://example.invalid", status, "unavailable", headers, None)
        return BytesIO(b'[1]')
    monkeypatch.setattr(sync.time, "sleep", sleeps.append)
    monkeypatch.setattr(sync.urllib.request, "urlopen", read)
    result = sync._http_json("https://example.invalid")
    assert result == ([1] if delay else None)
    assert sleeps == ([delay] if delay else [])


@pytest.mark.parametrize("n,coverage,expected", [
    (6, "DATA_UNAVAILABLE", (False, False)), (64, "COMPLETE", (False, True)),
    (65, "PARTIAL", (True, False)), (65, "COMPLETE", (True, True)),
])
def test_risk_coverage_is_independent_of_optional_points_and_verdict(ready, monkeypatch, n, coverage, expected):
    monkeypatch.setattr(inputs, "read_exchange_history", lambda code: history(n if code == "TAIEX" else 60))
    monkeypatch.setattr(inputs.guard, "regulatory_snapshot",
                        lambda *a, **kw: {"as_of_date": DAY, "coverage": coverage, "active": {"2330": [{}]}})
    report = inputs.examine("2330")
    item = report["items"][0]
    assert item["ready"] and all(item["optional"].values())
    assert item["risk"] == dict(zip(("benchmark", "regulatory"), expected))
    assert item["complete"] == all(expected)
    output = []
    assert inputs.describe(report, output.append)
    assert ("尚缺的風控資料" in "".join(output)) != all(expected)


def test_supplemental_research_does_not_change_screen_requirements(ready, monkeypatch):
    initial = inputs.examine("2330")
    first = initial["items"][0]
    assert first["complete"] and first["research"] == {"quarter": None, "industry": None}
    console = []
    assert inputs.describe(initial, console.append)
    assert any("quantos sync --type quality --codes 2330" in s for s in console)
    assert any("quantos sync --type sectors" in s for s in console)
    monkeypatch.setattr(inputs, "local_quality", lambda root, codes, day: {"2330": {"roe": 14.4, "checks": 0}})
    monkeypatch.setattr(inputs.SectorEngine, "get_stock_profile", lambda *a, **kw: {
        "classification_date": "2026-12-10", "sector_code": "24",
    })
    monkeypatch.setattr(inputs.SectorEngine, "analyze_sector", lambda *a, **kw: {
        "scope": "INDUSTRY", "date": DAY, "sector_code": "24",
        "ma20_samples": 90, "ma20_above_count": 46, "ma20_breadth_pct": 51.1,
    })
    updated = inputs.examine("2330")
    entry = updated["items"][0]
    assert entry["research"] == {"quarter": {"roe": 14.4, "checks": 0}, "industry": {"above": 46, "total": 90}}
    assert {**entry, "research": first["research"]} == first
    console.clear()
    assert inputs.describe(updated, console.append)
    assert "14.400%" in str(console) and "0/9" in str(console) and "46/90" in str(console)
    assert "quantos sync" not in str(console)
