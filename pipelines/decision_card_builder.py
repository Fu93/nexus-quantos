#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
decision_card_builder.py — 統一決策卡(四大天王進場+TP/SL + 系統偏見 + 和諧關鍵位)
==============================================================================
整合 (量化規範 2026-08-26 A 案):
  1. patterns.py 四大天王: type/breakout(=entry)/target1/target2/stop/rr
  2. 技術 bias: 用 tw_technical(vote_system/MA/MACD) 自算 多/空/中立
  3. 和諧關鍵位註記: harmonic.detect_harmonic(近期 D) 附註
輸出: 統一 JSON 決策卡 + 人類可讀文字。

用法:
  python3 decision_card_builder.py 2454
"""
import os as _p_os, sys as _p_sys
for _p_d in (_p_os.path.dirname(_p_os.path.abspath(__file__)), _p_os.path.dirname(_p_os.path.dirname(_p_os.path.abspath(__file__)))):
    if _p_d not in _p_sys.path:
        _p_sys.path.insert(0, _p_d)
import sys, os, json, datetime
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tw_technical as ta
import patterns as pt
import harmonic as HARM
from core.data_provider import UnifiedDataProvider
from core.pattern_facade import UnifiedPatternEngine

SPAN = 200  # 和諧偵測窗口


def fetch(sym, full: bool = False):
    """獲取標的之歷史行情。向後相容契約：預設回傳 7 元組 (code, o, h, l, c, v, src)；若 full=True 則回傳 10 元組。"""
    code = sym.upper().replace('.TWO', '').replace('.TW', '').strip()
    res10 = None
    # 優先由 UnifiedDataProvider 湖倉/快取外觀獲取高階強型別數據
    try:
        k = UnifiedDataProvider.get_kline(code, days=SPAN + 50)
        if k and k.closes and len(k.closes) >= 10:
            res10 = (
                code,
                list(k.opens),
                list(k.highs),
                list(k.lows),
                list(k.closes),
                list(k.volumes),
                'lakehouse/tw_cache' if k.is_cached else 'provider',
                k.dates,
                k.is_stale,
                k.name
            )
    except Exception:
        pass

    if res10 is None:
        # 次之網路降級 (Yahoo / ta.fetch_ohlcv)
        symbols_to_try = [sym] if ('.' in sym) else [code + '.TW', code + '.TWO']
        for net_sym in symbols_to_try:
            for attempt in range(2):
                try:
                    dates, o, h, l, c, v = ta.fetch_ohlcv(net_sym)
                    o, h, l, c = ta.clean(o), ta.clean(h), ta.clean(l), ta.clean(c)
                    res10 = (code, o, h, l, c, v, 'yahoo', dates, False, code)
                    break
                except Exception:
                    continue
            if res10:
                break

    if res10 is None:
        # 最後快取降級
        for ext in ('_TW', '_TWO'):
            p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'tw_cache', f'{code}{ext}.json')
            if os.path.exists(p):
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                    dates = d.get('dates', [])
                    res10 = (code, list(d['o']), list(d['h']), list(d['l']), list(d['c']), list(d['v']), 'cache_fallback', dates, True, code)
                    break
                except Exception:
                    continue

    if res10 is None:
        raise RuntimeError(f'無法取得 {sym}')

    if full:
        return res10
    return res10[:7]


def tech_bias(c, h, l, v):
    """技術面偏見(多/空/中立)。用 MA+MACD柱+三維投票 綜合。"""
    score = 0
    ma20 = ta.sma(c, 20)[-1]; ma60 = ta.sma(c, 60)[-1] if len(c) >= 60 else None
    n = len(c)
    # 價格位置
    if c[-1] > ma20: score += 1
    else: score -= 1
    if ma60 is not None:
        if c[-1] > ma60: score += 1
        else: score -= 1
        if ma20 > ma60: score += 1    # 多頭排列
        else: score -= 1
    # MACD 柱
    try:
        dif, dea, hist = ta.macd(c)
        score += 1 if hist[-1] > 0 else -1 if hist[-1] < 0 else 0
    except Exception:
        pass
    # 三維投票
    try:
        dif, dea, hist = ta.macd(c)
        rs = ta.vote_system(c[:n], h[:n], l[:n], v[:n], dif, dea, hist)
        trend = rs.get('trend') if isinstance(rs, dict) else None
        if isinstance(trend, (int, float)):
            score += trend
    except Exception:
        pass
    if score >= 2: return 'bullish', score
    if score <= -2: return 'bearish', score
    return 'neutral', score


def add_inst_plugin_signals(card, code):
    """Optional external signal hook (no-op when plugin is not installed)."""
    card["inst_plugin_signals"] = {"available": False, "reason": "optional_plugin_not_installed"}


def build_card(sym):
    code, o, h, l, c, v, src, dates, is_stale, name = fetch(sym, full=True)
    last_bar_date = dates[-1] if dates else str(datetime.date.today())
    card = {
        'ticker': code,
        'name': name,
        'date': last_bar_date,
        'as_of_today': str(datetime.date.today()),
        'is_stale': is_stale,
        'data_source': src,
        'last_close': round(c[-1], 2),
        'bars': len(c),
    }
    # ① 統一形態門面分析 (Master Patterns + Geometric + Harmonics)
    try:
        pat_report = UnifiedPatternEngine.analyze(opens=o, highs=h, lows=l, closes=c, volumes=v, symbol=code)
        card['master_patterns'] = [p.to_dict() for p in pat_report.master_patterns]
        card['best_pattern'] = pat_report.best_pattern.to_dict() if pat_report.best_pattern else None
        card['ttm_squeeze'] = pat_report.ttm_squeeze
        card['virgin_poc'] = pat_report.virgin_poc
    except Exception:
        card['master_patterns'] = []
        card['best_pattern'] = None

    # 四大天王幾何形態 (相容原欄位)
    cont = [e for e in pt.detect_continuation(h, l, c, volumes=v)
            if e.get('target') is not None]
    patterns_found = []
    for e in cont:
        patterns_found.append({
            'type': e['type'], 'dir': e.get('dir'),
            'entry': e.get('breakout'), 'stop': e.get('stop'),
            'targets': [e.get('target'), e.get('target2')], 'rr': e.get('rr'),
            'breakout': e.get('breakout'),
            'upper_touch': e.get('upper_touch_points'),
            'lower_touch': e.get('lower_touch_points'),
            'status': e.get('status'), 'confirm': e.get('confirm'),
        })
    card['patterns'] = patterns_found
    # ② 技術 bias
    bias, bscore = tech_bias(c, h, l, v)
    card['system_bias'] = bias
    card['bias_score'] = bscore
    # ③ 和諧關鍵位(近期 D)
    pats = HARM.detect_harmonic(h, l, c, window=5, span=SPAN)
    recent_harmony = []
    _w = min(SPAN, len(c))          # 實際窗口(資料不足200根時縮小)
    for p in pats:
        D = p['D'] + (len(c) - _w)  # 全序列 idx(窗口內idx → 全序列)
        if len(c) - D > 6:  # D 不是最近完成 → 標「遠古/不活躍」
            active = False
        else:
            active = True
        recent_harmony.append({
            'pattern': p['pattern'], 'direction': p['direction'],
            'D': round(p['prz'], 2), 'D_active': active,
            'ratios': p['ratios'], 'status': 'complete',
        })
    card['harmony'] = recent_harmony
    # ④ 潛在/不完整 和諧 (Pine Potential 風格)
    incomp = HARM.detect_incomplete(h, l, c, window=5, span=SPAN)
    potential = []
    for p in incomp:
        potential.append({
            'pattern_candidate': p.get('pattern_candidate'),
            'direction': p['direction'],
            'C_idx': p['C'], 'potential_D': p.get('potential_D'),
            'potential_D_idx': p.get('potential_D_idx'),
            'confidence': p.get('confidence'),
            'score': p.get('score'),
            'status': 'incomplete',
        })
    card['potential_harmony'] = potential
    # 機構籌碼外掛信號合併得分區塊（選用外掛，未安裝時不影響既有欄位）
    add_inst_plugin_signals(card, code)
    # Ⓜ MACD 策略規格引擎掃描 (依據《MACD 技術分析與交易策略規格》)
    try:
        from core.macd_strategy_engine import MACDStrategyEngine
        ms = MACDStrategyEngine.scan_symbol(dates or [], o, h, l, c, v)
        card['macd_strategy'] = ms
        if ms and ms.get('symbol_status') in ('SIGNAL_PENDING', 'LONG'):
            from tradeplan import build_trade_plan_from_macd
            card['trade_plan_macd'] = build_trade_plan_from_macd(ms)
        else:
            card['trade_plan_macd'] = {}
    except Exception:
        card['macd_strategy'] = {}
        card['trade_plan_macd'] = {}
    return card


def scan_sym(sym):
    """掃描單支, 回傳 (card, text)。"""
    card = build_card(sym)
    lines = []
    stale_tag = " [資料滯後/待補抓]" if card.get('is_stale') else ""
    lines.append(f"【{card['ticker']} {card.get('name', '')} 決策卡】 K線基準日: {card['date']}{stale_tag} | 收盤 {card['last_close']} ({card['data_source']},{card['bars']}根)")
    lines.append(f"系統偏見: {card['system_bias']} (score={card['bias_score']})")
    
    # 大師級與莎拉新式形態
    if card.get('master_patterns'):
        for mp in card['master_patterns']:
            lines.append(f"  [大師形態] {mp['name']} (評級:{mp.get('grade','A')} | 品質分:{mp.get('quality_score', 0):.1f})")
            if mp.get('pivot'):
                lines.append(f"    樞紐位: {mp['pivot']} | 防守: {mp.get('stop_loss')} | 目標: {mp.get('target')} | 指引: {mp.get('action_guide')}")

    if not card['patterns']:
        lines.append("  [提示] 無偵測到四大天王(箱/三角/旗/楔) + 量幅")
    for pe in card['patterns']:
        tgt = '/'.join(str(t) for t in pe['targets'] if t)
        lines.append(f"  幾何形態: {pe['type']} ({pe['dir']})")
        lines.append(f"    Entry(breakout): {pe['entry']} | Stop: {pe['stop']} | Target1/2: {tgt} | RR: {pe['rr']}")
        lines.append(f"    status={pe['status']} confirm={pe['confirm']}")
    if card['harmony']:
        for hx in card['harmony']:
            act = '活躍' if hx['D_active'] else '遠古/不活躍'
            ar = hx['ratios']
            lines.append(f"  和諧: {hx['pattern']}({hx['direction']}) D≈{hx['D']} [{act}] AB{ar.get('AB')} BC{ar.get('BC')} CD{ar.get('CD')}")
    else:
        lines.append("  和諧: 無近期形態")
    if card.get('potential_harmony'):
        for ph in card['potential_harmony']:
            sc = ph.get('score')
            sc_txt = f" score={sc['score']:.2f}" if sc else ''
            lines.append(f"  潛在和諧: 可能{ph.get('pattern_candidate')}({ph['direction']}) 潛在D~{ph.get('potential_D')} @idx{ph.get('potential_D_idx')} [{ph.get('confidence')}]{sc_txt}")
    # 機構共振真信號區塊
    cm = card.get('inst_plugin_signals') or {}
    if cm.get('error'):
        lines.append(f"  [機構共振] 接入失敗({cm['error']})")
    elif cm.get('triggered'):
        names = '、'.join(d['name'] for d in cm.get('triggered_detail', []))
        lines.append(f"  [S級][機構共振](合分={cm['score']}, 近{cm.get('window')}根): 觸發「{names}」→ 建議 {cm.get('recommendation')}")
    else:
        lines.append(f"  [S級][機構共振](合分={cm.get('score')}): 今日無觸發 → {cm.get('recommendation')}")
    # Ⓜ MACD 規格策略區塊
    ms = card.get('macd_strategy') or {}
    st = ms.get('symbol_status')
    if st == 'SIGNAL_PENDING':
        strats = ', '.join(ms.get('active_strategies', []))
        lines.append(f"  [動能策略] 【MACD 候選待突破 (SIGNAL_PENDING)】: {strats} (Age={ms.get('age', 1)}/{ms.get('max_age', 5)})")
        lines.append(f"    關鍵K高(觸發): {ms.get('key_high')} | 關鍵K低(破位線): {ms.get('key_low')} | 防守停損: {ms.get('stop_price')} (ATR={ms.get('atr')})")
        if ms.get('tp1_1_5r'):
            lines.append(f"    多階梯計畫: 1.5R保本線={ms.get('tp1_1_5r')} | 2.5R追蹤停損線={ms.get('tp2_2_5r')}")
        if ms.get('confirmation_hint'):
            lines.append(f"    指引: {ms.get('confirmation_hint')}")
    elif st == 'LONG':
        strats = ', '.join(ms.get('active_strategies', []))
        lines.append(f"  [動能策略] 【MACD 突破持倉中 (LONG)】: {strats}")
        lines.append(f"    基準觸發價: {ms.get('entry_trigger')} | 當前防守停損: {ms.get('stop_price')}")
        if ms.get('tp1_1_5r'):
            lines.append(f"    多階梯計畫: 1.5R保本線={ms.get('tp1_1_5r')} | 2.5R追蹤停損線={ms.get('tp2_2_5r')}")
    elif st == 'FLAT':
        lines.append(f"  [動能策略] MACD: 柱={ms.get('histogram')} DIF={ms.get('macd')} (無待突破候選)")
    text = '\n'.join(lines)
    return card, text


if __name__ == '__main__':
    if len(sys.argv) < 2:
        print('用法: python3 decision_card_builder.py 2454 [2454 3231 ...]'); sys.exit(1)
    for sym in sys.argv[1:]:
        try:
            card, text = scan_sym(sym)
            print(text)
            print()
            print('--- JSON ---')
            print(json.dumps(card, ensure_ascii=False, indent=2, default=str))
        except Exception as ex:
            print(f'{sym}: 失敗 {str(ex)[:80]}')
