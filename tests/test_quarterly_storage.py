"""The batch importers can share a workspace with the single-issuer importer."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
from threading import Barrier

import pytest

from core import fundamentals_backfill as public, mops_fundamentals as mops, quarterly_storage as storage


@pytest.fixture
def files(tmp_path, monkeypatch):
    paths = [tmp_path / name for name in ("roe_monthly.json", "piotroski_monthly.json", "state.json")]
    for tool in (public, mops):
        monkeypatch.setattr(tool, "ROE_PATH", str(paths[0]))
        monkeypatch.setattr(tool, "FS_PATH", str(paths[1]))
    monkeypatch.setattr("core.market_time.market_today", lambda: date(2026, 12, 24))
    monkeypatch.setattr(public, "_token", lambda: pytest.fail("no credentials"))
    monkeypatch.setattr(mops, "_fetch_rows", lambda *a, **kw: pytest.fail("no network"))
    monkeypatch.delenv("QUANTOS_OFFLINE", raising=False)
    monkeypatch.delenv("QUANTOS_FROZEN_DEMO", raising=False)
    return paths


def observations(code, *args):
    return {"code": code, "roe": [("2026-11", 0.0)], "fscore": [("2026-11", 0)]}


def run(tool, files, codes=("2330",), **kwargs):
    args = (codes,) if tool is public else (codes, [(2026, 2), (2026, 3)])
    return tool.bulk_backfill(*args, resume_path=files[2], workers=1, pause=0, progress=False, **kwargs)


@pytest.mark.parametrize("tool,method", [(public, "_fetch_safe"), (mops, "_fetch_code")])
@pytest.mark.parametrize("broken", ["{", "[]", '{"x":NaN}', '{"x":1e999}', '{"x":[],"x":[]}'])
def test_invalid_snapshot_stops_before_network_and_never_changes_the_other_file(files, monkeypatch, tool, method, broken):
    files[1].write_text(broken)
    monkeypatch.setattr(tool, method, lambda *a: pytest.fail("provider started"))
    with pytest.raises(ValueError):
        run(tool, files)
    assert not files[0].exists() and not files[2].exists()
    assert files[1].read_text() == broken


@pytest.mark.parametrize("tool,method", [(public, "_fetch_safe"), (mops, "_fetch_code")])
def test_resume_checks_both_series_and_ignores_missing_data(files, monkeypatch, tool, method):
    monkeypatch.setattr(tool, method, observations)
    first = run(tool, files, dry_run=True)
    assert first["roe_added"] == first["fscore_added"] == 1
    assert not list(files[0].parent.iterdir())
    run(tool, files)
    assert run(tool, files)["todo"] == 0
    files[0].write_text("{}")
    assert run(tool, files)["roe_added"] == 1
    files[1].write_text("{}")
    assert run(tool, files)["fscore_added"] == 1
    monkeypatch.setattr(tool, method, lambda code, *a: dict(observations(code), fscore=[]))
    assert run(tool, files, ["2603"])["partial"] == 1
    monkeypatch.setattr(tool, method, observations)
    assert run(tool, files, ["2603"])["fscore_added"] == 1
    assert run(tool, files, ["2603"])["todo"] == 0


def test_select_todo_checks_cutoff_and_score_validity(files):
    r, f, _ = files
    r.write_text(json.dumps({"2330": [["2026-08", 3]], "2454": [["2026-11", 12]],
                             "2603": [["2027-03", 34]], "2317": [["2026-11", 0]]}))
    f.write_text(json.dumps({"2330": [["2026-08", 4]], "2454": [["2026-11", 99]],
                             "2603": [["2027-03", 5]], "2317": [["2026-11", 0]]}))
    assert public.select_todo(codes=["2330", "2454", "2603", "2317", "0050"],
                              roe_path=r, fs_path=f) == ["2330", "2454", "2603"]


def test_concurrent_backfills_preserve_both_issuers_and_checkpoints(files, monkeypatch):
    gate = Barrier(2, timeout=10)

    def overlap(code, *args):
        gate.wait()
        return observations(code)

    monkeypatch.setattr(public, "_fetch_safe", overlap)
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(run, public, files, [code]) for code in ("2330", "2603")]
        assert [j.result()["roe_added"] for j in jobs] == [1, 1]
    for path in files[:2]:
        assert set(storage.read_object(path)) == {"2330", "2603"}
    assert set(storage.read_object(files[2])["done"]) == {"2330", "2603"}


def test_second_file_write_failure_cannot_checkpoint_an_incomplete_pair(files, monkeypatch):
    real = storage.write_object

    def interrupted(path, data):
        if path == files[1]:
            raise OSError("disk full")
        real(path, data)

    monkeypatch.setattr(public, "_fetch_safe", observations)
    monkeypatch.setattr(storage, "write_object", interrupted)
    with pytest.raises(OSError, match="disk full"):
        run(public, files)
    assert not files[2].exists()
    monkeypatch.setattr(storage, "write_object", real)
    result = run(public, files)
    assert result["roe_added"] == 0 and result["fscore_added"] == 1
    assert run(public, files)["todo"] == 0


def test_offline_or_invalid_scope_cannot_mark_a_code_done(files, monkeypatch):
    for tool in (public, mops):
        with pytest.raises(ValueError):
            run(tool, files, flush_every=0)
        with pytest.raises(ValueError):
            run(tool, files, ["0050"])
        for flag in ("QUANTOS_OFFLINE", "QUANTOS_FROZEN_DEMO"):
            monkeypatch.setenv(flag, "1")
            with pytest.raises(ValueError, match="OFFLINE"):
                run(tool, files)
            monkeypatch.delenv(flag)
    assert not any(p.exists() for p in files)


def test_recheck_scope_after_cutoff_and_wrong_issuer(files, monkeypatch):
    monkeypatch.setattr("core.market_time.market_today", lambda: date(2026, 11, 13))
    monkeypatch.setattr(public, "_fetch_safe", lambda code, *_: {
        "code": code, "roe": [("2026-08", 10)], "fscore": [("2026-08", 6)]})
    run(public, files)
    assert run(public, files)["todo"] == 0
    monkeypatch.setattr("core.market_time.market_today", lambda: date(2026, 11, 14))
    monkeypatch.setattr(public, "_fetch_safe", lambda *args: observations("9999"))
    assert run(public, files)["errors"] == 1
    assert storage.read_object(files[0]) == {"2330": [["2026-08", 10]]}
    assert not storage.read_object(files[2])["done"]
    monkeypatch.setattr(public, "_fetch_safe", observations)
    assert run(public, files)["roe_added"] == 1


@pytest.mark.parametrize("score", [-1, 11, 1.2, True, "7"])
def test_invalid_score_does_not_publish_a_partial_batch(files, score):
    rows = [observations("2330"), dict(observations("2603"), fscore=[("2026-11", score)])]
    with pytest.raises(ValueError, match="2603"):
        storage.merge_missing(*files[:2], rows)
    assert not any(p.exists() for p in files)


def test_daily_provider_rereads_history_after_network_returns(files, monkeypatch):
    from pipelines import daily_refresh_fund as daily
    monkeypatch.setattr(daily, "ROE_PATH", str(files[0]))
    monkeypatch.setattr(daily, "FS_PATH", str(files[1]))

    def fetch(code):
        storage.merge_missing(*files[:2], [observations("2603")])
        return observations(code)

    monkeypatch.setattr(daily, "_yf_fetch", fetch)
    monkeypatch.setattr(daily, "_compute", lambda row: (row["roe"], row["fscore"]))
    assert daily._fetch_yf_codes(["2330"], 1) == (1, 1, [])
    assert set(storage.read_object(files[0])) == set(storage.read_object(files[1])) == {"2603", "2330"}
    files[1].write_text("{")
    with pytest.raises(ValueError):
        daily._load_json(files[1])
    assert files[1].read_text() == "{"
