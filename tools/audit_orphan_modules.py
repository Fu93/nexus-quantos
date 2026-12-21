# -*- coding: utf-8 -*-
"""
tools/audit_orphan_modules.py
孤兒模組棘輪 (Orphan Module Ratchet)
================================================================================

為什麼需要這個工具 (2026-10-10, 核心孤兒模組深度研究)
--------------------------------------------------------------------------------
實測 `core/` 底下同時存在六個「零生產呼叫者」的完整模組：

  engine_health.py / volume_cost_anchor.py / risk_control.py /
  alpha_to_execution_pipeline.py / cross_market_arbitrage_engine.py /
  cache_manager.py

它們都不是草稿（全部 TRACKED），有的甚至**曾經接線過**（engine_health 在
2026-09-26 被接入 unified_engine，重構時被抹除、後續版本沒有帶回）。問題不在
程式碼品質，而在流程：一個檔案只要有測試、能 import，就會一路綠燈通過 CI ——
而「沒有任何人生產路徑呼叫它」這件事，目前沒有任何閘門看得見。

孤兒模組的代價不是磁碟空間，而是三個具體風險：
  1. **假成功**：cross_market 的兩腿全被拒仍回報 EXECUTED（實測），
     上層無從察覺；alpha_to_execution 恆報 COMPLETED。
  2. **雙胞胎**：孤兒常與生產路徑的實作語意分歧（risk_control 讀真實持倉、
     fail-closed；facade 內那份只看本輪掃描結果、fail-open），維護者以為被保護了。
  3. **重構失憶**：曾被接線的模組會靜默掉線，而沒有測試斷言它仍被呼叫。

本工具是棘輪，不是警告：
  1. 盤點 `core/` 下**零生產呼叫者**的模組；
  2. 與 `tools/orphan_modules_baseline.json` 比對 —— **只在新孤兒出現時失敗**。

「生產呼叫者」定義：任何非 `tests/`、`tools/`、`research/`、`scratch/`、
`_archive/` 的檔案（含 .py / .yaml / .json / .md 等文字檔）中出現該模組的
import 路徑或模組路徑字串。純測試引用不算 —— 只有自己測試在用的模組仍是孤兒，
診斷會另外列出 test/other 引用數供判斷。

退出碼: 0 = 通過; 1 = 棘輪觸發或 baseline 缺失。
用法:
    python -m tools.audit_orphan_modules
    python -m tools.audit_orphan_modules --no-baseline
    python -m tools.audit_orphan_modules --update-baseline   # 人工審核後收緊
"""

import argparse
import json
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_PATH = os.path.join(BASE_DIR, "tools", "orphan_modules_baseline.json")

#: 新出現、尚未經人工審核的孤兒在 triage 中的預設值
DEFAULT_TRIAGE_NOTE = "待人工審核（本次 --update-baseline 新增，尚未判讀）"

SCAN_PACKAGES = ["core"]

EXCLUDE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules",
    "scratch", "_archive", "_retired_bak", "data", "price_cache", "modules",
    ".gemini", "experiments", "dist", "build", ".mypy_cache", ".ruff_cache",
}

#: 這些目錄不算「生產呼叫者」
#:   tests/tools/research/scratch/_archive —— 純測試或開發引用不算採用；
#:   docs —— 文件「提到」一個模組不是「呼叫」它（實測：docs 曾讓六個已知孤兒
#:   全部誤判為有引用，因為 changelog 與稽核報告會寫出 core.x.y 全名）。
#:   .tmp / logs —— 2026-10-20：稽核工具自己寫出的報告（含 core/xxx 路徑）被當成
#:   生產引用，讓所有孤兒一次消失（實測：一份 .tmp/*.json 稽核報告使 orphans 由 1 變 0，
#:   `test_update_baseline_preserves_human_triage` 因此無種子可用而失敗）。暫存產物
#:   與日誌永遠不是採用證據。
NON_PRODUCTION_DIRS = (
    "tests", "tools", "research", "scratch", "_archive", "docs", ".tmp", "logs",
)

TEXT_EXT = (".py", ".yaml", ".yml", ".json", ".toml", ".cfg", ".ini", ".md", ".txt", ".sh", ".bat")

#: import 路徑（core.x.y / core/x/y）與相對 import（from .x import / from ..x.y import）
_DOTTED_RE = re.compile(r"\bcore\.([A-Za-z_][\w.]*)")
_SLASH_RE = re.compile(r"\bcore[/\\]([A-Za-z_][\w/\\]*)")
_FROM_CORE_RE = re.compile(r"from\s+core\s+import\s+([^\n#]+)")
_REL_IMPORT_RE = re.compile(r"from\s+\.+([A-Za-z_][\w.]*)\s+import")

#: 已知的合法孤兒來源（不掃描）
_SKIP_NAMES = {"__init__.py", "conftest.py"}


def _candidate_modules():
    """回傳 {模組路徑: abs_path}，模組路徑以 POSIX 相對路徑表示（不含 .py）。"""
    found = {}
    for pkg in SCAN_PACKAGES:
        root_dir = os.path.join(BASE_DIR, pkg)
        if not os.path.isdir(root_dir):
            continue
        for root, dirs, files in os.walk(root_dir):
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
            for name in files:
                if not name.endswith(".py") or name in _SKIP_NAMES:
                    continue
                abs_path = os.path.join(root, name)
                rel = os.path.relpath(abs_path, BASE_DIR).replace("\\", "/")
                found[rel[:-3]] = abs_path
    return found


def _iter_referrer_files():
    for root, dirs, files in os.walk(BASE_DIR):
        dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
        for name in files:
            if not name.endswith(TEXT_EXT):
                continue
            abs_path = os.path.join(root, name)
            rel = os.path.relpath(abs_path, BASE_DIR).replace("\\", "/")
            yield rel, abs_path


def _is_production(rel: str) -> bool:
    head = rel.split("/", 1)[0]
    if head in NON_PRODUCTION_DIRS:
        return False
    # 散文類文件（Markdown / 純文字）不觸發任何程式碼，不算呼叫者
    if rel.lower().endswith((".md", ".txt")):
        return False
    return True


def _module_tokens(src: str, rel_referrer: str):
    """抽出一個檔案中引用到的 core.* 模組路徑集合。"""
    tokens = set()

    for m in _DOTTED_RE.finditer(src):
        tokens.add("core/" + m.group(1).replace(".", "/"))

    for m in _SLASH_RE.finditer(src):
        tokens.add("core/" + m.group(1).replace("\\", "/"))

    for m in _FROM_CORE_RE.finditer(src):
        body = m.group(1)
        for part in body.split(","):
            token = part.strip().split(" as ")[0].strip().strip("()")
            if re.fullmatch(r"[A-Za-z_][\w.]*", token):
                tokens.add("core/" + token.replace(".", "/"))

    # core/ 套件內部的相對 import（from .engine_health import ...）
    if rel_referrer.startswith("core/"):
        pkg_dir = os.path.dirname(rel_referrer)
        for m in _REL_IMPORT_RE.finditer(src):
            target = os.path.normpath(os.path.join(pkg_dir, m.group(1).replace(".", "/")))
            tokens.add(target.replace("\\", "/"))

    return tokens


def scan_repo():
    """回傳 (orphans, stats)；orphans: {模組路徑: {...}}。"""
    candidates = _candidate_modules()
    prod_refs = {rel: set() for rel in candidates}
    test_refs = {rel: 0 for rel in candidates}

    scanned = 0
    for rel_referrer, abs_path in _iter_referrer_files():
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                src = f.read()
        except (OSError, UnicodeDecodeError):
            continue
        scanned += 1
        is_prod = _is_production(rel_referrer)
        for token in _module_tokens(src, rel_referrer):
            if token not in candidates:
                continue
            if token == rel_referrer[:-3]:
                continue  # 自己引用自己不算
            if is_prod:
                prod_refs[token].add(rel_referrer)
            else:
                test_refs[token] += 1

    orphans = {}
    for rel, refs in prod_refs.items():
        if refs:
            continue
        orphans[rel] = {
            "test_or_other_refs": test_refs[rel],
            "path": rel + ".py",
        }

    stats = {
        "candidate_modules": len(candidates),
        "files_scanned": scanned,
    }
    return orphans, stats


def load_baseline_payload():
    """讀出 baseline 的**完整** payload（含 note / triage 等人工欄位）。

    只回傳 orphans 會弄丟審核紀錄：`--update-baseline` 需要沿用上一個版本
    的人工 triage，所以必須看得到整份文件。
    """
    if not os.path.exists(BASELINE_PATH):
        return None
    try:
        with open(BASELINE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def load_baseline():
    data = load_baseline_payload()
    if data is None:
        return None
    mods = data.get("orphans")
    if isinstance(mods, dict):
        return mods
    if isinstance(mods, list):
        return {k: {} for k in mods}
    return {}


def write_baseline(orphans, previous=None):
    """覆寫 baseline，並**沿用**上一份的人工 triage 審核紀錄。

    為什麼要沿用：`--update-baseline` 的語意是「人工審核後收緊基準」。
    triage 記載的是每個孤兒的處置理由（死亡遺產／該接而未接／建置期依賴）。
    舊版直接重建 payload，等於一次合法的收緊動作會**靜默清空所有審核紀錄**，
    下一個人只能從零重新判讀 —— 這與本工具存在的理由（避免『重構失憶』）
    正好相反。

    新出現、沒有審核紀錄的孤兒會標上 `DEFAULT_TRIAGE_NOTE`，讓
    「未經審核」在檔案裡看得見，而不是留白。
    已不再孤兒的舊紀錄**不刪除**，改由 main() 提示人工清理（不靜默丟資料）。
    """
    triage = {}
    if isinstance(previous, dict) and isinstance(previous.get("triage"), dict):
        triage = {str(k): v for k, v in previous["triage"].items()}

    current_paths = {info.get("path", rel + ".py") for rel, info in orphans.items()}
    for path in sorted(current_paths):
        triage.setdefault(path, DEFAULT_TRIAGE_NOTE)

    payload = {
        "note": (
            "core/ 孤兒模組棘輪（零生產呼叫者）。此基準只允許縮小：新增孤兒模組會讓 CI 失敗。"
            "每個項目都必須經人工審核 —— 判定為『死亡遺產』者應移除，"
            "判定為『該接而未接』者應接線後自 baseline 刪除。"
            "triage 欄位為人工審核紀錄，--update-baseline 會保留。"
        ),
        "total": len(orphans),
        "orphans": {rel: orphans[rel] for rel in sorted(orphans)},
        "triage": {k: triage[k] for k in sorted(triage)},
    }
    with open(BASELINE_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return payload["total"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Orphan module ratchet (core/)")
    parser.add_argument("--update-baseline", action="store_true",
                        help="以目前掃描結果覆寫 baseline（需人工審核後才執行）")
    parser.add_argument("--no-baseline", action="store_true",
                        help="忽略 baseline，只做盤點（永遠回傳 0）")
    args = parser.parse_args(argv)

    orphans, stats = scan_repo()

    if stats["files_scanned"] == 0 or stats["candidate_modules"] == 0:
        print("[FAIL] 掃描到零個檔案或零個候選模組 —— 工具沒有真的在掃描，"
              "而不是程式碼健康。")
        return 1

    print("=" * 78)
    print("  Orphan Module Audit (core/ production-callers ratchet)")
    print("=" * 78)
    print(f"  掃描文字檔數: {stats['files_scanned']}")
    print(f"  core/ 候選模組數: {stats['candidate_modules']}")
    print(f"  零生產呼叫者模組數: {len(orphans)}")
    for rel in sorted(orphans):
        n = orphans[rel]["test_or_other_refs"]
        print(f"    {rel}.py  (非生產引用: {n})")

    if args.update_baseline:
        previous = load_baseline_payload()
        total = write_baseline(orphans, previous=previous)
        print(f"\n[BASELINE] 已寫入（total={total}）到 "
              f"{os.path.relpath(BASELINE_PATH, BASE_DIR).replace(chr(92), '/')}")
        kept = sorted((previous or {}).get("triage", {}) or {})
        print(f"[BASELINE] 沿用 {len(kept)} 筆人工 triage 審核紀錄。")
        current_paths = {info.get("path", rel + ".py") for rel, info in orphans.items()}
        stale = [k for k in kept if k not in current_paths]
        if stale:
            print("[INFO] 以下 triage 紀錄已不再對應任何孤兒，請人工確認後刪除：")
            for k in stale:
                print(f"    - {k}")
        for path in sorted(current_paths):
            if path not in kept:
                print(f"[WARN] 新孤兒尚無審核紀錄，已標記為待審核: {path}")
        return 0

    if args.no_baseline:
        print("\n[INFO] --no-baseline: 僅盤點，未執行棘輪比對。")
        return 0

    baseline = load_baseline()
    if baseline is None:
        print("\n[FAIL] 找不到或無法解析 baseline。首次使用請執行："
              "\n       python -m tools.audit_orphan_modules --update-baseline")
        return 1

    print(f"\n  baseline 孤兒數: {len(baseline)}")

    added = sorted(set(orphans) - set(baseline))
    adopted = sorted(set(baseline) - set(orphans))

    for rel in adopted:
        print(f"[INFO] 已不再孤兒（可收緊 baseline）: {rel}.py")

    if added:
        print(f"\n[FAIL] 新增了 {len(added)} 個零生產呼叫者的模組 —— 棘輪已觸發：")
        for rel in added:
            print(f"    + {rel}.py")
        print("\n  原則：core/ 下的模組必須有生產呼叫者，或明確標記為候選。"
              "\n    1. 接線：讓真正的生產路徑 import 並使用它；"
              "\n    2. 或刪除/移入 _archive/：沒有人呼叫的完整模組是維護負債；"
              "\n    3. 若是刻意的研究/工具模組，請放進 tools/ 或 research/，"
              "\n       那些目錄不在本棘輪的範圍內。"
              "\n  註：只有測試引用不算採用 —— 測試只證明它能跑，不證明它被用。")
        return 1

    print(f"\n[PASS] 無新增孤兒模組（{len(orphans)} 個，與 baseline 持平或更少）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
