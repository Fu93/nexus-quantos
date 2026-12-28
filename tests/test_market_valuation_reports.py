"""Official TWSE/TPEx valuation publication. Never carry an older flow to a newer day."""
from datetime import datetime
import sqlite3
from types import SimpleNamespace

import pytest

import main
from core import data_provider, exchange_quotes, institutional_flows as flows, market_data_sync as market
from core.db_helper import db_session

DAY = "2026-12-24"
TW, OTC = market._TWSE_URLS, market._TPEX_URLS


@pytest.fixture
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(exchange_quotes, "market_now", lambda: datetime(2026, 12, 27, 10))
    monkeypatch.setattr(data_provider, "DATA_DIR", tmp_path)
    inputs = {
        TW["valuation"]: [dict(Date="1151224", Code="2330", PEratio="21.58", DividendYield="1.04", PBratio="7.86"),
                          dict(Date="1151224", Code="2317", PEratio="", DividendYield="", PBratio="1.60")],
        OTC["valuation"]: [dict(Date="1151224", SecuritiesCompanyCode="6488",
                                PriceEarningRatio="N/A", YieldRatio="0.00", PriceBookRatio="1.90")],
        TW["industry"]: [dict(出表日期="1151226", 公司代號="2330", 產業別="24"),
                         dict(出表日期="1151226", 公司代號="2317", 產業別="31")],
        OTC["industry"]: [dict(Date="1151227", SecuritiesCompanyCode="6488", SecuritiesIndustryCode="24")],
    }
    requested = []

    def fetch(url, **_):
        requested.append(url)
        return inputs[url]

    monkeypatch.setattr(market, "_http_json", fetch)
    svc = market.MarketDataSync(str(tmp_path / "institutional.db"), str(tmp_path / "market_data.db"))
    return SimpleNamespace(svc=svc, sources=inputs, calls=requested, db=svc.market_db_path)


def report(batch):
    with db_session(batch.db, readonly=True) as db:
        return db.execute(
            "SELECT code,pe,pb,yield,industry_date,inst_total,snapshot_date,fetched_at FROM market ORDER BY code"
        ).fetchall()


def observation(symbol, total):
    return dict(date=DAY, stock_id=symbol, stock_name="test", foreign_net=total, trust_net=-1, dealer_net=1,
                dealer_prop_net=4, dealer_hedge_net=-3, total_net=total)


def publish(batch):
    flows.publish(batch.svc.db_path, DAY, [observation("2330", -541)], [observation("6488", 0)])


def test_verified_snapshot_can_include_measured_zeroes_and_no_flow(batch):
    publish(batch)
    stats = batch.svc.sync_market_snapshot(DAY)
    assert set(batch.calls) == set(batch.sources) and len(batch.calls) == 4
    assert stats["institutional_matches"] == 2
    assert stats["pe_count"] == 1 and stats["yield_count"] == 2 and stats["pb_count"] == 3
    assert [row[:-1] for row in report(batch)] == [
        ("2317", None, 1.60, None, "2026-12-26", None, DAY),
        ("2330", 21.58, 7.86, 1.04, "2026-12-26", -541, DAY),
        ("6488", None, 1.90, 0, "2026-12-27", 0, DAY),
    ]
    assert data_provider.DataProvider.get_financials("6488.TWO", as_of_date=DAY).dividend_yield_pct == 0
    assert data_provider.DataProvider.get_financials("2330", as_of_date="2026-12-23").pe_ratio is None


@pytest.mark.parametrize("source", [TW["valuation"], OTC["valuation"], TW["industry"], OTC["industry"]])
@pytest.mark.parametrize("missing", [None, {}, [], [None], [{}]])
def test_missing_or_truncated_sources_preserve_the_last_good_table(batch, source, missing):
    batch.svc.sync_market_snapshot()
    before = report(batch)
    batch.sources[TW["valuation"]][0]["PEratio"] = "55.55"
    batch.sources[source] = missing
    with pytest.raises(ValueError):
        batch.svc.sync_market_snapshot()
    assert before == report(batch)


@pytest.mark.parametrize("field,value", [
    ("PEratio", True), ("PEratio", "P/E 100"), ("DividendYield", "10%"), ("DividendYield", "1,0"),
    ("PEratio", "nan"), ("PBratio", float("inf")), ("PBratio", "3USD"), ("Code", "23/30"),
    ("Code", 1), ("Code", None), ("Date", "1151223"), ("Date", "20261224-closed"),
])
def test_source_fields_are_not_guessed(batch, field, value):
    batch.sources[TW["valuation"]][0][field] = value
    with pytest.raises(ValueError):
        batch.svc.sync_market_snapshot()


@pytest.mark.parametrize("field", ["valuation", "industry"])
def test_repeated_issuer_never_wins_by_order(batch, field):
    batch.sources[OTC[field]] *= 2
    with pytest.raises(ValueError, match="DUPLICATE"):
        batch.svc.sync_market_snapshot()


def test_both_boards_cannot_own_the_same_issuer(batch):
    for key in ("valuation", "industry"):
        batch.sources[OTC[key]][0]["SecuritiesCompanyCode"] = "2330"
    with pytest.raises(ValueError, match="DUPLICATE_MARKET_ISSUER"):
        batch.svc.sync_market_snapshot()


def test_conflicting_classification_dates_are_not_hidden(batch):
    batch.sources[TW["industry"]][0]["出表日期"] = "1151225"
    with pytest.raises(ValueError, match="INDUSTRY_MIXED_DATES"):
        batch.svc.sync_market_snapshot()


@pytest.mark.parametrize("bad", ["2026-12-23", "2026-12-25", "", "2026-12-24zz", 0, "2099-01-01"])
def test_only_closed_current_valuation_day_before_any_download(batch, bad):
    with pytest.raises(ValueError):
        batch.svc.sync_market_snapshot(bad)
    assert batch.calls == []


@pytest.mark.parametrize("statement", [
    "DELETE FROM institutional_coverage",
    "UPDATE institutional_coverage SET twse_count=10",
    "UPDATE institutional_daily SET dealer_net=100",
    "UPDATE institutional_daily SET total_net=-1",
    "UPDATE institutional_daily SET fetched_at='stale'",
    "UPDATE institutional_daily SET trade_date='2026-12-23'",
    "UPDATE institutional_daily SET total_net=0.5, foreign_net=0.5",
])
def test_unconfirmed_flows_are_cleared_without_losing_valid_multiples(batch, statement):
    publish(batch)
    assert batch.svc.sync_market_snapshot()["inst_total_refreshed"]
    with db_session(batch.svc.db_path) as db:
        db.execute(statement)
    result = batch.svc.sync_market_snapshot()
    assert result["institutional_matches"] == 0 and not result["inst_total_refreshed"]
    rows = report(batch)
    assert all(row[5] is None for row in rows) and rows[1][1] == 21.58


def test_old_published_detail_does_not_survive_a_receipt_replacement(batch):
    publish(batch)
    batch.svc.sync_market_snapshot()
    flows.publish(batch.svc.db_path, DAY, [observation("2317", 2)], [observation("6488", 3)])
    batch.svc.sync_market_snapshot()
    assert [r[5] for r in report(batch)] == [2, None, 3]


def test_trigger_failure_rolls_back_both_boards_and_flows(batch):
    batch.svc.sync_market_snapshot()
    first = report(batch)
    publish(batch)
    with db_session(batch.db) as db:
        db.execute("""CREATE TRIGGER reject BEFORE UPDATE ON market WHEN new.code='6488'
                      BEGIN SELECT RAISE(ABORT, 'refused'); END""")
    batch.sources[TW["valuation"]][0]["PEratio"] = "1,000.20"
    with pytest.raises(sqlite3.IntegrityError, match="refused"):
        batch.svc.sync_market_snapshot()
    assert first == report(batch)


def test_cli_covers_both_markets_and_explicitly_reports_gaps(batch, monkeypatch, capsys):
    monkeypatch.setattr(market, "MarketDataSync", lambda: batch.svc)
    command = SimpleNamespace(type="valuation", date=DAY)
    main.cmd_sync(command)
    out = capsys.readouterr().out
    assert DAY in out and "上市 2 檔、上櫃 1 檔" in out and "法人資料核對 0 檔" in out
    assert "2026-12-26" in out and "2026-12-27" in out
    batch.sources[OTC["valuation"]] = None
    with pytest.raises(SystemExit) as exc:
        main.cmd_sync(command)
    assert exc.value.code == 1 and "TPEX_VALUATION_EMPTY" in capsys.readouterr().out


@pytest.mark.parametrize("which", ["valuation", "breadth"])
@pytest.mark.parametrize("kwargs", [{"codes":"2317"}, {"limit":3}, {"months":2}])
def test_cli_rejects_an_inapplicable_subset_before_network(which, kwargs, batch):
    with pytest.raises(SystemExit) as exc:
        main.cmd_sync(SimpleNamespace(type=which, date=DAY, **kwargs))
    assert exc.value.code == 2 and batch.calls == []
