"""On-demand fixtures for synchronous Chromium acceptance tests."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit
from urllib.request import urlopen

import pytest


@pytest.fixture(autouse=True)
def offline_reports(request, monkeypatch):
    """Avoid spawning automatic report downloads in offline test runs."""
    if request.node.get_closest_marker("live_data") is None:
        monkeypatch.setenv("QUANTOS_OFFLINE", "1")


@pytest.fixture(scope="module")
def paper_origin(tmp_path_factory):
    """One isolated server per test module. No production files or inherited accounts."""
    from scripts.demo_runtime import demo_environment, stage_runtime

    temp = tmp_path_factory.mktemp("browser")
    session = temp / "session"
    root = Path(__file__).resolve().parents[1]
    # Seed in a clean interpreter. Imported engine singletons in the pytest
    # process may already point at another test's home or the source checkout.
    env = {k: os.environ[k] for k in (
        "PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "LD_LIBRARY_PATH", "VIRTUAL_ENV",
    ) if k in os.environ}
    env.update({
        "HOME": str(temp), "USERPROFILE": str(temp), "PYTHONUTF8": "1",
        "PYTHONPATH": str(root), "PYTHONDONTWRITEBYTECODE": "1",
        "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
    })
    subprocess.run(
        [sys.executable, "-c", (
            "import sys\n"
            "from pathlib import Path\n"
            "from scripts.demo_runtime import offline_only\n"
            "from scripts.seed_demo_snapshot import _prepare\n"
            "offline_only()\n"
            "_prepare(Path(sys.argv[1]), bars_only=False)\n"
        ), str(session)],
        check=True, cwd=temp, env=env, timeout=120,
    )
    stage_runtime(session, web=True)
    log = temp / "uvicorn.log"
    with log.open("wb") as output, subprocess.Popen(
        [sys.executable, "main.py", "serve", "--host", "127.0.0.1", "--port", "0"],
        cwd=session, env={**env, **demo_environment(session)}, stdout=output, stderr=subprocess.STDOUT,
    ) as proc:
        try:
            deadline = time.monotonic() + 60
            while proc.poll() is None and time.monotonic() < deadline:
                # Let the OS reserve a port, including under pytest-xdist.
                match = re.search(r"Uvicorn running on (http://127\.0\.0\.1:\d+)", log.read_text(errors="replace"))
                if match:
                    origin = match.group(1)
                    break
                time.sleep(0.05)
            else:
                pytest.fail(log.read_text(errors="replace")[-1600:])
            with urlopen(origin + "/api/terminal/account", timeout=20) as response:
                initial = json.load(response)
            assert initial["frozen_demo"] is True and initial["simulation"] is True
            assert initial["cash_balance_twd"] == 10_000_000 and initial["positions"] == {}
            yield origin
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    trace = log.read_text(errors="replace")
    assert "leaked shared_memory" not in trace
    assert "External lookups are disabled" not in trace
    assert "Exception in ASGI application" not in trace


@pytest.fixture(scope="module")
def chromium_browser():
    from playwright.sync_api import sync_playwright

    executable = shutil.which("google-chrome") or shutil.which("chromium")
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(executable_path=executable, headless=True)
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def expected_http_errors():
    """Explicit negative cases still have to assert their response body and UI state."""
    return set()


@pytest.fixture
def desk(paper_origin, chromium_browser, expected_http_errors):
    """Independent storage and page error checks. Block requests off the test origin."""
    errors = []
    context = chromium_browser.new_context(
        base_url=paper_origin, viewport={"width": 1440, "height": 960}, locale="zh-TW",
        timezone_id="Asia/Taipei", service_workers="block",
    )

    def only_local(route):
        url = urlsplit(route.request.url)
        if url.scheme in ("http", "https") and url.netloc != urlsplit(paper_origin).netloc:
            errors.append(f"External request to {url.hostname}")
            route.abort()
        else:
            route.continue_()

    def http_error(response):
        key = (response.status, urlsplit(response.url).path)
        if response.status >= 400 and key not in expected_http_errors:
            errors.append(f"{key[0]} {key[1]}")

    def console_error(msg):
        if msg.type != "error":
            return
        path = urlsplit(msg.location.get("url", "")).path
        for code, expected_path in expected_http_errors:
            if path == expected_path and msg.text.startswith(
                f"Failed to load resource: the server responded with a status of {code} "
            ):
                return
        errors.append(f"{path} {msg.text[:300]}")

    def observe(page):
        page.set_default_timeout(15_000)
        page.on("pageerror", lambda exc: errors.append(exc.stack or str(exc)))
        page.on("response", http_error)
        page.on("console", console_error)

    context.route("**/*", only_local)
    context.on("page", observe)
    try:
        yield context.new_page()
    finally:
        context.close()
    assert not errors, errors


@pytest.fixture
def observed_terminal_prices(frozen_omni_market, monkeypatch, tmp_path):
    """Use dated bars in a private tree, even if the developer has no local market cache."""
    from api.routers import charts
    from core import broker_chip, data_provider, lakehouse_manager as lh

    root = tmp_path / "market"
    cache = root / "data/tw_cache"
    for file in (Path(__file__).parent / "fixtures/settled_market").glob("*.json"):
        shutil.copyfile(file, cache / file.name)
    monkeypatch.setattr(data_provider, "FROZEN_DEMO", True)
    monkeypatch.setattr(data_provider, "TW_CACHE_DIR", str(cache))
    monkeypatch.setattr(data_provider, "DATA_DIR", str(root / "data"))
    monkeypatch.setattr(data_provider.DataProvider, "_memory_cache", {})
    monkeypatch.setattr(data_provider.DataProvider, "_name_map_cache", {})
    monkeypatch.setattr(broker_chip, "DATA_DIR", root / "data")
    monkeypatch.setattr(broker_chip, "FROZEN_DEMO", True)
    monkeypatch.setattr(charts, "REPO_ROOT", root)
    monkeypatch.setattr(lh.LakehouseManager, "is_healthy", lambda self: False)
    return cache
