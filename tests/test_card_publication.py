"""A completed scan remains authoritative even when the optional chart build fails."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from api.routers import charts, views
from core import card_publication as pub
from core.card_publication import CardSnapshot


def row(status="ON-HOLD", code="2330"):
    return {
        "code": code, "board": ".TW", "close": 2195, "name": "台積電", "alpha_score": 78.2,
        "data_date": "2026-12-21", "track_type": status,
        "decision_card": {"price": 2195, "confidence": 78.2, "direction": "NEUTRAL",
                          "raw_data": {"plan_status": status, "execution_masked": True}},
    }


@pytest.fixture
def reports(tmp_path, monkeypatch):
    folder = tmp_path / "reports"
    folder.mkdir()
    monkeypatch.setattr(views, "reports_dir", folder)
    monkeypatch.setattr(charts, "REPO_ROOT", tmp_path)
    return folder


def render(folder, data=None):
    result = CardSnapshot.publish(folder, data or [row()])
    extra = [{**r, "chart_png_b64": "payload", "more": True} for r in result.cards]
    result.write_views(extra, "<html>Verified report</html>")
    return result


def page(lang="zh-TW"):
    response = views.serve_decision_dashboard(lang)
    assert response.headers["Cache-Control"] == "no-store"
    return response.body.decode("utf-8")


def test_verified_publication_serves_matching_views_without_embedded_images(reports):
    report = render(reports)
    assert "Verified report" in page()
    rows = charts._load_terminal_data()
    assert rows[0]["more"] and rows[0]["chart_png_b64"] == ""
    assert report.cards == [row()]
    rows[0]["decision_card"]["price"] = 1
    assert report.cards == [row()]


@pytest.mark.parametrize("state", ["DEFENSIVE", "BLOCKED", "ON-HOLD", "VOID_CANCELLED"])
def test_same_day_same_price_different_risk_state_suppresses_a_stale_view(reports, state):
    previous = render(reports, [row("ACTIVE")])
    source = [row(state)]
    CardSnapshot.publish(reports, source)
    assert charts._load_terminal_data() == source
    assert "Verified report" not in page() and state in page()
    assert previous.derived(pub.DASHBOARD) is None
    with pytest.raises(ValueError, match="SUPERSEDED"):
        previous.write_views(previous.cards, "Late success")
    assert "Late success" not in page()


def test_complete_empty_scan_does_not_reuse_old_rankings(reports):
    render(reports)
    CardSnapshot.publish(reports, [])
    assert charts._load_terminal_data() == []
    assert "本次掃描沒有" in page() and "Verified report" not in page()
    assert "No candidates" in page("en")
    (reports / pub.SOURCE).unlink()
    assert "No verified scan" in page("en") and charts._load_terminal_data() == []


@pytest.mark.parametrize("broken", ["{no", "null", "{}", "[null]", '[{"code":"2330","close":NaN}]',
                                    '[{"code":"2330","price":1e400}]', '[{"code":"0050"},{"code":"0050"}]'])
def test_unreadable_source_never_exposes_even_valid_earlier_outputs(reports, broken):
    render(reports)
    (reports / pub.SOURCE).write_text(broken, encoding="utf-8")
    assert charts._load_terminal_data() == [] and "No verified scan" in page("en")


def test_malformed_or_mismatched_view_artifacts_do_not_replace_source(reports):
    render(reports)
    (reports / pub.DASHBOARD).write_text("Unfinished page", encoding="utf-8")
    (reports / pub.ENRICHED).write_text(json.dumps([row("ACTIVE")]), encoding="utf-8")
    assert "Unfinished page" not in page() and charts._load_terminal_data() == [row()]
    render(reports)
    (reports / pub.MANIFEST).write_text("{", encoding="utf-8")
    assert charts._load_terminal_data() == [row()] and "Verified report" not in page()


def test_summary_escapes_display_name_and_missing_data_not_reported_as_zero(reports):
    source = {**row(), "name": "Acme & <Ticker>", "close": None}
    CardSnapshot.publish(reports, [source])
    body = page("en")
    assert "Acme &amp; &lt;Ticker&gt;" in body and "<Ticker>" not in body
    assert "<td>—</td>" in body and "terminal?symbol=2330&amp;lang=en" in body


def test_atomic_write_failure_keeps_previous_snapshot_and_cleans_temporary_files(monkeypatch, reports):
    previous = render(reports)
    initial = set(reports.iterdir())

    def interrupted(*args):
        raise OSError("disk unavailable")

    monkeypatch.setattr(pub.os, "replace", interrupted)
    with pytest.raises(OSError, match="disk unavailable"):
        CardSnapshot.publish(reports, [])
    assert CardSnapshot.read(reports) == previous
    assert set(reports.iterdir()) == initial and "Verified report" in page()


def test_crash_after_first_replacement_cannot_activate_unfinished_artifacts(reports, monkeypatch):
    render(reports)
    newer = CardSnapshot.publish(reports, [row("BLOCKED")])
    write = pub._atomic

    def interrupt(path, content):
        if path.name == pub.DASHBOARD:
            raise OSError("render failed")
        write(path, content)

    monkeypatch.setattr(pub, "_atomic", interrupt)
    with pytest.raises(OSError):
        newer.write_views(newer.cards, "Unfinished")
    assert charts._load_terminal_data() == newer.cards and "BLOCKED" in page()


def test_render_rejects_lost_rows_changed_prices_and_unmasked_targets(reports):
    source = CardSnapshot.publish(reports, [row(), row(code="2317")])
    for rows in ([], source.cards[1:], source.cards[::-1]):
        with pytest.raises(ValueError):
            source.write_views(rows, "<html>Partial</html>")
    for key, altered in (("track_type", "ACTIVE"), ("close", 2190), ("board", ".TWO"), ("data_date", "2026-12-22")):
        changed = source.cards
        changed[0][key] = altered
        with pytest.raises(ValueError, match="CARD_MISMATCH"):
            source.write_views(changed, "Incorrect")
    for field, value in (("entry_range", [100, 200]), ("stop_loss", 500), ("staged_entry", {"enabled": True})):
        modified = source.cards
        modified[0]["decision_card"][field] = value
        with pytest.raises(ValueError, match="CARD_MISMATCH"):
            source.write_views(modified, "<html>Unmasked</html>")
    assert "Incorrect" not in page() and not (reports / pub.MANIFEST).exists()


@pytest.mark.parametrize("changed", [{"board": ".TWO"}, {"latest_date": "2026-12-18"}, {"latest_close": 9999}])
def test_build_cannot_attach_a_different_market_to_the_original_report(monkeypatch, reports, changed):
    from tools import build_decision_dashboard as builder

    snapshot = CardSnapshot.publish(reports, [row()])
    data = dict(closes=[2195], latest_date="2026-12-21", latest_close=2195, board=".TW")
    monkeypatch.setattr(builder.DataProvider, "get_kline", lambda *a, **k: SimpleNamespace(**{**data, **changed}))
    monkeypatch.setattr(builder.DataProvider, "get_latest_market_date", lambda: "2026-12-21")
    with pytest.raises(ValueError, match="INCOMPLETE_CARD_RENDER"):
        builder.build_snapshot(snapshot)
    assert charts._load_terminal_data() == snapshot.cards
    assert not (reports / pub.ENRICHED).exists()


def test_compile_waits_for_success_preserves_input_and_has_no_html_for_empty_scan(monkeypatch, reports):
    from tools import build_decision_dashboard as builder

    monkeypatch.setattr(builder, "DATA_PATH", str(reports / pub.SOURCE))
    assert not builder.main()
    CardSnapshot.publish(reports, [])
    assert not builder.main()
    original = row()
    snapshot = CardSnapshot.publish(reports, [deepcopy(original)])
    monkeypatch.setattr(builder, "enrich_cards_with_kline", lambda cards, **kw: [{**cards[0], "extra": 1}])
    monkeypatch.setattr(builder, "generate_html", lambda cards: "<html>Finished</html>")
    assert builder.main()
    assert "Finished" in page() and charts._load_terminal_data()[0]["extra"] == 1
    assert snapshot.cards == [original]


def test_incremental_publication_serializes_concurrent_reads_and_preserves_exports(reports):
    from concurrent.futures import ThreadPoolExecutor

    original = render(reports)
    codes = [str(7000+i) for i in range(12)]
    with ThreadPoolExecutor(max_workers=6) as workers:
        list(workers.map(lambda c: CardSnapshot.publish(reports, [row(code=c)], merge=True), codes))
    latest = CardSnapshot.read(reports)
    assert sorted(r["code"] for r in latest.cards) == ["2330", *codes]
    assert latest.derived(pub.DASHBOARD) is None
    html = (reports / pub.DASHBOARD).read_text(encoding="utf-8")
    assert "Verified report" not in html and all(c in html for c in codes) and "/terminal?" not in html
    out = reports / "報告 匯出/資料.json"
    latest.export(out)
    assert out.read_bytes() == latest.source
    with pytest.raises(ValueError, match="SUPERSEDED"):
        original.export(out)
    assert out.read_bytes() == latest.source
    for reserved in (pub.ENRICHED, pub.DASHBOARD, pub.MANIFEST, ".cards.lock"):
        with pytest.raises(ValueError, match="衝突"):
            latest.export(reports / reserved)


def test_merge_preserves_unreadable_existing_file_and_verified_html(reports):
    render(reports)
    source = reports / pub.SOURCE
    html = (reports / pub.DASHBOARD).read_bytes()
    for text in ("[", 'null', '[{"code":"2454"}]'):
        source.write_text(text)
        with pytest.raises(ValueError):
            CardSnapshot.publish(reports, [row()], merge=True)
        assert source.read_text() == text and (reports / pub.DASHBOARD).read_bytes() == html


def test_direct_view_and_enriched_file_cannot_look_active_after_an_empty_scan(reports):
    render(reports, [row("ACTIVE")])
    snapshot = CardSnapshot.publish(reports, [])
    assert not snapshot.refresh_views()
    assert (reports / pub.ENRICHED).read_bytes() == b"[]"
    html = (reports / pub.DASHBOARD).read_text(encoding="utf-8")
    assert "本次掃描沒有" in html and "Verified report" not in html


def test_summary_links_only_to_a_matching_chart_and_respects_language(reports):
    render(reports)
    for lang in ("zh-TW", "en"):
        body = views.serve_decision_dashboard(lang, summary=True).body.decode()
        assert f'href="/decision?symbol=2330&amp;lang={lang}"' in body
        assert "Verified report" not in body and "unavailable" not in body and "尚未就緒" not in body
    (reports / pub.DASHBOARD).write_text("stale report")
    body = views.serve_decision_dashboard("en", summary=True).body.decode()
    assert "unavailable" in body and "decision?symbol" not in body and "/terminal?symbol=2330" in body
    offline = pub.scan_summary([row()], lang="en", portable=True, chart_available=True)
    assert "href=" not in offline
