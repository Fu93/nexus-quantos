"""TWSE ex-dates are a read-only companion to the original price-return ledger."""
import hashlib
import json
import shutil
from collections import Counter, defaultdict
from decimal import Decimal
from types import SimpleNamespace

import pytest

from scripts import audit_distributions as audit
from scripts import holdout_sources as sources


def payload():
    return {
        "stat": "OK", "strDate": "20220101", "endDate": "20221231",
        "fields": ["資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價", "權值+息值", "權/息"],
        "data": [
            ["111年06月29日", "1773", "勝一", "208.00", "164.00", "44.000000", "權息"],
            ["111年06月29日", "1234", "A", "1,060.00", "1,058.76", "1.237645", "息"],
            ["111年06月30日", "1234", "A", "10.00", "10.01", "-0.012345", "權"],
            ["111年06月29日", "0050", "ETF", "100.00", "99.00", "1.000000", "息"],
        ],
    }


def test_rate_is_not_the_rounded_price_difference_or_subscription_value():
    data = payload()
    original = json.dumps(data)
    rows = sources.distribution_rows(data, 2022)
    assert [(r["symbol"], r["ex_date"], r["kind"], r["cash_per_share_twd"]) for r in rows] == [
        ("1234", "2022-06-29", "cash", "1.237645"),
        ("1773", "2022-06-29", "mixed", ""),
        ("1234", "2022-06-30", "rights", ""),
    ]
    assert json.dumps(data) == original
    assert sources.distribution_dates(2025) == ("20250101", "20251128")


@pytest.mark.parametrize(("column", "bad"), [
    (0, "111年02月30日"), (0, "110年06月29日"), (0, "2022-06-29"), (1, "1234 "),
    (2, None), (3, "1,,060"), (4, "1,058.52"), (5, "NaN"), (5, "--"), (5, "1e0"), (6, "未知"),
])
def test_bad_reference_rows_are_rejected(column, bad):
    d = payload()
    d["data"][1][column] = bad
    with pytest.raises(ValueError):
        sources.distribution_rows(d, 2022)


@pytest.mark.parametrize("year", [2014, 2026, 2022.0, True, "2022", "../2022"])
def test_cannot_leave_annual_source_window(year):
    with pytest.raises(ValueError):
        sources.distribution_dates(year)


def test_unknown_year_end_and_duplicate_keys_are_not_silently_clipped():
    data = payload()
    data["data"].append(data["data"][0])
    with pytest.raises(ValueError, match="Duplicate"):
        sources.distribution_rows(data, 2022)
    data = payload()
    data["strDate"] = "20250101"
    data["endDate"] = "20251128"
    data["data"] = [data["data"][1]]
    data["data"][0][0] = "114年11月29日"
    with pytest.raises(ValueError, match="out-of-range"):
        sources.distribution_rows(data, 2025)
    data["endDate"] = "20251231"
    with pytest.raises(ValueError, match="Invalid TWSE"):
        sources.distribution_rows(data, 2025)


@pytest.mark.parametrize("bad", [[], {"stat": "failed"}, {"data": []}, {"fields": ["other"]}, {"data": [None]}])
def test_partial_responses_are_not_accepted(bad):
    data = {**payload(), **bad} if isinstance(bad, dict) else bad
    with pytest.raises(ValueError if isinstance(bad, dict) else TypeError):
        sources.distribution_rows(data, 2022)


def test_public_cache_requires_explicit_fetch_and_validates_before_writing(tmp_path, monkeypatch):
    calls = []
    bodies = iter([{"stat": "OK", "data": []}, payload()])

    def get(url, **kwargs):
        calls.append((url, kwargs))
        body = json.dumps(next(bodies)).encode()
        return SimpleNamespace(content=body, json=lambda: json.loads(body), raise_for_status=lambda: None)

    monkeypatch.setattr(sources.requests, "get", get)
    offline = sources.PublicCache(tmp_path)
    with pytest.raises(FileNotFoundError, match="audit_distributions"):
        offline.distributions(2022)
    assert not calls
    with pytest.raises(ValueError):
        sources.PublicCache(tmp_path, fetch=True).distributions(2022)
    assert not list(tmp_path.iterdir())
    fetched = sources.PublicCache(tmp_path, fetch=True).distributions(2022)
    assert fetched == offline.distributions(2022) and len(calls) == 2
    assert calls[1][0] == sources.TWT49U
    assert calls[1][1]["params"] == {"startDate": "20220101", "endDate": "20221231", "response": "json"}


def sale(day, n=20, entry=24, signal=23, symbol="1234"):
    return {"year": "2022", "rule": "primary", "symbol": symbol, "signal_date": f"2022-06-{signal}",
            "entry_date": f"2022-06-{entry}", "exit_date": f"2022-06-{day}", "shares": str(n)}


def test_prior_inventory_after_partial_sale_and_exit_on_the_ex_date():
    events = sources.distribution_rows(payload(), 2022)
    sales = [sale(28, 40), sale(29, 30), sale(30, 30)]
    before = json.dumps(sales)
    rows = audit.crossings(sales, events)
    assert rows == audit.crossings(sales[::-1], events[::-1])
    assert json.dumps(sales) == before
    assert [(x["entry_shares"], x["prior_shares"], x["gross_claim_twd"]) for x in rows] == [
        ("100", "60", "74.258700"), ("100", "30", ""),
    ]
    assert audit.summary(rows)["primary"]["gross_cash_only_twd"] == "74.258700"


def test_buying_on_or_after_the_ex_date_does_not_create_a_claim():
    cash = sources.distribution_rows(payload(), 2022)[0]
    for entry in (29, 30):
        row, = audit.crossings([sale(30, entry=entry)], [cash])
        assert (row["timing"], row["prior_shares"], row["gross_claim_twd"]) == (
            "before_or_at_entry", "0", "0.000000",
        )
    assert audit.crossings([sale(28), sale(30, entry=30, signal=29)], [cash]) == []
    assert audit.crossings([sale(29, symbol="1773")], [cash]) == []


def test_missing_cash_mixed_amounts_and_double_counting_fail_closed():
    cash, mixed, _ = sources.distribution_rows(payload(), 2022)
    for events in [[cash, cash], [dict(mixed, cash_per_share_twd="44.000000")],
                   [dict(cash, cash_per_share_twd="")], [dict(cash, cash_per_share_twd="0.000000")]]:
        with pytest.raises(ValueError):
            audit.crossings([sale(30)], events)
    for leg in (sale(22), sale(29, -4), sale(30, entry=23)):
        with pytest.raises(ValueError):
            audit.crossings([leg], [cash])

def test_published_exposure_against_each_previous_close():
    result = audit.check()
    events = audit.read(audit.DOCS / audit.CSV)
    assert sum(r["ordinary_rows"] for r in result["windows"]) == 8998
    assert sum(r["member_rows"] for r in result["windows"]) == 1126
    assert sum(r["outside_clock"] for r in result["windows"]) == 13
    assert len(events) == 118
    assert len({(r["symbol"], r["ex_date"]) for r in events}) == 60

    # Independent path: apply each opening and partial sale to the daily
    # inventory in time order. Read it before processing today's trades.
    changes = defaultdict(Counter)
    for f in audit.read(audit.DOCS / "site/holdout_fills.csv"):
        changes[f["rule"], f["entry_date"]][f["symbol"]] += int(f["shares"])
        changes[f["rule"], f["exit_date"]][f["symbol"]] -= int(f["shares"])
    by_day = defaultdict(list)
    for r in events:
        by_day[r["rule"], r["ex_date"]].append(r)
    previous = defaultdict(Counter)
    matched = 0
    closes = {(r["rule"], r["date"]): r for r in audit.read(audit.DOCS / "site/holdout_daily.csv")}
    # An announced ex-date can fall between sessions. Observe the preceding
    # inventory without creating a trading day or assuming an opening price.
    assert by_day.keys() - closes.keys() == {("rolling", "2024-07-24")}
    for k in sorted(closes.keys() | by_day.keys()):
        positions = previous[k[0]]
        for event in by_day[k]:
            assert int(event["prior_shares"]) == positions[event["symbol"]]
            matched += 1
        if k not in closes:
            assert not changes[k] and positions["1503"] == 2319
            continue
        close = closes[k]
        positions.update(changes[k])
        assert all(n >= 0 for n in positions.values())
        assert sum(q > 0 for q in positions.values()) == int(close["holdings"])
    assert matched == len(events) and all(not any(p.values()) for p in previous.values())

    primary = [r for r in events if r["rule"] == "primary"]
    held = [r for r in primary if r["timing"] == "held"]
    assert len(held) == 27 and len(primary) == 36
    assert sum(Decimal(r["gross_claim_twd"]) for r in held if r["kind"] == "cash") == Decimal("489177.912460")
    assert all(r["entry_date"] == r["ex_date"] for r in primary if r["timing"] != "held")
    mixed, = [r for r in held if r["symbol"] == "1773"]
    assert mixed["prior_shares"] == "3455" and mixed["gross_claim_twd"] == ""


def test_changed_published_exposure_is_detected_even_with_updated_digest(tmp_path):
    shutil.copytree(audit.DOCS / "site", tmp_path / "site",
                    ignore=lambda path, names: [n for n in names if not n.startswith("holdout")])
    original = (audit.DOCS / audit.CSV).read_bytes()
    changed = original.replace(b",3455,3455,mixed,", b",3455,3454,mixed,", 1)
    assert changed != original
    (tmp_path / audit.CSV).write_bytes(changed)
    manifest = json.loads((audit.DOCS / audit.MANIFEST).read_bytes())
    manifest["events_sha256"] = hashlib.sha256(changed).hexdigest()
    (tmp_path / audit.MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Distribution mismatch"):
        audit.check(tmp_path)


def test_event_cannot_be_invented_or_dropped_by_moving_the_clock():
    # The official date is retained even if the index never opened on it.
    event = {"ex_date": "2022-06-26", "symbol": "1234", "kind": "cash", "cash_per_share_twd": "1.000000"}
    item, = audit.crossings([sale(27)], [event])
    assert item["ex_date"] == "2022-06-26" and item["gross_claim_twd"] == "20.000000"
    assert audit.crossings([sale(24)], [event]) == []


def test_source_revision_is_detected_even_when_no_fill_changes(monkeypatch, tmp_path):
    saved = json.loads((audit.DOCS / audit.MANIFEST).read_bytes())
    csv_bytes = (audit.DOCS / audit.CSV).read_bytes()
    saved["windows"][-1]["normalized_sha256"] = "0" * 64
    monkeypatch.setattr(audit, "build", lambda *args: (csv_bytes, saved))
    with pytest.raises(ValueError, match="inputs"):
        audit.check(cache=tmp_path)
