# -*- coding: utf-8 -*-
"""
core/concentration_guard.py
機構級投資組合集中度約束引擎 (Portfolio Concentration Guard)

設計理念:
防範單一股票評分過高時，投資組合大量押注同一二級產業族群或高相關幣種，
導致遭遇系統性逆風或族群出貨時引發同質連鎖停損。

核心規則:
1. 台股二級產業族群上限: 單一族群在最終推薦組合中上限 MAX_PER_SECTOR (預設 2 檔)。
2. 加密貨幣相關群上限: 單一高相關群做多曝險不超過總風險預算 CONC_CAP_RATIO (預設 35%)。

2026-09-30 審查澄清 (debug-deep12) — 哪些已接、哪些不該接:
─────────────────────────────────────────────────────────────
【已接上線】enforce_twse_sector_limit()
    台股族群 2 檔上限。已有生產呼叫端:
      core/funnel_screener.py:660 · dashboard.py:175 · main.py:1478
    注意: main.py 的呼叫端只印警報, `allowed/blocked` 未被套用 (純稽核);
          funnel 與 dashboard 的呼叫端有 try/except 降級, 例外時檢查略過。

【不該接 (crypto 專用)】concentration_guard() / evaluate_portfolio_risk()
                        / get_concentration_adjusted_size()
    這三個函式操作的是 CORR_GROUPS (BTC-ETH / SOL-索拉納系 / L1-大漲 …) 與
    _CRYPTO_QUOTE_SUFFIXES (USDT/USDC/BUSD/FDUSD/PERP), 屬於**加密貨幣相關性
    配對策略**的風控, 與台股選股管線無資料流關係 —— 台股 funnel 不會產出這種
    position 結構, 因此「零生產呼叫端」是**正確狀態**, 不是漏接。
    (2026-09-30 之前的審查報告曾誤標為「台股風控空轉」, 此處更正。)
    保留實作供加密策略未來接線; 另注意這三函式對缺欄位採 .get(key, 0) 容錯,
    缺 risk_pct/capital/side 時會靜默視為 0 → 一律合規, 接線前須先補輸入契約。
"""

import os
import sys
from typing import List, Dict, Any, Tuple, Optional, Union

# 參數標準
CONC_CAP_RATIO = 0.35   # 單一相關群做多曝險 <= 總風險預算 35%
MAX_PER_SECTOR = 2      # 同一二級產業族群在 TOP 組合中最多允許入選檔數 (嚴控骨牌連鎖)
CORR_BIN_THRESH = 0.70  # 相關性 >= 0.70 視為同一風險群
MIN_GROUP_SIZE = 2      # 至少 2 幣/股才算「群」


def get_stock_sector(code: str) -> str:
    """查詢台股標的所屬二級產業族群 (透過 SectorEngine 圖譜)"""
    clean = str(code).upper().replace(".TWO", "").replace(".TW", "").strip()
    try:
        from core.sector_engine import SectorEngine
        prof = SectorEngine().get_stock_profile(clean, include_peers=False)
        if prof and prof.get("sector_name"):
            return prof["sector_name"]
    except Exception:
        pass
    return "其他/未分類"


def enforce_twse_sector_limit(
    candidates: List[Any],
    max_per_sector: int = MAX_PER_SECTOR
) -> Tuple[List[Any], List[Dict[str, Any]], Dict[str, int]]:
    """
    對台股候選名單或 TOP 決策卡執行族群集中度硬性熔斷 (Sector Concentration Guard)。
    
    支援格式:
    - candidates: list[FunnelCandidate] | list[DecisionCard] | list[dict] | list[str]
    - max_per_sector: 單一族群上限檔數 (預設 2 檔)
    
    回傳:
    - (allowed, blocked, sector_counts)
    """
    allowed: List[Any] = []
    blocked: List[Dict[str, Any]] = []
    sector_counts: Dict[str, int] = {}

    for item in candidates:
        if isinstance(item, str):
            code = item
        elif hasattr(item, 'code'):
            code = getattr(item, 'code', '')
        elif hasattr(item, 'symbol'):
            code = getattr(item, 'symbol', '').split()[0]
        elif isinstance(item, dict):
            code = item.get('code') or item.get('symbol', '').split()[0]
        else:
            code = str(item)

        clean_code = str(code).upper().replace(".TWO", "").replace(".TW", "").strip()
        sec = get_stock_sector(clean_code)
        curr_cnt = sector_counts.get(sec, 0)
        
        if curr_cnt < max_per_sector:
            sector_counts[sec] = curr_cnt + 1
            allowed.append(item)
        else:
            blocked.append({
                "item": item,
                "code": clean_code,
                "sector": sec,
                "reason": f"族群集中度超限熔斷: 同產業 [{sec}] 已達上限 {max_per_sector} 檔，此標的轉入觀察防守池，杜絕同族群同質連損。"
            })

    return allowed, blocked, sector_counts


# 加密高相關幣種群對照表
CORR_GROUPS = {
    "BTC-ETH": ["BTC", "ETH"],
    "SOL-索拉納系": ["SOL", "BNB"],
    "L1-大型": ["ADA", "AVAX", "DOT"],
    "DeFi系": ["UNI", "LINK", "AAVE"],
    "迷因系": ["DOGE", "SHIB"],
}
_SYM_GROUP = {}
for _g, _syms in CORR_GROUPS.items():
    for _s in _syms:
        _SYM_GROUP[_s.upper()] = _g

# 報價幣/衍生字尾 — 生產端持倉 symbol 是 BTCUSDT/ETHUSDT 格式
_CRYPTO_QUOTE_SUFFIXES = ("USDT", "USDC", "BUSD", "FDUSD", "PERP")


def _base_asset(sym) -> str:
    """2026-09-29 修復(debug-deep7): 舊碼只認裸代碼 BTC/ETH — 生產端持倉是 BTCUSDT
    格式, 全部落入 ungrouped → 相關群 35% 上限「換格式即繞過」。先剝報價幣字尾再對表
    (僅當剝完後命中對照表才採用, 避免誤剝台股代碼)。"""
    s = str(sym).upper().replace(".TWO", "").replace(".TW", "").strip()
    if s in _SYM_GROUP:
        return s
    for _suf in _CRYPTO_QUOTE_SUFFIXES:
        if s.endswith(_suf) and len(s) > len(_suf):
            base = s[:-len(_suf)]
            if base in _SYM_GROUP:
                return base
    return s


def group_symbols(symbols: List[str]) -> Tuple[Dict[str, List[str]], List[str]]:
    """將持倉 symbol 分配到相關群。回傳 dict{群名: [symbols]} + 未分群清單."""
    groups: Dict[str, List[str]] = {}
    ungrouped: List[str] = []
    for s in symbols:
        g = _SYM_GROUP.get(_base_asset(s))
        if g:
            groups.setdefault(g, []).append(s)
        else:
            ungrouped.append(s)
    return groups, ungrouped


def concentration(positions: List[Dict[str, Any]], budget: float = 1.0) -> Dict[str, Any]:
    """計算每「相關群」的做多風險占比(相對於總風險預算)."""
    long_pos = [p for p in positions if p.get('side') == 'long']
    if not long_pos:
        return {"groups": {}, "ungrouped_risk": 0.0, "n": 0, "total_long": 0.0}
    groups, ungrouped = group_symbols([p['symbol'] for p in long_pos])
    out_groups = {}
    for g, syms in groups.items():
        # 2026-09-29: 分群/合計統一走 _base_asset(剝 USDT 字尾), 否則 BTCUSDT 與 BTC
        #   會被拆成兩個「群」計算, cap 形同虛設
        risk = sum(p.get('risk_pct', 0) for p in long_pos if _SYM_GROUP.get(_base_asset(p['symbol'])) == g)
        out_groups[g] = {
            "risk": round(risk, 4),
            "ratio": round(risk / max(1e-6, budget), 4),
            "symbols": [p['symbol'] for p in long_pos if _SYM_GROUP.get(_base_asset(p['symbol'])) == g]
        }
    ungrouped_risk = sum(p.get('risk_pct', 0) for p in long_pos if _base_asset(p['symbol']) not in _SYM_GROUP)
    return {
        "groups": out_groups,
        "ungrouped_risk": round(ungrouped_risk, 4),
        "n": len(long_pos),
        "total_long": round(sum(p.get('risk_pct', 0) for p in long_pos), 4)
    }


def concentration_guard(positions: List[Dict[str, Any]], budget: float = 1.0) -> Dict[str, Any]:
    """核心檢查。回傳 {ok, violations[], suggestions[], group_map, conc}"""
    conc = concentration(positions, budget)
    violations = []
    suggestions = []
    ok = True
    for g, info in conc["groups"].items():
        if info["ratio"] > CONC_CAP_RATIO:
            ok = False
            over = info["ratio"] - CONC_CAP_RATIO
            viol = (f"相關群「{g}」做多曝險 {info['ratio']:.0%} > 上限 {CONC_CAP_RATIO:.0%} "
                    f"(標的: {', '.join(info['symbols'])}), 超限 {over:.0%}")
            violations.append(viol)
            suggestions.append(
                f"建議: 對「{g}」降倉 {over:.0%} (至 {CONC_CAP_RATIO:.0%}), "
                f"或將其中高相關標的 (如 {', '.join(info['symbols'])}) 拆分至其他低相關標的。"
            )
    return {
        "ok": ok,
        "violations": violations,
        "suggestions": suggestions,
        "group_map": {g: info['symbols'] for g, info in conc["groups"].items()},
        "conc": conc
    }


def evaluate_portfolio_risk(
    positions: List[Dict[str, Any]],
    total_equity: float,
    sector_cap_pct: float = 30.0,
    single_asset_cap_pct: float = 15.0
) -> Dict[str, Any]:
    """
    投資組合集中度風控審查 (單一標的上限與二級產業族群上限)
    """
    single_cap_twd = total_equity * (single_asset_cap_pct / 100.0)
    sector_cap_twd = total_equity * (sector_cap_pct / 100.0)

    single_assets = {}
    sectors = {}
    violations = []

    # 1. 單一標的審查
    for p in positions:
        sym = p.get("symbol", "")
        cap = float(p.get("capital", 0.0))
        sec = p.get("sector") or get_stock_sector(sym)

        is_over = cap > single_cap_twd
        residual = max(0.0, single_cap_twd - cap)
        single_assets[sym] = {
            "symbol": sym,
            "capital": cap,
            "weight_pct": round((cap / total_equity) * 100.0, 2) if total_equity > 0 else 0.0,
            "is_over_cap": is_over,
            "residual_capacity_twd": residual,
            "sector": sec
        }
        if is_over:
            violations.append(f"單一標的 {sym} 配置超限 ({cap:,.0f} > 上限 {single_cap_twd:,.0f})")

        # 累加族群資本
        if sec not in sectors:
            sectors[sec] = {
                "sector": sec,
                "capital": 0.0,
                "symbols": []
            }
        sectors[sec]["capital"] += cap
        sectors[sec]["symbols"].append(sym)

    # 2. 產業板塊審查
    for sec, s_info in sectors.items():
        s_cap = s_info["capital"]
        is_over = s_cap > sector_cap_twd
        residual = max(0.0, sector_cap_twd - s_cap)
        s_info["weight_pct"] = round((s_cap / total_equity) * 100.0, 2) if total_equity > 0 else 0.0
        s_info["is_over_cap"] = is_over
        s_info["residual_capacity_twd"] = residual
        if is_over:
            violations.append(f"產業族群 {sec} 配置超限 ({s_cap:,.0f} > 上限 {sector_cap_twd:,.0f})")

    return {
        "is_compliant": len(violations) == 0,
        "violations": violations,
        "single_assets": single_assets,
        "sectors": sectors,
        "total_equity": total_equity
    }


def get_concentration_adjusted_size(
    symbol: str,
    proposed_capital: float,
    current_positions: List[Dict[str, Any]],
    total_equity: float,
    sector_cap_pct: float = 30.0,
    single_asset_cap_pct: float = 15.0,
    sector: Optional[str] = None
) -> Dict[str, Any]:
    """
    動態集中度平滑定倉調節 (剩餘容量限制與額度截斷)
    """
    single_cap_twd = total_equity * (single_asset_cap_pct / 100.0)
    sector_cap_twd = total_equity * (sector_cap_pct / 100.0)

    # 現有該標的持倉
    curr_sym_cap = sum(float(p.get("capital", 0.0)) for p in current_positions if p.get("symbol") == symbol)
    single_residual = max(0.0, single_cap_twd - curr_sym_cap)

    # 現有該族群持倉
    sec = sector or get_stock_sector(symbol)
    curr_sec_cap = sum(float(p.get("capital", 0.0)) for p in current_positions if (p.get("sector") == sec or get_stock_sector(p.get("symbol", "")) == sec))
    sec_residual = max(0.0, sector_cap_twd - curr_sec_cap)

    # 允許開倉上限
    allowed = min(proposed_capital, single_residual, sec_residual)
    allowed = max(0.0, allowed)

    is_constrained = allowed < proposed_capital
    discount_factor = (allowed / proposed_capital) if proposed_capital > 0 else 1.0

    reason = ""
    if is_constrained:
        if sec_residual < single_residual:
            reason = f"產業族群【{sec}】集中度超額截斷 (剩餘額度 {sec_residual:,.0f} 元)"
        else:
            reason = f"單一標的【{symbol}】集中度超額截斷 (剩餘額度 {single_residual:,.0f} 元)"

    return {
        "symbol": symbol,
        "sector": sec,
        "proposed_capital": proposed_capital,
        "adjusted_capital": allowed,
        "discount_factor": discount_factor,
        "is_constrained": is_constrained,
        "constraint_reason": reason
    }

