"""Offline SCREEN contracts. Display limits never change the research sample."""
import json
from pathlib import Path
import shutil

from fastapi.testclient import TestClient
import pytest

from core import whales_screener as screen
from core import whale_syndicate_engine as pairs
from core.broker_branch_pipeline import BrokerBranchPipeline
from core.db_helper import db_session

DAY = "2026-12-22"
URL = "/api/terminal/whales_screener"


@pytest.fixture
def files(tmp_path, monkeypatch):
    market = tmp_path / "market_data.db"
    reports = tmp_path / "institutional.db"
    monkeypatch.setattr(screen, "MKT_DB_PATH", market)
    monkeypatch.setattr(screen, "INST_DB_PATH", reports)
    monkeypatch.setattr(screen, "reporting_day", lambda: DAY)
    monkeypatch.setattr(pairs, "reporting_day", lambda: DAY)
    monkeypatch.setattr(pairs, "whale_syndicate_engine", pairs.WhaleSyndicateEngine(market, reports))
    return reports, market


@pytest.fixture
def archive(files):
    source = Path(__file__).resolve().parents[1] / "examples" / "demo_snapshot"
    for path in files:
        shutil.copyfile(source / f"{path.stem}_demo.db", path)
    return screen.WhalesScreenerEngine.get()


def test_limits_are_independent_and_never_become_thresholds(archive):
    first = None
    for n in (2, 30, 1):
        result = archive.scan_all_radars(n)
        assert result["status"] == "SUCCESS"
        assert len(result["master_radar"]) == n
        assert len(result["short_squeeze_radar"]) == min(n, 22)
        assert result["coverage"]["margin_cascade"]["evaluated"] == 2251
        assert result["coverage"]["short_squeeze"]["evaluated"] == 2086
        assert result["coverage"]["accumulation"]["reason"] == "NEED_PRIOR_WEEK"
        for key, count in result["counts"].items():
            assert len(result[key + "_radar"]) == count <= n
            if key != "master":
                assert result["coverage"][key]["returned"] == count
                single = archive.scan(key, n)
                assert single["items"] == result[key + "_radar"]
                assert single["coverage"][key] == result["coverage"][key]
        assert all(r["short_ratio_pct"] >= 20 and r["short_balance"] >= 150
                   for r in result["short_squeeze_radar"])
        if first is None:
            first = result["master_radar"][0].copy()
        assert result["master_radar"][0] == first
        result["master_radar"][0]["code"] = "changed"
        json.dumps(result, allow_nan=False)


def test_refresh_reads_changes_and_newer_observations_cannot_leak(archive, files):
    reports, market = files
    expected = archive.scan_short_squeeze()
    assert expected
    with db_session(reports) as db:
        db.execute("UPDATE margin_daily SET short_margin_ratio=1000, short_balance=0")
        db.execute("""INSERT INTO margin_daily(date,stock_id,margin_balance,short_balance)
                      VALUES('2026-12-23','2330',100,5000)""")
    result = archive.scan("squeeze")
    assert result["items"] == [] and result["status"] == "SUCCESS"
    assert result["coverage"]["short_squeeze"]["status"] == "NO_MATCHES"
    with db_session(market) as db:
        db.execute("UPDATE broker_branch_daily SET trade_date='2026-12-23' WHERE code='2330'")
    assert all(r["code"] != "2330" for r in archive.scan_scalpers())
    assert archive.scan("margin")["items"] == archive.scan_margin_liquidation(limit=25)


def credit_table(path, rows):
    with db_session(path) as db:
        db.execute("""CREATE TABLE margin_daily (date TEXT,stock_id TEXT, stock_name TEXT,
            margin_balance, margin_diff, short_balance, short_diff, short_margin_ratio)""")
        db.executemany("INSERT INTO margin_daily VALUES (?,?,'stock',?,?,?,0,0)",
                       [(DAY, *r) for r in rows])
        db.execute("CREATE TABLE daily_quotes (code, date, close)")


def test_measures_reject_malformed_denominators_and_never_round_into_eligibility(files):
    credit_table(files[0], [
        ("2330", 1000, -201, 200), ("0050", 1000, -200, 199),
        ("2881A", 750, -250, 150), ("3000", 0, 0, 300),
        ("3100", 1001, -205, 200), ("3500", 60, 100, 100),
        ("9999", -5, -6, -1), ("1234", 50001, None, 10000),
        ("2603", 300, -500, None), ("*bad", 500, -600, 500),
    ])
    engine = screen.WhalesScreenerEngine()
    with db_session(files[0]) as db:
        db.executemany("INSERT INTO daily_quotes VALUES(?,?,?)", [
            ("2330", DAY, 80), ("2881A", "2026-12-21", 60), ("2881A", "2026-12-23", 20),
            ("2603", DAY, 50), ("2603", DAY, 55),
        ])
    shorts = engine.scan_short_squeeze()
    assert [r["code"] for r in shorts] == ["2330", "2881A"]
    assert shorts[0]["short_ratio_pct"] == 20 and shorts[0]["price"] == 80
    assert shorts[1]["price"] is shorts[1]["price_date"] is None
    assert engine.scan_short_squeeze(20.01) == []
    assert len(engine.scan_short_squeeze(19)) == 5
    margin = engine.scan_margin_liquidation()
    assert [r["code"] for r in margin] == ["2603", "2881A", "3100", "2330"]
    assert margin[0]["price"] is None
    assert all("trigger_price_130" not in row and "mmr_pct" not in row for row in margin)
    result = engine.scan_all_radars()
    assert [row["radar"] for row in result["master_radar"][:4]] == [
        "margin_cascade", "short_squeeze", "margin_cascade", "short_squeeze",
    ]


def test_unchanged_small_band_and_exact_prior_week_required(files):
    with db_session(files[0]) as db:
        db.execute("CREATE TABLE tdcc_distribution (date,stock_id,large_1000_ratio,retail_10_ratio,total_shareholders)")
        db.executemany("INSERT INTO tdcc_distribution VALUES(?,?,?,?,?)", [
            ("2026-12-18", "2330", 50.3, 15, 100), ("2026-12-11", "2330", 50.1, 15, 105),
            ("2026-12-18", "2454", 60, 25, 150), ("2026-12-11", "2454", 59, 24, 140),
            ("2026-12-18", "2603", 70, None, 15), ("2026-12-11", "2603", 10, 50, 200),
            ("2026-12-18", "1101", 80, 10, 400), ("2026-12-04", "1101", 70, 15, 410),
        ])
    engine = screen.WhalesScreenerEngine()
    result = engine.scan_all_radars(1)
    row, = result["accumulation_radar"]
    assert (row["code"], row["diff_whale_1000"], row["diff_shareholders"]) == ("2330", 0.2, -5)
    assert row["price"] is None and engine.scan_accumulation(0.201) == []
    assert result["coverage"]["accumulation"]["rejected"] == 1
    assert result["coverage"]["short_squeeze"]["reason"] == "INVALID_REPORT"
    with db_session(files[0]) as db:
        db.execute("DELETE FROM tdcc_distribution WHERE date='2026-12-11'")
    assert engine.scan("accumulation")["status"] == "DATA_UNAVAILABLE"


def test_leader_counts_names_and_incomplete_rows(files):
    _, path = files
    BrokerBranchPipeline(path)
    with db_session(path) as db:
        db.executemany("INSERT INTO broker_branch_daily VALUES (?,?,?,?,?,?,?,?,?,?,NULL)", [
            (DAY, "2330", "BUY", 2, "001", "範例-新竹", 203, 3, 200, 4.0),
            (DAY, "2330", "BUY", 3, "002", "台北證券", 181, 1, 180, 3.6),
            (DAY, "2330", "SELL", 1, "003", "範例-台北", 20, 120, -100, 2),
            (DAY, "2454", "SELL", 1, "003", "範例-台北", 20, 120, -99, 2),
        ])
    engine = screen.WhalesScreenerEngine()
    row, = engine.scan_scalpers()
    assert (row["spread_lots"], row["spread_pp"], row["full_lists"]) == (280, 5.6, False)
    district, = engine.scan_geo_insiders()
    assert district["geo_location"] == "新竹" and district["rank"] == 2
    assert not {"verdict", "tactics", "radar_score", "distance_km"} & district.keys()
    assert engine.scan("geo")["coverage"]["geo_insider"]["rejected"] == 1
    assert engine.scan_syndicates() == []


def test_future_pairs_are_excluded_from_the_panel_and_screen(files):
    _, path = files
    BrokerBranchPipeline(path)
    with db_session(path) as db:
        for i, day in enumerate(["16", "17", "18", "21", "22", "23"]):
            for pos in (1, 2):
                qty = pos * (100 + i)
                db.execute("INSERT INTO broker_branch_daily VALUES (?,?,?,?,?,?,?,?,?,?,NULL)",
                           ("2026-12-" + day, "2330", "BUY", pos, "0" + str(pos), "Seat " + str(pos),
                            qty, 0, qty, 1.0))
    engine = screen.WhalesScreenerEngine()
    row, = engine.scan_syndicates()
    assert row["trade_date"] == DAY and row["pair_screen"]["common_sessions"] == 5
    assert row["pair_screen"]["correlation"] == 1.0
    assert row["price"] is None and row["price_date"] == DAY
    with db_session(path) as db:
        db.execute("UPDATE broker_branch_daily SET buy_lots=500, net_lots=500")
    assert engine.scan("syn")["coverage"]["syndicate"]["reason"] == "NEED_COMMON_DAYS"


def test_only_paired_dated_unexpired_bond_and_spot_can_enter(files):
    credit_table(files[0], [])
    path = files[0].with_name("taiwan_convertible_bonds.json")
    with db_session(files[0]) as db:
        db.execute("INSERT INTO daily_quotes VALUES ('2330',?,200)", (DAY,))
        db.execute("INSERT INTO daily_quotes VALUES ('2454','2026-12-21',100)")
    base = dict(underlying_code="2330", cb_code="23301", conversion_price=100,
                cb_market_price=190, maturity_date="2027-01-01", quote_date=DAY)
    path.write_text(json.dumps([
        base, None, dict(base, cb_code="24541", underlying_code="2454"),
        dict(base, cb_code="23302", maturity_date=DAY), dict(base, cb_code="23303", quote_date=None),
        dict(base, cb_code="23304", cb_market_price=None), dict(base, cb_code="23305", conversion_price=0),
    ]))
    engine = screen.WhalesScreenerEngine()
    row, = engine.scan_cb_synergy()
    assert row["cpr_pct"] == -5 and row["parity_price"] == 200 and row["price_date"] == DAY
    assert engine.scan("cb")["coverage"]["cb_synergy"]["rejected"] == 6
    for invalid in ({}, [base, base]):
        path.write_text(json.dumps(invalid))
        assert engine.scan("cb")["coverage"]["cb_synergy"]["reason"] == "INVALID_REPORT"


def test_no_files_returns_explicit_coverage_without_creating_databases(files):
    data = screen.WhalesScreenerEngine().scan()
    assert data["status"] == "DATA_UNAVAILABLE" and data["master_radar"] == []
    assert all(summary["status"] == "UNAVAILABLE" for summary in data["coverage"].values())
    assert all(not path.exists() for path in files)


@pytest.mark.parametrize("value", [0, -1, True, 1.1, 101, "1", None])
def test_rejects_invalid_limits(files, value):
    with pytest.raises(ValueError):
        screen.WhalesScreenerEngine().scan_all_radars(value)


@pytest.mark.parametrize("value", [float("inf"), float("nan"), -1, False, "1"])
def test_rejects_invalid_thresholds(files, value):
    with pytest.raises(ValueError):
        screen.WhalesScreenerEngine().scan_short_squeeze(value)


def test_http_contract_rejects_ambiguous_or_unsupported_filters(archive):
    from app import app
    client = TestClient(app)
    for query in ("radar=anything", "radar=", "limit=0", "limit=101", "limit=-1", "limit=1.5"):
        assert client.get(f"{URL}?{query}").status_code == 422
    for alias, canonical in screen.ALIASES.items():
        result = client.get(URL, params={"radar": alias.upper(), "limit": 1})
        assert result.status_code == 200
        data = result.json()
        if canonical == "all":
            assert data["counts"]["master"] == 1
        else:
            assert data["radar"] == canonical and data["count"] == len(data["items"]) <= 1
    assert client.get(URL).json()["limit"] == 25
