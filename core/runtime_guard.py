# -*- coding: utf-8 -*-
"""
core/runtime_guard.py
================================================================================
執行環境與位元組碼資產的守門人
================================================================================
背景
--------------------------------------------------------------------------------
`core/unified_engine.py` 已被還原為 126,409 bytes 的原始碼（2026-10-03 實測），
並經 `tools/verify_pyc_equiv.py` 驗證與線上引擎 `core/unified_engine.pyc`
(133,179 bytes) 位元組碼等價。但 `core/__init__.py` 的
`_CoreBytecodeFallbackFinder` 從 `sys.meta_path[0]` 攔截，只要同層 .pyc 存在就
優先載入 —— 這是刻意的守護（見 tests/test_unified_engine_pyc_guard.py），
代價是修改 .py 目前不會生效，且「0-byte 佔位檔」的舊敘述已不成立。

該 pyc 的 magic number 是 CPython **3.12 專屬**。但 `pyproject.toml` 長期宣告
`requires-python = ">=3.11"` —— 專案「宣告支援」的版本範圍比「實際能跑」的更寬。
在 3.11 或 3.13 上，`UnifiedAssetEngine` 無法載入，所有評分與風控判斷靜默失效。

本模組把這件事從「隱性地壞掉」變成「顯性地說清楚」。

設計原則
--------------------------------------------------------------------------------
**不在 `import core` 時無差別拋錯。**

106 個 core 模組中只有 1 個依賴位元組碼。萬一在 `core/__init__.py` 一進入就
對版本不符直接 raise，會讓 95% 完全正常的功能跟著一起死。那是壞的設計。

正確的切點是「錯誤發生的地方」：當 fallback finder 真的要拿 pyc 頂替一個
0-byte 模組時，才驗證 magic 並在不符時立刻拋出帶修復指引的例外。這樣：

  - 3.12 上 → 完全無感，一行都不執行
  - 3.13 上跑不需要引擎的功能 → 正常運作
  - 3.13 上碰引擎 → 立刻得到「這是 3.12 位元組碼，換版本會死」的明確診斷，
    而不是 `cannot import name 'UnifiedAssetEngine'` 這種會讓人查三小時的訊息

同時提供 `check_runtime()` 讓 CLI 與 API 在啟動時主動揭露狀態。
================================================================================
"""

from __future__ import annotations

import importlib.util
import marshal
import os
import sys
from typing import Any, Dict, List, NamedTuple, Optional

__all__ = [
    "REQUIRED_PYTHON",
    "RuntimeEnvironmentError",
    "BytecodeMagicMismatch",
    "KnownMagic",
    "check_runtime",
    "format_runtime_report",
    "assert_runtime_supported",
    "pyc_magic_is_known",
    "read_pyc_magic",
    "describe_bytecode_mismatch",
]


# ── 版本需求 ────────────────────────────────────────────────────────────────
#: 本專案要求的最低 CPython 版本（**下限，非唯一支援版本**）。
#: 2026-10-03 決策引擎切換至原始碼後，這裡不再代表「唯一能載入 pyc 的版本」。
#: 下限的實際依據是 3.12 才有的 API（例如 shutil.rmtree(onexc=)，見 cron_runner.py）
#: 與 datetime.UTC(3.11+)。3.13 尚未實測，因此 check_runtime() 會發出 warning
#: 而不是 blocker；一旦屆時 core/ 仍有「0-byte .py + 可用 .pyc」的模組，才會因
#: 位元組碼 magic 不符而升級為 blocker。
REQUIRED_PYTHON = (3, 12)


class RuntimeEnvironmentError(RuntimeError):
    """執行環境不滿足硬性需求（且無法降級運作）。"""


class BytecodeMagicMismatch(RuntimeEnvironmentError):
    """位元組碼資產的 magic number 與目前直譯器不符。"""


# ── 已知的 CPython pyc magic ────────────────────────────────────────────────
# 這些是 CPython 各版本「一般編譯」(非 --opt) 的 magic number。檔案開頭
# 4 bytes 是該數值的 little-endian 表示，前 2 bytes 才是 magic 本體。
#
# 為什麼需要這張表
# ------------------------------------------------------------------
# `core/source_health.py` 的 `_is_real_bytecode()` 早期版本只拿檔案 magic 去比
# 對「當前直譯器」的 `importlib.util.MAGIC_NUMBER`。這在單一版本環境下沒問題，
# 但一旦有人真的在 3.13 上執行診斷工具，它會把**真正的** 3.12 位元組碼判成
# 「不是 pyc」，進而讓 `_recovery_material()` 回報「本模組沒有任何可用的位元組碼
# 基準」—— 一份指向死路的清單，而且完全沒有錯誤訊息。
#
# 這正是本次審計揭露的二階缺陷：診斷工具在最需要它的時候會說謊。
class KnownMagic(NamedTuple):
    version: str
    value: int

    @property
    def prefix(self) -> bytes:
        """檔案開頭用來識別此版本的前 2 bytes。"""
        return self.value.to_bytes(2, "little")


KNOWN_PYC_MAGICS: tuple[KnownMagic, ...] = (
    KnownMagic("3.7", 3394),
    KnownMagic("3.8", 3413),
    KnownMagic("3.9", 3425),
    KnownMagic("3.10", 3439),
    KnownMagic("3.11", 3495),
    KnownMagic("3.12", 3531),  # == 0x0dcb → 檔案前綴 cb 0d
    KnownMagic("3.13", 3571),
    KnownMagic("3.14", 3621),
)

_KNOWN_MAGIC_BY_VALUE = {m.value: m.version for m in KNOWN_PYC_MAGICS}


def read_pyc_magic(pyc_path: str) -> Optional[int]:
    """讀取 pyc 檔開頭 2 bytes 還原出的 magic number；不是 pyc 則回傳 None。"""
    try:
        with open(pyc_path, "rb") as f:
            header = f.read(4)
    except OSError:
        return None
    if len(header) < 4:
        return None
    return int.from_bytes(header[:2], "little")


def pyc_magic_is_known(pyc_path_or_magic: Any) -> bool:
    """
    該 pyc（或 magic number）是否屬於任一已知 CPython 版本。

    刻意**不**要求等於當前直譯器的 magic —— 判斷「這是不是真實位元組碼」與
    「這能不能在當前直譯器跑」是兩件事。前者用於還原素材盤點（必須寬鬆），
    後者用於載入前守衛（必須嚴格）。混為一談會讓診斷工具在最需要時說謊。
    """
    if isinstance(pyc_path_or_magic, (int, bytes)):
        magic = (pyc_path_or_magic if isinstance(pyc_path_or_magic, int)
                 else int.from_bytes(pyc_path_or_magic[:2], "little"))
        return magic in _KNOWN_MAGIC_BY_VALUE
    magic = read_pyc_magic(str(pyc_path_or_magic))
    return magic is not None and magic in _KNOWN_MAGIC_BY_VALUE


def describe_bytecode_mismatch(pyc_path: str) -> str:
    """產生當 pyc 無法在當前直譯器載入時的完整診斷與修復指引。"""
    magic = read_pyc_magic(pyc_path)
    cur = ".".join(str(v) for v in sys.version_info[:3])
    cur_magic = int.from_bytes(importlib.util.MAGIC_NUMBER[:2], "little")

    lines = [
        f"位元組碼資產無法在目前直譯器載入。",
        f"  資產: {pyc_path}",
        f"  直譯器: Python {cur}",
        f"  資產 magic: 0x{magic:04x}"
        + (f" (CPython {_KNOWN_MAGIC_BY_VALUE[magic]})" if magic in _KNOWN_MAGIC_BY_VALUE else " (未知的 magic)"),
        f"  直譯器需要: 0x{cur_magic:04x}",
        "",
        "這是硬性不相容，不是可降級的警告。pyc 的 bytecode 版本在 CPython 每次",
        "語言升級時都會更動，跨版本載入會得到靜默錯誤的結果。",
        "",
        "修復選項 (擇一):",
        f"  1. 改用 CPython {REQUIRED_PYTHON[0]}.{REQUIRED_PYTHON[1]} 執行，或將該 .pyc 換成",
        "     對應版本的位元組碼。",
        "     Windows/py launcher:  py -3.12 main.py <cmd>",
        "  2. 若該模組的原始碼還在，直接刪除這個 .pyc —— 原始碼存在時位元組碼本來就",
        "     不會被採用（見 core/__init__.py 的 _sibling_pyc_candidates）。",
        f"     決策引擎已於 2026-10-03 完成切換，原始碼為權威來源，見",
        "     docs/engine_bytecode_transition.md。",
        "",
        "不要試圖用別的版本重新 compile 這份 pyc —— 沒有原始碼就沒有可重編的依據。",
    ]
    return "\n".join(lines)


# ── 位元組碼資產載入前守衛 ──────────────────────────────────────────────────
def assert_bytecode_loadable(pyc_path: str, fullname: str = "") -> None:
    """
    在把 pyc 交給 import 機制**之前**驗證它能在當前直譯器載入。

    由 `core/__init__.py` 的 `_CoreBytecodeFallbackFinder` 呼叫。只在真的要拿
    位元組碼頂替 0-byte 模組時才執行，因此對不需要引擎的程式碼路徑零影響。
    """
    if not os.path.exists(pyc_path):
        raise BytecodeMagicMismatch(
            f"{fullname or pyc_path}: 位元組碼資產不存在，無法作為退載入來源。\n"
            f"  檔案位置: {pyc_path}"
        )

    if os.path.getsize(pyc_path) == 0:
        raise BytecodeMagicMismatch(
            f"{fullname or pyc_path}: pyc 檔案為空 (0 bytes)，無法作為退載入來源。\n"
            f"  檔案位置: {pyc_path}"
        )

    if not pyc_magic_is_known(pyc_path):
        raise BytecodeMagicMismatch(
            f"{fullname or pyc_path}: 檔案不具任何已知 CPython 版本的可辨識 magic，"
            f"可能已損毀或不是 pyc。\n"
            f"  檔案位置: {pyc_path}"
        )

    with open(pyc_path, "rb") as f:
        header = f.read(4)

    if header[:4] != importlib.util.MAGIC_NUMBER:
        raise BytecodeMagicMismatch(
            f"{fullname or pyc_path} 無法在 Python "
            f"{sys.version_info.major}.{sys.version_info.minor} 載入。\n"
            + describe_bytecode_mismatch(pyc_path)
        )


# ── 環境狀態報告 ────────────────────────────────────────────────────────────
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _bytecode_dependent_modules() -> List[str]:
    """找出 core/ 下「0-byte .py 但有 .pyc」的可執行模組（位元組碼依賴者）。"""
    core_dir = os.path.join(_REPO_ROOT, "core")
    out: List[str] = []
    if not os.path.isdir(core_dir):
        return out
    for fn in sorted(os.listdir(core_dir)):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        py = os.path.join(core_dir, fn)
        if not os.path.isfile(py) or os.path.getsize(py) > 0:
            continue
        pyc = os.path.splitext(py)[0] + ".pyc"
        if os.path.exists(pyc) and os.path.getsize(pyc) > 0:
            out.append(fn[:-3])
    return out


def check_runtime() -> Dict[str, Any]:
    """
    回傳執行環境的完整狀態，供 CLI / API / CI 顯示。

    回傳結構:
        ok         — 沒有 blocker，可以正常運作
        python     — 目前直譯器字串
        required   — 要求的版本字串
        blockers   — 會擋住核心功能的問題
        warnings   — 已知且被追蹤的降級
        bytecode_dependent_modules — 哪些模組靠位元組碼才能跑
    """
    cur = sys.version_info[:2]
    required = f"{REQUIRED_PYTHON[0]}.{REQUIRED_PYTHON[1]}"
    cur_s = f"{cur[0]}.{cur[1]}"

    blockers: List[str] = []
    warnings: List[str] = []

    deps = _bytecode_dependent_modules()

    # 2026-10-03: `ok` 的語意改為「沒有 blocker」，與本函式 docstring 一致。
    # 舊版寫 `ok = cur == REQUIRED_PYTHON`，等於把「非指定版本」一律視為不 ok,
    # 於是 `python -m core.runtime_guard` 在 3.13 上會 exit 1 —— 但那個版本約束
    # 原本只是為了 pyc 的 magic，而決策引擎已改用原始碼。現在:
    #   低於下限        → blocker（真的跑不起來）
    #   高於下限但未實測 → warning（但要是有位元組碼依賴模組，就升級為 blocker）
    if cur < REQUIRED_PYTHON:
        blockers.append(
            f"Python {cur_s} 低於本專案最低需求 {required}。"
            f"3.12 才提供的 API（例如 shutil.rmtree(onexc=)）會直接失敗。"
        )
    elif cur > REQUIRED_PYTHON:
        if deps:
            blockers.append(
                f"Python {cur_s} 無法載入 CPython {required} 的位元組碼，"
                f"而 {len(deps)} 個核心模組 ({', '.join(deps)}) 僅以此形式存在。"
            )
        else:
            warnings.append(
                f"Python {cur_s} 高於最低需求 {required} 且尚未實測；"
                f"目前 core/ 無位元組碼依賴模組，核心功能應可正常運作。"
            )

    ok = not blockers

    return {
        "ok": ok,
        "python": ".".join(str(v) for v in sys.version_info[:3]),
        "required": required,
        "bytecode_magic": importlib.util.MAGIC_NUMBER.hex(),
        "bytecode_dependent_modules": deps,
        "blockers": blockers,
        "warnings": warnings,
    }


def format_runtime_report(report: Optional[Dict[str, Any]] = None) -> str:
    """把 check_runtime() 的結果轉成人可讀的區塊。"""
    r = report or check_runtime()
    tag = "[OK ]" if r["ok"] else ("[WARN]" if not r["blockers"] else "[FAIL]")
    lines = [
        f"{tag} 執行環境: Python {r['python']} (要求 {r['required']}, "
        f"bytecode magic {r['bytecode_magic']})",
    ]
    if r["bytecode_dependent_modules"]:
        lines.append(
            f"       位元組碼依賴模組 ({len(r['bytecode_dependent_modules'])}): "
            + ", ".join(r["bytecode_dependent_modules"])
        )
    for w in r["warnings"]:
        lines.append(f"       [WARN] {w}")
    for b in r["blockers"]:
        lines.append(f"       [BLOCK] {b}")
    return "\n".join(lines)


def assert_runtime_supported() -> None:
    """有 blocker 就拋出；否則靜默通過。供 CLI 啟動與關鍵路徑使用。"""
    r = check_runtime()
    if r["blockers"]:
        raise RuntimeEnvironmentError(
            "Nexus QuantOS 無法在此執行環境運作:\n"
            + "\n".join(f"  - {b}" for b in r["blockers"])
            + f"\n\n{describe_bytecode_mismatch('core/unified_engine.pyc')}"
        )


def _self_test() -> int:  # pragma: no cover - 手動診斷入口
    """python -m core.runtime_guard"""
    r = check_runtime()
    print(format_runtime_report(r))
    deps = r["bytecode_dependent_modules"]
    for name in deps:
        pyc = os.path.join(_REPO_ROOT, "core", f"{name}.pyc")
        magic = read_pyc_magic(pyc)
        size = os.path.getsize(pyc)
        with open(pyc, "rb") as f:
            data = f.read()
        try:
            top = marshal.loads(data[16:])
            n_code = sum(1 for c in top.co_consts if hasattr(c, "co_code"))
            shell = "空殼" if n_code == 0 else f"真實 ({n_code} 個 code object)"
        except Exception as e:  # pragma: no cover
            shell = f"無法解析 ({e})"
        print(f"  - core/{name}.pyc: {size:,} bytes, magic 0x{magic:04x} "
              f"({_KNOWN_MAGIC_BY_VALUE.get(magic, '?')}), {shell}")
    return 0 if r["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_self_test())