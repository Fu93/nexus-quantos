"""Pin published sessions separately from historical market activity."""
from datetime import date, timedelta
import hashlib
import io
import json
import urllib.request

import pytest

from core import trading_calendar as calendar
from scripts import verify_exchange_calendar as verifier


def test_historical_exchange_clock_matches_156_monthly_reports():
    days = calendar.get_trading_days("2014-01-01", "2026-12-24")
    # Recompute from public FMTQIK with scripts.verify_exchange_calendar.
    assert len(days) == 3167
    digest = hashlib.sha256("\n".join(d.isoformat() for d in days).encode()).hexdigest()
    assert digest == "32b897ed909875ff49616de230640819d6edf76f13579ebed5449aeb4d4489bf"
    assert len([day for day in days if day.weekday() == 5]) == 9
    assert all(calendar.has_calendar_coverage(date(y, 5, 31)) for y in range(2014, 2028))
    assert not calendar.has_calendar_coverage(date(2013, 12, 31))
    assert not calendar.has_calendar_coverage(date(2028, 1, 3))


def test_distinct_session_types():
    assert calendar.next_trading_day(date(2014, 12, 26)) == date(2014, 12, 27)
    assert calendar.previous_trading_day(date(2025, 6, 3)) == date(2025, 6, 2)
    assert calendar.next_pipeline_date(date(2026, 7, 9)) == date(2026, 7, 13)
    assert calendar.next_pipeline_date(date(2026, 10, 22)) == date(2026, 10, 27)
    assert calendar.next_trading_day(date(2026, 12, 31)) == date(2027, 1, 4)
    assert calendar.next_trading_day(date(2027, 2, 1)) == date(2027, 2, 11)
    assert calendar.previous_trading_day(date(2027, 2, 11)) == date(2027, 2, 1)
    assert len(calendar.get_trading_days("2027-01-01", "2027-12-31")) == 242
    for month, day in [(1, 4), (2, 1), (2, 11), (2, 12), (2, 26), (5, 3)]:
        assert calendar.is_trading_day(date(2027, month, day))
    for year in range(2021, 2028):
        days = calendar.settlement_only_days(year)
        assert len(days) == 2
        assert not any(calendar.is_trading_day(day) for day in days)
    assert calendar.settlement_only_days(2020) == ()


def schedule():
    # Minimal dated feed including a cross-date footnote and a repeated
    # heading with settlement-only text (as in the 2021 and 2022 feeds).
    records = [
        ["2027-01-01", "中華民國開國紀念日", "放假"],
        ["2027-01-04", "國曆新年開始交易日", ""],
        ["2027-02-01", "農曆春節前最後交易日", "2月2日及2月3日市場無交易，僅辦理結算交割作業。"],
        ["2027-02-02", "農曆春節前最後交易日", "2月2日市場無交易，僅辦理結算交割作業。"],
        ["2027-02-03", "市場無交易，僅辦理結算交割作業。", ""],
        ["2027-02-11", "農曆春節後開始交易日", ""],
    ]
    records += [[f"2027-{day}", "假日", "依規定放假"] for day in
                ("02-04", "02-05", "02-08", "02-09", "02-10", "02-28", "03-01",
                 "04-05", "04-06", "05-01", "10-10", "10-11", "12-24", "12-25")]
    return {"stat": "ok", "date": "20270101", "fields": ["日期", "名稱", "說明"],
            "data": records, "total": len(records)}


def roc_schedule():
    rows = []
    for raw, name, note in schedule()["data"]:
        d = date.fromisoformat(raw)
        rows.append({"Name": name, "Description": note,
                     "Weekday": "一二三四五六日"[d.weekday()],
                     "Date": f"{d.year - 1911}{d.month:02}{d.day:02}"})
    return rows


def test_roc_schedule_and_dated_schedule_identical():
    year, closed, meta = calendar._parse_schedule(schedule(), 2027)
    assert (year, closed, meta) == calendar._parse_schedule(roc_schedule())
    assert meta == {"first_session": "2027-01-04", "last_before_lunar_new_year": "2027-02-01",
                    "first_after_lunar_new_year": "2027-02-11",
                    "settlement_only": ["2027-02-02", "2027-02-03"]}
    assert {"2027-02-02", "2027-02-03", "2027-02-04"} <= closed
    assert not closed & {"2027-02-01", "2027-02-11", "2027-02-28"}
    for index, value in [(0, {"Weekday": "三"}), (2, {"Date": "1160231"}),
                         (3, {"Date": "1150202"}), (4, {"Name": "複核中"})]:
        rows = roc_schedule()
        rows[index].update(value)
        with pytest.raises(ValueError):
            calendar._parse_schedule(rows)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    target = tmp_path / "config" / "trading_calendar.json"
    target.parent.mkdir()
    monkeypatch.setattr(calendar, "_PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(calendar, "_CALENDAR_FILE", target)
    monkeypatch.setattr(calendar, "market_today", lambda: date(2026, 12, 27))
    monkeypatch.setattr(calendar, "_cache", {"holidays": None, "extra_trading": None})
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    return target


@pytest.mark.parametrize("year", [None, 2027])
def test_calendar_sync_preserves_overrides_and_uses_requested_year(isolated, monkeypatch, year):
    calls = []

    def fetch(request, timeout):
        calls.append(request.full_url)
        response = io.BytesIO(json.dumps(roc_schedule() if year is None else schedule()).encode())
        response.status = 200
        return response

    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    config = {"extra_holidays": ["2027-02-01", "2027-08-30", "2024-10-02"],
              "extra_trading_days": ["2014-12-27"], "custom": 1}
    isolated.write_text(json.dumps(config))
    assert not calendar.is_trading_day(date(2027, 2, 1))
    assert calendar.update_calendar_from_twse(year)
    assert len(calls) == 1
    assert ("date=20270101" if year else "openapi.twse.com.tw") in calls[0]
    saved = json.loads(isolated.read_text())
    assert "2027-02-01" not in saved["extra_holidays"]
    assert {"2024-10-02", "2027-08-30"} < set(saved["extra_holidays"])
    assert saved["custom"] == 1 and saved["extra_trading_days"] == ["2014-12-27"]
    assert calendar.is_trading_day(date(2027, 2, 1))
    assert calendar.settlement_only_days(2027) == (date(2027, 2, 2), date(2027, 2, 3))
    assert not calendar.has_calendar_coverage(date(2014, 12, 27))
    assert not list(isolated.parent.glob("*.tmp"))


@pytest.mark.parametrize("issue", [
    "year", "day", "marker", "gap", "duplicate", "heading", "partial", "fields",
    "metadata", "empty", "missing_holiday", "conflict", "corrupt", "stale", "invalid_date",
])
def test_failed_update_never_replaces_calendar(isolated, monkeypatch, issue):
    target_year = 2027
    doc = schedule()
    old = "{}"
    if issue == "year":
        target_year = 2026
    elif issue == "day":
        doc["data"][0][0] = "2027-02-29"
    elif issue == "marker":
        doc["data"][1][1] = "假日"
    elif issue == "gap":
        doc["data"][6][0] = "2027-02-07"
    elif issue == "duplicate":
        doc["data"][7] = doc["data"][0]
    elif issue == "heading":
        doc["data"][0][1:] = ["公告", ""]
    elif issue == "partial":
        doc["total"] += 1
    elif issue == "fields":
        doc["fields"].reverse()
    elif issue == "metadata":
        doc["date"] = "20260101"
    elif issue == "empty":
        doc = []
    elif issue == "missing_holiday":
        doc["data"].pop()
        doc["total"] -= 1
    elif issue == "conflict":
        old = '{"extra_trading_days":["2027-02-02"]}'
    elif issue == "corrupt":
        old = '{"extra_holidays":'
    elif issue == "stale":
        monkeypatch.setattr(calendar, "market_today", lambda: date(2028, 1, 3))
        target_year = None
    elif issue == "invalid_date":
        old = '{"extra_holidays":["2026-02-30"]}'
    monkeypatch.setattr(calendar, "_schedule_payload", lambda year: doc)
    isolated.write_text(old)
    assert not calendar.update_calendar_from_twse(target_year)
    assert isolated.read_text() == old


@pytest.mark.parametrize("flag", ["QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"])
def test_no_implicit_exchange_download(isolated, monkeypatch, flag):
    monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: pytest.fail("network call"))
    assert not calendar.update_calendar_from_twse()
    assert not isolated.exists()
    with pytest.raises(OSError, match="Offline"):
        verifier._load(isolated.parent, "202607", True)


def test_missing_quotes_cannot_turn_into_exchange_holidays(isolated):
    cache = isolated.parents[1] / "data" / "tw_cache"
    cache.mkdir(parents=True)
    for file in ["2330.json", "2330_TW.json", "2454.TW.json", "9999.HK.json", "SPY.json"]:
        (cache / file).write_text(json.dumps({"dates": ["2026-07-08", "2026-07-10", "2026-07-13"]}))
    for file, rows in [("1111.json", ["bad"]), ("1112.json", ["1960-01-01"]),
                       ("1113.json", ["2028-12-29"]), ("1114.json", [])]:
        (cache / file).write_text(json.dumps({"dates": rows}))
    check = calendar.backfill_calendar_from_market_data(2)
    assert check["total_files"] == 2
    assert check["missing_sessions"] == ["2026-07-09"]
    assert check["unexpected_sessions"] == ["2026-07-10"]
    assert not check["added"] and not isolated.exists()
    assert calendar.is_trading_day(date(2026, 7, 9))
    assert calendar.backfill_calendar_from_market_data(3)["no_coverage"]
    with pytest.raises(ValueError):
        calendar.backfill_calendar_from_market_data(0)


def activity():
    return {"stat": "OK", "date": "20260701", "fields": verifier.FIELDS.copy(),
            "data": [[f"115/07/{day:02}", "2,345", "778,890", "123", "118.50", "0.02"]
                     for day in (9, 13)]}


def test_cross_check_missing_and_unconfirmed_sessions(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(verifier, "market_today", lambda: date(2026, 12, 1))
    args = [str(tmp_path), "--start", "2026-07-09", "--through", "2026-07-13"]
    with pytest.raises(SystemExit):
        verifier.main(args)
    path = tmp_path / "fmtqik_202607.json"
    doc = activity()
    path.write_text(json.dumps(doc))
    assert verifier.main(args) == 0
    assert json.loads(capsys.readouterr().out)["sessions"] == 2
    doc["data"][0][0] = "115/07/10"
    path.write_text(json.dumps(doc))
    assert verifier.main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["unconfirmed_sessions"] == ["2026-07-09"]
    assert result["missing_sessions"] == ["2026-07-10"]
    today = verifier.market_today()
    with pytest.raises(ValueError):
        verifier.audit(tmp_path, today, today)
    with pytest.raises(ValueError):
        verifier.audit(tmp_path, today, today - timedelta(days=1))


@pytest.mark.parametrize("issue", ["date", "fields", "month", "duplicate", "turnover", "row", "status"])
def test_exchange_activity_must_be_verifiable(issue):
    doc = activity()
    if issue == "date":
        doc["data"][0][0] = "Invalid"
    elif issue == "fields":
        doc["fields"].reverse()
    elif issue == "month":
        doc["data"][0][0] = "115/06/09"
    elif issue == "duplicate":
        doc["data"][0] = doc["data"][1]
    elif issue == "turnover":
        doc["data"][0][1] = "0"
    elif issue == "row":
        doc["data"][0].pop()
    elif issue == "status":
        doc["stat"] = "fail"
    with pytest.raises(ValueError):
        verifier.session_dates(doc, "202607")
