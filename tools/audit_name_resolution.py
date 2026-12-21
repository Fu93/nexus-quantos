# -*- coding: utf-8 -*-
"""
tools/audit_name_resolution.py
Name-Resolution Integrity Gate for Institutional CI Hygiene.
================================================================================
2026-10-04 深度除錯事件:
  專案全套 972 個測試全綠, 但 pyflakes 顯示 24 個 undefined name, 其中 22 個
  位於「except 只含 pass/continue/return None/print」的 try 內 —— 也就是
  **無聲死碼**:
    - core/unified_engine.py `_analyze_crypto` 的 pt 未 import →
      crypto 決策卡「幾何整理形態」維度從未產生。
    - core/market_streamer.py `_fetch_live_mis_snapshot` 的 urllib 未 import →
      即時 5-Bid/5-Ask 從未生效, 全部退回模擬資料。
    - analyze.py 18 處 `import importlib.util as _x` + 裸用 importlib →
      ROE/Piotroski/估值/做空候選/綜合研判全部 NameError 被吞掉。
  同一輪另一類 pyflakes 抓不到的缺陷:
    - `from core.margin_chip_engine import sync_margin_data` 等 3 處 import
      目標在原始碼中根本不存在 (函式只存在於歸檔 .pyc) → 讀寫到 _archive 的
      0.5MB 過期 DB。

本工具把這兩類都變成 CI 硬性關卡:
  A. undefined name (pyflakes) — 標註是否位於會吞例外的 try 內。
  B. missing local import target (AST) — `from <repo 模組> import <name>` 而
     該模組原始碼沒有定義 name。支援: 同目錄相對 import、包內子模組、
     star-reexport 目標跳過 (無法靜態判定)。

退出碼: 0 = 乾淨; 1 = 發現問題; 2 = 無法執行檢查 (例如 pyflakes 未安裝)。
"""
import ast
import os
import re
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Set, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCAN_DIRS = (
    "core", "api", "pipelines", "taiwan_strategy",
    "tests", "tools", "experiments",
)
EXCLUDE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv",
    "node_modules", "_archive", "scratch", "data", "price_cache",
    "logs", "reports", "frontend",
}

_RE_UNDEFINED = re.compile(r"^(.*?):(\d+):(\d+): undefined name '([^']+)'$")


def iter_py_files() -> List[str]:
    """回傳掃描範圍內所有 .py 的絕對路徑。"""
    files: List[str] = []
    for name in sorted(os.listdir(BASE_DIR)):
        p = os.path.join(BASE_DIR, name)
        if os.path.isfile(p) and name.endswith(".py"):
            files.append(p)
    for d in SCAN_DIRS:
        root_dir = os.path.join(BASE_DIR, d)
        if not os.path.isdir(root_dir):
            continue
        for root, dirs, names in os.walk(root_dir):
            dirs[:] = [sub for sub in dirs if sub not in EXCLUDE_DIRS]
            for fn in names:
                if fn.endswith(".py"):
                    files.append(os.path.join(root, fn))
    return files


# ---------------------------------------------------------------------------
# A. undefined name (pyflakes)
# ---------------------------------------------------------------------------

def run_pyflakes(files: Sequence[str]) -> Optional[List[Tuple[str, int, str]]]:
    """執行 pyflakes, 回傳 [(relpath, lineno, name)]; 找不到 pyflakes 回 None。"""
    rel = [os.path.relpath(f, BASE_DIR) for f in files]
    proc = subprocess.run(
        [sys.executable, "-B", "-m", "pyflakes"] + rel,
        cwd=BASE_DIR, capture_output=True, text=True, encoding="utf-8",
        errors="replace",
    )
    if "No module named pyflakes" in (proc.stderr or ""):
        return None
    out: List[Tuple[str, int, str]] = []
    for line in (proc.stdout or "").splitlines():
        m = _RE_UNDEFINED.match(line.strip())
        if m:
            out.append((m.group(1), int(m.group(2)), m.group(4)))
    return out


def _handler_swallows(handler: ast.ExceptHandler) -> bool:
    """handler 只含 pass/continue/return None/print(...) 視為吞例外。"""
    for node in handler.body:
        if isinstance(node, (ast.Pass, ast.Continue)):
            continue
        if isinstance(node, ast.Return):
            if node.value is None or isinstance(node.value, ast.Constant):
                continue
            return False
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            if getattr(node.value.func, "id", "") == "print":
                continue
            return False
        return False
    return True


def find_swallowing_try_line(tree: ast.AST, lineno: int) -> Optional[int]:
    """回傳包住 lineno 的最內層「會吞例外」的 try 起始行; 沒有則 None。"""
    best: Optional[ast.Try] = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        end = node.end_lineno or node.lineno
        if node.lineno <= lineno <= end and any(
            _handler_swallows(h) for h in node.handlers
        ):
            if best is None or best.lineno < node.lineno:
                best = node
    return best.lineno if best is not None else None


def check_undefined_names() -> Tuple[Optional[List[dict]], List[str]]:
    """回傳 (findings, files); findings 為 None 代表無法執行檢查。"""
    files = iter_py_files()
    raw = run_pyflakes(files)
    if raw is None:
        return None, files
    trees: Dict[str, Optional[ast.AST]] = {}
    findings = []
    for relpath, lineno, name in raw:
        path = os.path.join(BASE_DIR, relpath)
        if path not in trees:
            try:
                with open(path, encoding="utf-8") as fh:
                    trees[path] = ast.parse(fh.read())
            except (SyntaxError, OSError, UnicodeDecodeError):
                trees[path] = None
        tree = trees[path]
        try_line = find_swallowing_try_line(tree, lineno) if tree is not None else None
        findings.append({
            "path": relpath,
            "line": lineno,
            "name": name,
            "swallowed_try_line": try_line,
        })
    return findings, files


# ---------------------------------------------------------------------------
# B. missing local import target (AST)
# ---------------------------------------------------------------------------

def _resolve_module_file(base_dir: str, module: str, level: int) -> Optional[str]:
    """把 `from <module> import ...` 解析成 repo 內的檔案; 解析不到回 None。"""
    parts = [p for p in (module or "").split(".") if p]
    root = base_dir
    for _ in range(max(level - 1, 0)):
        root = os.path.dirname(root)
    if parts:
        search_roots = [root]
        if level == 0:
            for extra in (BASE_DIR, os.path.join(BASE_DIR, "pipelines")):
                if extra not in search_roots:
                    search_roots.append(extra)
        for sr in search_roots:
            cand = os.path.join(sr, *parts)
            if os.path.exists(cand + ".py"):
                return cand + ".py"
            init = os.path.join(cand, "__init__.py")
            if os.path.exists(init):
                return init
        return None
    if level:
        init = os.path.join(root, "__init__.py")
        return init if os.path.exists(init) else None
    return None


def module_toplevel_names(path: str) -> Tuple[Optional[Set[str]], bool]:
    """回傳 (模組頂層綁定名稱, 是否有 star import); 無法解析回 (None, False)。"""
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
    except (SyntaxError, OSError, UnicodeDecodeError):
        return None, False
    names: Set[str] = set()
    has_star = False

    def scan(node: ast.AST) -> None:
        nonlocal has_star
        for n in node.body:
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(n.name)
            elif isinstance(n, ast.Assign):
                for target in n.targets:
                    for sub in ast.walk(target):
                        if isinstance(sub, ast.Name):
                            names.add(sub.id)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                names.add(n.target.id)
            elif isinstance(n, (ast.Import, ast.ImportFrom)):
                if isinstance(n, ast.ImportFrom) and any(
                    a.name == "*" for a in n.names
                ):
                    has_star = True
                for a in n.names:
                    if a.name != "*":
                        names.add(a.asname or a.name.split(".")[0])
            elif isinstance(n, (ast.If, ast.Try, ast.For, ast.While, ast.With)):
                scan(n)

    scan(tree)
    return names, has_star


def check_missing_imports(files: Sequence[str]) -> List[dict]:
    cache: Dict[str, Tuple[Optional[Set[str]], bool]] = {}
    findings = []
    for path in files:
        try:
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
        except (SyntaxError, OSError, UnicodeDecodeError):
            continue
        base_dir = os.path.dirname(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            if any(a.name == "*" for a in node.names):
                continue
            target = _resolve_module_file(base_dir, node.module, node.level)
            if not target:
                continue
            if target not in cache:
                cache[target] = module_toplevel_names(target)
            names, has_star = cache[target]
            if names is None or has_star:
                continue
            pkg_dir = os.path.dirname(target) if target.endswith("__init__.py") else None
            for a in node.names:
                if a.name in names:
                    continue
                if pkg_dir and (
                    os.path.exists(os.path.join(pkg_dir, a.name + ".py"))
                    or os.path.isdir(os.path.join(pkg_dir, a.name))
                ):
                    continue  # 子模組 import, 合法
                findings.append({
                    "path": os.path.relpath(path, BASE_DIR),
                    "line": node.lineno,
                    "module": node.module,
                    "name": a.name,
                    "target": os.path.relpath(target, BASE_DIR),
                })
    return findings


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    print("=" * 78)
    print("  Name-Resolution Integrity Audit (undefined names / missing imports)")
    print("=" * 78)

    undefined, files = check_undefined_names()
    if undefined is None:
        print("[FATAL] pyflakes 不可用, 無法執行 undefined-name 檢查。")
        print("        請先安裝: python -m pip install pyflakes")
        return 2

    swallowed = [u for u in undefined if u["swallowed_try_line"]]
    if undefined:
        print(f"[FAIL] undefined name: {len(undefined)} 處 "
              f"(其中 {len(swallowed)} 處位於會吞例外的 try 內 = 無聲死碼)")
        for u in undefined[:40]:
            extra = f"  <-- swallowed try @L{u['swallowed_try_line']}" if u["swallowed_try_line"] else ""
            print(f"  - {u['path']}:{u['line']}  {u['name']}{extra}")
        if len(undefined) > 40:
            print(f"  ... and {len(undefined) - 40} more")
    else:
        print(f"[OK] undefined name: 0 處 (掃描 {len(files)} 個 .py)")

    missing = check_missing_imports(files)
    if missing:
        print(f"[FAIL] 原始碼缺少 import 目標: {len(missing)} 處")
        for m in missing:
            print(f"  - {m['path']}:{m['line']}  "
                  f"from {m['module']} import {m['name']}  (target: {m['target']})")
    else:
        print("[OK] 本地 import 目標全數存在於原始碼")

    if undefined or missing:
        print("\n修正後重跑; 不得以註解/noqa 掩蓋未定義名稱。")
    return 0 if not (undefined or missing) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
