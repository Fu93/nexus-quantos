# -*- coding: utf-8 -*-
"""
core/macro_params.py
宏觀參數權威單源（無風險利率 / 股權風險溢價 / 全市場 PE 水位）
================================================================================
系統無利率資料源 API（台灣 10Y 公債無免費穩定端點），故採靜態錨點 + 環境變數
動態覆寫入口。任何模組不得自行硬編 rf/ERP/市場PE，一律經由本模組取得。

解析優先序（高 → 低）：
1. get_macro_params(overrides=...) 傳入值（單次呼叫，明示優先）
2. 環境變數 MACRO_RF / MACRO_ERP / MACRO_PE_CURRENT
3. data/macro_overrides.json 的 rf / erp / market_pe_current
4. data/market_pe.json 的 pe_median（僅 PE 水位）
5. 本模組靜態錨點

3、4 兩層是 `main.py refresh-macro` 的落盤產物。該指令寫入後會在同一次
程序內重新呼叫 get_macro_params() 做前後對照，若不讀回這兩個檔案，「動態
解析」與「PE 乘數」都只會印出前後相同的不動值。
"""
import json
import os

# ── 本模組擁有的設定檔位置 ──
_DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
OVERRIDES_FILE = os.path.join(_DATA_DIR, "macro_overrides.json")
PE_STATE_FILE = os.path.join(_DATA_DIR, "market_pe.json")

# 預設錨點（台灣 10Y 公債基準 1.6% / 台灣市場長期 ERP 5.5%，Damodaran 校準）
RISK_FREE_RATE = float(os.environ.get("MACRO_RF", 0.016))
ERP_TW = float(os.environ.get("MACRO_ERP", 0.055))
LAST_UPDATED = "2026-09-23"      # 錨點基準日
SOURCE_NOTE = "台灣10Y公債基準/台灣市場長期ERP(Damodaran校準)/全市場PE錨點15.5x，可經 MACRO_RF/MACRO_ERP/MACRO_PE_CURRENT 環境變數覆寫"

# ── 全市場 PE 水位（市場水位乘數，用於對 PE_RANGES 縮放） ──
MARKET_PE_ANCHOR = 15.5                                    # 台股長期中位數 PE 錨點
PE_MULT_LOW, PE_MULT_HIGH = 0.75, 1.25                     # 乘數 clamp 上下限（防過度縮放）


def _read_json(path):
    """讀設定檔；不存在或壞掉都回 None（設定缺失不得中斷參數解析）。"""
    try:
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _as_positive(value):
    """轉為正浮點；非正或不可解析回 None（避免 pe_mult 除零/反向縮放）。"""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _resolve_pe_current():
    """依優先序解析目前市場 PE 水位，回傳 (值 or None, 來源標籤)。"""
    env = _as_positive(os.environ.get("MACRO_PE_CURRENT"))
    if env is not None:
        return env, "env:MACRO_PE_CURRENT"
    ovr = _read_json(OVERRIDES_FILE)
    if ovr:
        v = _as_positive(ovr.get("market_pe_current"))
        if v is not None:
            return v, f"file:{os.path.basename(OVERRIDES_FILE)}"
    state = _read_json(PE_STATE_FILE)
    if state:
        v = _as_positive(state.get("pe_median"))
        if v is not None:
            return v, f"file:{os.path.basename(PE_STATE_FILE)}"
    return None, "anchor"


_pe_value, PE_SOURCE = _resolve_pe_current()
MARKET_PE_CURRENT = _pe_value if _pe_value is not None else MARKET_PE_ANCHOR


def _resolve_rate(env_key, disk_key, module_default):
    """rf / erp 的同序解析（無對應的 market_pe.json 欄位）。"""
    env = os.environ.get(env_key)
    if env is not None and _as_positive(env) is not None:
        return float(env), f"env:{env_key}"
    ovr = _read_json(OVERRIDES_FILE)
    if ovr:
        v = _as_positive(ovr.get(disk_key))
        if v is not None:
            return v, f"file:{os.path.basename(OVERRIDES_FILE)}"
    return module_default, "anchor"


RISK_FREE_RATE, RF_SOURCE = _resolve_rate("MACRO_RF", "rf", RISK_FREE_RATE)
ERP_TW, ERP_SOURCE = _resolve_rate("MACRO_ERP", "erp", ERP_TW)


def _pe_mult(current):
    """乘數 = MARKET_PE_ANCHOR / MARKET_PE_CURRENT；current<=0 時回退 1.0。"""
    if current is None or current <= 0:
        return 1.0
    return round(min(PE_MULT_HIGH, max(PE_MULT_LOW, MARKET_PE_ANCHOR / current)), 4)


def get_macro_params(overrides=None):
    """取得宏觀參數（含時效與來源標註）。overrides: dict 可對本次調用臨時覆寫
    rf/erp/market_pe_current（market_pe_current 影響 pe_mult 計算）。

    每次呼叫都重新解析環境變數與兩個落盤設定檔，因此 refresh-macro 寫入檔案後
    在同一程序內即可看到前後差異（此處不做模組級快取）。
    """
    rf, rf_src = _resolve_rate("MACRO_RF", "rf", RISK_FREE_RATE)
    erp, erp_src = _resolve_rate("MACRO_ERP", "erp", ERP_TW)
    pe_current, pe_src = _resolve_pe_current()
    if pe_current is None:
        pe_current = MARKET_PE_ANCHOR
    if overrides:
        if _as_positive(overrides.get("rf")) is not None:
            rf, rf_src = float(overrides["rf"]), "caller"
        if _as_positive(overrides.get("erp")) is not None:
            erp, erp_src = float(overrides["erp"]), "caller"
        if _as_positive(overrides.get("market_pe_current")) is not None:
            pe_current, pe_src = float(overrides["market_pe_current"]), "caller"
    return {
        "risk_free_rate": rf,
        "erp": erp,
        "rf_pct": round(rf * 100, 2),
        "erp_pct": round(erp * 100, 2),
        "market_pe_anchor": MARKET_PE_ANCHOR,
        "market_pe_current": pe_current,
        "pe_mult": _pe_mult(pe_current),
        # AUDIT A-21: 靜態錨點可接受，但輸出必須能看出「這是哪一天的基準」與
        #   「是否仍在使用靜態值」，不得只印 Rf 1.6% 讓人誤以為是即時利率。
        "anchor_date": LAST_UPDATED,
        "is_static_anchor": rf_src == "anchor" or erp_src == "anchor" or pe_src == "anchor",
        "last_updated": LAST_UPDATED,
        "source": SOURCE_NOTE,
        "rf_source": rf_src,
        "erp_source": erp_src,
        "market_pe_source": pe_src,
    }
