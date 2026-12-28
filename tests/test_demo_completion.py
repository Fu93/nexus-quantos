"""Verify the completed private replay and preserve the frozen published case."""
import csv
import json

import pytest

from core import frozen_prices
from core.mops_fundamentals import build_records, local_quality
from core.trading_calendar import get_trading_days
from scripts import seed_demo_snapshot as demo
from scripts.demo_filings import stage_filings


def test_replay_has_all_traded_sessions_without_holiday_or_suspension_fills(tmp_path):
    demo.stage_inputs(tmp_path, bars_only=True, complete=True)
    quotes = tmp_path / "price_cache"
    names = sorted(quotes.glob("[0-9]*.csv"))
    assert len(names) == 12
    common = {d.isoformat() for d in get_trading_days("2025-12-22", "2026-12-21")}
    assert len(common) == 241
    counts = {}
    for path in names:
        code = path.stem
        with path.open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        with (demo.SRC_SNAP_DIR / "price_cache" / path.name).open(encoding="utf-8-sig") as stream:
            n = sum(float(row["volume"]) > 0 for row in csv.DictReader(stream))
        if len(rows) > n:
            counts[code] = len(rows) - n
        days = [d.isoformat() for d in get_trading_days(rows[0]["date"], "2026-12-21")]
        if code == "0052":
            days = [d for d in days if not "2025-11-18" < d < "2025-11-26"]
        cache = json.loads((tmp_path / "data/tw_cache" / (code + "_TW.json")).read_bytes())
        assert [row["date"] for row in rows] == cache["dates"] == days
        assert set(days) >= common
        for field in ("open", "high", "low", "close", "volume"):
            assert [float(row[field]) for row in rows] == cache[field[0]]
        assert all(v > 0 and int(v) == v for v in cache["v"])
    assert counts == {"0050": 1, "0051": 40, "0052": 40, "1104": 40, "2317": 40}
    with (quotes / "TAIEX.csv").open(encoding="utf-8-sig") as stream:
        assert list(csv.DictReader(stream))[-1] == {"date": "2026-12-21", "close": "39520.69"}


def test_supplement_cannot_be_appended_to_a_different_series_or_applied_twice(tmp_path):
    original = demo.SRC_SNAP_DIR / "price_cache/2317.csv"
    with original.open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    extended = frozen_prices.completed_rows(original, rows)
    assert extended[-1]["close"] == "228.0"
    with pytest.raises(ValueError, match="Unrecognized"):
        frozen_prices.completed_rows(original, extended)
    with pytest.raises(ValueError, match="Unrecognized"):
        frozen_prices.completed_rows(original, rows[:-1])
    fake = tmp_path / original.name
    fake.write_bytes(original.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="Unrecognized"):
        frozen_prices.completed_rows(fake, rows)


def test_corrupt_supplement_is_not_published(tmp_path, monkeypatch):
    file = tmp_path / "fake.json"
    file.write_bytes(frozen_prices._SUPPLEMENT.read_bytes().replace(b"39520.69", b"39520.68"))
    monkeypatch.setattr(frozen_prices, "_SUPPLEMENT", file)
    with pytest.raises(ValueError, match="Unverified"):
        frozen_prices.completion()


def test_quarterly_evidence_and_sector_applicability(tmp_path):
    demo.stage_inputs(tmp_path, bars_only=False, complete=True)
    stage_filings(tmp_path)
    doc = frozen_prices.completion()
    filings = doc["filings"]
    assert len(filings) == 9
    for code, reports in filings.items():
        assert [r["season"] for r in reports] == [1, 2, 3]
        for r in reports:
            assert r["code"] == code and r["scope"] == "C" and r["year"] == 2026
            b = r["balance"]
            assert b["liabilities"] + b["total_equity"] == b["assets"]
            if "noncurrent_breakdown" in r:
                parts = r["noncurrent_breakdown"]
                assert parts["NoncurrentLiabilities"] == sum(parts[k] for k in (
                    "DeferredTaxLiabilities", "NoncurrentLeaseLiabilities", "OtherNoncurrentLiabilities"))
                assert b["long_term_borrowings"] == 0
    quality = local_quality(tmp_path / "data", list(filings), "2026-12-21", include_details=True)
    assert {k: v["checks"] for k, v in quality.items()} == {
        "1104": 7, "2308": 5, "2317": 3, "2330": 8, "2382": 3, "2412": 9, "2454": 4, "2603": 8}
    assert not build_records(filings["2881"])[1]
    assert not local_quality(tmp_path / "data", list(filings), "2026-11-13")
    assert filings["2881"][2]["eps_ytd"] == 8.80
    assert filings["2881"][2]["eps_quarter"] == 2.13
    assert quality["2308"]["details"]["profit"] == 23494595
    assert quality["2412"]["details"]["profit"] == 12221524


def test_linked_filings_cannot_replace_a_private_or_original_input(tmp_path):
    demo.stage_inputs(tmp_path, bars_only=False, complete=True)
    roe = tmp_path / "data/roe_monthly.json"
    before = roe.read_bytes()
    (tmp_path / "original.json").hardlink_to(roe)
    with pytest.raises(ValueError, match="private demo inputs"):
        stage_filings(tmp_path)
    assert roe.read_bytes() == before and not (tmp_path / "data/quality_filings").exists()


def test_exchange_shares_match_every_traded_bar_and_use_post_split_units():
    from scripts.audit_demo_bars import complete_series, verify_complete
    rows = complete_series()
    assert sum(map(len, rows.values())) == 3055
    by_day = {row["date"]: int(row["volume"]) for row in rows["0052"]}
    assert by_day["2025-11-17"] == 4415657 * 7
    assert by_day["2025-11-18"] == 12055630 * 7
    last = rows["2330"][-1]
    assert int(last["volume"]) == 28841692
    with pytest.raises(ValueError, match="Exchange bar mismatch"):
        verify_complete({"2330": [last]}, {"2330": {last["date"]: [0, 0, 0, 0, 28841691]}})


def test_exchange_volumes_fail_closed_on_date_gaps_and_corruption(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="Missing exchange volume"):
        frozen_prices.exchange_rows("2330", [{"date": "2026-12-20"}])
    with pytest.raises(ValueError, match="Incomplete price calendar"):
        frozen_prices.exchange_rows("2330", [])
    file = tmp_path / "shares.csv"
    file.write_bytes(frozen_prices._SHARES.read_bytes().replace(b"28841692", b"28841691"))
    monkeypatch.setattr(frozen_prices, "_SHARES", file)
    with pytest.raises(ValueError, match="Unverified STOCK_DAY"):
        frozen_prices.exchange_rows("2330", [])
