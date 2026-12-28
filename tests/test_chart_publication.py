"""Every chart receipt addresses a single, verified PNG and HTML publication."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin
import pytest

from api.services import chart_publication as service
from api.routers import charts


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    from app import app
    from core import chart_engine

    monkeypatch.setattr(charts, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(service, "market_now", lambda: datetime(2026, 12, 22, 16))

    class Renderer:
        calls = 0
        fail = None

        def __init__(self, output_dir):
            self.folder = Path(output_dir)

        def generate_chart(self, code, *, days, dark, lang, output_filename, html_filename):
            Renderer.calls += 1
            if self.fail == "missing":
                return None
            if self.fail == "wrong":
                return self.folder / "other.png"
            path = self.folder / output_filename
            info = PngImagePlugin.PngInfo()
            info.add_text("QuantOS", json.dumps({"data_date": "2026-12-22", "bars": days,
                                                "trade_plan": {"revision": Renderer.calls}}))
            image = Image.new("RGB", (64, 64), "black" if dark else "white")
            image.save(path, pnginfo=info)
            if self.fail == "html":
                raise OSError("Stopped between outputs")
            if self.fail == "partial":
                return path
            html = self.folder / html_filename
            html.write_text(f"<html>{code} {lang} {Renderer.calls} LightweightCharts.createChart</html>")
            if self.fail == "short":
                html.write_text("<html>")
            if self.fail == "png":
                path.write_text("broken")
            return str(path)

    monkeypatch.setattr(chart_engine, "InstitutionalChartEngine", Renderer)
    return TestClient(app), Renderer, tmp_path


META = "/api/terminal/chart/2330?days=90&dark=true&lang=en&format=meta"


def test_files_are_pinned_across_refresh_and_never_cross_request_boundaries(endpoint):
    client, renderer, root = endpoint
    first = client.get(META).json()
    assert first["available"] and first["bars"] == 90
    for key in ("png_url", "html_url"):
        assert f"generation={first['generation']}" in first[key]
        assert client.get(first[key]).status_code == 200
    assert client.get(META).json() == first and renderer.calls == 1
    new = client.get(META + "&refresh=true").json()
    assert new["generation"] != first["generation"] and new["trade_plan"] == {"revision": 2}
    assert "2330 en 1 " in client.get(first["html_url"]).text
    assert "2330 en 2 " in client.get(new["html_url"]).text
    for wrong in ("2330", "en&", "days=90", "dark=true"):
        substitute = {"2330": "2603", "en&": "zh-TW&", "days=90": "days=120", "dark=true": "dark=false"}[wrong]
        assert client.get(first["png_url"].replace(wrong, substitute, 1)).status_code == 404
    assert client.get(new["html_url"] + "&refresh=true").status_code == 400
    assert client.get(META + "&generation=unknown").status_code == 404
    assert client.get(META.replace("format=meta", "format=bad")).status_code == 400
    assert renderer.calls == 2


@pytest.mark.parametrize("failure", ["missing", "wrong", "partial", "html", "short", "png"])
def test_failed_refresh_never_serves_previous_html_or_partial_png(endpoint, failure):
    client, renderer, root = endpoint
    old = client.get(META).json()
    renderer.fail = failure
    response = client.get(META.replace("format=meta", "format=html&refresh=true"))
    assert response.status_code == 404
    assert not client.get(META + "&refresh=true").json()["available"]
    assert client.get(old["html_url"]).status_code == 200
    cache = service.ChartCache(root, "2330", 90, True, "en")
    assert len(list(cache.base.iterdir())) == 1


@pytest.mark.parametrize("filename", ["core/indicators.py", "pipelines/harmonic.py", "pipelines/patterns.py",
                                     "price_cache/2330.csv", "data/institutional.db-wal", "data/market_data.db",
                                     "data/tw_cache/TWII_index.json", "data/tw_cache/2330_TW.json"])
def test_local_change_invalidates_the_unpinned_view(endpoint, filename):
    client, renderer, root = endpoint
    observed = client.get(META).json()
    path = root / filename
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("corrected")
    revision = client.get(META).json()
    assert observed["generation"] != revision["generation"]
    assert client.get(META).json() == revision and renderer.calls == 2
    assert client.get(observed["png_url"]).status_code == 200


def test_local_change_during_an_unpinned_lookup_and_cache_expiry(endpoint, monkeypatch):
    client, renderer, root = endpoint
    first = client.get(META).json()
    cache = service.ChartCache(root, "2330", 90, True, "en")
    receipt = cache.lookup().folder / "receipt.json"
    now = receipt.stat().st_mtime
    monkeypatch.setattr(service.time, "time", lambda: now + service._MAX_AGE)
    assert cache.lookup() is None and cache.lookup(first["generation"]) is not None
    monkeypatch.setattr(service.time, "time", lambda: now + 1)
    assert cache.lookup() is not None
    monkeypatch.setattr(service, "market_now", lambda: datetime(2026, 12, 23, 10))
    assert cache.lookup() is None


@pytest.mark.parametrize("change", ["png", "html", "receipt", "linked"])
def test_tampering_either_file_invalidates_the_entire_pair(endpoint, change):
    client, renderer, root = endpoint
    old = client.get(META).json()
    pair = service.ChartCache(root, "2330", 90, True, "en").lookup()
    if change == "linked":
        original = pair.png.rename(root / "untouched.png")
        pair.png.symlink_to(original)
    else:
        target = pair.folder / "receipt.json" if change == "receipt" else getattr(pair, change)
        target.write_text("damaged")
    for key in ("png_url", "html_url"):
        assert client.get(old[key]).status_code == 404
    assert client.get(META).json()["generation"] != old["generation"] and renderer.calls == 2


def test_one_cold_render_under_load_and_pruning_keeps_unrelated_work(endpoint):
    client, renderer, root = endpoint
    with ThreadPoolExecutor(max_workers=6) as pool:
        pairs = list(pool.map(lambda _: charts._chart_pair("2330"), range(10)))
    assert renderer.calls == 1 and len({p.generation for p in pairs}) == 1
    cache = service.ChartCache(root, "2330", 120, False, "zh-TW")
    other = cache.base.parent / "my-chart.html"
    other.write_text("manual")
    note = pairs[0].folder / "notes.txt"
    note.write_text("notes")
    changed = charts._chart_pair("2330", refresh=True)
    changed.png.write_text("changed")
    fresh = charts._chart_pair("2330", refresh=True)
    cache._prune(keep=0)
    assert not fresh.folder.exists()
    assert other.read_text() == "manual" and note.read_text() == "notes"
    assert changed.png.read_text() == "changed"


def test_untrusted_destination_and_parameters(tmp_path):
    for bad in (("../bad", 30, "en"), ("2330", 0, "en"), ("2330", 30, "other")):
        with pytest.raises(ValueError):
            service.ChartCache(tmp_path, bad[0], bad[1], False, bad[2])
    (tmp_path / "other").mkdir()
    (tmp_path / "reports").symlink_to(tmp_path / "other", target_is_directory=True)
    with pytest.raises(ValueError):
        service.ChartCache(tmp_path, "2330", 120, True, "en")
    assert not list((tmp_path / "other").iterdir())


def test_empty_read_only_sqlite_wal_does_not_rerender(endpoint):
    client, renderer, root = endpoint
    first = client.get(META).json()
    wal = root / "data" / "market_data.db-wal"
    wal.parent.mkdir()
    wal.touch()
    assert client.get(META).json() == first
    wal.unlink()
    wal.touch()
    assert client.get(META).json() == first
    wal.write_bytes(b"changed")
    second = client.get(META).json()
    assert second["generation"] != first["generation"]
    assert client.get(META).json() == second
    wal.write_bytes(b"")
    assert client.get(META).json()["generation"] != second["generation"]
    assert renderer.calls == 3


def test_lost_publication_cannot_resurrect_old_files_and_malformed_receipts_are_skipped(endpoint):
    client, renderer, root = endpoint
    cache = service.ChartCache(root, "2330", 90, True, "en")
    old = client.get(META).json()
    first = cache.lookup(old["generation"])
    client.get(META + "&refresh=true")
    latest = cache.lookup()
    latest.png.unlink()
    latest.html.unlink()
    assert cache.lookup() is None
    assert cache.lookup(old["generation"]) == first
    (latest.folder / "receipt.json").write_text("bad")
    cache._prune(keep=0)
    assert latest.folder.is_dir()
    assert not first.folder.exists()
