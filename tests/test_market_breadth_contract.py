# -*- coding: utf-8 -*-
"""市場寬度契約：日期必須對齊、雙市場缺一不可、缺資料只能標不可用。

這些測試不打網路；TWSE/TPEx fetch 由 monkeypatch 提供固定回應，驗證寫入契約。
"""
import sqlite3
from types import SimpleNamespace

import pytest

from core.db_helper import db_session

from core import daily_data_chain as chain
from core import market_breadth_engine as mb


def _twse(date, adv=400, dec=500, flat=100):
    return {
        "advance": adv, "decline": dec, "flat": flat,
        "limit_up": 10, "limit_down": 1, "date": date, "error": None,
    }


def _tpex(date, adv=300, dec=350, flat=70):
    return {
        "advance": adv, "decline": dec, "flat": flat,
        "date": date, "error": None,
    }


def _counts(db, date):
    con = sqlite3.connect(db)
    try:
        return con.execute(
            "SELECT twse_advance, twse_decline, tpex_advance, tpex_decline, "
            "total_advance, total_decline, adr_pct FROM market_breadth_daily WHERE date=?",
            (date,),
        ).fetchone()
    finally:
        con.close()


def test_breadth_with_empty_tpex_writes_no_row_and_marks_unavailable(tmp_path, monkeypatch):
    db = str(tmp_path / "institutional.db")
    monkeypatch.setattr(mb, "fetch_twse_breadth", lambda d=None: _twse("2026-10-16"))
    monkeypatch.setattr(mb, "fetch_tpex_breadth", lambda d=None: {
        "advance": 0, "decline": 0, "flat": 0, "date": "2026-10-16",
        "error": "TPEX_BREADTH_EMPTY",
    })

    res = mb.sync_market_breadth(db, "2026-10-16")

    assert res["status"] == "DATA_UNAVAILABLE"
    assert res["note"] == "no_write"
    assert "TPEX_BREADTH_EMPTY" in res["error"]
    assert _counts(db, "2026-10-16") is None
    unavailable = mb.get_market_breadth_unavailable(db)
    assert "TPEX_BREADTH_EMPTY" in unavailable["2026-10-16"]["reason"]


def test_breadth_rejects_official_date_mismatch(tmp_path, monkeypatch):
    db = str(tmp_path / "institutional.db")
    monkeypatch.setattr(mb, "fetch_twse_breadth", lambda d=None: _twse("2026-10-15"))
    monkeypatch.setattr(mb, "fetch_tpex_breadth", lambda d=None: _tpex("2026-10-16"))

    res = mb.sync_market_breadth(db, "2026-10-16")

    assert res["status"] == "DATA_UNAVAILABLE"
    assert "TWSE_DATE_MISMATCH" in res["error"]
    assert _counts(db, "2026-10-16") is None


def test_breadth_writes_only_same_day_both_markets_and_clears_failure(tmp_path, monkeypatch):
    db = str(tmp_path / "institutional.db")
    con = sqlite3.connect(db)
    mb._init_breadth_db(con)
    con.execute(
        "INSERT INTO market_breadth_unavailable VALUES ('2026-10-16','TPEX_BREADTH_EMPTY','x','old')"
    )
    con.commit()
    con.close()

    monkeypatch.setattr(mb, "fetch_twse_breadth", lambda d=None: _twse("2026-10-16"))
    monkeypatch.setattr(mb, "fetch_tpex_breadth", lambda d=None: _tpex("2026-10-16"))

    res = mb.sync_market_breadth(db, "2026-10-16")

    assert res["status"] == "OK"
    assert res["date"] == "2026-10-16"
    assert res["total_advance"] == 700
    assert res["total_decline"] == 850
    assert _counts(db, "2026-10-16") == (400, 500, 300, 350, 700, 850, 45.16)
    assert mb.get_market_breadth_unavailable(db) == {}


def test_backfill_skips_failed_day_and_never_carries_previous_row(tmp_path, monkeypatch):
    db = str(tmp_path / "institutional.db")

    def twse(date=None):
        return _twse(date)

    def tpex(date=None):
        if date == "2026-10-06":
            return {"advance": 0, "decline": 0, "flat": 0, "date": date,
                    "error": "TPEX_BREADTH_EMPTY"}
        return _tpex(date, adv=300 + int(date[-1]), dec=350 + int(date[-1]), flat=70)

    monkeypatch.setattr(mb, "fetch_twse_breadth", twse)
    monkeypatch.setattr(mb, "fetch_tpex_breadth", tpex)

    stats = mb.sync_market_breadth_range(
        db, start_date="2026-10-05", end_date="2026-10-07", include_existing=True
    )

    assert stats["status"] == "DEGRADED"
    assert stats["synced"] == ["2026-10-05", "2026-10-07"]
    assert "2026-10-06" in stats["unavailable"]
    assert _counts(db, "2026-10-06") is None
    assert _counts(db, "2026-10-07")[2] == 307  # 當日 TPEx，不是 10/05 的 305
    unavailable = mb.get_market_breadth_unavailable(db)
    assert set(unavailable) == {"2026-10-06"}


def test_chain_reports_breadth_domain_error_when_source_unavailable(tmp_path, monkeypatch):
    db = str(tmp_path / "institutional.db")
    monkeypatch.setattr(mb, "fetch_twse_breadth", lambda d=None: _twse("2026-10-16"))
    monkeypatch.setattr(mb, "fetch_tpex_breadth", lambda d=None: {
        "advance": 0, "decline": 0, "flat": 0, "date": "2026-10-16",
        "error": "TPEX_BREADTH_EMPTY",
    })

    rep = chain._sync_breadth(db, "2026-10-16")

    assert rep["domain"] == "market_breadth"
    assert rep["status"] == "error"
    assert rep["latest"] is None
    assert "TPEX_BREADTH_EMPTY" in rep["error"]
    assert rep["coverage"]["pct"] == 0.0


def test_chain_reports_breadth_ok_with_counts(tmp_path, monkeypatch):
    db = str(tmp_path / "institutional.db")
    monkeypatch.setattr(mb, "fetch_twse_breadth", lambda d=None: _twse("2026-10-16"))
    monkeypatch.setattr(mb, "fetch_tpex_breadth", lambda d=None: _tpex("2026-10-16"))

    rep = chain._sync_breadth(db, "2026-10-16")

    assert rep["status"] == "ok"
    assert rep["latest"] == "2026-10-16"
    assert rep["coverage"]["pct"] == 100.0
    assert rep["details"]["totals"] == {"advance": 700, "decline": 850, "adr_pct": 45.16}
    assert rep["details"]["twse"] == {"advance": 400, "decline": 500}
    assert rep["details"]["tpex"] == {"advance": 300, "decline": 350}


DAY = "2026-10-16"


@pytest.fixture
def reports(tmp_path, monkeypatch):
    db = tmp_path / "test.db"
    args = SimpleNamespace(db=db, listed=_twse(DAY), otc=_tpex(DAY), calls=[])
    monkeypatch.setattr(mb, "fetch_twse_breadth", lambda day: args.calls.append(day) or args.listed)
    monkeypatch.setattr(mb, "fetch_tpex_breadth", lambda day: args.calls.append(day) or args.otc)
    return args


@pytest.mark.parametrize("bad", ["", True, "2026-10-17", "2026-10-16UTC", "202610-16", "2026-02-29",
                                 "20261016junk", "2026/10-16", "2100-01-01"])
def test_invalid_days_do_not_become_latest_or_touch_the_database(reports, bad):
    result = mb.sync_market_breadth(reports.db, bad)
    assert result["status"] == "DATA_UNAVAILABLE" and not reports.db.exists()
    with pytest.raises(ValueError):
        mb.sync_market_breadth_range(reports.db, start_date=bad, end_date=DAY)
    assert reports.calls == []


@pytest.mark.parametrize("change", [
    {"date": None}, {"date": "2026-10-15"}, {"error": "source error"}, {"advance": -2}, {"decline": False},
    {"flat": "0"}, {"advance": float("nan")}, {"advance": 0, "decline": 0}, {"advance": 1e12}, {"excluded": -1},
])
@pytest.mark.parametrize("board", ["listed", "otc"])
def test_incomplete_exchange_never_publishes_half_a_day(reports, board, change):
    getattr(reports, board).update(change)
    result = mb.sync_market_breadth(reports.db, DAY)
    assert result["status"] == "DATA_UNAVAILABLE" and result["risk_multiplier"] is None
    assert DAY in mb.get_market_breadth_unavailable(reports.db)
    assert mb.get_latest_market_breadth(reports.db) is None


@pytest.mark.parametrize(("up", "risk"), [(0, .4), (24, .4), (25, .7), (39, .7), (40, 1), (64, 1), (65, 1.1), (100, 1.1)])
def test_ratio_counts_only_movers_even_on_a_one_sided_market(reports, up, risk):
    reports.listed.update(advance=up, decline=100-up, flat=400, limit_up=0, limit_down=0)
    reports.otc.update(advance=up, decline=100-up, flat=600, excluded=123)
    result = mb.sync_market_breadth(reports.db, DAY)
    assert result["adr_pct"] == up and result["risk_multiplier"] == risk
    assert result["tsmc_change_pct"] is None and result["is_tsmc_camouflage"] is None
    assert dict(mb.get_latest_market_breadth(reports.db), status="OK") == result
    assert chain._sync_breadth(str(reports.db), DAY)["status"] == "ok"


def test_a_failed_recheck_keeps_the_last_good_observation_and_retries(reports):
    db = reports.db
    first = mb.sync_market_breadth(db, DAY)
    reports.otc["date"] = "2026-10-15"
    assert mb.sync_market_breadth(db, DAY)["status"] == "DATA_UNAVAILABLE"
    assert dict(mb.get_latest_market_breadth(db), status="OK") == first
    failed = chain._sync_breadth(str(db), DAY)
    assert failed["status"] == "error" and failed["details"]["totals"] is None
    reports.otc.update(date=DAY, advance=302)
    assert mb.sync_market_breadth_range(db, end_date=DAY)["synced"] == [DAY]
    assert mb.get_latest_market_breadth(db)["total_advance"] == 702
    assert not mb.get_market_breadth_unavailable(db)


@pytest.mark.parametrize("field,value", [
    ("source", None), ("tpex_flat", -1), ("total_advance", 0), ("total_decline", 50), ("adr_pct", 33.5),
    ("risk_multiplier", 1.1), ("twse_limit_up", 500), ("breadth_regime", "BREADTH_WEAK"),
    ("mega_cap", "[]"), ("mega_cap", "{}"), ("tsmc_change_pct", 0), ("is_tsmc_camouflage", 1),
])
def test_legacy_or_inconsistent_cache_requires_reimport(reports, field, value):
    db = reports.db
    mb.sync_market_breadth(db, DAY)
    with db_session(db) as conn:
        conn.execute(f"UPDATE market_breadth_daily SET {field}=?", (value,))
    assert mb.get_latest_market_breadth(db) is None
    assert mb.sync_market_breadth_range(db, end_date=DAY)["synced"] == [DAY]
    assert mb.get_latest_market_breadth(db)["source"] == mb.SOURCE


def test_chain_verifies_requested_date_even_if_a_later_report_exists(reports):
    db = reports.db
    mb.sync_market_breadth(db, DAY)
    prior = "2026-10-15"
    reports.listed.update(date=prior, advance=250)
    reports.otc.update(date=prior, advance=250)
    result = chain._sync_breadth(str(db), prior)
    assert result["latest"] == prior and result["details"]["totals"]["advance"] == 500
    assert mb.get_latest_market_breadth(db)["total_advance"] == 700
    assert mb.get_latest_market_breadth(db, "2026-10-14") is None


def test_range_invalid_inputs_cannot_overwrite_or_expand_the_window(reports):
    for params in (dict(start_date=DAY, end_date="2026-10-15"), dict(max_days=0), dict(max_days=True)):
        with pytest.raises(ValueError):
            mb.sync_market_breadth_range(reports.db, **params)
    assert reports.calls == []


def test_breadth_cli_passes_date_and_refuses_to_acknowledge_a_failed_write(reports, capsys, monkeypatch):
    import main
    from core import market_data_sync
    from functools import partial

    monkeypatch.setattr(market_data_sync, "MarketDataSync", lambda: None)
    monkeypatch.setattr(mb, "sync_market_breadth", partial(mb.sync_market_breadth, db_path=reports.db))
    monkeypatch.setattr(mb, "get_latest_market_breadth", partial(mb.get_latest_market_breadth, db_path=reports.db))
    args = SimpleNamespace(type="breadth", date=DAY)
    main.cmd_sync(args)
    assert reports.calls == [DAY, DAY]
    out = capsys.readouterr().out
    assert DAY in out and "45.16%" in out and "上櫃 上漲 300" in out
    reports.otc.update(error="TPEX_REPORT_UNAVAILABLE")
    with pytest.raises(SystemExit) as exc:
        main.cmd_sync(args)
    out = capsys.readouterr().out
    assert exc.value.code == 1 and "TPEX_REPORT_UNAVAILABLE" in out and "[OK]" not in out
    reports.otc["error"] = None
    monkeypatch.setattr(mb, "get_latest_market_breadth", lambda **k: None)
    with pytest.raises(SystemExit):
        main.cmd_sync(args)
    assert "BREADTH_READBACK_MISMATCH" in capsys.readouterr().out
