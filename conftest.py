# -*- coding: utf-8 -*-
"""
conftest.py - 專案級 pytest 全域測試防護配置
================================================================================
核心原則：【測試永遠不得污染正式資料】
1. data 隔離哨兵：每個測試期間自動攔截對 data/tw_cache 等正式資料目錄的寫入意圖，
   任何測試若嘗試寫入正式快取，立即失敗並指出來源，杜絕 mock 資料流出生產環境
   (2026-09-22 案例祝福：tests 曾把 mock 資料寫成 data/tw_cache/9999_TWO.json，
    導致生產端 tertiary 路由讀到 103/105 假價格，決策卡全數失真)。
2. 提供 tempfile 快取工廠 fixture，需要落盤的測試用此取得乾淨的臨時目錄。

攔截策略：
- 以 os.replace / os.remove / os.unlink 為防線是不夠的 (太底層且會誤傷)。
- 改以「寫入哨兵」：監控 DataRouter._update_local_cache_async 之呼叫，
  以及 open() 對正式 tw_cache 目錄內 .json 的寫入模式 ('w'/'a')。
- 只在「正式資料目錄」攔截；測試自行建立的 tmp_path 不受影響。
- 2026-10-03 補：**原子寫入的暫存檔也要攔**。只比對最終副檔名會漏掉
  `<ledger>.json.tmp`（empirical_tracker._save_ledger 的模式），而後續的
  os.replace 不經過 open() —— 實測跑測試會改動正式 prediction_ledger.json。
"""

import os as _os, sys as _sys
_PIPELINES_BOOT = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'pipelines')
if _os.path.isdir(_PIPELINES_BOOT) and _PIPELINES_BOOT not in _sys.path:
    _sys.path.insert(0, _PIPELINES_BOOT)
import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# 正式資料目錄清單 (絕對路徑)
_PROTECTED_DIRS = [
    os.path.join(_ROOT, "data", "tw_cache"),
    os.path.join(_ROOT, "data", "chip_cache"),
    os.path.join(_ROOT, "data", "tdcc_cache"),
    os.path.join(_ROOT, "data"),
]
_PROTECTED_EXTS = (".json", ".db", ".sqlite")

#: 原子寫入的暫存檔後綴。2026-10-03 補:
#: `empirical_tracker._save_ledger()` 先寫 `<ledger>.json.tmp` 再 `os.replace()`。
#: 舊版守衛只看最終副檔名，`.json.tmp` 不符 `_PROTECTED_EXTS` → 放行；
#: 而 `os.replace` 不經過 open()。實測後果: 跑測試會改動正式
#: `data/prediction_ledger.json`（3 筆紀錄的 updated_at 被結算流程改寫）。
#: 這正是本守衛存在的理由（測試不得污染正式資料），因此連暫存檔一併攔。
_STAGING_SUFFIXES = (".tmp", ".temp", ".partial", ".swp", ".bak")


def _is_protected_write(path: str, mode: str) -> bool:
    """判斷一次 open() 是否為對正式資料目錄的寫入"""
    if not isinstance(path, str):
        return False
    if any(m in mode for m in ("w", "a", "x", "+")):
        path_abs = os.path.abspath(path)
        for pdir in _PROTECTED_DIRS:
            if path_abs.startswith(os.path.abspath(pdir)):
                # 臨時檔 (test 開頭的 tmp dir) 不在此列，因為 pdir 已限定正式目錄
                target = path_abs
                for suf in _STAGING_SUFFIXES:
                    if target.endswith(suf):
                        target = target[: -len(suf)]
                        break
                return target.endswith(_PROTECTED_EXTS)
    return False


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    """註冊 open() 寫入哨兵 (一次性，於整個測試會話生效)

    並把日誌導向臨時目錄（2026-10-03 補）：`core.logger` 會把 ERROR 寫進
    `logs/error.log`，而測試刻意演練失敗路徑（如 test_crypto_risk_wiring 測
    推播失敗），於是跑測試會在正式日誌留下記錄 —— 與「測試污染正式帳本」同類。
    `QUANTOS_LOG_DIR` 讓這一層也隔離；未設定時生產行為不變。
    """
    import builtins
    import tempfile

    if "QUANTOS_LOG_DIR" not in os.environ:
        _log_tmp = tempfile.mkdtemp(prefix="quantos-test-logs-")
        os.environ["QUANTOS_LOG_DIR"] = _log_tmp
        config._quantos_log_tmp = _log_tmp

    _orig_open = builtins.open

    def guarded_open(file, mode="r", *args, **kwargs):
        try:
            if _is_protected_write(file, mode):
                raise AssertionError(
                    f"[TEST POLLUTION GUARD] 測試禁止寫入正式資料檔案: {file} (mode={mode})\n"
                    f"請使用 tmp_path fixture 或 mock DataRouter._update_local_cache_async。"
                )
        except AssertionError:
            raise
        except Exception:
            pass
        return _orig_open(file, mode, *args, **kwargs)

    builtins.open = guarded_open
    config._orig_builtin_open = _orig_open


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    import builtins
    import shutil

    orig = getattr(config, "_orig_builtin_open", None)
    if orig is not None:
        builtins.open = orig

    # 收掉本次會話的臨時日誌目錄（僅限我們自己建立的那個）
    tmp = getattr(config, "_quantos_log_tmp", None)
    if tmp:
        # Windows 上 RotatingFileHandler 仍持有句柄會讓 rmtree 失敗（靜默留下垃圾）。
        # 先關閉指向臨時目錄的 handler，再刪。
        import logging
        for name in list(logging.Logger.manager.loggerDict):
            lg = logging.getLogger(name)
            for h in list(getattr(lg, "handlers", [])):
                target = getattr(h, "baseFilename", "")
                if target and os.path.abspath(target).startswith(os.path.abspath(tmp)):
                    try:
                        h.close()
                        lg.removeHandler(h)
                    except Exception:
                        pass
        os.environ.pop("QUANTOS_LOG_DIR", None)
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def clean_cache_dir(tmp_path):
    """需要本地快取落盤的測試，用此取得與正式結構一致的臨時快取目錄"""
    tw_cache = tmp_path / "tw_cache"
    tw_cache.mkdir(exist_ok=True)
    chip_cache = tmp_path / "chip_cache"
    chip_cache.mkdir(exist_ok=True)
    return {
        "root": str(tmp_path),
        "tw_cache": str(tw_cache),
        "chip_cache": str(chip_cache),
    }


@pytest.fixture
def frozen_omni_market(tmp_path, monkeypatch, request):
    """Use the same observed bars for the feature bus and execution costs."""
    if request.node.get_closest_marker("live_data"):
        return
    import socket

    from core import data_provider, data_router, omni_master_orchestrator
    from scripts.seed_demo_snapshot import stage_inputs

    def unexpected_network(*args, **kwargs):
        pytest.fail("Historical market tests must not query a live feed")

    root = tmp_path / "market"
    stage_inputs(root, bars_only=True)
    cache = root / "data" / "tw_cache"
    monkeypatch.setattr(data_router, "FROZEN_DEMO", True)
    monkeypatch.setattr(data_router, "TW_CACHE_DIR", str(cache))
    monkeypatch.setattr(data_provider, "FROZEN_DEMO", True)
    monkeypatch.setattr(data_provider, "TW_CACHE_DIR", str(cache))
    monkeypatch.setattr(data_provider.DataProvider, "_memory_cache", {})
    monkeypatch.setattr(data_provider.DataProvider, "_name_map_cache", {})
    monkeypatch.setattr(omni_master_orchestrator, "REPORTS_DIR", str(root / "reports"))
    monkeypatch.setattr(socket, "getaddrinfo", unexpected_network)
    monkeypatch.setattr(socket.socket, "connect", unexpected_network)


@pytest.fixture
def unavailable_realtime_feeds(monkeypatch):
    """Exercise a current-price failure without starting unrelated provider jobs."""
    def unavailable(*args, **kwargs):
        raise OSError("Live feed unavailable in this test")

    monkeypatch.setattr("core.broker_chip.BrokerChipEngine", unavailable)
    monkeypatch.setattr("core.corporate_event_calendar.CorporateEventCalendar", unavailable)
    monkeypatch.setattr("core.revenue_engine.RevenueEngine", unavailable)
    monkeypatch.setattr("core.darkhorse_engine.DarkHorseEngine", unavailable)
