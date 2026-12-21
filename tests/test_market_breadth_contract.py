# -*- coding: utf-8 -*-
"""市場寬度契約：日期必須對齊、雙市場缺一不可、缺資料只能標不可用。

這些測試不打網路；TWSE/TPEx fetch 由 monkeypatch 提供固定回應，驗證寫入契約。
"""
import sqlite3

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
