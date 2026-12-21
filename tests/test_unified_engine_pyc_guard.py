# -*- coding: utf-8 -*-
"""
tests/test_unified_engine_pyc_guard.py
================================================================================
決策引擎「原始碼為權威來源」守衛。

背景：core/unified_engine.py 曾是 126KB 的權威來源，後被還原為原始碼並以
tools/verify_pyc_equiv.py 驗證與退役 .pyc 等價。core/__init__.py 內仍安裝了
_CoreBytecodeFallbackFinder，若同層出現 .pyc 會反過來遮蔽原始碼 —— 那會造成
「改了 .py 卻跑舊 .pyc」的綠色假象。本檔把 CI hygiene job 的內聯檢查固定成
可重跑的測試，避免它只在 CI 裡以一大段 shell 存在。
"""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
ENGINE_SRC = ROOT / "core" / "unified_engine.py"
ENGINE_PYC = ROOT / "core" / "unified_engine.pyc"


def test_engine_source_present_and_substantial():
    assert ENGINE_SRC.exists(), f"權威引擎原始碼缺失: {ENGINE_SRC}"
    assert ENGINE_SRC.stat().st_size > 50_000, (
        f"引擎原始碼過小 ({ENGINE_SRC.stat().st_size} bytes)，疑似被半成品 stub 覆蓋"
    )
    # 語法必須可乾淨編譯（語意無損的第一道防線）
    compile(ENGINE_SRC.read_text(encoding="utf-8"), str(ENGINE_SRC), "exec")


def test_no_shadowing_pyc_beside_source():
    assert not ENGINE_PYC.exists(), (
        f"{ENGINE_PYC} 不應存在 —— 它會遮蔽原始碼，讓人誤以為 .pyc 仍是權威"
    )


def test_module_actually_loads_from_source():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import core.unified_engine as ue

    assert str(ue.__file__).endswith(".py"), f"引擎仍由位元組碼載入: {ue.__file__}"
