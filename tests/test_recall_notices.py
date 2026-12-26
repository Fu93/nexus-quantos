"""Only observed notices can generate an exchange deadline."""
from datetime import date, datetime, timedelta, timezone
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from app import app
from core import market_time, recall_notices as notices, margin_chip_engine as credit
from core.data_router import DataRouter
from core.db_helper import db_session
from core.trading_calendar import previous_trading_day

ROOT = "/api/terminal/chip/mandatory_recall/"
NOW = datetime(2026, 12, 27, 9, 30, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture
def tables():
    return {
        "TWSE": {
            "stat": "OK", "fields": notices.TWSE_FIELDS.copy(), "hints": "更新日期： 115/12/24",
            "data": [["2454  ", "聯發科", "115.12.29", "116.01.04", "除息"],
                     ["2454", "聯發科", "115.12.29", "", "其他"],
                     ["00400A", "基金", "115.12.31", "116.01.06", "分配收益"]], "total": 3,
        },
        "TPEX": [{
            "Date": "1151226", "SecuritiesCompanyCode": "5483", "CompanyName": "中美晶",
            "ShortSaleSuspensionStartDate": "1151229", "ShortSaleSuspensionEndDate": "1160104",
            "Reason": "",
        }],
    }


@pytest.fixture
def local(tmp_path, monkeypatch, tables):
    path = tmp_path / "institutional.db"
    monkeypatch.setattr(notices, "DB_PATH", path)
    monkeypatch.setattr(credit, "DB_PATH", path)
    for module in (notices, credit, market_time):
        monkeypatch.setattr(module, "market_now", lambda: NOW)
    payloads = {url: tables[market] for market, url in notices.URLS.items()}
    monkeypatch.setattr(notices, "_download", lambda url: deepcopy(payloads[url]))
    return path


@pytest.fixture
def client():
    return TestClient(app)


def test_offline_and_frozen_block_downloads(tmp_path, monkeypatch):
    path = tmp_path / "new.db"
    for flag in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"):
        monkeypatch.setenv(flag, "1")
        with pytest.raises(ValueError, match="offline"):
            notices.sync_notices(path)
        monkeypatch.delenv(flag)
    assert not path.exists()


def test_publication_dates_and_local_availability(local, monkeypatch, tables):
    assert notices.local_notices("TWSE", "2454", NOW.date()) is None
    assert not local.exists()
    result = notices.sync_notices()
    assert result == {"TWSE": {"date": "2026-12-24", "count": 3},
                      "TPEX": {"date": "2026-12-26", "count": 1}}
    assert notices.sync_notices() == result
    with db_session(local) as db:
        assert db.execute("SELECT count(*) FROM credit_short_notices").fetchone()[0] == 2
    assert notices.local_notices("TWSE", "2454", date(2026, 12, 26)) is None
    listed = notices.local_notices("TWSE", "2454", NOW.date())
    assert listed["observed_at"] == NOW.isoformat()
    assert len(listed["events"]) == 2
    assert listed["events"][0]["halt_short_selling_end_date"] == "2027-01-04"
    assert listed["events"][1]["halt_short_selling_end_date"] is None
    otc = notices.local_notices("TPEX", "5483", NOW.date())
    assert otc["events"][0]["reason"] is None
    assert not notices.local_notices("TWSE", "5483", NOW.date())["events"]

    # A later observation can replace the current list while preserving
    # the version known to an earlier research session.
    monkeypatch.setattr(notices, "market_now", lambda: NOW + timedelta(days=1))
    tables["TWSE"].update(data=[], total=0, hints="更新日期： 115/12/28")
    notices.sync_notices()
    assert not notices.local_notices("TWSE", "2454", date(2026, 12, 28))["events"]
    assert notices.local_notices("TWSE", "2454", NOW.date()) == listed


@pytest.mark.parametrize("issue", [
    "coverage", "unknown", "missing", "duplicate", "fields", "count", "hints", "empty_otc",
    "future", "mixed", "missing_field", "symbol", "closed", "reversed", "bad_end", "bad_roc",
])
def test_reject_partial_or_ambiguous_updates(local, tables, issue):
    notices.sync_notices()
    tw, otc = tables["TWSE"], tables["TPEX"]
    original = notices.local_notices("TWSE", "2454", NOW.date())
    if issue == "coverage":
        tw["data"][0][3] = "117.01.02"
    elif issue == "unknown":
        tw["stat"] = "error"
    elif issue == "missing":
        tw["data"][0].pop()
    elif issue == "duplicate":
        tw["data"][1] = tw["data"][0].copy()
    elif issue == "fields":
        tw["fields"].reverse()
    elif issue == "count":
        tw["total"] += 1
    elif issue == "hints":
        tw["hints"] = "115/12/24"
    elif issue == "empty_otc":
        otc.clear()
    elif issue == "future":
        otc[0]["Date"] = "1151229"
    elif issue == "mixed":
        otc.append({**otc[0], "Date": "1151223"})
    elif issue == "missing_field":
        otc[0].pop("Reason")
    elif issue == "symbol":
        otc[0]["SecuritiesCompanyCode"] = "../foo"
    elif issue == "closed":
        tw["data"][0][2] = "115.12.25"
    elif issue == "reversed":
        tw["data"][0][3] = "115.12.28"
    elif issue == "bad_end":
        tw["data"][0][3] = "116.01.03"
    elif issue == "bad_roc":
        otc[0]["Date"] = "20261226"
    with pytest.raises(ValueError):
        notices.sync_notices()
    assert notices.local_notices("TWSE", "2454", NOW.date()) == original


def test_pair_is_atomic_even_on_late_failure(local, monkeypatch, tables):
    notices.sync_notices()
    tables["TWSE"]["data"][0][4] = "更正"
    tables["TPEX"][0]["Date"] = "1151224"
    monkeypatch.setattr(notices, "market_now", lambda: NOW + timedelta(minutes=1))
    with pytest.raises(ValueError, match="backwards"):
        notices.sync_notices()
    assert notices.local_notices("TWSE", "2454", NOW.date())["events"][0]["reason"] == "除息"
    with db_session(local) as db:
        db.execute("UPDATE credit_short_notices SET payload='{' WHERE market='TWSE'")
        db.execute("UPDATE credit_short_notices SET released='2026-12-23' WHERE market='TPEX'")
    assert notices.local_notices("TWSE", "2454", NOW.date()) is None
    assert notices.local_notices("TPEX", "5483", NOW.date()) is None


def test_explicit_and_implicit_inputs_stay_separate(local, client, monkeypatch):
    monkeypatch.setattr(DataRouter, "get_ohlcv", lambda *a, **kw: pytest.fail("no price needed"))
    none = client.get(ROOT + "2330").json()
    assert none["status"] == "DATA_UNAVAILABLE" and none["reason"] == "NO_SNAPSHOT"
    assert none["agm_schedule"] is none["squeeze_analysis"] is none["target_last_recall_date"] is None
    notices.sync_notices()
    assert client.get(ROOT + "2330").json()["notice_status"] == "NO_MATCH"
    assert client.get(ROOT + "2454?as_of_date=2026-12-24").json()["notice_status"] == "NO_SNAPSHOT"
    for symbol in ["2454", "5483"]:
        row = client.get(ROOT + symbol).json()
        assert row["basis"] == "EXCHANGE_NOTICE" and row["notice_status"] == "MATCH"
        assert row["session_date"] == "2026-12-24" and row["as_of_date"] == "2026-12-27"
        assert row["target_last_recall_date"] == "2026-12-29"
        assert row["missing_inputs"] == ["SAME_SESSION_CREDIT"]
        assert row["squeeze_analysis"]["margin_short_balance_shares"] is None
    past = client.get(ROOT + "2454?agm_date=2026-05-29").json()
    assert past["basis"] == "USER_SCENARIO" and past["reason"] == "PAST_EVENTS_ONLY"
    assert past["target_last_recall_date"] is past["squeeze_analysis"] is None
    assert past["agm_schedule"]["last_recall_date"] == "2026-03-23"
    assert past["notice_report"]["events"][0]["last_recall_date"] == "2026-12-29"
    both = client.get(ROOT + "2454?agm_date=2026-05-29&book_closure_start=2027-01-06").json()
    assert both["basis"] == "USER_SCENARIO" and both["target_last_recall_date"] == "2026-12-28"
    assert both["ex_dividend_schedule"]["remaining_sessions"] == 1
    assert both["notice_report"]["events"][0]["remaining_sessions"] == 2


def test_earlier_snapshot_does_not_imply_restriction_still_applies(local, client, monkeypatch):
    notices.sync_notices()
    for module in (notices, market_time, credit):
        monkeypatch.setattr(module, "market_now", lambda: NOW + timedelta(days=1, hours=8))
    result = client.get(ROOT + "2454").json()
    assert result["reason"] == "OLDER_SNAPSHOT" and result["target_last_recall_date"] is None
    assert result["notice_report"]["events"][0]["last_recall_date"] == "2026-12-29"


def make_bars():
    d = date(2026, 12, 24)
    days = [d.isoformat()]
    for _ in range(20):
        d = previous_trading_day(d)
        days.insert(0, d.isoformat())
    return days, [], [], [], [], [1_200_000] * 20 + [999_999_999]


def test_cutoff_excludes_future_volumes_and_sbl_is_not_credit(local, client, monkeypatch):
    profile = {"market": "TWSE", "unit": "lots", "short_balance": 24, "date": "2026-12-23",
               "sbl_verified": False, "sbl_balance_shares": 0}
    monkeypatch.setattr(credit, "get_stock_margin_profile", lambda *a, **kw: profile)
    prices = make_bars()

    def bars(self, sym, *, force_source):
        assert sym == "2330.TW" and force_source == "TERTIARY"
        return prices

    monkeypatch.setattr(DataRouter, "get_ohlcv", bars)
    url = ROOT + "2330?as_of_date=2026-12-23&book_closure_start=2027-01-06"
    got = client.get(url).json()
    assert got["status"] == "SUCCESS"
    analysis = got["squeeze_analysis"]
    assert analysis["margin_short_balance_shares"] == 24_000
    assert analysis["sbl_short_balance_shares"] is analysis["free_float_shares"] is None
    assert analysis["hypothetical_daily_adv_pct"] == 1.0
    profile.update(sbl_verified=True, sbl_balance_shares=12_676_514)
    assert client.get(url).json()["squeeze_analysis"]["sbl_short_balance_shares"] == 12_676_514
    assert client.get(url).json()["squeeze_analysis"]["hypothetical_daily_adv_pct"] == 1.0
    prices[-1][2] = 0
    assert client.get(url).json()["missing_inputs"] == ["TWENTY_SESSION_VOLUME"]
    profile["date"] = "2026-12-22"
    assert client.get(url).json()["squeeze_analysis"]["margin_short_balance_shares"] is None


@pytest.mark.parametrize("tail,reason", [
    ("2330?agm_date=2026-02-30", "INVALID_DATE"),
    ("2330?ex_dividend_date=2026-02-28", "USE_BOOK_CLOSURE_START"),
    ("2330?book_closure_start=2028-02-02", "CALENDAR_UNAVAILABLE"),
    ("2330?as_of_date=2026-12-28", "FUTURE_OBSERVATION"),
    ("0050?agm_date=2027-06-03", "AGM_REQUIRES_ORDINARY_STOCK"),
])
def test_refuse_invalid_periods_and_non_agm_subjects(client, local, tail, reason):
    response = client.get(ROOT + tail)
    assert response.status_code == 422 and response.json()["detail"] == reason
    assert "true_squeeze_index" not in response.text


def test_agm_reconciliation_retains_amendments_and_omitted_ends(tmp_path, capsys, monkeypatch):
    import json
    from scripts import verify_recall_dates as verify

    # Two starts for one company, one missing end, one emergency closure.
    rows = [
        ["2330", "台積電", "115.03.11", "", "股東常會"],
        ["2330", "台積電", "115.03.26", "115.03.31", " 股東常會 "],
        ["006208", "基金", "115.07.10", "115.07.15", "分配收益"],
    ]
    history = {"stat": "OK", "fields": notices.TWSE_FIELDS, "total": 3, "data": rows,
               "params": {"startDate": "20260101", "endDate": "20261224", "stockNo": ""}}
    agm = [["2330", "常會", "1150604", "1150406", "1150604", "1150417"],
           ["1234", "臨時會", "1150603", "1150505", "1150603", "1150404"]]
    monkeypatch.setattr(verify, "market_today", lambda: NOW.date())
    calls = []

    def fetch(url):
        calls.append(url)
        if url == verify.MEETINGS:
            return [dict(zip(verify.COLUMNS, r)) for r in agm]
        return history

    monkeypatch.setattr(verify, "_download", fetch)
    path = tmp_path / "review.json"
    args = [str(path), "--through", "2026-12-24"]
    assert verify.main(args + ["--fetch"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["matched_issuers"] == result["excluded_extraordinary"] == 1
    assert result["emergency_deferrals"] == result["unknown_ends"] == 1
    assert result["multiple_agm_starts"] == ["2330"]
    assert verify.main(args) == 0 and len(calls) == 2
    rows[1][2] = "115.03.25"
    agm[0][3] = "1150405"
    altered = {"history": history, "meetings": agm}
    result = verify.compare(altered, date(2026, 12, 24))
    assert result["closure_differences"] and result["span_differences"]
    assert result["no_matching_announcement"]
    history["params"]["stockNo"] = "2330"
    with pytest.raises(ValueError):
        verify.compare(altered, date(2026, 12, 24))
