#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
tools/engine_ab_compare.py — 決策引擎 A/B 影子驗證（.pyc vs .py）
================================================================================
用途
--------------------------------------------------------------------------------
在**不改動載入來源**的前提下，讓兩個版本的全資產決策引擎對同一批標的各產出一次
決策卡，逐欄位比對，用實證回答一個問題：

    「把 core/__init__.py 的 fallback finder 拿掉、改用 core/unified_engine.py
      當正式來源，行為會不會變？」

為什麼需要它（而不只是相信 tools/verify_pyc_equiv.py）
--------------------------------------------------------------------------------
verify_pyc_equiv.py 已證明兩者位元組碼等價（MATCH，16 個 code object），但那是
**靜態**證明，看不到三件動態的事：

  1. `core/__init__.py:_attach_staged_entry()` 會猴補 `analyze()` —— 換來源後
     這個猴補是否仍正確附著。
  2. 引擎內部若有模組層級的狀態（lru_cache、dict 快取）或依賴 `__file__` 的行為，
     換來源可能改變。
  3. 等價性驗證忽略行號；若某處依賴 traceback/行號或 `__file__` 路徑，靜態驗證看不到。

比對設計（公平性的關鍵）
--------------------------------------------------------------------------------
兩個引擎在**同一個行程**內依序執行，且共用同一組底層資料層模組
（`core.data_provider` 等只會被 import 一次）→ 第二次執行會命中第一次建立的
LRU/檔案快取，因此兩邊看到的行情輸入相同。這排除了「兩次抓到的資料不同」
被誤判成「引擎行為不同」的可能。

已知的雜訊欄位（時間戳、時鐘依賴的字串）會被單獨歸類為 `time_dependent`，
不計入語意差異，但仍完整列出。

用法
--------------------------------------------------------------------------------
    python -X utf8 tools/engine_ab_compare.py                      # 預設標的
    python -X utf8 tools/engine_ab_compare.py 2330 2317 BTCUSDT    # 自訂標的
    python -X utf8 tools/engine_ab_compare.py --json out.json      # 另存完整結果

離開碼：0 = 語意一致；1 = 有語意差異；2 = 執行失敗（無法完成比對）
"""

import argparse
import dataclasses
import datetime as _dt
import json
import os
import re
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

DEFAULT_TICKERS = ["2330", "2317", "2454", "BTCUSDT", "ETHUSDT"]

# 時間依賴的內容：分析時間戳、日期等。這類差異不是引擎語意差異。
_TIME_PATTERNS = [
    re.compile(r"\d{4}-\d{2}-\d{2}"),
    re.compile(r"\d{1,2}:\d{2}(:\d{2})?"),
    re.compile(r"\[\d{1,2}:\d{2}\]"),
]


def _jsonable(obj, _depth=0):
    """把 dataclass / datetime / set / tuple 轉成可比較的純 JSON 結構。"""
    if _depth > 12:
        return repr(obj)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _jsonable(getattr(obj, f.name), _depth + 1)
                for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(k): _jsonable(v, _depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v, _depth + 1) for v in obj]
    if isinstance(obj, set):
        return sorted(_jsonable(v, _depth + 1) for v in obj)
    if isinstance(obj, (_dt.datetime, _dt.date, _dt.time)):
        return obj.isoformat()
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        # float 收斂到固定精度，避免 repr 差異（NaN 需特別處理）
        if isinstance(obj, float):
            if obj != obj:
                return "NaN"
            if obj in (float("inf"), float("-inf")):
                return str(obj)
            return round(obj, 10)
        return obj
    return repr(obj)


def _looks_time_dependent(a, b):
    """兩段字串只差在時間/日期時，視為時間依賴而非語意差異。"""
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    na, nb = a, b
    for pat in _TIME_PATTERNS:
        na = pat.sub("<T>", na)
        nb = pat.sub("<T>", nb)
    return na == nb and a != b


def _fmt_variants(v):
    """一個數值可能的字串呈現（含千分位/不同小數位），用於辨識「數字被寫進文字」。"""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return []
    out = set()
    for spec in ("{}", "{:.1f}", "{:.2f}", "{:.3f}", "{:,.0f}", "{:,.1f}", "{:,.2f}", "{:,.3f}"):
        try:
            out.add(spec.format(v))
        except (ValueError, TypeError):
            pass
    return sorted(out, key=len, reverse=True)


def _string_diff_is_noise(sa, sb, noisy_value_pairs):
    """字串差異若只是「某個已知雜訊數值的另一種寫法」，就不是語意差異。

    實例：`dimensions[0].desc` 內嵌「未平倉持倉量 (OI): 97,559.7」，
    而 `raw_data.oi` 已被對照組判定為即時資料雜訊（97559.697 vs 97555.038）。
    同一個數字換個格式出現在文字裡，仍然是同一筆雜訊。
    """
    if not isinstance(sa, str) or not isinstance(sb, str):
        return False
    for va, vb in noisy_value_pairs:
        for fa in _fmt_variants(va):
            if fa not in sa:
                continue
            for fb in _fmt_variants(vb):
                if fb in sb and sa.replace(fa, "<N>") == sb.replace(fb, "<N>"):
                    return True
    return False


def _diff(a, b, path=""):
    """遞迴比對兩個已 _jsonable 的結構，回傳 (語意差異, 時間依賴差異) 清單。"""
    sem, time_dep = [], []
    if type(a) is not type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float))):
        sem.append((path, a, b))
        return sem, time_dep

    def _child(key):
        # 根層不得產生前導點（實測 bug：path="" 時 f"{path}.{key}" 會得到 ".b.c"）
        return f"{path}.{key}" if path else str(key)

    if isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                sem.append((_child(k), a.get(k, "<缺失>"), b.get(k, "<缺失>")))
            else:
                s, t = _diff(a[k], b[k], _child(k))
                sem += s
                time_dep += t
    elif isinstance(a, list):
        if len(a) != len(b):
            sem.append((f"{path}[]", f"len={len(a)}", f"len={len(b)}"))
        for i, (x, y) in enumerate(zip(a, b)):
            s, t = _diff(x, y, f"{path}[{i}]")
            sem += s
            time_dep += t
    else:
        if a != b:
            if _looks_time_dependent(a, b):
                time_dep.append((path, a, b))
            else:
                sem.append((path, a, b))
    return sem, time_dep


# ── 引擎載入 ──────────────────────────────────────────────────────────────────

def load_engine_from_pyc():
    """目前正式路徑：core/__init__.py 的 fallback finder 讓同層 .pyc 優先。"""
    import core.unified_engine as ue
    return ue


def load_engine_from_source():
    """模擬切換後的世界：移除 fallback finder，重新 import 讓 .py 生效。

    必須重跑 core/__init__.py 對 class 做的事（_attach_staged_entry 猴補與
    兩個揭露旗標），否則差異會來自「少了猴補」而不是「換了來源」——
    那會讓整個比對失去意義。
    """
    import core
    import importlib

    sys.meta_path = [f for f in sys.meta_path
                     if not isinstance(f, core._CoreBytecodeFallbackFinder)]
    sys.modules.pop("core.unified_engine", None)
    ue = importlib.import_module("core.unified_engine")
    ue.__bytecode_fallback__ = str(getattr(ue, "__file__", "")).lower().endswith(".pyc")
    ue.__engine_source__ = getattr(ue, "__file__", "")
    core._attach_staged_entry(ue)
    return ue


def run_cards(ue, tickers):
    """對每個標的跑一次 analyze()，回傳 {ticker: card 或 error}。"""
    out = {}
    for t in tickers:
        try:
            card = ue.UnifiedAssetEngine(t).analyze()
            out[t] = _jsonable(card)
        except Exception as e:  # noqa: BLE001
            out[t] = {"__error__": f"{type(e).__name__}: {e}",
                      "__traceback__": traceback.format_exc()[-800:]}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="決策引擎 A/B 影子驗證（.pyc vs .py）")
    ap.add_argument("tickers", nargs="*", default=None, help="標的代碼（預設一組台股+加密）")
    ap.add_argument("--json", dest="json_out", default=None, help="把完整結果寫成 JSON")
    args = ap.parse_args(argv)

    tickers = args.tickers or DEFAULT_TICKERS

    print("=" * 78)
    print("決策引擎 A/B 影子驗證（.pyc 引擎 vs .py 引擎）")
    print("=" * 78)

    ue_pyc = load_engine_from_pyc()
    src_pyc = getattr(ue_pyc, "__file__", "?")
    print(f"[A] 現行來源 : {src_pyc}")
    print(f"    猴補已掛 : {getattr(ue_pyc.UnifiedAssetEngine, '_staged_entry_hooked', False)}")
    cards_pyc = run_cards(ue_pyc, tickers)

    # ── 對照組（control）────────────────────────────────────────────────────
    # 同一個引擎、同一份程式，跑第二次。凡是在「自己 vs 自己」就會變動的欄位，
    # 都是即時資料或時鐘造成的雜訊，不能當成引擎差異。沒有這組對照，任何
    # live 欄位（未平倉量、資金費率…）都會被誤判成「換來源導致行為改變」。
    print("[A'] 對照組   : 同一引擎重跑一次（偵測即時資料漂移）")
    cards_pyc2 = run_cards(ue_pyc, tickers)

    ue_src = load_engine_from_source()
    src_src = getattr(ue_src, "__file__", "?")
    print(f"[B] 候選來源 : {src_src}")
    print(f"    猴補已掛 : {getattr(ue_src.UnifiedAssetEngine, '_staged_entry_hooked', False)}")

    if str(src_pyc).lower().endswith(".pyc") == str(src_src).lower().endswith(".pyc"):
        print("[FATAL] 兩個引擎的來源型態相同 —— 比對前提不成立（finder 未被繞過？）")
        return 2

    cards_src = run_cards(ue_src, tickers)

    print("-" * 78)
    all_sem, all_time, errored, noisy = {}, {}, {}, {}
    for t in tickers:
        a, a2, b = cards_pyc[t], cards_pyc2[t], cards_src[t]
        if isinstance(a, dict) and "__error__" in a:
            errored[t] = ("A", a["__error__"])
        if isinstance(b, dict) and "__error__" in b:
            errored[t] = ("B", b["__error__"])

        # 對照組差異 → 雜訊欄位集合（只比對路徑，不比對值）＋雜訊數值配對
        ctrl = _diff(a, a2, path=t)[0]
        noise_paths = {p for p, _, _ in ctrl}
        noise_pairs = [(va, vb) for _, va, vb in ctrl
                       if isinstance(va, (int, float)) and isinstance(vb, (int, float))
                       and not isinstance(va, bool) and not isinstance(vb, bool)]

        sem, td = _diff(a, b, path=t)
        # 把「自我對照也會變」的路徑、以及「內嵌了雜訊數值」的字串，從語意差異中剔除
        def _is_noise(p, va, vb):
            if p in noise_paths:
                return True
            if _string_diff_is_noise(va, vb, noise_pairs):
                return True
            return False

        noisy[t] = [(p, va, vb) for p, va, vb in sem if _is_noise(p, va, vb)]
        sem = [(p, va, vb) for p, va, vb in sem if not _is_noise(p, va, vb)]
        # 也剔除只在時間字串上不同的
        sem = [(p, va, vb) for p, va, vb in sem if not _looks_time_dependent(va, vb)]

        all_sem[t], all_time[t] = sem, td
        flag = "一致" if not sem else f"[*] {len(sem)} 處語意差異"
        extra = f"（排除 {len(noisy[t])} 處即時資料/時鐘雜訊）" if noisy[t] else ""
        print(f"  {t:<10} {flag} {extra}")

    print("-" * 78)
    total_sem = sum(len(v) for v in all_sem.values())
    total_time = sum(len(v) for v in all_time.values())
    total_noise = sum(len(v) for v in noisy.values())

    if total_noise:
        print(f"[已排除的雜訊] {total_noise} 處（同一引擎重跑就會變 → 即時資料或時鐘）：")
        for t in tickers:
            for path, va, vb in noisy[t][:10]:
                print(f"  {path}: A={str(va)[:60]} | A'={str(vb)[:60]}")
    if total_sem:
        print(f"[差異明細] 共 {total_sem} 處語意差異：")
        for t in tickers:
            for path, va, vb in all_sem[t][:40]:
                print(f"  {path}\n      A(.pyc) = {str(va)[:160]}\n      B(.py)  = {str(vb)[:160]}")
    if total_time:
        print(f"[時間依賴] 共 {total_time} 處（不計入語意差異）：")
        for t in tickers:
            for path, va, vb in all_time[t][:10]:
                print(f"  {path}: A={str(va)[:70]} | B={str(vb)[:70]}")
    if errored:
        print("[例外] 有標的無法產出決策卡：")
        for t, (side, err) in errored.items():
            print(f"  {t} ({side}): {err[:200]}")

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({"tickers": tickers,
                       "engine_a": src_pyc, "engine_b": src_src,
                       "cards_a": cards_pyc, "cards_a_control": cards_pyc2,
                       "cards_b": cards_src,
                       "semantic_diffs": {k: [list(map(str, d)) for d in v] for k, v in all_sem.items()},
                       "excluded_noise": {k: [list(map(str, d)) for d in v] for k, v in noisy.items()},
                       "time_dependent_diffs": {k: [list(map(str, d)) for d in v] for k, v in all_time.items()}},
                      f, ensure_ascii=False, indent=1)
        print(f"[已寫出] {args.json_out}")

    print("=" * 78)
    if errored:
        print("結論：比對未完成（有標的失敗），不得據此判斷等價性。")
        return 2
    if total_sem:
        print(f"結論：兩個引擎有 {total_sem} 處語意差異（已排除 {total_noise} 處即時資料雜訊）"
              f" —— 切換前必須先查清楚。")
        return 1
    print(f"結論：{len(tickers)} 個標的的決策卡逐欄位一致"
          f"（已排除 {total_noise} 處即時資料/時鐘雜訊、{total_time} 處時間依賴差異）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
