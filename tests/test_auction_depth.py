"""Issuer and time holdouts for conditional five-level liquidity."""
import csv
from datetime import date
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from scripts import audit_auction_depth as depth

SITE = Path(__file__).parents[1] / "docs/site/auction"


@pytest.mark.parametrize("first,later,folder", [
    ("2026-12-24", "2026-12-30", "second"),
    ("2026-12-29", "2026-12-29", "second"),
    ("2026-12-30", "2026-12-29", "second"),
    ("2026-12-29", "2026-12-30", "./first"),
])
def test_invalid_session_plan_stops_before_any_download(monkeypatch, first, later, folder):
    monkeypatch.setattr(sys, "argv", ["audit", "market", "first", "--through", "2026-12-24",
                                      "--session", first, "--later", later, folder, "--capture"])
    monkeypatch.setattr(depth, "capture", lambda *args: pytest.fail("Invalid capture plan"))
    with pytest.raises(ValueError, match="increasing sessions"):
        depth.main()


def test_only_dated_closing_quotes_count_toward_the_time_holdout():
    session = date(2026, 12, 29)
    quote = dict(c="2330", ch="2330.tw", ex="tse", d="20261229", t="13:30:00")
    doc = dict(rtcode="0000", queryTime=dict(sysDate="20261229", sysTime="13:45:00"), msgArray=[quote])
    assert depth.closing_batch(doc, session) == "20261229 13:45:00"
    with pytest.raises(ValueError, match="post-close"):
        depth.closing_batch(dict(doc, queryTime=dict(sysDate="20261229", sysTime="13:04:00")), session)
    for change in (dict(d="20261228"), dict(t="12:30:00"), dict(ex="otc"), dict(ch="1101.tw")):
        with pytest.raises(ValueError, match="closing session"):
            depth.closing_batch(dict(doc, msgArray=[dict(quote, **change)]), session)
    delayed = dict(doc, queryTime=dict(sysDate="20261230", sysTime="04:15:00"),
                   msgArray=[dict(quote, t="13:33:00")])
    assert depth.closing_batch(delayed, session) == "20261230 04:15:00"
    with pytest.raises(ValueError):
        depth.closing_batch(delayed, date(2026, 12, 30))


def test_delayed_close_completes_roster_but_stays_out_of_regular_close(tmp_path, monkeypatch):
    codes = [str(i) for i in range(1101, 1121)]
    market = {s: dict(board="TSE", kind="STOCK", price=40, volume=100_000) for s in codes}
    monkeypatch.setattr(depth.board, "dates", lambda *args: range(20))
    monkeypatch.setattr(depth.board, "session", lambda _: {"items": market})
    book = SimpleNamespace(bids=[(40., 50)], asks=[(40.05, 50)])
    monkeypatch.setattr(depth.RealtimeOrderBookEngine, "parse_mis_data", lambda self, row: book)
    monkeypatch.setattr(depth, "auction_risk", lambda bars: (4_000_000, .02))
    rows = [dict(c=c, ch=c + ".tw", ex="tse", d="20261230",
                 t="13:33:00" if c == codes[0] else "13:30:00") for c in codes]
    (tmp_path / "0").write_text(json.dumps(dict(
        rtcode="0000", queryTime=dict(sysDate="20261230", sysTime="13:45:00"), msgArray=rows)))
    observed = []
    report = depth.audit(tmp_path, date(2026, 12, 24), date(2026, 12, 30), observations=observed)
    assert report["roster"] == len(codes) and report["excluded"] == {"unusable_book": 1}
    assert {r["symbol"] for r in observed} == set(codes[1:])


def test_capture_resumes_only_matching_batches_and_rejects_silent_partial_responses(tmp_path, monkeypatch):
    through, session = date(2026, 12, 24), date(2026, 12, 30)
    codes = [str(i) for i in range(1101, 1162)]
    items = {code: dict(board="TSE", kind="STOCK") for code in codes}
    monkeypatch.setattr(depth.board, "offline", lambda: False)
    monkeypatch.setattr(depth.board, "session", lambda _: {"items": items})
    monkeypatch.setattr(depth.time, "sleep", lambda _: None)
    calls = []

    def batch(codes):
        return dict(rtcode="0000", queryTime=dict(sysDate="20261230", sysTime="13:45:00"),
                    msgArray=[dict(c=code, ch=code + ".tw", ex="tse", d="20261230", t="13:30:00")
                              for code in codes])

    def interrupted(url, **kwargs):
        calls.append(url)
        if len(calls) == 2:
            raise ConnectionError("connection interrupted")
        return batch(codes[:60])

    monkeypatch.setattr(depth.board, "download", interrupted)
    with pytest.raises(ConnectionError):
        depth.capture(tmp_path, through, session)
    first = (tmp_path / "0").read_bytes()
    assert not (tmp_path / "60").exists()
    with pytest.raises(ValueError, match="requested securities"):
        depth.capture(tmp_path, through, session)
    assert len(calls) == 3 and calls[1] == calls[2] and not (tmp_path / "60").exists()

    monkeypatch.setattr(depth.board, "download", lambda *a, **kw: batch(codes[60:]))
    depth.capture(tmp_path, through, session)
    assert first == (tmp_path / "0").read_bytes() and json.loads((tmp_path / "60").read_bytes()) == batch(codes[60:])
    monkeypatch.setattr(depth.board, "download", lambda *a, **kw: pytest.fail("Redownloaded a complete session"))
    depth.capture(tmp_path, through, session)
    with pytest.raises(ValueError, match="closing session"):
        depth.capture(tmp_path, through, date(2026, 12, 29))
    (tmp_path / "unrelated.txt").write_text("preserve")
    with pytest.raises(ValueError, match="dedicated"):
        depth.capture(tmp_path, through, session)
    assert (tmp_path / "unrelated.txt").read_text() == "preserve"


def test_median_and_model_use_training_only_and_stay_frozen_on_later_books():
    samples = [(str(i), 5, 2., 20. if depth.held_out(str(i)) else 3.) for i in range(80)]
    first = depth.evaluate(samples)
    assert first["training_median_bp"] == {5: 3.}
    assert first["median"]["mae_bp"] == first["fitted"]["mae_bp"] == 17.
    after = [(s, size, x, y if depth.held_out(s) else 150.) for s, size, x, y in samples]
    assert depth.evaluate(after, json.loads(json.dumps(first))) == first
    assert depth.evaluate(after)["fitted_scale"] != first["fitted_scale"]
    with pytest.raises(ValueError, match="Missing training median"):
        depth.evaluate([(s, 10, x, y) for s, _, x, y in after], first)
    with pytest.raises(ValueError, match="calibration dates"):
        depth.audit(None, date(2026, 12, 24), date(2026, 12, 29),
                    calibration={"session": "2026-12-29", "through": "2026-12-24"})


def test_shallow_books_remain_in_coverage_and_out_of_conditional_errors():
    rows = [dict(symbol=str(i), lots=n, side=side, observed_bp=None if i % 2 and n == 50 else 2., unit_bp=1.)
            for i in range(80) for n in depth.LOTS for side in ("bid", "ask")]
    result = depth.report_samples(rows)
    stats = result["depth"][50]
    assert stats["sides"] == 160 and stats["fillable"] == stats["unfilled"] == 80
    assert stats["unfilled_pct"] == 50
    assert result["by_lot"][50]["count"] + stats["test_unfilled"] == stats["test_sides"]
    with pytest.raises(ValueError, match="Duplicate"):
        depth.report_samples(rows + [rows[-1]])
    with pytest.raises(ValueError, match="Missing depth"):
        depth.report_samples(rows[1:])
    rows[0]["observed_bp"] = None
    with pytest.raises(ValueError, match="Larger order"):
        depth.report_samples(rows)


def test_published_depth_and_bilingual_projection_rebuild_from_observations():
    data = json.loads((SITE / "depth.json").read_text())
    raw = (SITE / "depth-samples.csv").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == data["samples_sha256"]
    samples = {}
    for row in csv.DictReader(raw.decode().splitlines()):
        row["lots"] = int(row["lots"])
        row["unit_bp"] = float(row["unit_bp"])
        row["observed_bp"] = float(row["observed_bp"]) if row["observed_bp"] else None
        samples.setdefault(row["session"], []).append(row)
    sessions = [data, *data["subsequent"]]
    assert len(sessions) >= 2
    assert [r["session"] for r in sessions] == sorted(samples)
    for i, report in enumerate(sessions):
        assert report["through"] < report["session"] and report["calibration_session"] == data["session"]
        rows = samples[report["session"]]
        assert len(rows) == 2 * len(depth.LOTS) * (report["roster"] - sum(report["excluded"].values()))
        rebuilt = depth.report_samples(rows, data if i else None)
        for key, value in json.loads(json.dumps(rebuilt)).items():
            assert value == report[key]
    public = (SITE / "depth.js").read_text().removeprefix("window.QUANTOS_DEPTH = ").removesuffix(";\n")
    assert json.loads(public) == depth.presentation(data)


def test_depth_tables_and_both_readmes_track_the_published_sessions():
    data = json.loads((SITE / "depth.json").read_text())
    sessions = [data, *data["subsequent"]]
    root = SITE.parents[2]
    article = (root / "docs/VALIDATION_RESULTS.md").read_text(encoding="utf-8")
    for report in sessions:
        date_label = report["session"]
        book = report["depth"]["50"]
        assert (f"| {date_label} | {book['sides']//2:,} | {book['fillable']:,} / {book['sides']:,} | "
                f"{book['unfilled_pct']:.2f}% | {report['test_issuers']:,} | {report['test_samples']:,} |") in article
        errors = " | ".join(f"{report[k]['mae_bp']:.2f} / {report[k]['rmse_bp']:.2f}"
                            for k in ("zero", "unit", "fitted", "median"))
        assert f"| {date_label} | {errors} |" in article
    for filename in ("README.md", "README.zh-TW.md"):
        text = (root / filename).read_text(encoding="utf-8")
        line = next(s for s in text.splitlines() if "VALIDATION_RESULTS.md#how-deep-are-the-displayed-books" in s)
        for report in (sessions[0], sessions[-1]):
            assert f"{report['depth']['50']['unfilled_pct']:.2f}%" in line
