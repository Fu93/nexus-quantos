"""First launch must isolate local data and accurately describe skipped checks."""
from pathlib import Path
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    from core import paths
    import uvicorn

    monkeypatch.delenv("QUANTOS_API_TOKEN", raising=False)
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    monkeypatch.setattr(paths, "FROZEN_DEMO", False)
    db = tmp_path / "strategy.db"
    monkeypatch.setattr(paths, "STRATEGY_DB_PATH", db)
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda name, **args: calls.append((name, args)))
    return db, calls


def test_first_launch_has_local_bind_and_empty_schema(workspace, monkeypatch):
    import main
    from core.db_helper import db_session

    db, calls = workspace
    monkeypatch.setattr(sys, "argv", ["quantos", "serve"])
    main.main()
    assert calls == [("app:app", {"host": "127.0.0.1", "port": 8501, "reload": False})]
    with db_session(str(db), readonly=True, commit_on_exit=False) as conn:
        for table in ("trade_records", "positions", "pipeline_runs"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_public_unauthenticated_bind_refused_before_creating_account(workspace):
    import main

    db, calls = workspace
    with pytest.raises(SystemExit) as error:
        main.cmd_serve(SimpleNamespace(host="0.0.0.0"))
    assert error.value.code == 2
    assert not calls and not db.exists()


def test_existing_and_external_account_require_explicit_setup(workspace, monkeypatch):
    from core import paths
    import main

    db, calls = workspace
    db.write_bytes(b"existing ledger")
    main.cmd_serve(SimpleNamespace())
    assert db.read_bytes() == b"existing ledger"
    external = db.with_name("custom.db")
    monkeypatch.setattr(paths, "STRATEGY_DB_PATH", external)
    main.cmd_serve(SimpleNamespace())
    assert len(calls) == 2 and not external.exists()


@pytest.mark.parametrize("via_env", [False, True])
def test_offline_guard_installed_in_cli_and_reloader(workspace, monkeypatch, via_env):
    import main
    from scripts import demo_runtime

    called = []
    monkeypatch.setattr(demo_runtime, "offline_only", lambda: called.append(os.getenv("QUANTOS_OFFLINE")))
    if via_env:
        monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(sys, "argv", ["quantos", "serve", "--reload"] + ([] if via_env else ["--offline"]))
    main.main()
    assert called == ["1"]
    assert workspace[1] == [("scripts.demo_runtime:offline_app",
                             {"host": "127.0.0.1", "port": 8501, "reload": True, "factory": True})]


def test_offline_factory_installs_socket_guard_before_import(tmp_path):
    # A fresh interpreter is required because an audit hook is process-wide.
    source = Path(__file__).resolve().parents[1]
    script = """
import socket, sys, types
from scripts.demo_runtime import offline_app
sys.modules['app'] = types.SimpleNamespace(app=42)
assert offline_app() == 42
for probe in (lambda: socket.getaddrinfo('offline-only.invalid', 80),
              lambda: socket.create_connection(('127.0.0.1', 0), timeout=1)):
    try:
        probe()
    except OSError as exc:
        assert 'offline mode' in str(exc)
    else:
        raise AssertionError('offline guard inactive')
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=15, cwd=tmp_path,
                   env={**os.environ, "PYTHONPATH": str(source)})


def test_offline_web_cannot_spawn_update_jobs(tmp_path, monkeypatch):
    from api.dependencies import EventBroadcaster, ProcessTaskManager

    monkeypatch.setenv("QUANTOS_OFFLINE", "1")
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kwargs: pytest.fail("unexpected update"))
    ok, detail, path = ProcessTaskManager(EventBroadcaster()).start_task(
        "pipeline", ["test"], tmp_path / "test.log", "test")
    assert not ok and "離線" in detail and path == ""


@pytest.mark.parametrize("reason", ["DEMO_MODE", "TEST_SUITE_NOT_INSTALLED", "OFFLINE_MODE", "MISSING_PYTEST"])
def test_unavailable_local_tests_are_neither_passing_nor_failing(tmp_path, monkeypatch, reason):
    from api.routers import health

    monkeypatch.setattr(health, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(health, "FROZEN_DEMO", reason == "DEMO_MODE")
    monkeypatch.setattr(health.threading, "Thread", lambda *a, **kw: pytest.fail("launched pytest"))
    monkeypatch.setattr(health, "_TEST_CACHE", {"result": {"ok": True}, "ts": health.time.time()})
    if reason in {"OFFLINE_MODE", "MISSING_PYTEST"}:
        for name in health.FAST_TESTS:
            p = tmp_path / name
            p.parent.mkdir(exist_ok=True)
            p.touch()
    if reason == "MISSING_PYTEST":
        monkeypatch.setattr(health.importlib.util, "find_spec", lambda name: None)
    result = health._run_pytest_cached()
    assert result["reason"] == ("TEST_SUITE_NOT_INSTALLED" if reason == "MISSING_PYTEST" else reason)
    assert result["ok"] is result["last_run"] is None
    assert not result["running"] and result["total"] == 0
