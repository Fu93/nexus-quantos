"""Sector screening must not borrow future membership or bridge missing market sessions."""
import json
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import main
from core import exchange_quotes, market_data_sync, revenue_archive
from core import sector_engine, sector_sessions as sessions
from core.db_helper import db_session
from core.unified_engine import _observed_industry_breadth

DAY = "2026-12-24"
DAYS = sessions.window(DAY)


def records(period="2026-11", exported="2026-12-27"):
    return [
        {"code": code, "name": code, "ym": period, "board": board, "industry": label, "exported": exported}
        for code, board, label in (
            ("2330", ".TW", "半導體業"), ("2454", ".TW", "半導體業"), ("6488", ".TWO", "半導體業"),
            ("2317", ".TW", "其他電子業"), ("1101", ".TW", "水泥工業")
        )
    ]


def quote(px, board, amount):
    return dict(o=px, h=px+1, l=px-1, c=px, v=100, board=board, name="股票", amount=amount)


def twse(day):
    n = 20 - DAYS.index(day)
    quotes = {"2330": quote(100 + n, ".TW", 11800),
              "2454": quote(200 - n, ".TW", 18200),
              "2317": quote(80 + n, ".TW", 9500)}
    # Full reports contain prices for ETFs that do not have ordinary-share details.
    quotes["0050"] = dict(o=90, h=90, l=90, c=90, v=1, board=".TW")
    return quotes, 10000 + n


def otc(day):
    quotes = {"6488": quote(200, ".TWO", 20001)}
    if day == DAYS[2]:
        quotes = {"3105": quote(150, ".TWO", 15000)}
    return quotes


@pytest.fixture
def service(tmp_path, monkeypatch):
    for key in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"):
        monkeypatch.delenv(key, raising=False)
    obj = market_data_sync.MarketDataSync(str(tmp_path / "institutional.db"), str(tmp_path / "market_data.db"))
    monkeypatch.setattr(market_data_sync, "MarketDataSync", lambda: obj)
    monkeypatch.setattr(sector_engine, "DATA_DIR", tmp_path)
    monkeypatch.setattr(exchange_quotes, "market_now", lambda: datetime(2026, 12, 24, 14, 30))
    monkeypatch.setattr(market_data_sync, "market_today", lambda: date(2026, 12, 27))
    monkeypatch.setattr(sessions.time, "sleep", lambda *a: None)
    monkeypatch.setattr(obj, "_fetch_twse_daily_quotes", twse)
    monkeypatch.setattr(obj, "_fetch_tpex_daily_quotes", otc)
    monkeypatch.setattr(revenue_archive, "fetch_months", lambda *a, **kw: (records(), 4, 1))
    monkeypatch.setattr(market_data_sync, "_http_json", lambda *a, **kw: pytest.fail("unexpected network"))
    return obj


def cli(**kwargs):
    main.cmd_sync(SimpleNamespace(**{"type": "sectors", "date": None, "codes": None,
                                    "months": None, "limit": None, **kwargs}))


def test_reuse_measured_turnover_calendar_and_sample_sizes(service, monkeypatch, capsys):
    cli()
    assert "21 個交易日，本次下載 21 日" in capsys.readouterr().out
    forbidden = lambda *a, **kw: pytest.fail("download on replay")
    monkeypatch.setattr(revenue_archive, "fetch_months", forbidden)
    monkeypatch.setattr(service, "_fetch_twse_daily_quotes", forbidden)
    cli()
    assert "本次下載 0 日" in capsys.readouterr().out
    engine = sector_engine.SectorEngine()
    profile = engine.get_stock_profile("2330")
    assert profile["classification_period"] == "2026-11"
    assert profile["classification_date"] == "2026-12-10"
    assert profile["classification_exported"] == "2026-12-27"
    result = engine.analyze_sector("2330")
    assert result["basis"] == "REPORTED_TURNOVER" and result["turnover_twd"] == 50001
    assert result["observed"] == result["return_samples"] == result["members"] == 3
    assert result["covered_universe_count"] == 4
    assert result["rs_5d_samples"] == result["rs_20d_samples"] == result["ma20_samples"] == 2
    assert result["rs_5d"] == round(100 * ((5 / 115 - 5 / 185) / 2 - 5 / 10015), 3)
    assert result["rs_20d"] == 4.8 and result["ma20_breadth_pct"] == 50
    assert _observed_industry_breadth(profile, result, DAY)[0] == 50
    assert _observed_industry_breadth({}, result, DAY)[0] is None
    from api.routers.terminal import get_terminal_stock_chain_route
    comparison = json.loads(get_terminal_stock_chain_route("2330").body)["industry"]
    assert comparison["ma20_above_count"] == 1 and comparison["rs_20d"] == 4.8
    assert comparison["date"] == DAY and "stocks" not in comparison
    assert json.loads(get_terminal_stock_chain_route("2317").body)["industry"] is None
    main.cmd_sector(SimpleNamespace(name="2330", top=1))
    message = capsys.readouterr().out
    assert "2026-12-27" in message and "20 日等權平均相對加權指數 +4.800" in message


def test_network_interruption_resumes_from_last_complete_pair(service, monkeypatch):
    calls = []

    def flaky(day):
        calls.append(day)
        if day == DAYS[4]:
            raise ValueError("truncated")
        return otc(day)

    monkeypatch.setattr(service, "_fetch_tpex_daily_quotes", flaky)
    with pytest.raises(ValueError, match="重跑可接續"):
        sessions.sync(service)
    assert calls == DAYS[:5]
    with db_session(service.db_path, readonly=True) as db:
        assert db.execute("SELECT COUNT(DISTINCT date) FROM daily_quotes").fetchone()[0] == 4
        assert db.execute("SELECT 1 FROM daily_quotes WHERE date=?", (DAYS[4],)).fetchone() is None
    monkeypatch.setattr(service, "_fetch_tpex_daily_quotes", otc)
    assert sessions.sync(service)["downloaded"] == 17


@pytest.mark.parametrize("sql", [
    "UPDATE daily_quote_sessions SET otc_count=9 WHERE date=?",
    "UPDATE daily_quote_details SET close=999 WHERE code='2330' AND date=?",
    "UPDATE daily_quote_details SET volume=0 WHERE code='2454' AND date=?",
    "UPDATE daily_quote_details SET amount=0 WHERE code='6488' AND date=?",
    "UPDATE daily_quote_details SET observed_at='older' WHERE date=?",
    "DELETE FROM daily_quote_details WHERE code='2330' AND date=?",
    "DELETE FROM daily_quotes WHERE code='0050' AND date=?",
])
def test_a_corrupt_or_detached_report_cannot_bridge_a_gap(service, sql):
    cli()
    with db_session(service.db_path) as db:
        db.execute(sql, (DAYS[10],))
    partial = sector_engine.SectorEngine().analyze_sector("2330")
    assert partial["rs_5d_samples"] == 2 and partial["rs_20d"] is None
    assert partial["ma20_samples"] == 0 and partial["ma20_breadth_pct"] is None
    assert sessions.sync(service)["downloaded"] == 1
    with db_session(service.db_path) as db:
        db.execute(sql, (DAY,))
    assert sector_engine.SectorEngine().rank_sectors() == []


def test_detached_benchmark_suppresses_relative_return_only(service):
    cli()
    with db_session(service.db_path) as db:
        db.execute("UPDATE daily_quote_benchmarks SET observed_at='detached' WHERE date=?", (DAYS[4],))
    partial = sector_engine.SectorEngine().analyze_sector("2330")
    assert partial["rs_5d"] is None and partial["rs_20d"] is None
    assert partial["ma20_samples"] == 2
    assert sessions.sync(service)["downloaded"] == 1


@pytest.mark.parametrize("bad", [None, 0, True, float("nan"), float("inf"), "1000"])
def test_unpriced_session_never_certifies_an_index_return(service, bad):
    listed, _ = twse(DAY)
    if bad is None:
        exchange_quotes.publish(service.db_path, DAY, listed, otc(DAY), index_close=bad)
    else:
        with pytest.raises(ValueError):
            exchange_quotes.publish(service.db_path, DAY, listed, otc(DAY), index_close=bad)
    with db_session(service.db_path, readonly=True) as db:
        assert sessions.receipts(db, DAYS).get(DAY) is None


def test_the_analysis_cutoff_controls_both_membership_and_prices(service):
    cli()
    prior = records("2026-10", "2026-11-22")
    prior[0]["industry"] = "其他"
    with db_session(service.db_path) as db:
        sessions.save_industries(db, prior)
    engine = sector_engine.SectorEngine(as_of="2026-12-09")
    assert engine.get_stock_profile("2330")["sector_code"] == "20"
    assert engine.analyze_sector("2330")["date"] == "2026-12-09"
    assert sector_engine.SectorEngine(as_of="2026-12-10").get_stock_profile("2330")["sector_code"] == "24"
    with db_session(service.db_path) as db:
        db.execute("DELETE FROM monthly_industries WHERE period='2026-11' AND code='6488'")
    assert not sector_engine.SectorEngine().official_sectors


def test_market_valuation_date_cannot_backdate_industry_or_accept_a_stale_quote(service, monkeypatch):
    tw, tp = market_data_sync._TWSE_URLS, market_data_sync._TPEX_URLS
    fixture = {
        tw["valuation"]: [{"Date": "1151224", "Code": "2317", "PEratio": "15"}],
        tp["valuation"]: [{"Date": "1151224", "SecuritiesCompanyCode": "6488", "PriceEarningRatio": "44"}],
        tw["industry"]: [{"出表日期": "1151226", "公司代號": "2317", "產業別": "31"}],
        tp["industry"]: [{"Date": "1151224", "SecuritiesCompanyCode": "6488", "SecuritiesIndustryCode": "24"}],
    }
    monkeypatch.setattr(market_data_sync, "_http_json", lambda url, **kw: fixture[url])
    monkeypatch.setattr("core.data_router._expected_latest_tw_bar_day", lambda: date.fromisoformat(DAY))
    assert service.sync_market_snapshot(DAY)["total_updated"] == 2
    with db_session(service.market_db_path, readonly=True) as db:
        assert db.execute("SELECT snapshot_date,industry_date FROM market WHERE code='2317'").fetchone() == (
            DAY, "2026-12-26")
    assert set(sector_engine.SectorEngine(as_of=DAY).official_sectors) == {"6488"}
    fixture[tp["valuation"]][0]["Date"] = "1151223"
    with pytest.raises(ValueError, match="TPEX_VALUATION_DATE_MISMATCH"):
        service.sync_market_snapshot(DAY)
    fixture[tp["valuation"]][0]["Date"] = "1151224"
    fixture[tw["valuation"]].append(fixture[tw["valuation"]][0])
    with pytest.raises(ValueError, match="DUPLICATE_TWSE_VALUATION"):
        service.sync_market_snapshot(DAY)


@pytest.mark.parametrize("kwargs", [{"codes": "2317"}, {"months": 1}, {"limit": 1}, {"date": "2026-12-25"}])
def test_invalid_market_options_fail_before_fetch(service, kwargs, monkeypatch):
    monkeypatch.setattr(revenue_archive, "fetch_months", lambda *a, **kw: pytest.fail("unexpected download"))
    with pytest.raises(SystemExit) as error:
        cli(**kwargs)
    assert error.value.code == 2


@pytest.mark.parametrize("flag", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_offline_does_not_refresh_the_panel(service, monkeypatch, flag):
    monkeypatch.setenv(flag, "1")
    with pytest.raises(SystemExit) as error:
        cli()
    assert error.value.code == 1
    assert not Path(service.market_db_path).exists()


def test_screen_cannot_count_a_thematic_group_or_a_mismatched_sample_as_industry(service):
    cli()
    engine = sector_engine.SectorEngine(as_of=DAY)
    detail = engine.analyze_sector("2330")
    profile = engine.get_stock_profile("2330")
    for patch in ({"scope": "THEMES"}, {"sector_code": "01"}, {"classification_period": "2026-10"},
                  {"ma20_samples": True}, {"ma20_above_count": 0}, {"ma20_breadth_pct": 51}):
        assert _observed_industry_breadth(profile, {**detail, **patch}, DAY)[0] is None
