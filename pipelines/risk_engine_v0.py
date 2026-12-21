#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / risk_engine_v0.py
「組合風險引擎 v0」— 獨立模組, 不碰 crypto_futures.py 凍結區
=====================================================================
設計動機(量化規範 2026-08-22): 做空 27 連虧/−78% 回撤證明單筆風控不足,
需「組合層」管理跨幣同向曝險、連虧熔斷、做空專屬限制、相關性。

本模組為「純計算 + 建議」引擎: 輸入持倉清單 + 市場狀態, 輸出風險決策。
**不 auto-trade、不改 crypto_futures.py**, 作為可獨立測試的骨架,
待量化規範確認後再由主流程呼叫。

架構(對應量化規範 v0.1 草圖):
  ┌─ detect_vol_state(): 滾動ATR分位 → 低/高波動(無前視)
  ├─ portfolio_exposure(): 多/空總曝險 + 淨曝險 + 集中度
  ├─ short_guard(): 做空子策略限制(曝險20%/單筆0.5%/禁加倉/低波動禁空)
  ├─ streak_breaker(): 連虧熔斷(滾動勝率<30%暫停/回撤>15%冷凍/單幣3連虧禁空)
  └─ stress_scale(): 壓力情境(極端行情/相關性) → 總倉縮放建議

2026-09-30 審查澄清 (debug-deep12) — 為何仍是零生產呼叫端:
─────────────────────────────────────────────────────────────
本模組是**加密合約策略**的組合風控, 不是台股選股管線的風控層:
  - SECTOR_MAP 46 個條目中 35 個是幣別代號 (UNI/AAVE/CRV/ARB/OP …), 僅 11 個台股代碼;
  - SINGLE_COIN_STREAK (單幣 3 連虧禁空)、SHORT_EXPO_CAP 20%、做空槓桿 ≤ 做多一半
    這些語意對「台股只做多」的流程 (main.py 有註明) 完全不適用;
  - 設計動機是「做空 27 連虧 / −78% 回撤」, 屬另一個策略的歷史教訓。

因此「沒有被主流程呼叫」是**正確狀態**, 不是漏接 (2026-09-30 之前的審查報告曾誤標
為「台股風控空轉」, 此處更正)。保留作為加密策略的風控骨架。
若日後要接線, 先處理兩個已知缺口:
  1. sector_exposure_guard(): 未映射標的一律歸 "OTHER" (L219) → 板塊上限完全不檢查;
  2. 多處用 p.get('side') == 'long' 大小寫敏感比對 (L59-60/67-68/83)。
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, json, math
from datetime import datetime, timedelta

pwd = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, pwd)

# ─────────────────────────── 參數(可調) ───────────────────────────
SHORT_EXPO_CAP = 0.20      # 做空總曝險 ≤ 總風險預算 20%
SHORT_PER_RISK = 0.005     # 做空單筆風險 ≤ 0.5%
LONG_PER_RISK  = 0.010     # 做多單筆風險 1%
SHORT_LEV_MULT = 0.5       # 做空槓桿 ≤ 做多一半
STREAK_PAUSE_WIN = 0.30    # 滾動N筆做空勝率 <30% → 暫停做空
STREAK_PAUSE_N   = 10      # 滾動窗口
SHORT_DD_FREEZE  = 0.15    # 做空累積回撤 >15% → 冷凍
SINGLE_COIN_STREAK = 3     # 單幣 3 連虧 → 禁空該幣
VOL_BARS  = 200            # 滾動波動率窗口(根)
VOL_FRAC  = 0.5            # 波動率分位閾值(50分位=高/低)

# ─────────────────────────── 1. 波動率狀態 ───────────────────────────
def detect_vol_state(atr_values, idx, window=VOL_BARS, frac=VOL_FRAC):
    """滾動ATR分位 → '高'/'低'. idx=當前根, 只用 [idx-window+1..idx] 滾動窗口(無前視).
    atr_values: 已算好的 ATR 序列。回傳 dict{state, pct}."""
    lo = max(0, idx - window + 1)
    raw_hist = atr_values[lo:idx+1]
    # R-2 fix: 過濾 None 值以防 TypeError
    hist = [v for v in raw_hist if v is not None]
    if len(hist) < 30:
        return {"state": "中", "pct": None, "reason": "窗口不足"}
    cur = atr_values[idx]
    if cur is None:
        return {"state": "中", "pct": None, "reason": "當前ATR為None"}
    pct = sum(1 for v in hist if v < cur) / len(hist)
    state = "高" if pct >= frac else ("低" if pct <= (1-frac) else "中")
    return {"state": state, "pct": round(pct, 3)}

# ─────────────────────────── 2. 組合曝險 ───────────────────────────
def portfolio_exposure(positions):
    """positions: list of dict{side:(long/short), risk_pct, symbol, notional}
    回傳 dict{long_total, short_total, net, long_cnt, short_cnt, concentration}"""
    long_r = sum(p.get('risk_pct', 0) for p in positions if str(p.get('side', '')).lower() in ('long', 'buy'))
    short_r = sum(p.get('risk_pct', 0) for p in positions if str(p.get('side', '')).lower() in ('short', 'sell'))
    net = long_r - short_r
    # 集中度: 最大單一方向的風險占比(近似同向集中)
    # 加密: 若同向且高相關, 名目曝險 ≈ 同向總和
    return {
        "long_total": round(long_r, 4), "short_total": round(short_r, 4),
        "net": round(net, 4),
        "long_cnt": sum(1 for p in positions if str(p.get('side', '')).lower() in ('long', 'buy')),
        "short_cnt": sum(1 for p in positions if str(p.get('side', '')).lower() in ('short', 'sell')),
        "n": len(positions),
    }

# ─────────────────────────── 3. 做空子策略限制 ───────────────────────────
def short_guard(positions, vol_state="中", budget=1.0):
    """做空子策略限制層。回傳 {ok, reasons[], allowed_short_total, notes[]}"""
    expo = portfolio_exposure(positions)
    reasons = []; notes = []; ok = True
    # 3.1 做空總曝險 ≤ 20% 總風險預算
    if expo["short_total"] > SHORT_EXPO_CAP * budget:
        reasons.append(f"做空曝險 {expo['short_total']:.2%} > 上限 {SHORT_EXPO_CAP*budget:.0%}")
        ok = False
    # 3.2 單筆做空風險 ≤ 0.5%
    for p in positions:
        if str(p.get('side', '')).lower() in ('short', 'sell') and p.get('risk_pct', 0) > SHORT_PER_RISK:
            reasons.append(f"做空單筆 {p.get('symbol')} 風險 {p.get('risk_pct'):.2%} > {SHORT_PER_RISK:.2%}")
            ok = False
    # 3.3 低波動不允許做空
    if vol_state == "低":
        if expo["short_cnt"] > 0:
            reasons.append("低波動狀態 → 做空被禁止(風險/生存考量)")
            ok = False
        notes.append("建議低波動做空曝險=0")
    return {"ok": ok, "reasons": reasons, "notes": notes,
            "allowed_short_total": min(expo["short_total"], SHORT_EXPO_CAP*budget) if ok else 0.0}

# ─────────────────────────── 4. 連虧熔斷 ───────────────────────────
def streak_breaker(short_results_history):
    """做空連虧保護。short_results_history: 依時間序的 [ret%...] 或 [{'ret':..}]
    回傳 {action:(normal/pause_short/freeze_short/ban_symbol), reasons[],
          recent_winrate, recent_streak, running_dd}"""
    if isinstance(short_results_history, dict):
        # 若傳入 {symbol: [rets]}，攤平所有報酬用於組合層回撤與勝率
        rets = []
        for v in short_results_history.values():
            rets.extend([r.get('ret', r) if isinstance(r, dict) else r for r in v])
    else:
        rets = [r.get('ret', r) if isinstance(r, dict) else r for r in short_results_history]
    reasons = []; action = "normal"
    recent = rets[-STREAK_PAUSE_N:]
    winrate = (sum(1 for r in recent if r > 0) / len(recent)) if recent else None
    
    # 嚴重度階梯
    SEVERITY = {"normal": 0, "pause_short": 1, "freeze_short": 2, "ban_symbol": 3}
    def _escalate(cur_action, new_action):
        return new_action if SEVERITY.get(new_action, 0) > SEVERITY.get(cur_action, 0) else cur_action

    # 4.1 滾動10筆勝率 <30% → 暫停做空
    if winrate is not None and len(recent) >= STREAK_PAUSE_N and winrate < STREAK_PAUSE_WIN:
        reasons.append(f"滾動{STREAK_PAUSE_N}筆做空勝率 {winrate:.0%} < {STREAK_PAUSE_WIN:.0%} → 暫停做空")
        action = _escalate(action, "pause_short")
    # 4.2 做空累積回撤 >15% → 冷凍
    # 累積回撤: 從最近高點到現在做空累計報酬的跌幅
    cum = 1.0; peak = 1.0; dd = 0.0
    for r in rets:
        cum *= (1 + r/100)
        peak = max(peak, cum); dd = min(dd, cum/peak - 1)
    if dd < -SHORT_DD_FREEZE:
        reasons.append(f"做空累積回撤 {dd:.1%} < -{SHORT_DD_FREEZE:.0%} → 冷凍做空")
        # R-1 fix: 使用嚴重度階梯提升，避免 pause_short 蓋過更嚴重的 freeze_short
        action = _escalate(action, "freeze_short")
    # R-5 fix: 實作單幣連虧判斷支援 (若傳入 dict 形式的 per_symbol 清單或 short_results_history 內含 symbol 欄位)
    banned_symbols = []
    if isinstance(short_results_history, dict):
        for sym, sym_rets in short_results_history.items():
            sym_r = [x.get('ret', x) if isinstance(x, dict) else x for x in sym_rets]
            if _max_streak(sym_r[-SINGLE_COIN_STREAK:]) >= SINGLE_COIN_STREAK:
                banned_symbols.append(sym)
    elif short_results_history and isinstance(short_results_history[0], dict) and 'symbol' in short_results_history[0]:
        by_sym = {}
        for x in short_results_history:
            by_sym.setdefault(x['symbol'], []).append(x.get('ret', 0))
        for sym, sym_r in by_sym.items():
            if _max_streak(sym_r[-SINGLE_COIN_STREAK:]) >= SINGLE_COIN_STREAK:
                banned_symbols.append(sym)
    if banned_symbols:
        reasons.append(f"單幣連虧≥{SINGLE_COIN_STREAK}筆 → 禁空名單: {','.join(banned_symbols)}")
        action = _escalate(action, "ban_symbol")

    return {"action": action, "reasons": reasons,
            "recent_winrate": round(winrate, 3) if winrate is not None else None,
            "recent_streak": _max_streak(rets), "running_dd": round(dd, 4),
            "banned_symbols": banned_symbols}

def _max_streak(rets):
    mx = cur = 0
    for r in rets:
        if r <= 0: cur += 1; mx = max(mx, cur)
        else: cur = 0
    return mx

# ─────────────────────────── 5. 壓力情境縮放 ───────────────────────────
def stress_scale(vol_state, exposure, correlation_risk=False):
    """壓力情境 → 總倉縮放建議. 回傳 {scale, reason}."""
    scale = 1.0; reasons = []
    if vol_state == "高":
        scale *= 0.5; reasons.append("高波動→總倉×0.5")
    if correlation_risk:      # 40幣同向高相關 → 有效曝險近同向總和
        scale *= 0.6; reasons.append("高相關環境→總倉×0.6")
    # R-4 fix: 集中度應看持倉數量偏向 (如做多或做空檔數佔比 > 70%) 或淨曝險超限
    if exposure["n"] > 0 and (max(exposure["long_cnt"], exposure["short_cnt"]) / exposure["n"] > 0.7):
        scale *= 0.8; reasons.append("方向集中度>70%→×0.8")
    elif abs(exposure["net"]) > 0.05:
        scale *= 0.8; reasons.append("淨曝險>5%→×0.8")
    return {"scale": round(scale, 3), "reason": " | ".join(reasons) if reasons else "正常"}

# ─────────────────────────── 6. 板塊相關性與總熱度天花板 (Portfolio Heat & Sector Guard) ───────────────────────────
SECTOR_MAP = {
    # 加密主要概念板塊 (移除 USDT 後置)
    "UNI": "DEFI", "AAVE": "DEFI", "CRV": "DEFI", "MKR": "DEFI", "COMP": "DEFI", "SNX": "DEFI",
    "ARB": "L2", "OP": "L2", "STRK": "L2", "ZK": "L2", "MANTA": "L2",
    "ETH": "L1", "SOL": "L1", "AVAX": "L1", "NEAR": "L1", "SUI": "L1", "APT": "L1", "ADA": "L1", "DOT": "L1", "BNB": "L1", "ATOM": "L1",
    "DOGE": "MEME", "SHIB": "MEME", "PEPE": "MEME", "WIF": "MEME", "FLOKI": "MEME",
    "FET": "AI", "RENDER": "AI", "AGIX": "AI", "OCEAN": "AI", "TAO": "AI",
    "FIL": "STORAGE", "AR": "STORAGE", "LINK": "ORACLE", "PYTH": "ORACLE",
    # 台股代表族群
    "2330": "晶圓代工", "2303": "晶圓代工",
    "2454": "IC設計", "3034": "IC設計", "3035": "IC設計",
    "2317": "AI伺服器", "2382": "AI伺服器", "3231": "AI伺服器",
    "2603": "航運", "2609": "航運", "2615": "航運"
}

def get_sector(symbol):
    """解析標的所屬板塊"""
    if not symbol: return "OTHER"
    clean = symbol.replace("USDT", "").replace(".TWO", "").replace(".TW", "").upper()
    return SECTOR_MAP.get(clean, "OTHER")

def sector_exposure_guard(positions, candidate_symbol=None, candidate_side=None,
                          max_per_sector=2, max_net_exposure=0.40):
    """
    板塊相關性與總曝險熔斷守衛:
    1. 同板塊/同概念幣種最多同時持倉 max_per_sector (預設2檔)，杜絕同質骨牌連損。
    2. 全組合淨曝險 (Net Exposure) 上限 ≤ max_net_exposure (預設40%)。
    """
    reasons = []
    ok = True
    sector_counts = {}

    for p in positions:
        sym = p.get('symbol', '')
        sec = get_sector(sym)
        sector_counts[sec] = sector_counts.get(sec, 0) + 1

    expo = portfolio_exposure(positions)
    cur_net = abs(expo.get('net', 0))

    if candidate_symbol:
        c_sec = get_sector(candidate_symbol)
        curr_cnt = sector_counts.get(c_sec, 0)
        # 僅對已知板塊進行板塊上限限制，OTHER 不應相互阻塞（非同質族群）
        if c_sec != "OTHER":
            limit = max_per_sector
            if curr_cnt >= limit:
                ok = False
                reasons.append(f"同板塊 [{c_sec}] 已持倉 {curr_cnt} 檔，達到上限 {limit} 檔，禁止同族群過度暴露")

    if cur_net > max_net_exposure:
        ok = False
        reasons.append(f"組合總淨曝險 {cur_net:.1%} 超過安全上限 {max_net_exposure:.0%}，全域冷卻")

    return {
        "ok": ok,
        "reasons": reasons,
        "sector_counts": sector_counts,
        "net_exposure": round(cur_net, 4)
    }

def get_max_leverage(side: str = 'long', base_leverage: float = 10.0) -> float:
    """計算方向推薦槓桿上限（做空槓桿 ≤ 做多一半）"""
    if str(side).lower() in ('short', 'sell'):
        return max(1.0, round(base_leverage * SHORT_LEV_MULT, 1))
    return max(1.0, float(base_leverage))

# ─────────────────────────── UI: 單檔總結 ───────────────────────────
def run_report(positions, short_history=None, atr_values=None, idx=None):
    print("=" * 64)
    print("組合風險引擎 v0 報告")
    print("=" * 64)
    expo = portfolio_exposure(positions)
    print(f"\n[組合曝險] 做多 {expo['long_total']:.2%} ({expo['long_cnt']}檔) | "
          f"做空 {expo['short_total']:.2%} ({expo['short_cnt']}檔) | 淨 {expo['net']:+.2%} | 共{expo['n']}檔")
    vol = "中"
    if atr_values is not None and idx is not None:
        vol = detect_vol_state(atr_values, idx)["state"]
    print(f"[波動率狀態] {vol}")
    guard = short_guard(positions, vol)
    print(f"\n[做空限制] {'[OK] OK' if guard['ok'] else '[禁止] 觸發'}: {guard['reasons'] if guard['reasons'] else '無'}")
    if short_history:
        sb = streak_breaker(short_history)
        print(f"[連虧熔斷] action={sb['action']} 近10筆勝率={sb['recent_winrate']} "
              f"最大連虧={sb['recent_streak']}筆 累積DD={sb['running_dd']:.1%}")
        for r in sb['reasons']: print(f"           [WARN] {r}")
    stress = stress_scale(vol, expo)
    print(f"[壓力情境] 建議總倉 ×{stress['scale']} ({stress['reason']})")
    print("\n[OK] 純計算引擎, 未改任何主流程(凍結區)")

if __name__ == "__main__":
    # 自測
    demo_positions = [
        {"side": "long", "symbol": "BTC", "risk_pct": 0.01},
        {"side": "long", "symbol": "ETH", "risk_pct": 0.01},
        {"side": "short", "symbol": "SOL", "risk_pct": 0.008},  # 超0.5%限
        {"side": "short", "symbol": "XRP", "risk_pct": 0.005},
        {"side": "short", "symbol": "BNB", "risk_pct": 0.005},
    ]
    # 模擬做空歷史(含連虧) 
    demo_hist = [-3, -2, -4, -1, -5, -2, -3, -4, -2, -6, -3] * 3  # 多連虧
    run_report(demo_positions, demo_hist, atr_values=[1]*30+[1.2]*200, idx=229)
