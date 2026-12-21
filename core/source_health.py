# -*- coding: utf-8 -*-
"""
core/source_health.py
================================================================================
核心模組「原始碼可用性」檢查 (Source Availability Check)
================================================================================
背景: core/ 下曾有數個模組只剩 0-byte 的 .py 佔位檔 (market_pe_calculator /
regulatory_guardrail / anchored_vwap_engine)，且沒有 .pyc 可供
core/__init__.py 的 _CoreBytecodeFallbackFinder 退載入。結果是
`import core.<mod>` 會成功(得到空模組)，直到呼叫端去取具體函式時才丟出
難以理解的 ImportError: cannot import name 'xxx' from 'core.<mod>'。

本模組把「這個模組的原始碼還在不在」變成一個可查詢、可行動的判斷，
讓 CLI 與 API 得以回報明確訊息，而不是 traceback。

修復指引是「實測」出來的，不是猜的: tools/pyc_backup/ 底下同時存在真實
位元組碼與 0-byte 空模組編譯出的空殼 (~125 bytes)，後者作為還原基準毫無
價值。因此 _recovery_material() 會實際解析每個候選 .pyc，只有含 code object
者才被列為可用基準; 若一個都沒有，就如實宣告「無有效位元組碼，無法以位元
組碼驗證還原結果」，而不是給使用者一份指向死路的清單。
================================================================================
"""

from __future__ import annotations

import glob
import importlib
import importlib.util
import marshal
import os
import sys

from .runtime_guard import REQUIRED_PYTHON, pyc_magic_is_known

__all__ = ["MissingSourceError", "module_source_state", "require_module", "require_attr"]


class MissingSourceError(ImportError):
    """核心模組原始碼遺失 (0-byte 或不存在，且無可退載入的 .pyc)。"""

    def __init__(self, module: str, state: "ModuleSourceState"):
        self.module = module
        self.state = state
        super().__init__(state.explain())


class ModuleSourceState:
    """單一模組的原始碼狀態判定結果。"""

    __slots__ = ("module", "py_path", "py_size", "pyc_available", "loaded_from")

    def __init__(self, module: str, py_path: str, py_size: int, pyc_available: bool,
                 loaded_from: str | None):
        self.module = module
        self.py_path = py_path
        self.py_size = py_size
        self.pyc_available = pyc_available
        self.loaded_from = loaded_from

    @property
    def has_source(self) -> bool:
        return self.py_size > 0

    @property
    def is_usable(self) -> bool:
        """有原始碼，或有 .pyc 可退載入 —— 皆視為可執行。"""
        return self.has_source or self.pyc_available

    def explain(self) -> str:
        if self.has_source:
            return f"{self.module} 原始碼正常 ({self.py_size} bytes)"
        if self.pyc_available:
            return (f"{self.module} 原始碼為空，但有 .pyc 位元組碼可退載入 "
                    f"(core/__init__.py 的 bytecode fallback)")
        short = self.module.split(".")[-1]
        head = (
            f"{self.module} 原始碼遺失 (0 bytes) 且無 .pyc 位元組碼可退載入。\n"
            f"  檔案位置: {self.py_path}\n"
            f"  後果: import {self.module} 雖會成功，但取得的是空模組，"
            f"取用任何函式都會拋 ImportError。\n"
        )
        return head + _recovery_material(short)

    def __repr__(self) -> str:  # pragma: no cover - 診斷用
        return (f"<ModuleSourceState {self.module} source={self.has_source} "
                f"size={self.py_size} pyc={self.pyc_available} usable={self.is_usable}>")


# ── 還原素材探測 (實測，不猜測) ────────────────────────────────────────────────

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def classify_pyc(pyc_path: str) -> str:
    """把一個 .pyc 分成四類，而不是只有「真/假」兩分。

    為什麼需要四類 (2026-10-03 審計)
    ------------------------------------------------------------------
    早期版本只回傳 bool，判準是「magic == 當前直譯器的 MAGIC_NUMBER」且
    「marshal 解得出 code objects」。這在單一版本環境下看似正確，實際有兩個
    缺陷，且**兩個都會讓診斷工具在最需要它的時候說謊**:

      1. 在 Python 3.13 上執行本診斷時，真正的 3.12 位元組碼會因為 magic 不符
         而被判成垃圾。
      2. 反過來，marshal 的格式本身也隨版本變動。即使放寬 magic 判準，一個 3.13
         直譯器也不一定能 unmarshal 3.12 的 code object —— 那是「無法驗證」，
         不是「不是真位元組碼」。

    這兩種情況在原本的 bool 判準下都會塌縮成 False，而 `_recovery_material()`
    會據此回報「本模組沒有任何可用的位元組碼基準，還原結果無法經位元組碼驗證」
    —— 一份指向死路的清單，使用者無從得知真相其實是「你換版本了，換回去就行」。

    回傳值:
        "real"          解析成功且內含 code object，可作為還原基準
        "shell"         解析成功但零個 code object (0-byte .py 編譯出的空殼)
        "unverifiable"  magic 屬於已知版本，但當前直譯器無法 marshal 它
        "not_pyc"       不具任何已知版本的 magic，或檔案過小／損毀
    """
    try:
        with open(pyc_path, "rb") as f:
            data = f.read()
    except OSError:
        return "not_pyc"

    if len(data) < 16:
        return "not_pyc"
    # 刻意用「已知版本集合」而非「當前直譯器」—— 見函式 docstring 的缺陷 (1)
    if not pyc_magic_is_known(pyc_path):
        return "not_pyc"

    try:
        top = marshal.loads(data[16:])
    except Exception:
        # magic 對得上卻解不開 → 跨版本 marshal 格式差異，見缺陷 (2)
        return "unverifiable"

    try:
        return "real" if any(hasattr(c, "co_code") for c in top.co_consts) else "shell"
    except Exception:
        return "unverifiable"


def _is_real_bytecode(pyc_path: str) -> bool:
    """該 .pyc 是否為含 code object 的真實位元組碼。

    0-byte 原始碼編譯出的空模組殼約 125 bytes，marshal 解出來的 code object
    底下沒有任何子 code。這種檔案作為還原基準毫無價值，必須排除。

    「unverifiable」也回傳 False —— 它確實不能當作還原基準。但差異必須被
    保留在 classify_pyc() 裡，否則使用者會被誤導去重寫一個其實沒壞的模組。
    """
    return classify_pyc(pyc_path) == "real"


def _recovery_material(short: str) -> str:
    """實際探測可用的還原素材，回傳如實的修復指引區塊。"""
    lines = ["  修復: 需還原原始碼。依實際探測到的素材:"]
    found_any = False

    real_pyc = [p for p in sorted(glob.glob(os.path.join(
        _REPO_ROOT, "tools", "pyc_backup", f"{short}.*.pyc")))
        if _is_real_bytecode(p)]
    # 先分類一次，後面兩個分支共用 (也避免 else 區塊定義的變數在外面被引用)
    _cands = sorted(glob.glob(os.path.join(
        _REPO_ROOT, "tools", "pyc_backup", f"{short}.*.pyc")))
    _kinds = {p: classify_pyc(p) for p in _cands}
    unverifiable = [p for p, k in _kinds.items() if k == "unverifiable"]

    if real_pyc:
        found_any = True
        lines.append("    - 可用位元組碼基準 (可經 tools/verify_pyc_equiv.py 驗證還原結果):")
        for p in real_pyc:
            lines.append(f"        {os.path.relpath(p, _REPO_ROOT)} "
                         f"({os.path.getsize(p)} bytes)")
    else:
        shells = [p for p, k in _kinds.items() if k == "shell"]

        if unverifiable:
            # 這是最容易誤導使用者的一支: 檔案其實是好的，只是目前直譯器解不開。
            lines.append("    - [存在但本直譯器無法解析] tools/pyc_backup/ 下的位元組碼:")
            for p in unverifiable:
                lines.append(f"        {os.path.relpath(p, _REPO_ROOT)} "
                             f"({os.path.getsize(p)} bytes)")
            req = ".".join(str(v) for v in REQUIRED_PYTHON)
            lines.append(f"        這些檔案的 CPython 版本並非目前的 "
                         f"{'.'.join(str(v) for v in sys.version_info[:2])}，"
                         f"marshal 格式跨版本不相容。")
            lines.append(f"        修復: 改用 CPython {req} 重新執行本診斷，"
                         f"它們就能作為還原基準被驗證。")
        else:
            lines.append("    - [無] tools/pyc_backup/ 下沒有任何有效位元組碼"
                         + (f" (僅 {os.path.basename(shells[0])} 等 "
                            f"{len(shells)} 個 125-bytes 空模組殼，無還原價值)"
                            if shells else ""))

    # 2026-10-04 修正: 這裡原本只掃 scratch/transcript_recovery/<short>/，
    # 但本專案實際的復原素材放在 scratch/transcript_recovery_v2/<short>.json。
    # 結果是診斷工具對 market_pe_calculator 回報「無任何 transcript 素材」——
    # 而該檔案確實存在且含前 100 行原文。診斷在最需要它的時候說謊，比沒有診斷更糟。
    for label, pattern in (
        ("transcript 素材", os.path.join("scratch", "transcript_recovery", short, "*")),
        ("transcript 素材 v2", os.path.join("scratch", "transcript_recovery_v2", f"{short}.json")),
        ("已拼裝候選稿", os.path.join("scratch", "candidates", f"{short}__*")),
    ):
        hits = sorted(glob.glob(os.path.join(_REPO_ROOT, pattern)))
        hits = [h for h in hits if os.path.isfile(h) and os.path.getsize(h) > 0]
        if hits:
            found_any = True
            lines.append(f"    - {label}:")
            for h in hits:
                lines.append(f"        {os.path.relpath(h, _REPO_ROOT)} "
                             f"({os.path.getsize(h)} bytes)")

    if not real_pyc:
        if unverifiable:
            lines.append("    結論: 基準位元組碼**存在**，只是當前直譯器版本不符而無法驗證。")
            lines.append("          換回專案指定版本後，這些檔案就可作為還原基準 —— "
                         "不要因為這份報告而誤以為原始碼不可還原。")
        else:
            lines.append("    結論: 本模組沒有任何可用的位元組碼基準，"
                         "還原結果無法經位元組碼驗證，")
            lines.append("          必須改用編譯 + 人工行為審查，並明確標示「未經驗證」。")
    return "\n".join(lines)


def module_source_state(module: str) -> ModuleSourceState:
    """判定 core.<module> 的原始碼是否還在，並回傳狀態物件。

    注意: 這個函式**不得拋出**。
    ----------------------------------------------------
    2026-10-03: `core/__init__.py` 的 `_CoreBytecodeFallbackFinder` 現在會對
    「0-byte 原始碼 + 無 pyc」的模組在 `find_spec` 階段直接拋 ImportError
    (讓空模組這種最惡劣的失效方式不再靜靜發生)。而 `importlib.util.find_spec()`
    會把那個例外往上傳 —— 於是診斷工具自己被它要診斷的問題炸掉。
    這個 bug 是寫 pre-commit hook 時實際執行 `python -m core.source_health`
    才發現的，而不是靠「讀起來應該沒問題」。

    這是本專案反覆出現的型態：**診斷路徑與被診斷路徑互相糾纏**。
    所以這裡必須把 ImportError 轉成「不可用」狀態 —— 而那正是它想表達的事實：
    這個模組就是不能用。當成 ModuleNotFoundError 會讓 `explain()` 給出錯誤的
    診斷方向（叫你去把檔案找回來，而不是指出它既沒原始碼也沒位元組碼）。
    """
    if not module.startswith("core."):
        module = f"core.{module}"
    mod_name = module.split(".", 1)[1]

    py_path = os.path.join(_REPO_ROOT, "core", f"{mod_name}.py")

    try:
        spec = importlib.util.find_spec(module)
    except ImportError:
        # finder 主動拒絕 = 0-byte 且無可用 pyc。直接從檔案系統判定。
        size = 0
        if os.path.exists(py_path):
            try:
                size = os.path.getsize(py_path)
            except OSError:
                size = 0
        return ModuleSourceState(module, py_path, size, False, py_path)

    if spec is None or not spec.origin or spec.origin in ("built-in", "frozen"):
        return ModuleSourceState(module, "<not found>", 0, False, None)

    py_path = spec.origin
    # 由 .pyc 退載入時 origin 會指向 .pyc。但「載入來源」與「原始碼是否存在」
    # 是兩件事 —— 舊版在此直接回報 py_size=0，等於斷言同層 .py 必然是 0-byte
    # 佔位檔。2026-10-03 審計發現該斷言已不成立（core/unified_engine.py 已還原為
    # 126,409 bytes 且與 .pyc 位元組碼等價），後果是 product_readiness 對外謊報
    # 「lacks auditable Python source (0-byte .py)」—— 診斷工具在最需要它的時候說謊。
    # 現在照實回報同層原始碼的路徑與大小；實際載入來源另存於 loaded_from。
    if py_path.endswith(".pyc"):
        src_py = os.path.splitext(py_path)[0] + ".py"
        size = 0
        if os.path.exists(src_py):
            try:
                size = os.path.getsize(src_py)
            except OSError:
                size = 0
        return ModuleSourceState(module, src_py, size, True, py_path)

    try:
        size = os.path.getsize(py_path)
    except OSError:
        size = 0

    pyc_candidate = os.path.splitext(py_path)[0] + ".pyc"
    pyc_available = os.path.exists(pyc_candidate) and os.path.getsize(pyc_candidate) > 0

    return ModuleSourceState(module, py_path, size, pyc_available, py_path)


def require_module(module: str) -> object:
    """取得模組；原始碼遺失且無 .pyc 時拋出可行動的 MissingSourceError。"""
    state = module_source_state(module)
    if not state.is_usable:
        raise MissingSourceError(module, state)
    return importlib.import_module(module)


def require_attr(module: str, *attrs: str) -> object:
    """
    取得模組並確認具備指定屬性。缺屬性時拋出帶說明的 ImportError。

    兩種失敗被刻意區分:
      - 模組本身沒原始碼  → MissingSourceError (需還原原始碼)
      - 模組在但缺該函式  → ImportError (多為改名/介面漂移，可直接改呼叫端)
    """
    mod = require_module(module)
    missing = [a for a in attrs if not hasattr(mod, a)]
    if missing:
        available = sorted(a for a in dir(mod) if not a.startswith("_"))[:12]
        raise ImportError(
            f"{module} 缺少必要介面: {', '.join(missing)}。\n"
            f"  模組原始碼存在，但對應函式已改名或介面漂移。\n"
            f"  現有公開符號(前 12 個): {', '.join(available) or '<無>'}\n"
            f"  修復: 更新呼叫端 main.py 的匯入名稱以對齊模組實際介面。"
        )
    return mod


if __name__ == "__main__":  # 診斷入口: python -m core.source_health
    import sys

    targets = sys.argv[1:] or [
        "core.market_pe_calculator",
        "core.regulatory_guardrail",
        "core.anchored_vwap_engine",
        "core.unified_engine",
    ]
    for t in targets:
        st = module_source_state(t)
        flag = "OK " if st.is_usable else "BAD"
        print(f"[{flag}] {t}: {st.explain().splitlines()[0]}")
