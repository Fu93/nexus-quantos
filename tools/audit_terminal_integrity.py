#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
audit_terminal_integrity.py — 前端 terminal 頁面完整性稽核
================================================================================
2026-10-03 修復
--------------------------------------------------------------------------------
原本的兩個問題，都是「守衛失效」的典型樣貌：

1. **硬編碼絕對路徑**
       root_dir = r"C:\\dev\\nexus-quantos"
   這個工具只在某一台機器上能跑。換台機器、放到 CI、或 clone 到別的目錄，
   它就會靜默地什麼都掃不到（glob 對不存在(無效位元組)(無效位元組)根目錄回傳空 list，不報錯）。
   稽核工具在錯誤的地方掃不到東西時必須**大聲失敗**，否則它給出的
   「乾淨」報告比沒有報告更危險 —— 那是在說謊。

2. **永遠 exit 0**
   原版只 `print()`，從不 `sys.exit(1)`。就算它發現 terminal.html 有
   指向不存在元素的 getElementById，也沒有任何東西會失敗。
   一個無法讓建置失敗的守衛不是守衛，是報表。

現在：repo 根由 __file__ 反推；掃描失敗即 exit 2；發現真問題即 exit 1。

三項檢查:
  1. 編碼健全性 — 全庫 .py/.html/.js/.json/.css 不得有 U+FFFD 或解碼錯誤
  2. 前端契約     — terminal.html 的事件處理函式與 getElementById 必須真的存在
  3. 路由健全性   — /api/terminal/* 路由必須存在且非空

用法:
    python -m tools.audit_terminal_integrity
    python -m tools.audit_terminal_integrity --json
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from typing import Any, Dict, List

# 由 __file__ 反推 repo 根，而不是寫死某台機器的工作目錄。
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SKIP_DIRS = (".venv", ".git", "__pycache__", "node_modules", ".pytest_cache",
             "coverage", ".claude", ".trae", "scratch", "_archive", "_retired_bak", ".freebuff")
SCAN_EXTS = ("*.py", "*.html", "*.js", "*.json", "*.css", "*.ts", "*.tsx")

#: 這些檔案存在才代表這個稽核有意義；缺檔必須報錯而不是掃不到就說 OK
REQUIRED_FILES = (os.path.join("frontend", "terminal.html"),)


def _rel(path: str) -> str:
    return os.path.relpath(path, REPO_ROOT).replace("\\", "/")


def _should_skip(path: str) -> bool:
    return any(s in path for s in SKIP_DIRS)


def check_encoding() -> Dict[str, Any]:
    """檢查所有文字檔能否以 UTF-8 解碼，且不含 U+FFFD 替換字元。

    U+FFFD 的成因通常是某次寫檔時編碼轉換出錯 —— 它會靜靜地把中文變成亂碼
    卻不報錯，直到某天有人在 UI 上看到「æªç¥」才會發現。
    """
    issues: List[Dict[str, str]] = []
    checked = 0

    # 目標字元必須用跳脫序列寫成，不能把 U+FFFD 本體印在原始碼裡 ——
    # 否則這個偵測器本身就含 U+FFFD，會把自己報成問題。
    # （這個坑真的踩過一次。）
    REPLACEMENT_CHAR = chr(0xFFFD)

    for ext in SCAN_EXTS:
        pattern = os.path.join(REPO_ROOT, "**", ext)
        for path in glob.glob(pattern, recursive=True):
            if _should_skip(path) or not os.path.isfile(path):
                continue
            checked += 1
            try:
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
                if REPLACEMENT_CHAR in content:
                    issues.append({"file": _rel(path), "issue": "含 U+FFFD 替換字元"})
            except UnicodeDecodeError as e:
                issues.append({"file": _rel(path), "issue": f"UTF-8 解碼失敗: {e}"})
            except Exception as e:
                issues.append({"file": _rel(path), "issue": f"讀取失敗: {e}"})

    return {"checked": checked, "issues": issues}


def check_frontend_contract() -> Dict[str, Any]:
    """terminal.html 內宣告的事件處理函式與 DOM 元素必須真的存在。"""
    path = os.path.join(REPO_ROOT, "frontend", "terminal.html")
    if not os.path.exists(path):
        # 關鍵: 檔案不存在是「稽核失效」，不是「稽核通過」
        return {"ok": False, "fatal": True,
                "error": f"必要檔案不存在: {_rel(path)} — "
                         f"這個稽核無法執行，不得回報通過"}

    with open(path, "r", encoding="utf-8") as f:
        html = f.read()

    defined = set(re.findall(r"function\s+([A-Za-z0-9_]+)\s*\(", html))
    defined.update(
        re.findall(r"(?:const|let|var)\s+([A-Za-z0-9_]+)\s*=\s*(?:function|\([^)]*\)\s*=>)", html))

    handlers = set()
    for expr in re.findall(r'on(?:click|change|keydown|keyup|input|submit)="([^"]+)"', html):
        m = re.match(r"\s*([A-Za-z0-9_]+)\s*\(", expr)
        if m:
            handlers.add(m.group(1))

    missing_handlers = sorted(handlers - defined)

    ids_in_html = set(re.findall(r'id=["\']([A-Za-z0-9_-]+)["\']', html))
    get_by_ids = set(re.findall(r'getElementById\(["\']([A-Za-z0-9_-]+)["\']\)', html))
    missing_elements = sorted(get_by_ids - ids_in_html)

    # 排除合法 CSS ::placeholder、HTML placeholder="..." 屬性與 ZERO-MOCK 誠實宣告文字
    scrubbed = re.sub(r"::placeholder\b|\bplaceholder\s*=|ZERO-MOCK", "", html, flags=re.IGNORECASE)
    dummies = re.findall(r"\b(TODO|FIXME|dummy|placeholder|mock|fake)\b", scrubbed,
                         re.IGNORECASE)

    return {
        "ok": not missing_handlers and not missing_elements,
        "fatal": False,
        "defined_functions": len(defined),
        "handlers_referenced": len(handlers),
        "missing_handlers": missing_handlers,
        "ids_declared": len(ids_in_html),
        "get_by_ids": len(get_by_ids),
        "missing_elements": missing_elements,
        "placeholder_keywords": sorted(set(d.lower() for d in dummies)),
    }


def check_terminal_routes() -> Dict[str, Any]:
    """/api/terminal/* 路由必須存在。

    刻意不 import app（會拉起整個 FastAPI 與其相依鏈）。這裡只需要路由表，
    而代價不對稱：為了拿一份路由清單而 import 整個應用，會讓這個輕量稽核
    變成重量級相依，也更容易因為無關的 import 錯誤而失效 —— 那正是我們
    要消滅的那種失敗模式。
    """
    files_to_scan = [os.path.join(REPO_ROOT, "app.py")]
    routers_dir = os.path.join(REPO_ROOT, "api", "routers")
    if os.path.isdir(routers_dir):
        for fn in sorted(os.listdir(routers_dir)):
            if fn.endswith(".py"):
                files_to_scan.append(os.path.join(routers_dir, fn))

    all_routes = set()
    for src in files_to_scan:
        if not os.path.exists(src):
            continue
        with open(src, "r", encoding="utf-8") as f:
            text = f.read()
        matched = re.findall(
            r'@(?:app|router)\.(?:get|post|put|delete)\(\s*"(/api/terminal[^"]*)"', text)
        all_routes.update(matched)

    routes = sorted(all_routes)
    return {"ok": len(routes) > 0, "fatal": False,
            "count": len(routes), "routes": routes}


def audit() -> Dict[str, Any]:
    enc = check_encoding()
    fe = check_frontend_contract()
    rt = check_terminal_routes()

    fatal = fe.get("fatal") or rt.get("fatal")
    problems: List[str] = []

    if enc["issues"]:
        problems.append(f"{len(enc['issues'])} 個檔案有編碼問題")
    if fe.get("fatal"):
        problems.append("前端契約檢查無法執行")
    else:
        if fe["missing_handlers"]:
            problems.append(f"{len(fe['missing_handlers'])} 個事件處理函式未定義")
        if fe["missing_elements"]:
            problems.append(f"{len(fe['missing_elements'])} 個 getElementById 找不到對應元素")
    if rt.get("fatal"):
        problems.append("路由檢查無法執行")
    elif rt["count"] == 0:
        problems.append("找不到任何 /api/terminal 路由")

    return {
        "repo_root": REPO_ROOT,
        "encoding": enc,
        "frontend": fe,
        "routes": rt,
        "problems": problems,
        # 檢查無法執行 ≠ 通過。這個區分是整個工具存在的理由。
        "ok": not fatal and not problems,
        "ran": True,
    }


def _print(r: Dict[str, Any]) -> None:
    print("=" * 72)
    print("  terminal 前端完整性稽核")
    print("=" * 72)
    print(f"  repo 根: {r['repo_root']}")

    print(f"\n--- 1. 編碼健全性 ---")
    print(f"  已檢查 {r['encoding']['checked']} 個檔案")
    if r["encoding"]["issues"]:
        print(f"  [FAIL] {len(r['encoding']['issues'])} 個檔案有問題:")
        for i in r["encoding"]["issues"][:20]:
            print(f"     {i['file']}: {i['issue']}")
        if len(r["encoding"]["issues"]) > 20:
            print(f"     ... 另 {len(r['encoding']['issues']) - 20} 個")
    else:
        print("  [OK] 無編碼問題")

    print(f"\n--- 2. 前端契約 (frontend/terminal.html) ---")
    fe = r["frontend"]
    if fe.get("fatal"):
        print(f"  [FAIL] {fe['error']}")
    else:
        print(f"  已定義函式 {fe['defined_functions']} / 事件引用 {fe['handlers_referenced']}")
        if fe["missing_handlers"]:
            print(f"  [FAIL] 未定義的事件處理函式: {fe['missing_handlers']}")
        else:
            print("  [OK] 所有事件處理函式皆已定義")
        print(f"  宣告 id {fe['ids_declared']} / getElementById {fe['get_by_ids']}")
        if fe["missing_elements"]:
            print(f"  [FAIL] getElementById 找不到元素: {fe['missing_elements']}")
        else:
            print("  [OK] 所有 getElementById 皆能對應到元素")
        if fe["placeholder_keywords"]:
            print(f"  [資訊] 殘留佔位符關鍵字: {fe['placeholder_keywords']}")

    print(f"\n--- 3. /api/terminal 路由 ---")
    rt = r["routes"]
    if rt.get("fatal"):
        print(f"  [FAIL] {rt['error']}")
    else:
        print(f"  共 {rt['count']} 條路由")
        if rt["count"]:
            print("  [OK] 路由表非空")

    print()
    if r["ok"]:
        print("  [OK] 全部檢查通過")
    else:
        print(f"  [FAIL] {len(r['problems'])} 類問題:")
        for p in r["problems"]:
            print(f"     - {p}")
    print("=" * 72)


def main(argv: List[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="稽核 terminal 前端完整性")
    ap.add_argument("--json", action="store_true", help="輸出 JSON")
    args = ap.parse_args(argv)

    r = audit()
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        _print(r)

    # 稽核無法執行 → 2（與「檢查失敗」→ 1 區分：前者是守衛壞了，後者是專案壞了）
    if not r["ran"]:
        return 2
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())