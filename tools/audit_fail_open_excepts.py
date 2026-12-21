# -*- coding: utf-8 -*-
"""
tools/audit_fail_open_excepts.py
Fail-Open Exception Audit — 把「例外被吞掉後回傳一個像真的值」變成可見債務。
================================================================================

為什麼需要這個工具
--------------------------------------------------------------------------------
前兩輪除錯找到的病根是同一個型態：**某個變數該有作用卻沒作用**。

    第一輪: `except Exception: pass` 裡的 undefined name  —— 死碼，測試抓不到
    第二輪: `local variable assigned but never used`  —— 算了卻沒用
    第三輪: `except Exception: return <看起來合理的值>`  —— 最危險的一種

第三輪的危險在於它**完全不會出錯**：

    def _refresh_gapped_tw_cache(...):
        try:
            router = DataRouter()
        except Exception:
            return 0        # ← 「沒修任何檔」與「根本沒辦法修」回傳值相同

回傳 0 對呼叫端而言代表「成功，且無事可做」。於是空洞永久留在 K 線序列裡，
缺 K 棒會讓 MA / ATR / 形態計算全錯，而上層一路回報綠燈。

判斷「這段是壞的」需要知道呼叫端怎麼解讀那個值，那是語意問題不是語法問題。
所以本工具**不假裝能自動判定**，它做的是可機械化且誠實的那部分：

    1. 找出所有「廣泛例外處理器 (except Exception / BaseException / 裸 except)
       的 body 剛好是單一 return，且回傳一個字面值或空容器」的位置；
    2. 依回傳值分類嚴重度（見 SEVERITY_BY_VALUE）；
    3. 以 baseline 棘輪比對 —— **只在這類債務增加時失敗**。

第 3 點是關鍵設計。這不是要我把 73 處既有債務一次改掉（那是需要逐案判讀
語意的工作，不是機械替換該做的事）。它要做的是：**讓這筆帳不再能默默變大**，
並且每次執行都把現況印出來，讓它隨時可見。

回傳 0 / False / None / 空容器本身不必然是錯的 —— 對 `has_data()` 這種
述詞而言 fail-closed 才是正確答案。所以本工具刻意不做自動修正，只做盤點與棘輪。
"""

import argparse
import ast
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_PATH = os.path.join(BASE_DIR, "tools", "fail_open_baseline.json")

SCAN_DIRS = [
    "core", "api", "pipelines", "taiwan_strategy",
    "tools", "scripts", "tests",
]
#: 根目錄下的獨立模組也掃（data_provider.py / analyze.py / main.py ...）
SCAN_ROOT_FILES = True

EXCLUDE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules",
    "scratch", "_archive", "_retired_bak", "data", "price_cache", "modules",
    ".gemini", "experiments",
}

#: 會被視為「廣泛」的例外型別。ValueError/KeyError 等窄例外通常是有意識的取捨。
BROAD_EXCEPTION_NAMES = ("Exception", "BaseException")

#: 回傳值字面量 → 嚴重度。
#:
#: ``open``   回傳一個「看起來像真實讀值」的值 —— 呼叫端無從分辨是量測結果還是失敗。
#: ``closed`` 回傳 False / None / 空容器 —— 對述詞而言是正確的 fail-closed。
#:
#: 'neutral' 歸在 open：它是一個**類別讀值**，看起來就是一個正常的量測結果，
#: 與「資料不足」或「計算拋錯」完全無法區分（core/indicators.py 就是實例）。
SEVERITY_BY_VALUE = {
    "0": "open",
    "0.0": "open",
    "1": "open",
    "1.0": "open",
    "''": "open",
    "'neutral'": "open",
    '"neutral"': "open",
    "'NEUTRAL'": "open",
    '"NEUTRAL"': "open",
    "False": "closed",
    "True": "open",
    "None": "closed",
    "{}": "closed",
    "[]": "closed",
    "set()": "closed",
}


def _describe_return(node: ast.AST) -> str:
    """把回傳值節點描述成穩定的短字串（供 baseline 比對，不依賴絕對路徑）。"""
    if isinstance(node, ast.Constant):
        return repr(node.value)
    if isinstance(node, (ast.Dict, ast.List, ast.Set)):
        if not (getattr(node, "keys", None) or getattr(node, "elts", None)):
            return "{}" if isinstance(node, ast.Dict) else (
                "[]" if isinstance(node, ast.List) else "set()")
    try:
        return ast.unparse(node)
    except Exception:
        return "<unparseable>"


def _is_broad_handler(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:          # 裸 except:
        return True
    name = ast.unparse(handler.type)
    return any(b in name for b in BROAD_EXCEPTION_NAMES)


def scan_source(src: str) -> list:
    """回傳 [(lineno, 回傳值描述, 嚴重度)]；語法錯誤時回傳空清單而非崩潰。"""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []

    findings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        for handler in node.handlers:
            if not _is_broad_handler(handler):
                continue
            # body 必須剛好是單一 return，才是最難察覺的 fail-open 形狀
            if len(handler.body) != 1:
                continue
            stmt = handler.body[0]
            if not isinstance(stmt, ast.Return) or stmt.value is None:
                continue
            desc = _describe_return(stmt.value)
            severity = SEVERITY_BY_VALUE.get(desc)
            if severity is None:
                continue          # 回傳的是計算出來的東西，不是無聲中性值
            findings.append((stmt.lineno, desc, severity))
    return findings


def _iter_python_files():
    for d in SCAN_DIRS:
        root_dir = os.path.join(BASE_DIR, d)
        if not os.path.isdir(root_dir):
            continue
        for root, dirs, files in os.walk(root_dir):
            dirs[:] = [sub for sub in dirs if sub not in EXCLUDE_DIRS]
            for name in files:
                if name.endswith(".py"):
                    yield os.path.join(root, name)

    if SCAN_ROOT_FILES:
        for name in sorted(os.listdir(BASE_DIR)):
            p = os.path.join(BASE_DIR, name)
            if os.path.isfile(p) and name.endswith(".py"):
                yield p


def scan_repo() -> tuple:
    """掃全庫 → (命中表, 實際讀取到的 .py 檔數)。

    回傳檔案數是刻意的：一個回報「乾淨」但其實**一個檔案都沒掃到**的工具，
    語意是「我沒看」而不是「沒問題」—— 那比沒有這個工具更危險。
    但「掃了 N 個檔案、零命中」是**正常且健康的**狀態，不得誤判為工具故障。
    （第一版把「零命中」當故障，結果乾淨 repo 反而會 FAIL，已修正。）
    """
    result = {}
    scanned = 0
    for path in _iter_python_files():
        try:
            with open(path, "r", encoding="utf-8") as f:
                src = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        scanned += 1
        hits = scan_source(src)
        if hits:
            rel = os.path.relpath(path, BASE_DIR).replace("\\", "/")
            result[rel] = hits
    return result, scanned


def load_baseline() -> dict:
    if not os.path.exists(BASELINE_PATH):
        return {}
    try:
        with open(BASELINE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def total_count(per_file: dict) -> int:
    return sum(len(v) for v in per_file.values())


def open_count(per_file: dict) -> int:
    return sum(1 for hits in per_file.values()
               for _, _, sev in hits if sev == "open")


def build_report(current: dict, baseline: dict) -> dict:
    """比對現況與 baseline，回報新增（棘輪失敗）與減少（進步）。"""
    added, reduced = {}, {}
    for path, hits in current.items():
        n_cur, n_base = len(hits), len(baseline.get(path, []))
        if n_cur > n_base:
            added[path] = n_cur - n_base
        elif n_cur < n_base:
            reduced[path] = n_base - n_cur
    for path, base_hits in baseline.items():
        n_base = len(base_hits)
        if path not in current and n_base > 0:
            reduced[path] = n_base          # 檔案被刪/移出掃描範圍
    return {"added": added, "reduced": reduced}


def write_baseline(per_file: dict) -> int:
    payload = {path: [list(h) for h in sorted(hits)]
               for path, hits in sorted(per_file.items())}
    with open(BASELINE_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
    return len(payload)


def _print_report(current: dict, baseline: dict) -> None:
    by_value = {}
    for hits in current.values():
        for _, desc, sev in hits:
            by_value.setdefault((desc, sev), 0)
            by_value[(desc, sev)] += 1
    print("=" * 78)
    print("  Fail-Open Exception Audit (baseline ratchet)")
    print("=" * 78)
    print(f"  掃描檔案數 (有命中): {len(current)}")
    print(f"  命中總數: {total_count(current)}  "
          f"(其中 severity=open: {open_count(current)})")
    print(f"  baseline 總數: {total_count(baseline)}  "
          f"棘輪狀態: {'已建立' if baseline else '未建立'}")
    print("\n  依回傳值分類:")
    for (desc, sev), n in sorted(by_value.items(), key=lambda kv: -kv[1]):
        print(f"    {n:>4}  [{sev:<6}] return {desc}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Fail-open exception ratchet")
    parser.add_argument("--update-baseline", action="store_true",
                        help="以目前掃描結果覆寫 baseline（需人工審核後才執行）")
    parser.add_argument("--no-baseline", action="store_true",
                        help="忽略 baseline，只做盤點（永遠回傳 0）")
    args = parser.parse_args(argv)

    current, n_scanned = scan_repo()
    if n_scanned == 0:
        print("[FAIL] 掃描到零個 .py 檔案 —— 工具沒有真的在掃描，"
              "而不是程式碼乾淨。")
        return 1

    if args.update_baseline:
        n = write_baseline(current)
        print(f"[BASELINE] 已寫入 {n} 個檔案的基準到 "
              f"{os.path.relpath(BASELINE_PATH, BASE_DIR).replace(chr(92), '/')}")
        return 0

    if args.no_baseline:
        _print_report(current, {})
        print("\n[INFO] --no-baseline: 僅盤點，未執行棘輪比對。")
        return 0

    baseline = load_baseline()
    if not baseline:
        _print_report(current, baseline)
        print("\n[FAIL] 找不到 baseline。首次使用請執行："
              "\n       python -m tools.audit_fail_open_excepts --update-baseline")
        return 1

    _print_report(current, baseline)
    delta = build_report(current, baseline)

    if delta["reduced"]:
        n = sum(delta["reduced"].values())
        print(f"\n[INFO] 較 baseline 減少 {n} 處（可考慮收緊 baseline）:")
        for path, k in sorted(delta["reduced"].items()):
            print(f"    -{k}  {path}")

    passed = not delta["added"]
    if not passed:
        n = sum(delta["added"].values())
        print(f"\n[FAIL] fail-open 例外增加了 {n} 處 —— 棘輪已觸發:")
        for path, k in sorted(delta["added"].items()):
            print(f"    +{k}  {path}")
            for lineno, desc, sev in current[path][:6]:
                print(f"         L{lineno}  [{sev}] return {desc}")
        print("\n  原則: 例外不得回傳一個『看起來像真實讀值』的值。"
              "\n  真的要回傳中性值時，必須讓呼叫端分辨得出（例如回傳 None + "
              "明確 reason 欄位）。")
    else:
        print(f"\n[PASS] 無新增 fail-open 例外（總數 {total_count(current)}，"
              f"與 baseline 持平或更少）。")

    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())