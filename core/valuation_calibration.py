# -*- coding: utf-8 -*-
"""
core/valuation_calibration.py
離線估值校準自動刷新與回寫工具 (Valuation Calibration Refresh & Code Rewriter)
================================================================================
從歷史已結算回測/實證記錄中，分析各估值模型之實證偏差 (Empirical Bias)，
以 50% 慣性 + 50% 新實證之 EMA 平滑機制計算建議校準係數，並安全回寫至 valuation.py。
"""

import os
import sys
import json
import re
from datetime import datetime
from typing import Dict, Any, List, Optional

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VALUATION_PY_PATH = os.path.join(_BASE, "core", "valuation.py")
REPORT_PATH = os.path.join(_BASE, "data", "valuation_calibration_report.json")
# 2026-10-03 修復（評價報告 2-1）: 這裡原本寫死 "data/valuation_records.json" ——
#   那個檔案**不存在，也沒有任何程式寫它**；真正在累積記錄的是 ValuationTracker
#   寫的 data/valuation_ledger.json（實測 127 筆）。於是
#   `python main.py calibrate-valuation` 永遠讀到 0 筆樣本、每個方法的
#   sample_count 都是 0，校準功能從第一天起就是死的（典型的「寫的人與讀的人
#   不是同一份檔案」）。改成直接引用 tracker 的帳本常數，確保單一來源。
from .valuation_tracker import LEDGER_FILE as LEDGER_PATH   # noqa: E402


def _current_calib() -> Dict[str, float]:
    """讀取當前估值系統中的 METHOD_CALIB 字典"""
    try:
        from core.valuation import METHOD_CALIB
        if isinstance(METHOD_CALIB, dict):
            return dict(METHOD_CALIB)
    except Exception:
        pass

    try:
        from core import valuation
        if hasattr(valuation, "METHOD_CALIB") and isinstance(valuation.METHOD_CALIB, dict):
            return dict(valuation.METHOD_CALIB)
    except Exception:
        pass

    calib = {}
    try:
        with open(VALUATION_PY_PATH, "r", encoding="utf-8") as f:
            content = f.read()
        m = re.search(r"METHOD_CALIB\s*=\s*\{([^}]+)\}", content)
        if m:
            block = m.group(1)
            for line in block.splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    kv = re.search(r"['\"]([^'\"]+)['\"]\s*:\s*([-+]?[0-9]*\.?[0-9]+)", line)
                    if kv:
                        calib[kv.group(1)] = float(kv.group(2))
    except Exception:
        pass
    return calib


def compute_method_calibration(
    min_samples: int = 30,
    records: Optional[List[Dict[str, Any]]] = None,
    output_path: Optional[str] = None,
    existing_calib: Optional[Dict[str, float]] = None
) -> Dict[str, Any]:
    """
    計算估值模型經驗偏差與建議校準值
    """
    if existing_calib is None:
        existing_calib = _current_calib()

    if records is None:
        if os.path.exists(LEDGER_PATH):
            try:
                with open(LEDGER_PATH, "r", encoding="utf-8") as f:
                    records = json.load(f)
            except Exception:
                records = []
        else:
            records = []

    methods_dict = {}

    for method, ext_calib in existing_calib.items():
        # 篩選使用該方法的有效記錄
        matched = [r for r in records if method in r.get("methods_used", []) and float(r.get("fair", 0) or 0) > 0]

        # 優先窗口 T+20
        t20_recs = [r for r in matched if r.get("t20_price") is not None]
        # 備援窗口 T+60
        t60_recs = [r for r in matched if r.get("t60_price") is not None]

        if len(t20_recs) >= min_samples:
            window = "T+20"
            chosen_recs = t20_recs
            prices = [r["t20_price"] for r in chosen_recs]
        elif len(t60_recs) >= min_samples:
            window = "T+60"
            chosen_recs = t60_recs
            prices = [r["t60_price"] for r in chosen_recs]
        else:
            if len(t20_recs) > 0:
                window = "T+20"
                chosen_recs = t20_recs
                prices = [r["t20_price"] for r in chosen_recs]
            elif len(t60_recs) > 0:
                window = "T+60"
                chosen_recs = t60_recs
                prices = [r["t60_price"] for r in chosen_recs]
            else:
                window = None
                chosen_recs = []
                prices = []

        sample_count = len(chosen_recs)
        if chosen_recs:
            biases = [(p / r["fair"] - 1.0) for p, r in zip(prices, chosen_recs) if r.get("fair", 0) > 0]
            empirical_bias = round(sum(biases) / len(biases), 4) if biases else None
        else:
            empirical_bias = None

        if sample_count >= min_samples and empirical_bias is not None:
            status = "ok"
            # EMA 平滑: 50% 歷史慣性 + 50% 實證偏差
            raw_sugg = 0.5 * ext_calib + 0.5 * empirical_bias
            clamped = max(-0.5, min(0.5, raw_sugg))
            suggested_calib = round(clamped, 4)
        else:
            status = "not_enough_samples"
            suggested_calib = None

        methods_dict[method] = {
            "method": method,
            "sample_count": sample_count,
            "window": window,
            "empirical_bias": empirical_bias,
            "existing_calibration": ext_calib,
            "suggested_calibration": suggested_calib,
            "status": status
        }

    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "min_samples": min_samples,
        "total_samples": len(records),
        "total_settled_records": len([r for r in records if r.get("settled")]),
        "methods": methods_dict
    }

    if output_path:
        os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, ensure_ascii=False)

    return report


def apply_calibration_report(
    report_path: Optional[str] = None,
    src_path: Optional[str] = None,
    rebind: bool = True
) -> Dict[str, Any]:
    """
    安全套用建議校準至 valuation.py，保留原有尾端註釋並備份
    """
    target_report = report_path or REPORT_PATH
    target_src = src_path or VALUATION_PY_PATH

    if not os.path.exists(target_report):
        raise FileNotFoundError(f"校準報告未找到: {target_report}")
    if not os.path.exists(target_src):
        raise FileNotFoundError(f"目標源碼未找到: {target_src}")

    with open(target_report, "r", encoding="utf-8") as f:
        rep = json.load(f)

    with open(target_src, "r", encoding="utf-8") as f:
        src_content = f.read()

    base_calib = _current_calib()
    applied = []
    skipped = []

    for method, m_info in rep.get("methods", {}).items():
        if m_info.get("status") == "ok" and m_info.get("suggested_calibration") is not None:
            new_val = m_info["suggested_calibration"]
            old_val = m_info.get("existing_calibration", 0.0)
            applied.append({
                "method": method,
                "from": old_val,
                "to": new_val
            })
        else:
            skipped.append({
                "method": method,
                "reason": m_info.get("status")
            })

    # 回寫 source code
    new_lines = []
    lines = src_content.splitlines(keepends=True)
    for line in lines:
        mod_line = line
        for app in applied:
            m = app["method"]
            to_val = app["to"]
            # 匹配 'm': old_val 或 "m": old_val 並替換，保留後方註解
            pat = re.compile(rf"(['\"]{m}['\"]\s*:\s*)([-+]?[0-9]*\.?[0-9]+)(.*)")
            if pat.search(mod_line):
                mod_line = pat.sub(rf"\g<1>{to_val}\g<3>", mod_line)
        new_lines.append(mod_line)

    rewritten_src = "".join(new_lines)
    if "# backup_method_calib" not in rewritten_src:
        rewritten_src = f"# backup_method_calib = {base_calib}\n" + rewritten_src

    with open(target_src, "w", encoding="utf-8") as f:
        f.write(rewritten_src)

    # 備份更新至報告
    rep["last_apply"] = {
        "backup_method_calib": base_calib,
        "applied_changes": applied,
        "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    }

    with open(target_report, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=2, ensure_ascii=False)

    return {
        "applied": applied,
        "skipped": skipped,
        "source_rewritten": True
    }
