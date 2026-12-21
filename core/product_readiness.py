"""
Productization readiness checks for the active trading decision path.

三個層級，而不是一個 bool (2026-10-03 審計後重構)
================================================================================
本模組原本只有 `ready` / `blockers` 兩個欄位，而 `ready` **永遠**是 False：

    核心決策引擎以位元組碼執行（`core/unified_engine.pyc`），
    可稽核的 Python 原始碼不存在 → `state.has_source` 為 False →
    blockers 永遠非空 → ready 永遠 False。

（2026-10-03 更新：原始碼已還原為 126,409 bytes 且經位元組碼等價驗證，
上述「has_source 永遠為 False」已不成立。但 `ready` 仍然、也應該維持 False ——
理由改為「實際被執行的是 .pyc，不是那份可稽核的原始碼」。判準因此從
`has_source` 改綁 `state.loaded_from`，見下方 degradations 的註解。）

一個永遠 False 的欄位不是門禁，是裝飾品。因此 `assert_product_ready()`
寫好了卻從未被 production 呼叫過（grep 全 repo 只有 api/data_bridge.py 呼叫
非 assert 版的 check_product_readiness）—— 你寫了一個會喊「我不 ready」的閘門，
然後把它接在牆上。

現在分成三層，各自對應一個真實問題：

    operational  -- 系統**現在能不能跑出決策**？這才是啟動時該擋的
    ready        -- 系統是否達到**可上線的工程標準**（可稽核的原始碼等）
    paper_only   -- 永遠 True，除非有人明確推翻了它

    blockers     -- 阻擋 operational 的問題（引擎載入不了、版本不符...）
    degradations -- 不阻擋執行，但品質或可稽核性的已知債

`assert_operational()` 是可以安全接進 CLI 與 API 的那道門：
它在今天**不會**讓任何指令死掉，但一旦有人把 .pyc 刪掉或換錯 Python 版本，
它會立刻擋下來並說明原因。
`assert_product_ready()` 保留為「上線前」的那道更嚴格的門。
"""

import os
from typing import Any, Dict, List, Optional

from .runtime_guard import check_runtime
from .source_health import module_source_state


def check_product_readiness() -> Dict[str, Any]:
    """Return explicit blockers instead of treating executable fallback as production-ready."""
    state = module_source_state("core.unified_engine")
    runtime = check_runtime()

    # -- 阻擋實際運作的問題 ---------------------------------------------
    blockers: List[str] = list(runtime["blockers"])

    # 引擎既無原始碼又無位元組碼 -> 根本無法執行，這才是硬的 blocker
    if not state.has_source and not state.pyc_available:
        blockers.append(
            "core.unified_engine 既無原始碼也無位元組碼，決策引擎無法執行")

    operational = not blockers

    # -- 不阻擋執行，但阻止「可上線」評等的問題 --------------------------
    degradations: List[str] = []
    if not state.has_source:
        degradations.append(
            "core.unified_engine lacks auditable Python source "
            "(0-byte .py，決策邏輯不可稽核、無法 diff、無法 code review)")
    # 2026-10-03: 原始碼還原後，這裡的判準改為「實際執行來源」而非「原始碼是否存在」。
    #   只檢查 has_source 會讓狀態變成「原始碼等價且存在 → 無降級 → ready=True」，
    #   但真正被執行的是 .pyc，可稽核性債一點都沒少（且修改 .py 不會生效）。
    #   loaded_from 才是事實來源；tests/test_no_core_import_cycles.py 的
    #   test_assert_product_ready_still_fails_for_bytecode_engine 會守住這件事。
    if state.loaded_from and str(state.loaded_from).lower().endswith(".pyc"):
        if state.has_source:
            degradations.append(
                "UnifiedAssetEngine runs from bytecode (not an auditable execution "
                f"source): 原始碼已還原且經位元組碼等價驗證，但實際載入的是 "
                f"{os.path.basename(str(state.loaded_from))} —— "
                "core/__init__.py 的 fallback finder 讓 .pyc 優先，故修改 .py 不會生效。"
                "切換程序與回復方式見 docs/engine_bytecode_transition.md")
        else:
            degradations.append(
                "UnifiedAssetEngine runs from bytecode fallback "
                "(可執行，但原始碼不可稽核；且 core/__init__.py 的 _attach_staged_entry() "
                "會猴補 analyze()，故重建原始碼本身也不等於行為等價)")
    for w in runtime["warnings"]:
        degradations.append(w)

    # -- 可上線評等：任何 degradation 都擋 --------------------------------
    ready = operational and not degradations

    return {
        "ready": ready,
        "operational": operational,
        "paper_only": True,
        "blockers": blockers,
        "degradations": degradations,
        "unified_engine": {
            "has_source": state.has_source,
            "pyc_available": state.pyc_available,
            "loaded_from": state.loaded_from,
        },
        "runtime": runtime,
    }


def format_readiness_banner(report: Optional[Dict[str, Any]] = None,
                            *, quiet_if_clean: bool = True) -> str:
    """把 readiness 轉成人一眼看得懂的區塊。

    設計意圖：讓「用位元組碼跑」這件事在使用者每天會看到的介面上出現，
    而不是只存在於某個沒人會打開的診斷 JSON 裡。
    """
    r = report if report is not None else check_product_readiness()
    if quiet_if_clean and r["operational"] and not r["degradations"]:
        return ""

    lines = [
        "=" * 70,
        "  產品就緒狀態 (Product Readiness)",
        "=" * 70,
    ]
    if r["operational"]:
        lines.append("  [可執行] 系統目前可以正常產出決策。")
    else:
        lines.append("  [無法執行] 以下問題會阻止系統產出決策:")
        lines.extend(f"     ! {b}" for b in r["blockers"])

    if r["degradations"]:
        lines.append(
            f"  [已知降級] {len(r['degradations'])} 項不影響執行，但阻止上線評等:")
        lines.extend(f"     - {d}" for d in r["degradations"])

    ue = r["unified_engine"]
    if not ue["has_source"] and ue["pyc_available"]:
        lines.append(f"     決策引擎來源: {ue['loaded_from']}")
        lines.append("     注意: 這是位元組碼，原始碼不可稽核。修復進度見")
        lines.append("           tools/recovered_candidates/README.md")

    lines.append(f"  [紙上交易] paper_only={r['paper_only']}（本系統尚未對接實盤下單）")
    lines.append("=" * 70)
    return "\n".join(lines)


def assert_operational() -> None:
    """
    系統若真的跑不出決策就拋出。

    這是**可以安全接進啟動路徑**的那道門：今天它不會讓任何指令失敗，
    但一旦決策引擎的位元組碼資產遺失、或有人在錯誤的 Python 版本下啟動，
    它會立刻擋下來並說明修復方式，而不是讓 69 個 API 端點安靜地回傳空結果。
    """
    report = check_product_readiness()
    if not report["operational"]:
        raise RuntimeError(
            "Nexus QuantOS 無法運作:\n"
            + "\n".join(f"  - {b}" for b in report["blockers"])
            + "\n\n" + format_readiness_banner(report))


def assert_product_ready() -> None:
    """上線前的嚴格門：任何降級都算未就緒。"""
    report = check_product_readiness()
    if not report["ready"]:
        parts: List[str] = []
        if not report["operational"]:
            parts.extend(report["blockers"])
        parts.extend(report["degradations"])
        raise RuntimeError(
            "Product readiness failed: " + "; ".join(parts))


__all__ = [
    "assert_operational",
    "assert_product_ready",
    "check_product_readiness",
    "format_readiness_banner",
]