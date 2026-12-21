# -*- coding: utf-8 -*-
"""
Phase 0 guard contract:
- A production process that happens to import `unittest` must still write tw_cache.
- A process explicitly marked by pytest must still be refused.
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _run_python(code: str, extra_env=None):
    env = dict(os.environ)
    for key in ("PYTEST_CURRENT_TEST", "PYTEST_RUNNING", "TWQ_PYTEST_RUNNING"):
        env.pop(key, None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


_PRODUCTION_LIKE_WRITE = r"""
import os
import tempfile
import unittest  # noqa: F401 - the old guard treated this import as "pytest"
import core.data_router as dr

tmp = tempfile.mkdtemp(prefix="phase0-cache-")
dr.TW_CACHE_DIR = tmp
dr._DEFAULT_PROD_CACHE_DIR = os.path.abspath(tmp)

print("under_test", dr._running_under_test())
ok = dr.DataRouter().write_local_cache(
    "2330", ".TW",
    ["2026-01-02"], [10.0], [11.0], [9.0], [10.5], [1000.0],
)
print("write_ok", ok)
print("exists", os.path.exists(os.path.join(tmp, "2330_TW.json")))
"""


def test_production_process_importing_unittest_can_write_cache():
    proc = _run_python(_PRODUCTION_LIKE_WRITE)
    assert proc.returncode == 0, proc.stderr
    assert "under_test False" in proc.stdout
    assert "write_ok True" in proc.stdout
    assert "exists True" in proc.stdout


_PYTEST_MARKED_WRITE = r"""
import os
import tempfile
import core.data_router as dr

tmp = tempfile.mkdtemp(prefix="phase0-guard-")
dr.TW_CACHE_DIR = tmp
dr._DEFAULT_PROD_CACHE_DIR = os.path.abspath(tmp)

try:
    dr.DataRouter().write_local_cache(
        "2330", ".TW",
        ["2026-01-02"], [10.0], [11.0], [9.0], [10.5], [1000.0],
    )
except RuntimeError as exc:
    print("guard", str(exc))
    raise SystemExit(0)
raise SystemExit(3)
"""


def test_pytest_marked_process_is_still_refused():
    proc = _run_python(
        _PYTEST_MARKED_WRITE,
        {"PYTEST_CURRENT_TEST": "tests/test_data_write_guard.py::phase0"},
    )
    assert proc.returncode == 0, proc.stderr
    assert "TEST POLLUTION GUARD" in proc.stdout
    assert "guard" in proc.stdout


_EXPLICIT_PYTEST_ARGV = r"""
import sys
import unittest  # noqa: F401
sys.argv = ["pytest", "-q"]
from core.data_router import _running_under_test

print("under_test", _running_under_test())
"""


def test_explicit_pytest_argv_is_detected():
    proc = _run_python(_EXPLICIT_PYTEST_ARGV)
    assert proc.returncode == 0, proc.stderr
    assert "under_test True" in proc.stdout
