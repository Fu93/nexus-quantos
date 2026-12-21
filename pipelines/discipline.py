#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twstock-technical / discipline.py
決策紀律模組 (萃取融自 fusionalpha-acrypto-desk 的風控/紀律精髓 + 墨菲交易原則)

三大硬約束:
  1. 勝率區間: 訊號強度決定勝率上限 (強一致≤85%, 部分≤60%, 衝突≤50%, 不足≤50%)
  2. 盈虧比門檻: 加密須≥1.5, 否則墊觀望
  3. 防幻覺: 數據不足不得臆造, 輸出「數據不足」+ 觀望
"""

import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
def signal_strength(vote_total, adx=None):
    """
    依三維投票分數 + 趨勢強度 給出共振等級
    回傳 (等級, 勝率上限, 方向)
    """
    adx = adx or 0
    strength = abs(vote_total)
    if strength >= 3 and adx >= 25:
        return ("強一致", 0.85, "積極")
    elif strength >= 2:
        if adx >= 20: return ("部分一致", 0.60, "偏向")
        return ("衝突可用", 0.50, "謹慎")
    elif strength == 1:
        return ("軟訊號", 0.45, "觀望偏多" if vote_total>0 else "觀望偏空")
    else:
        return ("數據不足", 0.40, "觀望")

def risk_reward_ok(target, current, stop, direction="long", min_rr=1.5):
    """檢查盈虧比是否達標 (加密≥1.5)"""
    try:
        if direction=="long":
            reward=target-current; risk=current-stop
        else:
            reward=current-target; risk=stop-current
        if risk<=0 or reward<=0: return False, None
        rr=reward/risk
        return rr>=min_rr, round(rr,2)
    except (TypeError, ValueError) as e:
        # 非法輸入 (None/字串) → RR 檢查失敗 = 拒絕進場 (紀律防線採最保守路徑)，留痕供除錯
        print(f"[WARN] 盈虧比檢查收到非法輸入 (target={target}, stop={stop}): {e}")
        return False, None

def final_decision(signal, winrate_cap, adx, rr_ok, asset_type, level=None):
    """
    整合最終決策。
    signal: 三維投票的信號 (買進/賣出/觀望)
    winrate_cap: 勝率上限
    rr_ok: 盈虧比是否達標
    level: 共振等級(可傳)
    回傳 (方向, 勝率, 是否可行, 理由)
    """
    if level is None:
        level = signal_strength(abs(winrate_cap*100), adx)[0]
    # 加密: 盈虧比不達標 → 一律觀望
    if asset_type=='crypto' and not rr_ok:
        return ("觀望", 0.4, False, f"加密盈虧比<1.5 未達標, 依紀律墮觀望")
    # 方向只在買/賣且訊號明確時給勝率
    if signal in ("買進(偏多)","賣出(偏空)"):
        direction = "積極買入" if signal=="買進(偏多)" else "逢高減碼/觀望(台股只做多)"
        return (direction, winrate_cap, True,
                f"共振等級{level} 勝率上限{winrate_cap*100:.0f}%")
    return ("觀望", 0.4, False, "訊號未達買賣門檻, 遵守紀律")

def report_final_line(asset, direction, winrate, max_drawdown=None):
    """輸出統一的末行格式 (仿 fusionalpha)"""
    dd = f"{max_drawdown:.1f}%" if max_drawdown is not None else "N/A"
    return f"{asset}[{direction}][勝率:{winrate:.0f}%][最大回撤:{dd}]"

if __name__=="__main__":
    # 測試
    print("訊號強度(-2, ADX20):", signal_strength(-2,20))
    print("訊號強度(+3, ADX30):", signal_strength(3,30))
    print("盈虧比檢查(目標120/現100/停95):", risk_reward_ok(120,100,95,"long"))
    print("盈虧比檢查(加密,RR<1.5):", risk_reward_ok(110,100,95,"long")[0], risk_reward_ok(110,100,95,"long")[1])
