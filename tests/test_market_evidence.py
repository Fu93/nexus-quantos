"""Offline evidence must agree across the publication, trading day and issuer."""
from contextlib import closing
import csv
import json
from pathlib import Path
import sqlite3
from zipfile import ZipFile

import pytest

from scripts import audit_market_evidence as audit


@pytest.mark.parametrize("venue, shares", [("ESB", 100), ("ESB", 99), ("OTC", 100)])
def test_publication_must_match_the_daily_report(tmp_path, monkeypatch, venue, shares):
    monkeypatch.setattr(audit.board, "root", lambda: tmp_path)
    db = tmp_path / "audit.db"
    day = "2026-12-24"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE branch_share_publications(trade_date,code,venue,volume)")
        conn.execute("INSERT INTO branch_share_publications VALUES (?, '1260', ?, ?)", (day, venue, shares))
    with ZipFile(tmp_path / "history-v1.zip", "w") as out:
        out.writestr("1260", json.dumps({day: ["ESB", 2, 2, 2, 2, 100]}))
    if (venue, shares) == ("ESB", 100):
        assert audit.check_publications(db, [day]) == 1
    else:
        with pytest.raises(ValueError, match="Publication mismatch"):
            audit.check_publications(db, [day])


def test_transfers_and_overlapping_sources_only_count_once(tmp_path, monkeypatch):
    days = ["2026-12-24", "2026-12-23", "2026-12-22", "2026-12-21"]
    items = {"1234": {"board": "TSE", "kind": "STOCK", "name": "Issuer"}}
    bars = [{"date": d, "price": 1, "board": "TSE" if i < 3 else "ESB"} for i, d in enumerate(days)]
    monkeypatch.setattr(audit.history, "history", lambda *a, **kw: {
        "verified": 4, "bars": bars[:3], "previous": bars[3:]})
    monkeypatch.setattr(audit, "check_publications", lambda db, days: 1)
    monkeypatch.setattr(audit.branches, "_read_day", lambda db, d: (
        {"1234": 30} if d in (days[0], days[3]) else {}, {"1234"} if d == days[3] else set()))

    def reports(code, data, occupied):
        assert occupied == {days[0], days[3]}
        return [bars[1]]

    monkeypatch.setattr(audit.names, "reports", reports)
    output = tmp_path / "branches.csv"
    result = audit.check_branches(days, items, Path(__file__), output)
    assert result["all"] == dict(symbols=1, priced=4, rankings=1, disclosed=0, named=1, shares=1, missing=1, complete=0)
    with output.open(encoding="utf-8-sig") as stream:
        assert next(csv.DictReader(stream))["missing_dates"] == days[2]


def test_archive_must_match_pinned_release_before_unpacking(tmp_path):
    sample = tmp_path / "archive.zip"
    with ZipFile(sample, "w") as out:
        out.writestr("summary", "{}")
    with pytest.raises(ValueError, match="Unverified archive"):
        audit.check_archive([], sample)


@pytest.mark.parametrize("venue", ["TSE", "OTC"])
def test_regular_share_reports_cover_gaps_and_take_precedence(tmp_path, monkeypatch, venue):
    days = ["2026-12-24", "2026-12-23", "2026-12-22"]
    items = {"1234": {"board": venue, "kind": "STOCK", "name": "Issuer"}}
    bars = [{"date": d, "price": 50, "board": venue} for d in days]
    monkeypatch.setattr(audit.history, "history", lambda *a, **kw: {"verified": 3, "bars": bars, "previous": []})
    monkeypatch.setattr(audit, "check_publications", lambda db, days: 2)
    monkeypatch.setattr(audit.branches, "_read_day", lambda db, d: (
        {"1234": 30 if d == days[0] else 0} if d in days[:2] else {}, {"1234"} if d in days[:2] else set()))

    def reports(code, data, occupied):
        assert occupied == set(days[:2])
        return [bars[2]]

    monkeypatch.setattr(audit.names, "reports", reports)
    output = tmp_path / "branches.csv"
    result = audit.check_branches(days, items, Path(__file__), output)
    for key in ("all", "STOCK", venue + "-STOCK"):
        assert result[key] == dict(symbols=1, priced=3, rankings=0, disclosed=0, named=1, shares=2, missing=0, complete=1)
    with output.open(encoding="utf-8-sig") as stream:
        row = next(csv.DictReader(stream))
        assert (row["regular_shares"], row["esb_shares"], row["missing_dates"]) == ("2", "0", "")


def test_disclosure_is_a_separate_source_and_archives_cannot_double_count(tmp_path, monkeypatch):
    day = "2026-12-24"
    items = {"1234": {"board": "TSE", "kind": "ETF", "name": "Fund"}}
    bars = [{"date": day, "price": 50, "board": "TSE"}]
    monkeypatch.setattr(audit.history, "history", lambda *a, **kw: {"verified": 1, "bars": bars, "previous": []})
    monkeypatch.setattr(audit, "check_publications", lambda *args: 0)
    monkeypatch.setattr(audit.branches, "_read_day", lambda db, d: ({"1234": 0}, set()))
    monkeypatch.setattr(audit.names, "reports", lambda code, data, occupied: [] if day in occupied else bars)
    data = audit.check_branches([day], items, Path(__file__), tmp_path / "ok.csv")
    assert data["all"] == dict(symbols=1, priced=1, rankings=0, disclosed=1, named=0, shares=0, missing=0, complete=1)
    monkeypatch.setattr(audit.names, "reports", lambda *args: bars)
    with pytest.raises(ValueError, match="Overlapping"):
        audit.check_branches([day], items, Path(__file__), tmp_path / "overlap.csv")


def test_published_sources_form_a_partition_by_venue_and_kind():
    root = Path(__file__).parents[1] / "docs"
    report = json.loads((root / "market-audit.json").read_text())
    coverage = report["coverage"]
    for key, row in coverage.items():
        assert sum(row[x] for x in ("rankings", "disclosed", "named", "shares", "missing")) == row["priced"]
        if "-" not in key:
            venues = [v for k, v in coverage.items() if "-" in k and (key == "all" or k.endswith("-" + key))]
            for field in row:
                assert sum(v[field] for v in venues) == row[field]
    for path in (root / "MARKET_WORKSPACE.md", root / "MARKET_WORKSPACE.zh-TW.md"):
        text = path.read_text()
        row = coverage["all"]
        values = ("priced", "rankings", "disclosed", "named", "shares", "missing")
        assert " | ".join(f'**{row[k]:,}**' for k in values) in text
        assert f'{row["priced"] - row["missing"]:,}' in text
