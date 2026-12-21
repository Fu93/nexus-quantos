# -*- coding: utf-8 -*-
"""
core package initialization — Nexus QuantOS Engine Layer.

All core modules (including core/unified_engine.py) execute directly from
authoritative Python source files. `_attach_staged_entry()` attaches the
staged-entry helper without overwriting core/valuation.py outputs.
"""

import os as _os, sys as _sys
_PIPELINES_BOOT = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'pipelines')
if _os.path.isdir(_PIPELINES_BOOT) and _PIPELINES_BOOT not in _sys.path:
    _sys.path.insert(0, _PIPELINES_BOOT)
import glob
import os
import sys
import importlib.util
from importlib.abc import MetaPathFinder

from .runtime_guard import assert_bytecode_loadable

_CORE_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_CORE_DIR)
# 位元組碼備份的搜尋路徑（依序）。
# 2026-10-17 (A-19): 不再寫死某台開發機家目錄下的絕對路徑。
#   備份只可能存在於專案內兩個相對位置（_archive/scratch_pyc 與 .scratch_pyc），
#   因此改為在匯入時掃描這兩個根目錄下的 core/ 資料夾；需要自訂位置時用
#   QUANT_PYC_DIRS（os.pathsep 分隔）覆寫，換機器/容器不必改程式碼。
_PYC_ENV_DIRS = [
    p for p in os.environ.get("QUANT_PYC_DIRS", "").split(os.pathsep) if p
]
_PYC_DIRS = _PYC_ENV_DIRS + sorted({
    os.path.normpath(d)
    for _root in (
        os.path.join(_ROOT_DIR, "_archive", "scratch_pyc"),
        os.path.join(_ROOT_DIR, ".scratch_pyc"),
    )
    for d in glob.glob(os.path.join(_root, "**", "core"), recursive=True)
    if os.path.isdir(d)
})


def _missing_source_error(fullname, mod_name, py_path):
    """
    0-byte 原始碼 + 無可用 pyc 的模組，產生一個帶修復指引的 ImportError 並拋出。

    刻意「拋出」而非「回傳一個假的 spec」或「靜默 return None」。理由:
    空模組是最惡劣的失敗型態 —— import 成功所以沒有任何錯誤訊息，使用者要等到
    呼叫端取函式時才拿到 `cannot import name 'calc_pe' from 'core.<mod>'`，
    完全看不出真正的問題是「這個功能的原始碼遺失了，而它在別處根本不存在」。

    在 import 時就失敗，至少錯誤訊息可以指向真正的原因。

    兩點實作約束 (都踩過):
      1. 必須先確認 .py **確實存在**且為 0 bytes。find_spec 對不存在的模組也會
         被呼叫；若在那裡拋錯，`import core.typo_module` 會得到一個莫名其妙的
         訊息而不是標準的 ModuleNotFoundError。
      2. 絕對不能在這裡呼叫 importlib.util.find_spec（例如 source_health 的
         module_source_state 會做）—— 那會重入本 finder，造成無限遞迴。
         改用純檔案系統探測的 _recovery_material()。
    """
    if not os.path.exists(py_path) or os.path.getsize(py_path) != 0:
        # 模組根本不存在：交回 None 讓 import 機制正常回報 ModuleNotFoundError
        return None

    # 延遲 import 以避免循環: source_health 會 import 本檔的 runtime_guard，
    # 而 core/__init__ 此刻尚未完成初始化。_recovery_material 是純檔案系統探測。
    from .source_health import _recovery_material

    raise ImportError(
        f"{fullname}: 原始碼遺失且無可退載入的位元組碼。\n"
        f"  檔案位置: {py_path}\n"
        f"  後果: 這個模組的原始碼是 0 bytes，也沒有對應的 .pyc，"
        f"因此它的功能實際上不存在 —— import 它只會得到一個空模組"
        f"(實測 public symbols 為空)，而非你以為的那個模組。\n\n"
        f"{_recovery_material(mod_name)}\n\n"
        f"  呼叫端處置: 請勿假裝功能存在。改為誠實降級 "
        f"(參考 main.py cmd_refresh_macro 對 core.market_pe_calculator 的處理)。"
    ) from None

def _backup_pyc_candidates(mod_name, py_path):
    """回傳「可用於退載入」的備份 .pyc 候選路徑。

    契約（2026-10-03 抽成純函式以便測試）: **原始碼存在且非空時，一律回傳空清單。**
    _archive/scratch_pyc 內存有 regulatory_guardrail / anchored_vwap_engine /
    margin_chip_engine 等模組的**舊版**位元組碼；若讓備份候選無條件參與，這些過期
    的歸檔 pyc 會蓋掉現行原始碼，造成靜默的行為回退。
    """
    if os.path.exists(py_path) and os.path.getsize(py_path) > 0:
        return []
    return [os.path.join(d, f"{mod_name}.cpython-312.pyc") for d in _PYC_DIRS]


def _sibling_pyc_candidates(mod_name, py_path):
    """回傳「同層 .pyc」候選路徑。

    契約（2026-10-03 切換後）: **原始碼存在且非空時，一律回傳空清單。**

    這條規則在 2026-10-03 之前是相反的 —— 同層 .pyc 一律優先，因為當時
    core/unified_engine.py 是 0-byte 佔位檔，而「有人寫入半成品 stub 蓋掉線上
    引擎」是發生過的真實事故（.pre-commit-config.yaml 稱之為本專案最貴的教訓）。

    在決策引擎原始碼還原並通過位元組碼等價驗證與影子驗證後，權威來源已改為
    原始碼（見 docs/engine_bytecode_transition.md）。此時「.pyc 一律優先」會反過來
    變成陷阱：任何被放回 core/ 的舊 .pyc 都會靜默蓋掉現行原始碼。因此改為
    「原始碼存在 → 原始碼贏；原始碼遺失或 0 bytes → 才准用位元組碼退載入」，
    與 _backup_pyc_candidates 同一原則，退載入機制本身完整保留。
    """
    if os.path.exists(py_path) and os.path.getsize(py_path) > 0:
        return []
    return [os.path.join(_CORE_DIR, f"{mod_name}.pyc")]


class _CoreBytecodeFallbackFinder(MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if not fullname.startswith("core."):
            return None
        # 只處理 core/ 底層的直接子模組；core.<pkg>.<mod> 交給常規模組機制
        mod_name = fullname.split(".", 1)[1]
        if "." in mod_name:
            return None
        py_path = os.path.join(_CORE_DIR, f"{mod_name}.py")

        # 位元組碼退載入只在原始碼不存在或為 0 bytes 時才啟用（同層 + 備份）。
        pyc_candidates = (_sibling_pyc_candidates(mod_name, py_path)
                          + _backup_pyc_candidates(mod_name, py_path))
        for pyc_path in pyc_candidates:
            if os.path.exists(pyc_path) and os.path.getsize(pyc_path) > 0:
                # 位元組碼頂替 0-byte 原始碼 —— 全系統唯一會走到這裡的正常情況。
                # 載入前先驗證 magic 是否與當前直譯器相符：在 3.12 以外的版本上，
                # 這裡若不把關，下游只會得到令人困惑的 AttributeError /
                # "cannot import name 'UnifiedAssetEngine'"。改成帶完整修復
                # 指引的 BytecodeMagicMismatch (見 core/runtime_guard.py)。
                assert_bytecode_loadable(pyc_path, fullname)
                spec = importlib.util.spec_from_file_location(fullname, pyc_path)
                return spec

        # 0-byte .py 且沒有任何可用的 pyc → 原路 return None 會讓標準 loader
        # 載入那個空檔，得到一個 public symbols = [] 的空模組。import 成功，
        # 直到呼叫端取用具體函式才丟出難以理解的 ImportError。
        # 這是 2026-10-03 審計確認的缺陷 (實測: core.market_pe_calculator 的
        # public symbols 為空)。改成在此就大聲失敗。
        # 注意: _missing_source_error 對「模組不存在」會回傳 None，不影響
        # 正常的 ModuleNotFoundError 行為。
        return _missing_source_error(fullname, mod_name, py_path)

if not any(isinstance(f, _CoreBytecodeFallbackFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _CoreBytecodeFallbackFinder())


def _attach_staged_entry(mod):
    """Wire core.staged_entry into the bytecode-only engine (see module docstring)."""
    if not hasattr(mod, "UnifiedAssetEngine"):
        return
    cls = mod.UnifiedAssetEngine
    if getattr(cls, "_staged_entry_hooked", False):
        return
    cls._staged_entry_hooked = True
    _orig_analyze = cls.analyze

    def analyze(self):
        # 2026-09-29 (debug-deep8): 傳入 engine — staged_entry 的突破試探優先複用引擎
        #   已抓的行情(_tw_fetch_market_data), 不再重打網路(測試環境寫入哨兵也不會被踩)。
        return apply_staged_entry(_orig_analyze(self), engine=self)

    cls.analyze = analyze


try:
    from core.staged_entry import apply_staged_entry
    import core.unified_engine as _ue
    _ue.__bytecode_fallback__ = str(getattr(_ue, "__file__", "")).lower().endswith(".pyc")
    _ue.__engine_source__ = getattr(_ue, "__file__", "")
    _attach_staged_entry(_ue)
except Exception:
    pass
