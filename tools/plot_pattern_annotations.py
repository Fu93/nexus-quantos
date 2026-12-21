#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plot_pattern_annotations.py — 形態疊圖 (B 階段: 視覺輸出)
=======================================================
把 detect_continuation 的「上下軌觸點」與 harmonic 的「XABCD 點位」
疊在真實 K 線圖上, 輸出 PNG。

三層疊加 (量化規範 2026-08-26):
  1. K 線本體            (mplfinance)
  2. 形態邊界線:
       - 楔形/三角/旗/矩形: 上下緣觸點連線 (上緣紅 / 下緣綠)
       - 和諧: XABCD 折線 (灰點線) + D點標「潛在反轉區」
  3. 關鍵點位標記:
       - breakout / target / target2 水平虛線 + 標籤
       - CZ 供給/需求區(可選) 陰影區塊

用法:
  python3 plot_pattern_annotations.py 2454 [days]
輸出:
  <code>_<yyyymmdd>_pattern.png  (寫入 reports/ 或 ./)
"""
import os, sys, json, datetime
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.font_manager as fm
from core.chart_engine import setup_cjk_font
cjk_font = setup_cjk_font()
import matplotlib.dates as mdates
import mplfinance as mpf
import pandas as pd
import tw_technical as ta
import patterns as pt
import harmonic as harm

SPAN = 200  # 需與 harmonic.detect_harmonic 的 span 一致


def fetch(sym, days=80):
    """抓 sym K線, 回傳 (df, head_abs, n, h, l, c) 全序列。
    優先讀本地 cache(data/tw_cache/<code>_TW.json), 失敗才走即時網路。"""
    dates, o, h, l, c, v = None, None, None, None, None, None
    code = sym.upper().replace('.TWO', '').replace('.TW', '').strip()
    if '.' in sym:
        symbols_to_try = [sym]
    else:
        try:
            import scanner as sc
            pref_b = sc.board_of(code)
        except Exception:
            pref_b = ".TWO" if code.isdigit() and int(code) >= 6000 and code not in ("6415", "6669", "6533") else ".TW"
        other_b = ".TW" if pref_b == ".TWO" else ".TWO"
        symbols_to_try = [code + pref_b, code + other_b]
    for net_sym in symbols_to_try:
        try:
            dates, o, h, l, c, v = ta.fetch_ohlcv(net_sym)
            o, h, l, c = ta.clean(o), ta.clean(h), ta.clean(l), ta.clean(c)
            src = 'Yahoo'
            break
        except Exception:
            continue
        for cand in (f'data/tw_cache/{code}_TW.json', f'data/tw_cache/{code}_TWO.json'):
            if os.path.exists(cand):
                try:
                    d = json.load(open(cand))
                    if d.get('c'):
                        dates, o, h, l, c, v, src = d['dates'], list(d['o']), list(d['h']), list(d['l']), list(d['c']), list(d['v']), 'cache'
                        break
                except Exception:
                    pass
        if c is None:
            raise RuntimeError(f'yahoo+備援皆失敗: {sym}')
    n = len(c)
    tail = slice(max(0, n - days), n)
    dts = [datetime.datetime.strptime(str(x)[:10], '%Y-%m-%d') for x in dates[tail]]
    df = pd.DataFrame({'Open': o[tail], 'High': h[tail], 'Low': l[tail],
                       'Close': c[tail], 'Volume': v[tail]}, index=pd.DatetimeIndex(dts))
    head_abs = max(0, n - days)
    return df, head_abs, n, h, l, c


def plot_pattern(sym, days=80, out=None, cz=None):
    df, head_abs, n, h, l, c = fetch(sym, days)
    if df.empty:
        print('無資料'); return
    # 偵測
    cont = pt.detect_continuation(h, l, c)
    pats = harm.detect_harmonic(h, l, c)  # 局部index, offset=n-SPAN
    incomps = harm.detect_incomplete(h, l, c)  # 潛在/未完成 (全域 idx)
    # 中文字型: 用 mplfinance style 帶 rc 覆蓋, 避免 style 重設 font.family
    from mplfinance import make_marketcolors, make_mpf_style
    _mc = make_marketcolors(up='#ef5350', down='#26a69a', edge='inherit', wick='inherit', volume='inherit')
    _style = make_mpf_style(
        marketcolors=_mc,
        base_mpf_style='yahoo',
        rc={
            'font.sans-serif': [cjk_font, 'Microsoft JhengHei', 'DejaVu Sans', 'Arial'],
            'font.family': 'sans-serif',
            'axes.unicode_minus': False
        }
    )
    fig, axes = mpf.plot(df, type='candle', returnfig=True, volume=False,
                         style=_style, figsize=(16, 9), tight_layout=True, ylabel='價格')
    ax = axes[0]
    cur_ymin, cur_ymax = ax.get_ylim()
    y_pad = (cur_ymax - cur_ymin) * 0.20
    safe_min = cur_ymin - y_pad
    safe_max = cur_ymax + y_pad

    # 全序列 index → 繪圖窗 index
    def to_w(global_idx):
        return global_idx - head_abs

    # ── 形態邊界線 ──
    for e in cont:
        up = e.get('upper_touch_points') or []
        dn = e.get('lower_touch_points') or []
        # 觸點≥2 連觸點; 否則用擬合線(upper_line/lower_line) 補足完整邊界
        _ul = e.get('upper_line'); _ll = e.get('lower_line')
        if len(up) >= 2:
            xs = [to_w(i) for i, _ in up]; ys = [p for _, p in up]
            ax.plot(xs, ys, 'r-', linewidth=1.8, alpha=0.85, label='上緣')
            ax.scatter(xs, ys, color='red', s=28, zorder=5)
        elif _ul:
            xs = [to_w(i) for i, _ in _ul]; ys = [p for _, p in _ul]
            ax.plot(xs, ys, 'r-', linewidth=1.8, alpha=0.85, label='上緣(擬合)')
        if len(dn) >= 2:
            xs = [to_w(i) for i, _ in dn]; ys = [p for _, p in dn]
            ax.plot(xs, ys, 'g-', linewidth=1.8, alpha=0.85, label='下緣')
            ax.scatter(xs, ys, color='green', s=28, zorder=5)
        elif _ll:
            xs = [to_w(i) for i, _ in _ll]; ys = [p for _, p in _ll]
            ax.plot(xs, ys, 'g-', linewidth=1.8, alpha=0.85, label='下緣(擬合)')
        # 進場點(breakout/箱體觸及) — 綠色實線, 最醒目
        _ent = e.get('breakout')
        if _ent and safe_min <= _ent <= safe_max:
            ax.axhline(_ent, color='#0a7d33', linestyle='-', linewidth=1.6, alpha=0.95)
            ax.text(len(df) - 1, _ent, f' Entry:{_ent:.1f}', fontsize=9.5,
                    color='#0a7d33', va='bottom', ha='right', fontweight='bold',
                    bbox=dict(boxstyle='square,pad=0.15', facecolor='white', edgecolor='#0a7d33', alpha=0.85, linewidth=0.6))
        # 目標線
        for tk, tname, color, ls in [('target', 'Target', 'blue', '--'),
                                     ('target2', 'T2', 'purple', ':'),
                                     ('stop', 'Stop', 'orange', '--')]:
            tv = e.get(tk)
            if tv and safe_min <= tv <= safe_max:
                ax.axhline(tv, color=color, linestyle=ls, linewidth=1.2, alpha=0.8)
                ax.text(len(df) - 1, tv, f' {tname}:{tv:.1f}', fontsize=9,
                        color=color, va='bottom', ha='right',
                        bbox=dict(boxstyle='square,pad=0.15', facecolor='white', edgecolor=color, alpha=0.8, linewidth=0.5))
        ax.text(0.01, 0.98, f"{e['type']} ({e['dir']})", transform=ax.transAxes,
                fontsize=12, fontweight='bold', va='top',
                bbox=dict(boxstyle='round,pad=0.3', facecolor='wheat', edgecolor='#ff9800', alpha=0.85))

    # ── 和諧 XABCD ──
    for p in pats:
        seq = ['X', 'A', 'B', 'C', 'D']
        idxs = [p[k] + (n - SPAN) for k in seq]   # 全序列 index
        xs = [to_w(i) for i in idxs]
        # 排除繪圖窗外的點
        if len(xs) and (min(xs) < 0 or max(xs) >= len(df)):
            continue
        # 取價格 (X,Y 用 pivot 高低)
        ys = []
        zh = p.get('_zh', None)
        for k, gi in zip(seq, idxs):
            if 0 <= gi < n:
                ys.append(h[gi] if k in ('X', 'C', 'Y') else l[gi])
            else:
                ys.append(None)
        if any(y is None for y in ys):
            continue
        ax.plot(xs, ys, 'gray', linestyle=':', linewidth=1.3, alpha=0.9, label=f"{p['pattern']}")
        for k, x, y in zip(seq, xs, ys):
            ax.annotate(k, (x, y), textcoords='offset points', xytext=(0, 6),
                        fontsize=10, fontweight='bold',
                        color='darkred' if k == 'D' else 'gray')
        if safe_min <= p['prz'] <= safe_max:
            ax.axhline(p['prz'], color='darkred', linestyle='--', linewidth=0.9, alpha=0.6)
            ax.text(len(df) - 1, p['prz'], f" D ~ {p['prz']:.1f}",
                    fontsize=9, color='darkred', va='bottom', ha='right',
                    bbox=dict(boxstyle='square,pad=0.15', facecolor='white', edgecolor='darkred', alpha=0.8, linewidth=0.5))
        ax.text(0.01, 0.90, f"{p['pattern']}({'看跌' if p['direction']=='bearish' else '看漲'}), 僅視覺參考", 
                transform=ax.transAxes, fontsize=10, color='darkred', va='top',
                bbox=dict(boxstyle='round,pad=0.3', facecolor='mistyrose', edgecolor='darkred', alpha=0.85))

    # ── 潛在/未完成 和諧 (Pine Potential 風格) — C 到潛在 D 虛線延伸 ──
    for p in incomps:
        C = p['C']; pot_d = p.get('potential_D'); pot_i = p.get('potential_D_idx')
        wC = to_w(C)
        if wC < -2 or wC > len(df) + 2:
            continue
        bullish = p['direction'] == 'bullish'
        # 標 C 點
        c_price = l[C] if bullish else h[C]
        ax.plot([wC], [c_price], marker='o', color='darkorange', markersize=6)
        ax.annotate('C', (wC, c_price), textcoords='offset points', xytext=(0, -12),
                    fontsize=10, fontweight='bold', color='darkorange')
        # C → 潛在 D 虛線(看漲往下延伸/看跌往上)
        if pot_d is not None and 0 <= pot_i < n and wC < len(df):
            if safe_min <= pot_d <= safe_max:
                xL = min(wC + 1, len(df) - 1)
                ax.plot([wC+1, xL], [c_price, pot_d], 'darkorange', linestyle=':', linewidth=1.5, alpha=0.85)
                ax.axhline(pot_d, color='darkorange', linestyle=':', linewidth=1.0, alpha=0.6)
                ax.text(len(df) - 1, pot_d, f" 潛在D ~ {pot_d:.1f}", fontsize=9,
                        color='darkorange', va='bottom', ha='right',
                        bbox=dict(boxstyle='square,pad=0.15', facecolor='white', edgecolor='darkorange', alpha=0.8, linewidth=0.5))

    # ── CZ 供給/需求區 ──
    if cz:
        lo_, hi_ = cz
        if not (hi_ < safe_min or lo_ > safe_max):
            c_lo = max(lo_, safe_min)
            c_hi = min(hi_, safe_max)
            ax.axhspan(c_lo, c_hi, color='red', alpha=0.12)
            ax.text(0, (c_lo + c_hi) / 2, ' CZ供給區', fontsize=10,
                    color='darkred', va='center',
                    bbox=dict(boxstyle='square,pad=0.15', facecolor='white', edgecolor='darkred', alpha=0.8, linewidth=0.5))

    # ── 無型態時誠實標註 ──
    if not cont and not pats:
        ax.text(0.5, 0.5, '【風控提示】未偵測到 四大天王(箱/三角/旗/楔) 或 和諧型態',
                transform=ax.transAxes, fontsize=14, ha='center', va='center',
                color='#374151', bbox=dict(boxstyle='round,pad=0.5', facecolor='#f3f4f6', edgecolor='#9ca3af', alpha=0.85))

    ax.set_ylim(cur_ymin, cur_ymax)

    ax.set_title(f'{sym} 形態疊圖 {datetime.date.today().strftime("%Y-%m-%d")}  '
                 f'({len(df)}根)  現價{df["Close"].iloc[-1]:.1f}')
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(handles, labels, loc='upper right', fontsize=8)
    ax.grid(True, alpha=0.3)

    if out is None:
        out = f'{sym.replace(".", "_")}_{datetime.date.today().strftime("%Y%m%d")}_pattern.png'
    fig.savefig(out, dpi=140, bbox_inches='tight')
    plt.close(fig)
    print(f'已輸出: {out}')


if __name__ == '__main__':
    sym = sys.argv[1] if len(sys.argv) > 1 else '2454'
    days = int(sys.argv[2]) if len(sys.argv) > 2 else 80
    plot_pattern(sym, days=days)
