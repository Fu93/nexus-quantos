"""The zero-candidate path is itself a dated, reproducible research result."""
from copy import deepcopy
from datetime import datetime
import json

import pytest

from api.routers import views, signals
from core import card_publication as pub, scan_review
from core.card_publication import CardSnapshot
from core.funnel_screener import FunnelCandidate

DAY = "2026-12-24"


@pytest.fixture
def reports(tmp_path, monkeypatch):
    directory = tmp_path / "reports"
    monkeypatch.setattr(views, "reports_dir", directory)
    monkeypatch.setattr(signals, "RUNTIME_ROOT", tmp_path)
    monkeypatch.setattr(signals, "DAILY_SCAN_DIR", tmp_path)
    monkeypatch.setattr(signals, "market_now", lambda: datetime(2026, 12, 24, 16))
    monkeypatch.setattr(signals, "_ml_enhanced_available", lambda: False)
    return directory


def example(code="2330", day=DAY):
    item = FunnelCandidate(
        code, "Sample", ".TW", 2120., None, 14879244, None,
        eps_latest=78.75, eps_period="2026Q3", eps_basis="ytd",
        ma20=2147.25, ma60=2281.75, factor_points=(0, 0, 4.058, 20, None),
        vol_ratio_5d=.45, rs_5d=2.029, revenue_month="2026-11", rev_yoy=63.53,
    )
    exclusions = {code: "收盤 2120 低於 MA20"}
    return dict(as_of=day, counts=[1, 1, 0, 0], requested=[code],
                excluded=scan_review.excluded_evidence({code: item}, exclusions, [code]),
                warning_count=0, minimum=40.)


def page(lang="en"):
    return views.serve_decision_dashboard(lang=lang).body.decode()


def test_dated_zero_screen_preserves_missing_points_and_portable_report(reports):
    review = example()
    snap = CardSnapshot.publish(reports, [], review=review)
    assert snap.review() == review and snap.source == b"[]"
    live = page()
    for value in [DAY, "21.9 / 100", "95/110", "Missing", "0.0 / 30", "NT$2,147.25", "2026Q3 YTD EPS",
                  "63.53%", "0.45×", "/terminal?symbol=2330&amp;lang=en"]:
        assert value in live
    assert "缺資料" in page("zh-TW")
    offline = (reports / pub.DASHBOARD).read_text(encoding="utf-8")
    assert "21.9 / 100" in offline and "href=" not in offline and "<script" not in offline
    with pytest.raises(ValueError, match="衝突"):
        snap.export(reports / pub.REVIEW)


def test_identical_empty_card_bytes_get_independent_receipts_and_evidence(reports):
    previous = CardSnapshot.publish(reports, [], review=example())
    receipt = reports / "run.json"
    previous.acknowledge(receipt, regime="caution", session=DAY)
    old = (reports / pub.REVIEW).read_bytes()
    latest = CardSnapshot.publish(reports, [], review=example("2317"))
    assert previous.source == latest.source == b"[]" and previous != latest
    with pytest.raises(ValueError, match="INVALID_SCAN_RECEIPT"):
        CardSnapshot.for_run(reports, receipt, session=DAY)
    assert previous.review() is None and "2317" in page() and "2330" not in page()
    (reports / pub.REVIEW).write_bytes(old)
    assert latest.review() is None
    assert "No candidates" in page() and "2330" not in page()
    CardSnapshot.publish(reports, [])
    assert "2317" not in (reports / pub.DASHBOARD).read_text(encoding="utf-8")
    assert CardSnapshot.read(reports).review() is None


def test_invalid_auxiliary_data_hides_only_the_review(reports):
    snap = CardSnapshot.publish(reports, [], review=example())
    path = reports / pub.REVIEW
    data = json.loads(path.read_bytes())
    data["screen"]["excluded"]["2330"]["points"][0] = 12
    path.write_text(json.dumps(data))
    assert snap.review() is None and "21.9" not in page()
    path.write_bytes(b"[null]")
    assert snap.review() is None and "No candidates" in page()


@pytest.mark.parametrize("change", [
    {"counts": [1, 0, 1, 0]}, {"counts": [1, 1, 1, 1]}, {"counts": [True, 1, 0, 0]},
    {"as_of": "2026-02-30"}, {"requested": ["<script>"]}, {"excluded": {}}, {"minimum": -1},
    {"row": {"reason": "</div>"}}, {"row": {"period": "2026Q5"}}, {"row": {"close": False}},
    {"row": {"points": [0, 0, 4, 20, 15]}}, {"row": {"points": [0, 0, 21, 20, None]}},
    {"row": {"points": [0, 0, 21, 20]}}, {"row": {"revenue_month": "2026-13"}},
    {"row": {"ma20": -1}},
])
def test_inconsistent_review_is_rejected_before_replacing_prior_snapshot(reports, change):
    prior = CardSnapshot.publish(reports, [], review=example())
    data = deepcopy(example())
    if "row" in change:
        data["excluded"]["2330"].update(change["row"])
    else:
        data.update(change)
    with pytest.raises(ValueError):
        CardSnapshot.publish(reports, [], review=data)
    assert prior._current() and prior.review() == example()


def test_provider_error_paths_never_enter_html_or_metadata(reports):
    errors = {str(1110 + i): f"量價證據不足 • /home/test/{i}/report.html?q=<script>" for i in range(10)}
    evidence = scan_review.excluded_evidence({}, errors, None)
    assert "/home" not in json.dumps(evidence)
    data = {**example(), "requested": None, "excluded": evidence, "counts": [10, 10, 0, 0], "warning_count": 2}
    CardSnapshot.publish(reports, [], review=data)
    body = page()
    assert "More exclusions" in body and "2 data warnings" in body
    assert "/home" not in body and "<script" not in body


@pytest.mark.parametrize("csv_day,screen_wins", [
    ("20261222", True), ("20261223", True), ("20261224", False),
])
def test_dated_screen_supersedes_older_or_same_date_csv(tmp_path, reports, csv_day, screen_wins):
    import asyncio
    CardSnapshot.publish(reports, [], review=example(day="2026-12-23"))
    target = tmp_path / f"daily_short_signals_{csv_day}.csv"
    target.write_text("stock_id,score,direction,short\n2330,88,NEUTRAL,0\n")
    response = asyncio.run(signals.get_signals(cached_only=True))
    assert response["status"] == "success"
    assert response["meta"]["scan_date"] == ("2026-12-23" if screen_wins else DAY)
    assert response["meta"]["is_stale"] is screen_wins
    assert response["meta"]["has_screen"] is screen_wins
    assert (response["data"] == []) is screen_wins


def test_empty_scan_before_and_after_a_new_market_close(tmp_path, reports, monkeypatch):
    (tmp_path / "daily_short_signals_20261223.csv").write_text("stock_id,close\n")
    for source in ("csv", "report"):
        if source == "report":
            CardSnapshot.publish(reports, [], review=example(day="2026-12-23"))
        for minute, stale in ((29, False), (30, True)):
            monkeypatch.setattr(signals, "market_now", lambda: datetime(2026, 12, 24, 13, minute))
            assert signals._load_latest_short_signals() == ([], "2026-12-23", stale)
