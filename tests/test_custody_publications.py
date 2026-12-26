"""Verify dated TDCC observations and exact band arithmetic independently of the network."""
from datetime import datetime
import io
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from api.services.terminal_chip_service import TerminalChipService
from core import tdcc_shareholder_engine as tdcc
from core.db_helper import db_session

HEADER = "資料日期,證券代號,持股分級,人數,股數,占集保庫存數比例%"
DAYS = ["2026-11-27", "2026-12-04", "2026-12-11", "2026-12-18", "2026-12-24"]


def report(day=DAYS[-1], code="00406A", *, extra=0, adjustment=100, few=False):
    # Tier 16 reduces inventory but its accounts are excluded from the holder total.
    values = {1: (2, 3)} if few else {
        1: (20, 12100), 2: (10, 15000), 3: (2, 18000), 8: (1, 45000),
        12: (1, 500000), 14: (1, 1000000), 15: (1, 1400000 + extra),
    }
    owners, inventory = (sum(v[k] for v in values.values()) for k in (0, 1))
    adjustment = 0 if few else adjustment
    values[16] = int(adjustment > 0), adjustment
    values[17] = owners, inventory - adjustment
    lines = []
    for band in range(1, 18):
        count, quantity = values.get(band, (0, 0))
        pct = quantity * 10000 // (inventory - adjustment)
        lines.append([day.replace("-", ""), code.ljust(6), str(band), str(count), str(quantity),
                      f"{pct // 100}.{pct % 100:02d}"])
    return lines


def csv_bytes(lines):
    return ("\ufeff" + HEADER + "\r\n" + "\n".join(",".join(row) for row in lines)).encode()


@pytest.fixture
def books(tmp_path, monkeypatch):
    source, db = tmp_path / "tiers.csv", tmp_path / "institutional.db"
    monkeypatch.setattr(tdcc, "DB_PATH", db)
    monkeypatch.setattr(tdcc, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(tdcc, "market_now", lambda: datetime(2026, 12, 24, 18))
    source.write_bytes(csv_bytes(report() + report(code="8945", few=True)))
    return source, db


def test_exact_share_count_summary_and_individual_bands(books):
    source, db = books
    assert tdcc.import_week(source, db, expected_date="20261224") == {
        "date": DAYS[-1], "count": 2, "band_count": 34,
    }
    assert tdcc.sync_tdcc_data(str(source)) == 2
    with db_session(db, readonly=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tdcc_bands").fetchone()[0] == 34
        assert conn.execute("SELECT COUNT(*) FROM tdcc_distribution").fetchone()[0] == 2
    profile = tdcc.get_stock_tdcc_profile("00406A.two")
    assert profile["total_shareholders"] == 36
    assert profile["custody_shares"] == 2990000
    assert profile["adjustment_shares"] == 100
    assert profile["total_shares"] == profile["total_lots"] == 2990
    assert profile["avg_shares_per_person"] == round(2990 / 36, 6)
    assert profile["large_1000_people"] == 1
    assert profile["large_400_people"] == 3 and profile["retail_10_people"] == 32
    assert profile["retail_50_people"] == 33
    assert profile["large_1000_ratio"] == 46.82
    assert profile["bands"][14] == {"level": 15, "people": 1, "shares": 1400000, "pct": 46.82}
    for key in ("hhi", "gini", "grouped_gini", "band_hhi", "diff_1w_l1000",
                "diff_4w_people", "diff_1w_people", "whale_streak", "retail_exit_streak"):
        assert profile[key] is None
    tiny = tdcc.get_stock_tdcc_profile("8945")
    assert tiny["total_lots"] == 0.003 and tiny["custody_shares"] == 3
    assert tiny["grouped_gini"] == 0 and tiny["band_hhi"] == 10000
    assert tiny["large_1000_ratio"] == 0
    assert tdcc.get_stock_tdcc_profile("2330.TW") is None


@pytest.mark.parametrize("case", [
    "empty", "header", "truncated", "width", "duplicate", "date_mix", "bad_date", "not_week_end",
    "future", "alphabet", "negative", "fractional", "missing", "invalid_ratio", "wrong_percent",
    "count", "shares", "adjustment", "outside_band", "too_high", "no_holders", "tier_zero",
    "no_inventory", "total_percent", "oversized", "partial_update",
])
def test_malformed_input_preserves_existing_publication(books, case, monkeypatch):
    source, db = books
    tdcc.import_week(source)
    rows = report(extra=500000)
    if case == "empty":
        rows = []
    elif case == "truncated":
        rows.pop(11)
    elif case == "width":
        rows[0].pop()
    elif case == "duplicate":
        rows.append(rows[1])
    elif case == "date_mix":
        rows[1][0] = "20261218"
    elif case in ("bad_date", "not_week_end", "future"):
        new = {"bad_date": "2026-12-32", "not_week_end": "2026-12-23", "future": "2026-12-31"}[case]
        rows = report(new)
    elif case == "alphabet":
        rows[0][1] = "23?3"
    elif case == "negative":
        rows[0][3] = "-1"
    elif case == "fractional":
        rows[0][4] = "1.5"
    elif case == "missing":
        rows[3][3] = ""
    elif case == "invalid_ratio":
        rows[1][5] = "NaN"
    elif case == "wrong_percent":
        rows[1][5] = "1.00"
    elif case == "count":
        rows[-1][3] = "37"
    elif case == "shares":
        rows[-1][4] = "3490001"
    elif case == "adjustment":
        rows[-2][4] = "99"
    elif case == "outside_band":
        rows[0][3], rows[1][3] = "30", "0"
    elif case == "too_high":
        rows[0][3], rows[-1][3] = "12", "28"
    elif case == "no_holders":
        rows[-1][3] = "0"
    elif case == "tier_zero":
        rows[0][2] = "0"
    elif case == "no_inventory":
        rows[-1][4] = "0"
    elif case == "total_percent":
        rows[-1][5] = "99.90"
    elif case == "oversized":
        monkeypatch.setattr(tdcc, "_MAX_BYTES", 16)
    if case != "partial_update" and rows:
        rows += report(code="8945", few=True)
    source.write_bytes(csv_bytes(rows) if case != "header" else b"<html>Invalid</html>")
    with pytest.raises(ValueError):
        tdcc.sync_tdcc_data(str(source))
    assert tdcc.get_stock_tdcc_profile("00406A")["custody_shares"] == 2990000
    assert tdcc.get_stock_tdcc_profile("8945")["custody_shares"] == 3


def test_write_failure_rolls_back_summary_and_all_seventeen_bands(books):
    source, db = books
    tdcc.import_week(source)
    with db_session(db) as con:
        con.execute("""CREATE TRIGGER fail_late BEFORE INSERT ON tdcc_bands
            WHEN NEW.stock_id='8945' AND NEW.band=17 BEGIN SELECT RAISE(ABORT, 'storage failure'); END""")
    source.write_bytes(csv_bytes(report(extra=100000) + report(code="8945", few=True)))
    with pytest.raises(sqlite3.IntegrityError, match="storage failure"):
        tdcc.import_week(source)
    assert tdcc.get_stock_tdcc_profile("00406A")["custody_shares"] == 2990000
    assert tdcc.get_stock_tdcc_profile("8945")["custody_shares"] == 3


def publish(books, indexes, *, offset=0):
    source, db = books
    for index in indexes:
        source.write_bytes(csv_bytes(report(DAYS[index], extra=index * 180000 + offset, adjustment=0)))
        tdcc.import_week(source, db)


def test_holiday_and_four_week_change_require_the_right_calendar_basis(books):
    publish(books, [1, 2, 3, 4])
    four = tdcc.get_stock_tdcc_profile("00406A")
    assert four["date"] == DAYS[4] and four["base_1w"] == DAYS[3]
    assert four["history_count"] == 4 and four["base_4w"] is four["diff_4w_l1000"] is None
    assert four["whale_streak"] == 3 and four["retail_exit_streak"] == 0
    assert four["band_hhi"] is not None and 0 < four["grouped_gini"] < 1
    publish(books, [0])
    five = tdcc.get_stock_tdcc_history("00406A", weeks=5)
    assert len(five) == 5 and [r["date"] for r in five] == DAYS[::-1]
    assert five[0]["whale_streak"] == 4 and five[0]["diff_4w_people"] == 0
    assert five[0]["base_4w"] == DAYS[0]
    assert five[0]["diff_4w_l1000"] == round(five[0]["large_1000_ratio"] - five[-1]["large_1000_ratio"], 2)
    for newer, older in zip(five, five[1:]):
        assert newer["base_1w"] == older["date"]
        assert newer["diff_1w_l1000"] == round(newer["large_1000_ratio"] - older["large_1000_ratio"], 2)
    assert five[-1]["diff_1w_l1000"] is None
    assert tdcc.get_stock_tdcc_profile("00406A", as_of_date="2026-12-23") == five[1]
    api = TerminalChipService.get_tdcc_history("00406A.TWO", weeks=2)
    assert api["available"] and api["history"] == five[:2] and api["profile"] == five[0]
    assert not TerminalChipService.get_tdcc_history("2330")["available"]


def test_one_missing_week_does_not_turn_into_a_weekly_observation(books):
    publish(books, [0, 1, 2, 4])
    latest = tdcc.get_stock_tdcc_profile("00406A")
    assert latest["diff_1w_l1000"] is latest["whale_streak"] is latest["base_1w"] is None
    assert latest["diff_4w_l1000"] > 0 and latest["base_4w"] == DAYS[0]
    assert latest["regime"] == "NO_COMPARISON"
    publish(books, [3], offset=300000)
    lower = tdcc.get_stock_tdcc_profile("00406A")
    assert lower["whale_streak"] == 0 and lower["regime"] == "LOWER"
    publish(books, [3], offset=180000)
    same = tdcc.get_stock_tdcc_profile("00406A")
    assert same["whale_streak"] == same["diff_1w_l1000"] == 0 and same["regime"] == "UNCHANGED"


@pytest.mark.parametrize("bad", ["2026-12-23", "2026-12-31", "2026-02-30", "2026-12-25"])
def test_invalid_week_boundaries_and_future(books, bad):
    source, _ = books
    source.write_bytes(csv_bytes(report(bad)))
    with pytest.raises(ValueError):
        tdcc.import_week(source)


def test_before_weekly_close(books, monkeypatch):
    source, _ = books
    monkeypatch.setattr(tdcc, "market_now", lambda: datetime(2026, 12, 24, 13, 20))
    with pytest.raises(tdcc.TDCCDataError, match="completed"):
        tdcc.import_week(source)


@pytest.mark.parametrize("statement", [
    "UPDATE tdcc_bands SET shares=2 WHERE band=1",
    "UPDATE tdcc_bands SET people=-1 WHERE band=1",
    "UPDATE tdcc_bands SET band=18 WHERE band=1",
    "DELETE FROM tdcc_bands WHERE band=3",
    "UPDATE tdcc_distribution SET total_shareholders=0",
    "UPDATE tdcc_distribution SET large_1000_ratio=-3",
    "UPDATE tdcc_distribution SET large_400_ratio=13.5",
    "UPDATE tdcc_distribution SET date='2026-12-23'",
])
def test_invalid_persisted_rows_do_not_enter_versions_of_the_profile(books, statement):
    source, db = books
    tdcc.import_week(source)
    with db_session(db) as conn:
        conn.execute(statement)
    assert tdcc.get_stock_tdcc_profile("00406A") is None
    assert tdcc.get_stock_tdcc_history("00406A") == []


def test_archive_lot_truncation_does_not_hide_a_later_three_share_observation(books):
    source, db = books
    with db_session(db) as conn:
        tdcc._init_tdcc_db(conn)
        conn.execute("""INSERT INTO tdcc_distribution (date, stock_id, total_shareholders, total_shares,
                     retail_10_ratio, retail_10_people, retail_50_ratio, retail_50_people)
                     VALUES ('2026-12-18', '8945', 2, 0, 100, 2, 100, 2)""")
    tdcc.import_week(source)
    now, older = tdcc.get_stock_tdcc_history("8945")
    assert now["custody_shares"] == 3 and now["total_lots"] == 0.003 and now["diff_1w_people"] == 0
    assert older["custody_shares"] is older["total_lots"] is older["avg_shares_per_person"] is None
    assert older["source"] == "ARCHIVE_SUMMARY" and older["large_1000_ratio"] == 0


def test_cached_download_is_validated_before_replacement_and_offline_makes_no_request(books, monkeypatch):
    source, db = books
    calls = []

    def response(request, timeout):
        calls.append(request.full_url)
        assert timeout > 0
        if len(calls) == 1:
            raise OSError("unavailable")
        return io.BytesIO(source.read_bytes())

    monkeypatch.setattr(tdcc.urllib.request, "urlopen", response)
    monkeypatch.setattr(tdcc, "FROZEN_DEMO", False)
    assert tdcc.download_tdcc_csv() is None and calls == []
    with pytest.raises(tdcc.TDCCDataError, match="unavailable"):
        tdcc.sync_tdcc_data()
    with pytest.raises(FileNotFoundError):
        tdcc.import_week(db.parent / "not-here.csv")
    assert calls == []
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    assert tdcc.sync_tdcc_data() == 2 and calls == list(tdcc.URLS)
    cached = Path(tdcc.CACHE_DIR) / f"tdcc_{DAYS[-1]}.csv"
    assert cached.read_bytes() == source.read_bytes()
    before = cached.read_bytes()
    source.write_bytes(b"<html>unavailable</html>")
    assert tdcc.download_tdcc_csv(str(cached)) is None and cached.read_bytes() == before
    with pytest.raises(tdcc.TDCCDataError):
        tdcc.sync_tdcc_data()


def test_cli_exposes_date_and_explicit_mismatch(books, capsys, monkeypatch):
    import main
    from core import market_data_sync

    source, db = books
    monkeypatch.setattr(tdcc, "download_tdcc_csv", lambda: str(source))
    monkeypatch.setattr(market_data_sync, "MarketDataSync", lambda: None)
    main.cmd_sync(SimpleNamespace(type="tdcc", date=DAYS[-1]))
    out = capsys.readouterr().out
    assert DAYS[-1] in out and "2 檔" in out and "34 筆" in out
    with pytest.raises(SystemExit) as exc:
        main.cmd_sync(SimpleNamespace(type="tdcc", date=DAYS[0]))
    out = capsys.readouterr().out
    assert exc.value.code == 1 and DAYS[0] in out and DAYS[-1] in out and "[OK]" not in out
    assert not tdcc.get_stock_tdcc_history("8945", db, as_of_date=DAYS[0])


def test_structural_factors_do_not_invent_prices_order_book_or_unseen_concentration(books, monkeypatch):
    from core import data_provider, institutional_flows
    from core.taiwan_structural_factors import TaiwanStructuralFactors as factors

    monkeypatch.setattr(institutional_flows, "market_now", lambda: datetime(2026, 12, 24, 17))
    monkeypatch.setattr(data_provider.DataProvider, "get_cached_close_series", lambda *a, **k: None)
    missing = factors.evaluate_stock_structural_alpha("00406A")
    assert missing["status"] == "DATA_UNAVAILABLE"
    for field in ("current_price", "bdis_orderbook_skew", "retail_divergence_ratio", "tdcc_band_hhi",
                  "tdcc_hhi_concentration", "structural_composite_score", "large_shareholder_pct"):
        assert missing[field] is None
    publish(books, [4])
    single = factors.evaluate_stock_structural_alpha("00406A.TWO")
    assert single["current_price"] is single["retail_divergence_ratio"] is None
    assert single["tdcc_date"] == DAYS[-1] and single["tdcc_band_hhi"] > 0
    assert single["tdcc_hhi_concentration"] is None
    publish(books, [3])
    monkeypatch.setattr(data_provider.DataProvider, "get_cached_close_series",
                        lambda *a, **k: ([DAYS[-1], "2027-01-01"], [50.25, 2000]))
    result = factors.evaluate_stock_structural_alpha("00406A")
    actual = tdcc.get_stock_tdcc_profile("00406A")
    assert result["current_price"] == 50.25 and result["price_date"] == DAYS[-1]
    assert result["retail_divergence_ratio"] == round(actual["diff_1w_l1000"] - actual["diff_1w_r10"], 4)
    assert result["retail_divergence_unit"] == "percentage_points"


@pytest.mark.parametrize("bad", ["2026-12-18", "2026-12-20", "2026-12-25", "negative", "duplicate", "rank", "excess"])
def test_one_sided_scenario_never_projects_bad_or_ineligible_rankings(books, bad):
    _, db = books
    publish(books, [3])
    assert tdcc.get_stock_tdcc_profile_with_intraweek_estimate("2330") is None
    raw = tdcc.get_stock_tdcc_profile_with_intraweek_estimate("00406A")
    assert raw["intraweek_estimate"]["status"] == "NO_OBSERVATIONS"
    with db_session(db.with_name("market_data.db")) as conn:
        conn.execute("CREATE TABLE broker_branch_daily (trade_date, code, direction, rank, net_lots)")
        row = (bad if bad.startswith("2026") else "2026-12-21", "00406A", "BUY", 2 if bad == "rank" else 1,
               -2 if bad == "negative" else 200000 if bad == "excess" else 20)
        conn.execute("INSERT INTO broker_branch_daily VALUES (?,?,?,?,?)", row)
        if bad == "duplicate":
            conn.execute("INSERT INTO broker_branch_daily VALUES (?,?,?,?,?)", row)
    result = tdcc.get_stock_tdcc_profile_with_intraweek_estimate("00406A")
    assert result["intraweek_estimate"]["estimated_large_1000_ratio"] is None
    assert result["large_1000_ratio"] == raw["large_1000_ratio"]


def test_scenario_is_separate_from_measured_ownership_and_bounded_by_query_date(books):
    _, db = books
    publish(books, [3])
    with db_session(db.with_name("market_data.db")) as conn:
        conn.execute("CREATE TABLE broker_branch_daily (trade_date, code, direction, rank, net_lots)")
        conn.executemany("INSERT INTO broker_branch_daily VALUES (?, '00406A', ?, ?, ?)",
                         [("2026-12-21", "BUY", 1, 20), ("2026-12-21", "BUY", 2, 5),
                          ("2026-12-21", "SELL", 1, -20), ("2026-12-22", "BUY", 1, 100)])
    result = tdcc.get_stock_tdcc_profile_with_intraweek_estimate("00406A", as_of_date="2026-12-21")
    scenario = result.pop("intraweek_estimate")
    assert scenario["trade_dates_used"] == ["2026-12-21"] and scenario["intraweek_net_lots"] == 25
    assert scenario["status"] == "SCENARIO_ONLY" and scenario["assumption"]
    assert result == tdcc.get_stock_tdcc_profile("00406A")


@pytest.mark.parametrize("invalid", [0, 105, False, "13", -1])
def test_invalid_caps_cannot_leak_unbounded_history(books, invalid):
    publish(books, [3, 4])
    assert tdcc.get_stock_tdcc_history("00406A", weeks=invalid) == []
    assert tdcc.get_stock_tdcc_history("../00406A") == []


def test_turnover_reference_keeps_single_share_precision(books):
    from core.institutional_cost_engine import get_total_shares_from_tdcc

    source, db = books
    tdcc.import_week(source)
    assert get_total_shares_from_tdcc("8945", db, DAYS[-1]) == 0.003
    with db_session(db) as conn:
        conn.execute("UPDATE tdcc_distribution SET total_shares=0.0001 WHERE stock_id='8945'")
    assert get_total_shares_from_tdcc("8945", db, DAYS[-1]) is None
