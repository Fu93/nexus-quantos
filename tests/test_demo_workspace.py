"""The offline showcase must never claim or alter a regular account."""
import csv
import json
import os
import signal
from pathlib import Path

import pytest

from scripts import seed_demo_snapshot as demo
from scripts.demo_runtime import demo_environment, stage_runtime


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "data" / "quantos-demo"
    monkeypatch.setattr(demo, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(demo, "DEMO_ROOT", root)
    monkeypatch.setenv("QUANT_HOME", str(tmp_path))
    monkeypatch.setenv("QUANTOS_STRATEGY_DB_PATH", str(tmp_path / "my-account.db"))
    monkeypatch.setenv("QUANTOS_OMS_JOURNAL_PATH", str(tmp_path / "journal.jsonl"))
    return root


def test_all_private_caches_match_original_traded_sessions(workspace):
    demo.stage_inputs(workspace, bars_only=True)
    caches = sorted((workspace / "data/tw_cache").glob("*.json"))
    assert len(caches) == 12
    for cache in caches:
        csv_path = Path("price_cache") / (cache.stem.split("_")[0] + ".csv")
        series = json.loads(cache.read_text(encoding="utf-8"))
        with (demo.SRC_SNAP_DIR / csv_path).open(encoding="utf-8-sig") as f:
            expected = [row for row in csv.DictReader(f) if float(row["volume"]) > 0]
        with (workspace / csv_path).open(encoding="utf-8-sig") as f:
            assert list(csv.DictReader(f)) == expected
        assert series["dates"] == [row["date"] for row in expected]
        for field in ("open", "high", "low", "close", "volume"):
            assert series[field[0]] == [float(row[field]) for row in expected]


def test_dry_run_reuse_and_cleanup_only_owned_files(workspace):
    assert demo.seed_demo(dry_run=True)["files"]
    assert not workspace.parent.exists()
    account = workspace.parents[1]
    other = [
        account / "my-account.db", account / "journal.jsonl", account / "price_cache/2330.csv",
        account / "data/institutional.db", account / "data/results/daily_scan/notes.txt",
        account / "data/results/walkforward/notes.txt",
    ]
    for path in other:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"existing account")
    assert demo.clean_demo() == []
    meta = demo.seed_demo(bars_only=True)
    assert "price_cache/2330.csv" in meta["manifest"]
    assert not any(name.endswith(".db") for name in meta["manifest"])
    assert demo.seed_demo(bars_only=True) == meta
    with pytest.raises(demo.DemoError, match="different type"):
        demo.seed_demo()
    assert demo.MARKER in demo.clean_demo(dry_run=True)
    assert (workspace / demo.MARKER).exists()
    assert demo.clean_demo()
    assert not workspace.exists()
    assert all(p.read_bytes() == b"existing account" for p in other)
    env = demo_environment(workspace)
    assert env["QUANTOS_STRATEGY_DB_PATH"] == str(workspace / "strategy.db")
    assert not env["QUANTOS_OMS_JOURNAL_PATH"]
    assert os.environ["QUANT_HOME"] == str(account)


@pytest.mark.parametrize("change", ["changed", "added", "directory", "missing", "marker", "link"])
def test_unsafe_cleanup_is_refused_before_any_unlink(workspace, change):
    demo.seed_demo(bars_only=True)
    owned = workspace / "price_cache/2330.csv"
    if change == "changed":
        owned.write_text("mine")
    elif change == "added":
        (workspace / "notes").write_text("mine")
    elif change == "directory":
        (workspace / "unrelated").mkdir()
    elif change == "missing":
        owned.unlink()
    elif change == "marker":
        (workspace / demo.MARKER).unlink()
    elif change == "link":
        (workspace / "link").symlink_to(owned)
    before = {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}
    with pytest.raises(demo.DemoError):
        demo.clean_demo()
    with pytest.raises(demo.DemoError):
        demo.seed_demo(bars_only=True)
    assert all(path.read_bytes() == data for path, data in before.items())


def test_untrusted_destination_or_manifest(workspace):
    other = workspace.parents[1] / "account"
    other.mkdir()
    note = other / "notes"
    note.write_text("preserve")
    workspace.parent.mkdir()
    workspace.symlink_to(other, target_is_directory=True)
    with pytest.raises(demo.DemoError):
        demo.seed_demo(bars_only=True)
    workspace.unlink()
    demo.seed_demo(bars_only=True)
    marker = workspace / demo.MARKER
    meta = json.loads(marker.read_text(encoding="utf-8"))
    meta["manifest"]["../../account/notes"] = "unowned"
    marker.write_text(json.dumps(meta))
    with pytest.raises(demo.DemoError):
        demo.clean_demo()
    assert note.read_text() == "preserve"


def test_failed_build_is_never_published(workspace, monkeypatch):
    def fail(root, codes):
        assert Path.cwd() == root
        assert os.environ["QUANTOS_STRATEGY_DB_PATH"] == str(root / "strategy.db")
        assert not os.environ["QUANTOS_OMS_JOURNAL_PATH"]
        raise demo.DemoError("intentional failure")

    monkeypatch.setattr(demo, "_compute_real_demo_artifacts", fail)
    cwd = Path.cwd()
    with pytest.raises(demo.DemoError, match="intentional"):
        demo.seed_demo()
    assert Path.cwd() == cwd
    assert not workspace.exists() and not list(workspace.parent.iterdir())
    assert os.environ["QUANTOS_STRATEGY_DB_PATH"].endswith("my-account.db")


def test_disposable_runtime_has_no_host_reports_or_data(workspace):
    stage_runtime(workspace, web=True)
    assert (workspace / "core/paths.py").is_file()
    for name in ("data", "strategy.db", "reports", ".env", "price_cache", "frontend/app"):
        assert not (workspace / name).exists()


def test_sector_reference_is_shared_and_missing_values_refused():
    from core.data_loader import TWSE_INDUSTRY_CODE_MAP
    from core.sector_engine import OFFICIAL_SECTOR_NAMES
    from taiwan_strategy.facade import scan_market

    assert TWSE_INDUSTRY_CODE_MAP is OFFICIAL_SECTOR_NAMES
    assert "航運" in TWSE_INDUSTRY_CODE_MAP["15"]
    assert "金融" in TWSE_INDUSTRY_CODE_MAP["17"]
    assert "水泥" in TWSE_INDUSTRY_CODE_MAP["01"]
    with pytest.raises(ValueError, match="2603"):
        scan_market(as_of_date="2026-12-21", stock_ids=["2603"], offline=True,
                    stock_reference=({"2603": "長榮"}, {}))


@pytest.mark.parametrize("stop_signal", [signal.SIGINT, signal.SIGTERM])
def test_server_shutdown_preserves_session_until_child_exits(workspace, monkeypatch, stop_signal):
    # Simulate the OS callback without signalling pytest or opening a TCP port.
    from scripts import demo_runtime

    root = workspace.parents[1]
    index = root / "frontend/dist/index.html"
    index.parent.mkdir(parents=True)
    index.touch()
    events = []
    original = signal.getsignal(stop_signal)

    def prepare(session, bars_only):
        session.mkdir()
        return {"as_of_date": "2026-12-22"}

    class Server:
        def __init__(self, args, *, cwd, env, start_new_session):
            self.session = cwd
            assert env["QUANT_HOME"] == str(cwd)
            assert start_new_session == (os.name == "posix")

        def __enter__(self):
            events.append(self.session)
            return self

        def wait(self):
            signal.getsignal(stop_signal)(stop_signal, None)
            assert self.session.is_dir()
            return -signal.SIGTERM

        def terminate(self):
            events.append("stop")

        def __exit__(self, *args):
            assert self.session.is_dir()
            events.append("closed")

    monkeypatch.setattr(demo, "_prepare", prepare)
    monkeypatch.setattr(demo_runtime, "stage_runtime", lambda root, web: None)
    monkeypatch.setattr(demo.subprocess, "Popen", Server)
    assert demo.serve_demo("127.0.0.1", 8501) == 0
    assert signal.getsignal(stop_signal) == original
    assert not events[0].exists()
    assert events[-1] == "closed"
    if os.name == "posix" or stop_signal == signal.SIGTERM:
        assert events[1] == "stop"


def test_private_copy_matches_exchange_share_units_and_is_idempotent(workspace):
    import hashlib
    from core.db_helper import db_session

    original = demo.SRC_SNAP_DIR / "institutional_demo.db"
    before = hashlib.sha256(original.read_bytes()).hexdigest()
    demo.stage_inputs(workspace, bars_only=False)
    demo._quotes_in_shares(workspace)
    with db_session(workspace / "data/institutional.db", readonly=True) as db:
        balances = dict(db.execute(
            "SELECT code, volume FROM daily_quotes WHERE code IN ('2330','6488','5483','8299','3105')"
        ))
        assert balances == {
            "2330": 23_705_444, "6488": 10_825_229, "5483": 3_620_047,
            "8299": 4_326_968, "3105": 71_719_777,
        }
        assert db.execute("SELECT count(*) FROM daily_quotes WHERE typeof(volume)='integer'").fetchone()[0] == 6203
    assert hashlib.sha256(original.read_bytes()).hexdigest() == before


def test_unrecognized_or_changed_copy_cannot_be_converted(workspace):
    from core.db_helper import db_session

    demo.stage_inputs(workspace, bars_only=False)
    archive = workspace / "data/institutional.db"
    with db_session(archive) as db:
        db.execute("UPDATE daily_quotes SET volume=44 WHERE code='6488'")
    with pytest.raises(demo.DemoError, match="Unrecognized snapshot"):
        demo._quotes_in_shares(workspace)
    with pytest.raises(demo.DemoError, match="empty destination"):
        demo.stage_inputs(workspace, bars_only=False)
    with db_session(archive, readonly=True) as db:
        assert db.execute("SELECT volume FROM daily_quotes WHERE code='6488'").fetchone()[0] == 44
