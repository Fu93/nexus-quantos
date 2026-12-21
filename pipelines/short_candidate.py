#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
short_candidate.py - 台股做空候選評估 (研究整合版)
================================================================
整合 3 份子代理研究(做空框架/泡沫頂部/反向指標風控):

核心原則(研究結論):
  「估值貴 = 空它的理由, 不是空它的時機」
  - 高估值/連虧 → 只放「觀察清單」(候選池), 不進場
  - 三條件共振才到「可空點」: ①大盤技術性空頭 ②個股技術破位 ③極端反向指標
  - 制度限制: 處置股/平盤禁空/高券資比/除息強制回補 → 標「禁止空」

判定輸出: 候選(CANDI) / 可空點(SHORT) / 禁止空(BANNED) / 非候選(-)
用法: from short_candidate import eval_short_candidate
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import os, sys, importlib.util

def _load(name):
    s = importlib.util.spec_from_file_location(name, f"{name}.py")
    m = importlib.util.module_from_spec(s); s.loader.exec_module(m); return m

def eval_short_candidate(price, o, h, l, c, v, fair_value=None, eps_ttm=None,
                         fscore=None, market_bear=False, margin_ratio_pct=None,
                         is_turnaround=False, high_pe=False):
    """
    評估一檔股票是否為做空候選。回傳 dict。
    price: 現價 | o/h/l/c/v: K線 | fair_value: 估值合理價
    eps_ttm: TTM EPS(負=連虧) | fscore: Piotroski | market_bear: 大盤是否技術性空頭
    margin_ratio_pct: 券資比% | is_turnaround/high_pe: 由外部判定
    """
    msgs = []; signals = []
    # ══ 階段1: 是否進入候選池 (基本面泡沫特徵) ══
    is_candidate = False
    if eps_ttm is not None and eps_ttm < 0:
        is_candidate = True; msgs.append(f"連虧(TTM EPS {eps_ttm:.2f}) 但市值高 → 基本面脫鉤候選")
    if high_pe:
        is_candidate = True; msgs.append("高本益比 → 估值泡沫候選")
    if fair_value and fair_value > 0 and price > fair_value * 1.5:
        is_candidate = True; msgs.append(f"現價{price:.0f}高出估值{fair_value:.0f}溢價>50%")
    if not is_candidate:
        return {'status': '-', 'candidate': False, 'msgs': ['不具做空候選特徵(有獲利且估值合理)']}

    # ══ 階段2: 技術面破位檢查 (三條件之一) ══
    import tw_technical as ta
    c = ta.clean(c); h = ta.clean(h); l = ta.clean(l)
    ma20 = ta.sma(c, 20)[-1] if len(c)>=20 else None
    ma60 = ta.sma(c, 60)[-1] if len(c)>=60 else None
    lo60 = min(l[-60:]) if len(l)>=60 else (min(l) if l else None)
    broke = False
    if ma20 and price < ma20: broke=True; signals.append("跌破MA20")
    if ma60 and price < ma60: broke=True; signals.append("跌破MA60(季線)")
    if lo60 and price <= lo60*1.02: broke=True; signals.append("貼近60日低點(破位邊緣)")
    # SuperTrend 判斷
    try:
        _tsm = _load('trailing_stop')
        _st = _tsm.supertrend(h, l, c)
        _st_val = _st[-1] if isinstance(_st, (list, tuple)) and len(_st) > 0 else None
        if _st_val and price < _st_val:
            signals.append("SuperTrend空頭")
    except Exception:
        pass
    # ══ 階段3: 大盤方向 ══
    if market_bear:
        signals.append("大盤技術性空頭(順勢)")
    else:
        msgs.append("[WARN] 大盤非空頭: 裸空逆勢風險高")

    # ══ 階段4: 反向指標 + 制度限制 ══
    banned = []
    if margin_ratio_pct is not None and margin_ratio_pct > 40:
        banned.append(f"券資比{margin_ratio_pct:.0f}%>40% 高軋空風險, 禁裸空")
    if is_turnaround:
        banned.append("可能處置股(暫停融券)")
    broke_count = len([s for s in signals if ('跌破' in s) or ('破位' in s) or ('SuperTrend' in s)])
    if len(signals) >= 2 and not banned and market_bear:
        status = 'SHORT'
        msgs.append("[OK] 可空點: 大盤空 + 技術破位 共振")
        if broke_count >= 3:
            msgs.append(f"  破位嚴重({broke_count}項空頭訊號) → 高信心空點")
    elif banned:
        status = 'BANNED'
    elif broke_count >= 2 and market_bear:
        status = 'SHORT'
        msgs.append(f"可空點: 破位{broke_count}項 + 大盤空")
    elif broke_count >= 2:
        status = 'CANDI'
        msgs.append(f"[WARN] 強候選·待大盤轉空: 個股已破位{broke_count}項, 但大盤非空頭, 裸空逆勢風險高 — 等大盤轉空或破更關鍵位")
    else:
        status = 'CANDI'
        msgs.append("候選池但未到空點: 需 大盤空 + 破位 + 低券資比")

    return {'status': status, 'candidate': True, 'broke': broke,
            'signals': signals, 'banned': banned,
            'ma20': ma20, 'ma60': ma60, 'lo60': lo60, 'msgs': msgs}

if __name__ == "__main__":
    print("short_candidate 模組載入OK")
