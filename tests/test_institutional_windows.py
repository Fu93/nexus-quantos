"""Point-in-time reads across the original archive and the paired import."""
from datetime import datetime
import json
from pathlib import Path
import shutil

import pytest

from core import data_provider as provider, institutional_flows as flows
from core.broker_chip import BrokerChipEngine, InstitutionalDataManager
from core.db_helper import db_session


DAYS = [f"2026-12-{d}" for d in (15, 16, 17, 18, 21, 22, 23, 24)]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(flows, "market_now", lambda: datetime(2026, 12, 24, 15))
    monkeypatch.setattr(provider, "DATA_DIR", tmp_path)
    monkeypatch.setattr(provider, "CHIP_CACHE_DIR", tmp_path)
    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    manager = InstitutionalDataManager(str(tmp_path / "institutional.db"))
    return manager, tmp_path / "market_data.db"


def insert(path, days, code="6488", foreign=1, trust=-2, dealer=3, prop=4, hedge=-1):
    InstitutionalDataManager(str(path))
    with db_session(path) as db:
        db.executemany("""
            INSERT INTO institutional_daily (
                trade_date,code,foreign_net,trust_net,dealer_net,total_net,dealer_prop_net,dealer_hedge_net)
                VALUES (?,?,?,?,?,?,?,?)
        """, [(day, code, foreign, trust, dealer, foreign+trust+dealer, prop, hedge) for day in days])


def test_trading_window_precision_overlap_and_streaks(store):
    manager, archive = store
    insert(archive, DAYS[:4])
    insert(manager.db_path, DAYS[3:6])
    insert(manager.db_path, DAYS[6:], foreign=-70000000, trust=3420)
    view = manager.get_stock_institutional("6488.two", as_of_date=DAYS[5])
    assert view["inst_days_available"] == 6
    assert view["institutional_dates"] == DAYS[5::-1]
    assert view["inst_streak_foreign"] == 6 and view["inst_streak_trust"] == -6
    assert view["foreign_net_lots"] == 0.001 and view["total_inst_lots"] == 0.002
    assert view["total_5d_lots"] == 0.010 and view["dealer_prop_5d_lots"] == 0.020
    assert view["dealer_hedge_5d_lots"] == -0.005 and view["total_20d_lots"] is None
    earlier = provider.DataProvider.get_chip_summary("6488.TWO", as_of_date=DAYS[5])
    assert earlier.details["inst_date"] == DAYS[5]
    assert earlier.foreign_net_5d == 0.005 and earlier.trust_net_5d == -0.01
    assert earlier.dealer_net_5d == 0.015 and earlier.inst_total_5d == 0.010
    latest = manager.get_stock_institutional("6488")
    assert latest["inst_streak_foreign"] == -2 and latest["inst_streak_trust"] == 2
    assert latest["total_5d_lots"] == provider.DataProvider.get_chip_summary("6488").inst_total_5d
    assert latest["total_5d_lots"] != earlier.inst_total_5d


def test_today_is_invisible_before_close_and_weekends_use_the_last_published_day(store, monkeypatch):
    manager, _ = store
    insert(manager.db_path, DAYS)
    monkeypatch.setattr(flows, "market_now", lambda: datetime(2026, 12, 24, 13, 29))
    assert manager.get_stock_institutional("6488")["inst_date"] == DAYS[-2]
    assert flows.history(manager.db_path, "6488", as_of_date="2026-12-20")[0].day == "2026-12-18"
    assert flows.history(manager.db_path, "6488", as_of_date="2026-12-28")[0].day == DAYS[-2]


def test_partial_gap_has_no_five_day_exposure_even_when_five_rows_exist(store):
    manager, _ = store
    insert(manager.db_path, DAYS[:4] + DAYS[5:])
    view = manager.get_stock_institutional("6488")
    assert view["inst_streak_foreign"] == 3 and view["inst_days_available"] == 3
    assert view["total_5d_lots"] is view["foreign_20d_lots"] is None
    chip = provider.DataProvider.get_chip_summary("6488")
    assert chip.details["inst_sample_days"] == 3
    assert chip.foreign_net_5d is chip.inst_total_5d is None
    insert(manager.db_path, [DAYS[4]])
    fresh = provider.DataProvider.get_chip_summary("6488")
    assert fresh.inst_total_5d == 0.010  # Available immediately after the missing day's import.


def test_no_latest_data_is_distinct_from_measured_zero_or_unknown_desk_split(store):
    manager, _ = store
    absent = manager.get_stock_institutional("2330")
    assert absent["data_ok"] and not absent["has_data"]
    assert absent["foreign_net_lots"] is absent["inst_streak_trust"] is absent["total_5d_lots"] is None
    insert(manager.db_path, DAYS, foreign=0, trust=0, dealer=0, prop=0, hedge=0)
    actual = manager.get_stock_institutional("6488")
    assert actual["foreign_net_lots"] == actual["inst_streak_trust"] == actual["total_5d_lots"] == 0
    assert actual["dealer_net_lots"] == 0 and actual["dealer_prop_lots"] is None
    assert "淨額為零" in actual["inst_conviction_tag"]
    insert(manager.db_path, DAYS[:5], code="0050", prop=0, hedge=0)
    older = manager.get_stock_institutional("0050")
    assert older["dealer_net_lots"] == 0.003 and older["dealer_hedge_5d_lots"] is None


def test_checked_source_overrides_stale_archive_and_rejects_tampered_rows(store):
    manager, archive = store
    insert(archive, [DAYS[-1]])
    item = dict(stock_id="6488", stock_name="甲", date=DAYS[-1], foreign_net=-13, trust_net=0,
                dealer_prop_net=0, dealer_hedge_net=0, dealer_net=0, total_net=-13)
    flows.publish(manager.db_path, DAYS[-1], [{**item, "stock_id": "0050"}], [item])
    view = manager.get_stock_institutional("6488")
    assert view["inst_source"] == "PAIRED" and view["total_inst_lots"] == -0.013
    assert view["dealer_prop_lots"] == view["dealer_hedge_lots"] == 0
    with db_session(manager.db_path) as db:
        db.execute("UPDATE institutional_daily SET dealer_hedge_net=5")
    assert not manager.get_stock_institutional("6488")["data_ok"]
    with db_session(manager.db_path) as db:
        db.execute("UPDATE institutional_daily SET fetched_at='older'")
    assert not manager.get_stock_institutional("6488")["has_data"]


@pytest.mark.parametrize("case", ["conflict", "non_integer", "invalid_day", "impossible", "duplicate"])
def test_conflicting_damaged_or_misdated_totals_do_not_enter_the_model(store, case):
    manager, archive = store
    insert(manager.db_path, DAYS)
    with db_session(manager.db_path) as db:
        if case == "conflict":
            insert(archive, [DAYS[-1]], foreign=-100)
        if case == "non_integer":
            db.execute("UPDATE institutional_daily SET foreign_net=1.5, total_net=2.5")
        if case == "invalid_day":
            db.execute("UPDATE institutional_daily SET trade_date='2026-12-20' WHERE trade_date=?", (DAYS[4],))
        if case == "impossible":
            db.execute("UPDATE institutional_daily SET total_net=15")
        if case == "duplicate":
            db.execute("ALTER TABLE institutional_daily RENAME TO previous")
            db.execute("CREATE TABLE institutional_daily AS SELECT * FROM previous UNION ALL SELECT * FROM previous")
    bad = manager.get_stock_institutional("6488")
    assert not bad["data_ok"] and bad["error"] == "InstitutionalDataError"
    assert bad["total_inst_lots"] is None
    summary = provider.DataProvider.get_chip_summary("6488")
    assert summary.inst_total_5d is None and summary.details["inst_query_error"]


@pytest.mark.parametrize("code", ["", "2330.TW.TWO", "6490.T", "../0044", "00/23", "12ab!", "2330.TWO.TW"])
def test_bad_tickers_never_reach_a_file_path(store, code):
    view = provider.DataProvider.get_chip_summary(code)
    assert view.foreign_net_5d is None and view.details["inst_query_error"] == "InstitutionalDataError"


def test_legacy_metadata_cannot_be_counted_as_reported_shares(store, tmp_path):
    path = tmp_path / "00411A_TWO.json"
    raw = {"2026-11": {"inst_ratio": -0.5, "it_ratio": -0.25}, "2026-13": {"inst_ratio": 2},
           "2027-01": {"inst_ratio": 0}, "2026-12": {"inst_ratio": 0.5}}
    path.write_text(json.dumps(raw))
    summary = provider.DataProvider.get_chip_summary("00411A.TWO")
    assert summary.details["history_ym"] == ["2026-11"]
    assert summary.details["inst_ratio"] == -0.5 and summary.details["inst_bias"] == "法人賣超"
    assert summary.inst_total_5d is None
    earlier = provider.DataProvider.get_chip_summary("00411A", as_of_date="2026-12-22")
    assert "inst_ratio" not in earlier.details
    for data in [[], {}, {"2026-11": {"inst_ratio": "NaN"}}, {"2026-11": {"it_ratio": 0}}]:
        path.write_text(json.dumps(data))
        summary = provider.DataProvider.get_chip_summary("00411A")
        assert summary.details.get("inst_bias") is summary.inst_total_5d is None
    path.write_text(json.dumps(dict(foreign_net=[1] * 5, trust_net=[1] * 5, dealer_net=[1] * 5)))
    summary = provider.DataProvider.get_chip_summary("00411A")
    assert summary.details["chip_cache_format"] == "undated" and summary.inst_total_5d is None


def test_missing_database_and_bad_length_are_handled(tmp_path):
    path = tmp_path / "no.db"
    assert flows.history(path, "00411A") == [] and not path.exists()
    for invalid in [0, -1, True, "5", 2501, 0.5]:
        with pytest.raises(flows.InstitutionalDataError):
            flows.history(path, "2330", limit=invalid)


def test_frozen_archive_has_two_opposite_signs_and_no_fabricated_five_day_sum(store, tmp_path, monkeypatch):
    demo = Path(__file__).resolve().parents[1] / "examples" / "demo_snapshot"
    data = tmp_path / "staged"
    data.mkdir()
    for key in ("institutional", "market_data"):
        shutil.copyfile(demo / f"{key}_demo.db", data / f"{key}.db")
    engine = BrokerChipEngine(str(data))
    monkeypatch.setattr(engine.branch_pipeline, "fetch_branch_details", engine.branch_pipeline._load_from_db)
    manager = engine.inst_mgr
    earlier = manager.get_stock_institutional("2330.TW", as_of_date="2026-12-21")
    later = manager.get_stock_institutional("2330.TW", as_of_date="2026-12-22")
    assert earlier["total_inst_lots"] == 8944.482 and earlier["inst_streak_foreign"] == 2
    assert earlier["dealer_prop_lots"] == 1086.5
    assert later["total_inst_lots"] == -5481.602 and later["inst_streak_foreign"] == -1
    assert later["inst_days_available"] == 3
    assert later["dealer_prop_lots"] is later["foreign_5d_lots"] is None
    prices = [100.0] * 5
    before = engine.analyze_chips("2330", prices, prices, prices, prices, [100000000] * 5, dates=DAYS[:5])
    assert before.inst_date == "2026-12-21" and before.total_inst_lots == 8944.482
    assert before.concentration_5d is before.score_conc is before.chip_score is None
    assert before.concentration_1d == 8.94 and before.matched_inst_sessions == 2
    assert before.foreign_20d_lots is before.foreign_5d_lots is None


def test_large_future_flow_is_excluded_from_both_score_and_daily_output(store, tmp_path, monkeypatch):
    manager, _ = store
    insert(manager.db_path, DAYS[:5])
    engine = BrokerChipEngine(str(tmp_path))
    monkeypatch.setattr(engine.branch_pipeline, "fetch_branch_details", engine.branch_pipeline._load_from_db)
    prices = [100.0] * 5

    def snapshot():
        return engine.analyze_chips("6488", prices, prices, prices, prices, [1000] * 5, dates=DAYS[:5])

    before = snapshot()
    assert before.concentration_5d == 0.2 and before.total_5d_lots == 0.01
    insert(manager.db_path, DAYS[5:], foreign=-15000000)
    assert snapshot() == before  # Including the streak, display and all model components.


def test_legacy_archive_read_error_is_exposed_unless_primary_rows_are_available(store):
    manager, archive = store
    archive.write_text("not SQLite")
    assert not manager.get_stock_institutional("2330")["data_ok"]
    insert(manager.db_path, DAYS)
    assert manager.get_stock_institutional("6488")["total_5d_lots"] == 0.010


def test_market_window_uses_identical_reconciliation_and_dates(store):
    manager, archive = store
    main = manager.db_path
    insert(archive, DAYS[:4])
    insert(main, DAYS[3:6])
    insert(main, DAYS[6:], foreign=9000000)
    insert(archive, DAYS[1:6], "2330", foreign=0, trust=0, dealer=0)
    insert(main, DAYS[:5], "9999")  # complete but stale
    insert(main, DAYS[2:6], "8888")  # partial
    insert(main, DAYS[1:6], "5555")
    insert(archive, DAYS[1:2], "5555", trust=1)  # disagreeing sources
    assert flows.five_day_totals(main, DAYS[5]) == {"6488": 0.010, "2330": 0.0}
    assert flows.five_day_totals(main, DAYS[-1]) == {
        "6488": flows.net_lots(flows.history(main, "6488"), "total", 5),
    }
    with pytest.raises(flows.InstitutionalDataError):
        flows.five_day_totals(main, "2026-12-20")


def test_market_window_never_restores_a_superseded_flow(store):
    manager, archive = store
    main = manager.db_path
    insert(archive, DAYS[:5], "2330")
    insert(main, DAYS[:5])
    with db_session(main) as db:
        db.execute("CREATE TABLE IF NOT EXISTS institutional_coverage(trade_date TEXT, fetched_at TEXT)")
        db.execute("INSERT INTO institutional_coverage(trade_date,fetched_at) VALUES(?,?)", (DAYS[2], "other"))
    assert flows.five_day_totals(main, DAYS[4]) == {}
