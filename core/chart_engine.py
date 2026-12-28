# -*- coding: utf-8 -*-
"""Render a technical analysis chart as a PNG and an offline HTML document.

Both outputs use one validated daily window and the same dated research card.
The PNG compares the stock with TAIEX and plots available institutional flows.
The HTML view provides weekly aggregation, a crosshair and AVWAP re-anchoring.
"""

import os
import sys
import math
import json
import re
import datetime
import logging
from typing import Dict, Any, List, Optional, Tuple

_logger = logging.getLogger(__name__)

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.patches as patches
import matplotlib.font_manager as fm
from matplotlib.gridspec import GridSpec
import mplfinance as mpf
import pandas as pd
import html
import threading
import numpy as np

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PIPELINES_DIR = os.path.join(BASE_DIR, "pipelines")
for _p in (BASE_DIR, PIPELINES_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Matplotlib stateful pyplot 全域鎖：避免併發請求在 asyncio.to_thread 下互相污染 rcParams / figure
_CHART_RENDER_LOCK = threading.Lock()

import tw_technical as ta
import patterns as pt
import structure_filter as sf
from core.unified_engine import UnifiedAssetEngine
from core.paths import FROZEN_DEMO, PRICE_CACHE_DIR
from core.chart_observations import (
    IndexObservation, benchmark_comparison, close_location_volume, daily_indicators, investor_totals,
    research_levels, scenario_label, traded_bars, visible_harmonic, weekly_bars,
)


def clean_txt(s: str) -> str:
    """過濾表情符號與特殊字符，確保中文字型 100% 精準無方塊缺字"""
    if not s:
        return ""
    # 去除常見 emoji
    clean = re.sub(r'[\U00010000-\U0010ffff\u2190-\u21ff\u2600-\u26ff\u2700-\u27bf]', '', s)
    # 移除美元符號，徹底杜絕觸發 matplotlib mathtext LaTeX 解析異常
    clean = clean.replace('$', '')
    return clean.replace('↳', '->').replace('*', '*').replace('[核心價值]', '').replace('[警告]', '').replace('[緊急警戒]', '').replace('[熔斷止損]', '').replace('[目標價]', '').strip()


_EN_TERM_MAP = (
    ("強勢共振買進 / 回踩積極做多", "Strong Confluence Buy / Pullback Long"),
    ("強勢共振買進", "Strong Confluence Buy"),
    ("回踩積極做多", "Pullback Long"),
    ("拉回分批佈局", "Pullback Accumulate"),
    ("逢低分批買進", "Scale-In Buy"),
    ("觀望等待", "Neutral / Wait"),
    ("區間觀望", "Range Watch"),
    ("減碼避險", "Reduce / Hedge"),
    ("偏空避險", "Bearish Hedge"),
    ("放空警戒", "Short Watch"),
    ("放量突破起攻錨點", "Volume Breakout Anchor"),
    ("波段低點錨點", "Swing Low Anchor"),
    ("波段高點錨點", "Swing High Anchor"),
    ("區間低點錨點", "Range Low Anchor"),
    ("外資與投信合計轉買", "Foreign + trust net buying"),
    ("公司行事曆事件", "Corporate calendar event"),
    ("區間高點錨點", "Range High Anchor"),
    ("矩形整理", "Rectangle Consolidation"),
    ("下降三角形", "Descending Triangle"),
    ("上升三角形", "Ascending Triangle"),
    ("對稱三角形", "Symmetrical Triangle"),
    ("頭肩頂", "Head & Shoulders Top"),
    ("頭肩底", "Inverse Head & Shoulders"),
    ("雙重底", "Double Bottom"),
    ("雙重頂", "Double Top"),
    ("杯柄形態", "Cup & Handle"),
    ("上升楔形", "Rising Wedge"),
    ("下降楔形", "Falling Wedge"),
    ("多頭旗形", "Bull Flag"),
    ("空頭旗形", "Bear Flag"),
    ("往下突破機率高", "Bearish Breakdown Bias"),
    ("往上突破機率高", "Bullish Breakout Bias"),
    ("跌破風險高", "Breakdown Risk"),
    ("突破機會高", "Breakout Potential"),
    ("多頭延續", "Bullish Continuation"),
    ("空頭延續", "Bearish Continuation"),
    ("雙向觀望", "Bi-Directional"),
    ("上漲旗形", "Bull Flag"),
    ("下跌旗形", "Bear Flag"),
    ("上漲中繼", "Upside continuation"),
    ("下跌中繼", "Downside continuation"),
    ("看跌(下跌可能)", "Possible decline"),
    ("看漲(反彈可能)", "Possible rebound"),
    ("方向未定(等突破確認)", "Awaiting breakout"),
    ("沿原方向突破機率高", "Continuation bias"),
    ("喇叭形(擴大三角)", "Broadening formation"),
    ("反轉預警[WARN](機械突破易受挫)", "Reversal risk"),
    ("(突破確認)", " (confirmed)"),
)


def _translate_en_tag(text: str) -> str:
    """Map well-known Chinese strategy/pattern labels to concise English when lang='en'."""
    out = clean_txt(text)
    out = re.sub(r"近 (\d+) 日收盤低點", r"\1-day closing low", out)
    for zh_k, en_v in _EN_TERM_MAP:
        if zh_k in out:
            out = out.replace(zh_k, en_v)
    return out


def setup_cjk_font() -> str:
    """自動偵測並配置跨平台最佳中文字型"""
    available_fonts = {f.name for f in fm.fontManager.ttflist}
    candidates = [
        'Microsoft JhengHei',       # Windows 微軟正黑體
        'Microsoft JhengHei UI',
        'Noto Sans CJK TC',         # Debian/Linux fonts-noto-cjk
        'Noto Sans TC',             # Google 繁體中文
        'Noto Sans CJK JP',
        'PingFang TC',              # macOS 蘋方繁體
        'Microsoft YaHei',          # 微軟雅黑
        'SimHei',                   # 中易黑體
        'WenQuanYi Zen Hei',        # Linux / WSL
        'DejaVu Sans'
    ]
    selected_font = 'DejaVu Sans'
    for font in candidates:
        if font in available_fonts:
            selected_font = font
            break
            
    plt.rcParams['font.sans-serif'] = [selected_font, 'DejaVu Sans', 'Arial']
    plt.rcParams['axes.unicode_minus'] = False
    return selected_font


class AdaptiveAnnotationManager:
    """動態 2D 標籤防碰撞與排斥佈局管理器"""

    def __init__(self, x_span: float = 100.0, y_span: float = 50.0, y_min: float = 0.0, y_max: float = 100.0):
        self.x_span = max(1.0, float(x_span))
        self.y_span = max(1.0, float(y_span))
        self.y_min = float(y_min)
        self.y_max = float(y_max)
        self.boxes = []

    def register_box(self, x1: float, x2: float, y1: float, y2: float, tag: str = ''):
        self.boxes.append({
            'x1': min(x1, x2),
            'x2': max(x1, x2),
            'y1': min(y1, y2),
            'y2': max(y1, y2),
            'tag': tag
        })

    def check_collision(self, x1: float, x2: float, y1: float, y2: float, pad_x: float = 0.0, pad_y: float = 0.0) -> bool:
        bx1 = min(x1, x2) - pad_x
        bx2 = max(x1, x2) + pad_x
        by1 = min(y1, y2) - pad_y
        by2 = max(y1, y2) + pad_y
        for b in self.boxes:
            if max(bx1, b['x1']) < min(bx2, b['x2']) and max(by1, b['y1']) < min(by2, b['y2']):
                return True
        return False

    def allocate_label(
        self,
        base_x: float,
        base_y: float,
        width_x: float = 8.0,
        height_y: float = 2.0,
        preferred_va: str = 'bottom',
        preferred_ha: str = 'left',
        tag: str = '',
        max_attempts: int = 12
    ) -> Tuple[float, float, str, str]:
        step_y = self.y_span * 0.025
        curr_x = base_x
        curr_y = base_y
        curr_va = preferred_va
        curr_ha = preferred_ha

        def _get_box(x, y, va, ha):
            if ha == 'left':
                x1, x2 = x, x + width_x
            elif ha == 'right':
                x1, x2 = x - width_x, x
            else:
                x1, x2 = x - width_x / 2.0, x + width_x / 2.0

            if va == 'bottom':
                y1, y2 = y, y + height_y
            elif va == 'top':
                y1, y2 = y - height_y, y
            else:
                y1, y2 = y - height_y / 2.0, y + height_y / 2.0
            return x1, x2, y1, y2

        best_x, best_y, best_va, best_ha = curr_x, curr_y, curr_va, curr_ha
        x1, x2, y1, y2 = _get_box(curr_x, curr_y, curr_va, curr_ha)
        if self.check_collision(x1, x2, y1, y2):
            found = False
            signs = [1, -1] if preferred_va == 'bottom' else [-1, 1]
            for sign in signs:
                for step in range(1, max_attempts + 1):
                    cand_y = base_y + sign * step * step_y
                    cand_va = 'bottom' if sign > 0 else 'top'
                    cx1, cx2, cy1, cy2 = _get_box(curr_x, cand_y, cand_va, curr_ha)
                    if not self.check_collision(cx1, cx2, cy1, cy2):
                        best_y = cand_y
                        best_va = cand_va
                        found = True
                        break
                if found:
                    break
            if not found:
                cand_x = max(0.0, curr_x - width_x * 0.8)
                cx1, cx2, cy1, cy2 = _get_box(cand_x, curr_y, curr_va, 'right')
                if not self.check_collision(cx1, cx2, cy1, cy2):
                    best_x = cand_x
                    best_ha = 'right'

        fx1, fx2, fy1, fy2 = _get_box(best_x, best_y, best_va, best_ha)
        self.register_box(fx1, fx2, fy1, fy2, tag=tag)
        return best_x, best_y, best_va, best_ha


class InstitutionalChartEngine:
    """頂級機構量化交易圖表引擎"""

    def __init__(self, data_dir: Optional[str] = None, output_dir: Optional[str] = None):
        self.data_dir = data_dir or os.path.join(BASE_DIR, "data")
        self.output_dir = output_dir or os.path.join(BASE_DIR, "reports", "charts")
        os.makedirs(self.output_dir, exist_ok=True)
        self.font_family = setup_cjk_font()

    def generate_chart(
        self,
        symbol: str,
        days: int = 90,
        show_valuation: bool = True,
        show_smc: bool = True,
        show_harmonic: bool = True,
        show_plan: bool = True,
        show_vpvr: bool = True,
        show_macd: bool = True,
        output_filename: Optional[str] = None,
        dark: bool = False,
        lang: str = "zh-TW",
        **kwargs
    ) -> Optional[str]:
        """
        從同一組交易日資料產生 2K PNG 與離線互動圖。
        支援 lang="zh-TW"（繁體中文）與 lang="en"（International English）。
        """
        is_en = str(lang or "zh-TW").strip().lower().startswith("en")
        def _tr(zh: str, en: str) -> str:
            return en if is_en else zh

        subject = symbol.upper().strip()
        is_index = subject in ("TWII", "TAIEX", "^TWII")
        if is_index:
            code, instrument = "TWII", "^TWII"
            show_plan = show_valuation = show_vpvr = False
        else:
            engine = UnifiedAssetEngine(subject)
            card = engine.analyze()
            if not card:
                print(f"[ChartEngine] 無法分析標的 {subject}")
                return None
            code, board = engine.code, card.raw_data.get("board")
            if board not in (".TW", ".TWO") or card.symbol.split()[0] != code:
                return None
            instrument = code + board

        fetch_range = "2y" if int(days) > 180 else "1y"
        try:
            dates, o, h, l, c, v = traded_bars(*ta.fetch_ohlcv(instrument, range_=fetch_range), index=is_index)
        except (TypeError, OSError, RuntimeError, LookupError, ArithmeticError, ValueError) as exc:
            _logger.warning("[chart] %s history unavailable (%s)", instrument, exc)
            return None

        if c is None or len(c) < 20:
            print(f"[ChartEngine] 行情數據不足: {code}")
            return None

        n_total = len(c)
        n_win = min(days, n_total)
        head_abs = n_total - n_win

        dts = [datetime.datetime.strptime(str(d)[:10], '%Y-%m-%d') for d in dates[head_abs:]]
        df = pd.DataFrame({
            'Open': o[head_abs:],
            'High': h[head_abs:],
            'Low': l[head_abs:],
            'Close': c[head_abs:],
            'Volume': v[head_abs:]
        }, index=pd.DatetimeIndex(dts))

        latest_date = df.index[-1].date().isoformat()
        if is_index:
            card = IndexObservation(_tr("台灣加權指數", "TAIEX"), float(c[-1]),
                                    _tr("市場指數", "Market index"), latest_date)
        levels = research_levels(card, latest_date, float(df["Close"].iloc[-1]))
        if levels is None:
            _logger.warning("[chart] %s decision card and last bar disagree", code)
            return None
        active_mp = card.raw_data.get("chart_pattern")
        is_bearish = levels["direction"] == "bearish"

        for key, values in daily_indicators(c, v).items():
            df[key] = pd.Series(values[head_abs:], index=df.index, dtype=float)
        harmonic = visible_harmonic(df) if show_harmonic and not is_index else None
        if not show_valuation:
            levels = {**levels, "fair_price": None, "valuation_scenario": None}

        # Compare only exact, jointly observed sessions. TAIEX in the frozen
        # snapshot has closes only and is never presented as an OHLCV series.
        comparison = p_bench_series = None
        try:
            if is_index:
                c_tw = None
            elif FROZEN_DEMO:
                frame = pd.read_csv(PRICE_CACHE_DIR / "TAIEX.csv", usecols=["date", "close"])
                d_tw, c_tw = frame["date"], frame["close"]
            else:
                d_tw, _, _, _, c_tw, _ = ta.fetch_ohlcv("^TWII")
            if c_tw is not None and len(c_tw):
                benchmark = pd.Series(list(c_tw), index=pd.to_datetime([str(d)[:10] for d in d_tw]), dtype=float)
                paired = benchmark_comparison(df["Close"], benchmark)
                if paired is not None:
                    p_bench_series, comparison = paired
        except Exception as exc:
            _logger.warning("[chart] TAIEX comparison unavailable for %s (%s)", code, exc)

        # Net share flows require dated, reconciled reports for every plotted session.
        flow_summary = None
        try:
            flows = None if is_index else investor_totals(
                os.path.join(self.data_dir, "institutional.db"), code, dates[head_abs:],
            )
            if flows:
                flow_summary = {k: v for k, v in flows.items() if k not in ("foreign", "trust")}
        except Exception as exc:
            _logger.warning("[chart] Investor flow series unavailable for %s (%s)", code, exc)
            flows = None

        # 3. 建立畫布與主題色彩配置 (支援出版級深色 / 淺色雙主題)
        if dark:
            fig_bg = '#131722'
            ax_bg = '#1e222d'
            grid_color = '#2a2e39'
            spine_color = '#2a2e39'
            tick_color = '#d1d4dc'
            text_primary = '#ffffff'
            text_secondary = '#d1d4dc'
            hud1_color = '#ffffff'
            hud2_color = '#ffd54f'
            watermark_color = '#787b86'
            legend_bg = '#1e222d'
            legend_edge = '#2a2e39'
            legend_text = '#d1d4dc'
            bbox_bg = '#1e222d'
            macd_dif = '#ffffff'
            macd_dea = '#ffb74d'
            macd_zero = '#546e7a'
            color_vp_va = '#455a64'
            color_vp_nonva = '#263238'
            vma_color = '#ffeb3b'
            ma60_color = '#29b6f6'
            fair_color = '#ffd54f'
            cost_color = '#26c6da'
        else:
            fig_bg = '#ffffff'
            ax_bg = '#ffffff'
            grid_color = '#e0e3eb'
            spine_color = '#d0d3dc'
            tick_color = '#434651'
            text_primary = '#131722'
            text_secondary = '#434651'
            hud1_color = '#131722'
            hud2_color = '#b45309'
            watermark_color = '#787b86'
            legend_bg = '#ffffff'
            legend_edge = '#e0e3eb'
            legend_text = '#131722'
            bbox_bg = '#ffffff'
            macd_dif = '#1976d2'
            macd_dea = '#e65100'
            macd_zero = '#9e9e9e'
            color_vp_va = '#b0bec5'
            color_vp_nonva = '#e0e0e0'
            vma_color = '#f57f17'
            ma60_color = '#1976d2'
            fair_color = '#d97706'
            cost_color = '#00838f'

        fig = plt.figure(figsize=(18, 10.5), dpi=140, facecolor=fig_bg)
        ratios = [6.4, 1.8, 1.8] if show_macd else [8.2, 1.8]
        gs = GridSpec(len(ratios), 1, height_ratios=ratios, hspace=0.06, top=0.895, bottom=0.045, left=0.045, right=0.945, figure=fig)
        ax_main = fig.add_subplot(gs[0])
        ax_vol = fig.add_subplot(gs[1], sharex=ax_main)
        ax_macd = fig.add_subplot(gs[2], sharex=ax_main) if show_macd else None

        for ax in fig.axes:
            ax.set_facecolor(ax_bg)
            ax.grid(True, color=grid_color, linestyle='--', linewidth=0.6, alpha=0.7)
            ax.tick_params(colors=tick_color, labelsize=8.5)
            for spine in ax.spines.values():
                spine.set_color(spine_color)

        ax_main.tick_params(labelbottom=False)
        ax_vol.tick_params(labelbottom=not show_macd)
        bottom = ax_macd if show_macd else ax_vol

        x_idx = np.arange(len(df))

        # 4. 主圖繪製：K 線實體 (台股紅漲綠跌)
        width = 0.65
        width2 = 0.12
        up_mask = df['Close'] >= df['Open']
        down_mask = df['Close'] < df['Open']

        # 影線
        ax_main.vlines(x_idx[up_mask], df['Low'][up_mask], df['High'][up_mask], color='#ef5350', linewidth=width2 * 8)
        ax_main.vlines(x_idx[down_mask], df['Low'][down_mask], df['High'][down_mask], color='#26a69a', linewidth=width2 * 8)
        # 實體
        ax_main.bar(x_idx[up_mask], df['Close'][up_mask] - df['Open'][up_mask], width, bottom=df['Open'][up_mask], color='#ef5350', edgecolor='#ef5350')
        ax_main.bar(x_idx[down_mask], df['Open'][down_mask] - df['Close'][down_mask], width, bottom=df['Close'][down_mask], color='#26a69a', edgecolor='#26a69a')

        # 均線疊加
        ax_main.plot(x_idx, df['MA20'], color='#ff9800', linewidth=1.3, alpha=0.9, label=_tr('MA20 月線', 'MA20'))
        if not df['MA60'].isna().all():
            ax_main.plot(x_idx, df['MA60'], color=ma60_color, linewidth=1.3, alpha=0.9, label=_tr('MA60 季線', 'MA60'))
        if not df['MA120'].isna().all():
            ax_main.plot(x_idx, df['MA120'], color='#ab47bc', linewidth=1.2, alpha=0.8, label=_tr('MA120 半年線', 'MA120'))

        if comparison is not None:
            taiex_label = f"TAIEX {comparison['taiex_pct']:+.1f}% ({comparison['start']} – {comparison['end']})"
            ax_main.plot(x_idx, p_bench_series, color='#90caf9', linestyle='-.', linewidth=1.1, alpha=0.75, label=taiex_label, zorder=2)

        df["AD"] = close_location_volume(df["High"], df["Low"], df["Close"], df["Volume"])

        # 4.6. 事件錨定 AVWAP 軌道與加權標準差通道 (±1σ)
        av_anchor_tag = p_anchor = None
        try:
            from core.anchored_vwap_engine import calc_anchored_vwap_profile
            av_prof = {} if is_index else calc_anchored_vwap_profile(
                str(code),
                [d.strftime('%Y-%m-%d') for d in df.index],
                df['High'].tolist(),
                df['Low'].tolist(),
                df['Close'].tolist(),
                df['Volume'].tolist()
            )
            if av_prof.get('status') == 'OK' and av_prof.get('anchors'):
                p_anchor = av_prof['anchors'][0]
                a_name_raw = p_anchor.get('name', 'AVWAP')
                a_name = _translate_en_tag(a_name_raw) if is_en else clean_txt(a_name_raw)
                a_series = p_anchor.get('series', [])
                if a_series:
                    s_map = {s['time']: s for s in a_series}
                    avwap_pts = []
                    up_pts = []
                    dn_pts = []
                    xs_pts = []
                    for xi, (dt, _) in enumerate(df.iterrows()):
                        dt_s = dt.strftime('%Y-%m-%d')
                        if dt_s in s_map:
                            xs_pts.append(xi)
                            avwap_pts.append(s_map[dt_s]['vwap'])
                            up_pts.append(s_map[dt_s]['upper_1s'])
                            dn_pts.append(s_map[dt_s]['lower_1s'])
                    if xs_pts:
                        ax_main.plot(xs_pts, avwap_pts, color='#f59e0b', linewidth=1.8, label=f'AVWAP ({a_name})', zorder=4)
                        ax_main.plot(xs_pts, up_pts, color='#f59e0b', linestyle='--', linewidth=0.9, alpha=0.6)
                        ax_main.plot(xs_pts, dn_pts, color='#f59e0b', linestyle='--', linewidth=0.9, alpha=0.6)
                        ax_main.fill_between(xs_pts, dn_pts, up_pts, color='#f59e0b', alpha=0.07)
                        final_avwap = avwap_pts[-1]
                        av_anchor_tag = {'price': final_avwap, 'text': f"AVWAP: {final_avwap:.1f}", 'color': '#f59e0b', 'bold': True}
        except Exception as e:
            _logger.warning("[chart_engine] AVWAP 繪製失敗 (%s): %s", code, e)

        # 5. 橫向籌碼分佈 (Volume Profile / VPVR) 在主圖右側繪製
        profile = poc_price = None
        fvgs = []
        if show_vpvr and len(df) >= 20:
            try:
                from core.anchored_vwap_engine import calc_anchored_volume_profile

                profile = calc_anchored_volume_profile(0, df.High.tolist(), df.Low.tolist(),
                                                       df.Close.tolist(), df.Volume.tolist(), num_bins=35)
                poc_price = profile['poc']
                edges = profile['edges']
                max_w = len(df) * 0.18
                max_v = max(profile['estimated_shares'])
                for b, amount in enumerate(profile['estimated_shares']):
                    bar_len = amount / max_v * max_w
                    is_va = b in profile['value_bins']
                    ax_main.fill_betweenx(
                        edges[b:b+2], len(df) - 1 - bar_len, len(df) - 1,
                        color=color_vp_va if is_va else color_vp_nonva,
                        alpha=0.45 if is_va else 0.25, edgecolor=None,
                    )
                if poc_price is not None:
                    ax_main.axhline(poc_price, color='#ff5252', linestyle=':', linewidth=1.2, alpha=0.85)
                    ax_main.text(
                        len(df) - 1 - max_w, poc_price,
                        f" {_tr('估算量峰', 'Est. volume peak')}: {poc_price:.2f} ",
                        color='#ff5252', fontsize=8, va='bottom', ha='right', fontweight='bold',
                        bbox=dict(boxstyle='round,pad=0.2', facecolor=bbox_bg, edgecolor='#ff5252', alpha=0.85, linewidth=0.7)
                    )
            except Exception as e:
                _logger.warning("[chart_engine] POC 籌碼峰標註失敗 (%s): %s", code, e)

        # 6. SMC 價值失衡缺口 (Fair Value Gaps)
        if show_smc:
            try:
                fvgs = sf.fvg_zone(h, l, c, lookback=n_win, need_active=True)
                for fvg_idx, fvg in enumerate(fvgs[:3]):
                    formed_local = max(0, fvg['formed_idx'] - head_abs)
                    top, bot = fvg['top'], fvg['bottom']
                    color_fvg = '#ffd54f' if fvg['side'] == 'bull' else '#b39ddb'
                    ax_main.fill_between(
                        [formed_local, len(df) - 1],
                        [bot, bot],
                        [top, top],
                        color=color_fvg,
                        alpha=0.20,
                        edgecolor=color_fvg,
                        linestyle='--',
                        linewidth=0.8
                    )
                    # 橫向水平交錯排列，杜絕多個鄰近 FVG 標籤互相疊蓋
                    x_pos = min(len(df) - 4, formed_local + 2 + fvg_idx * 15)
                    ax_main.text(
                        x_pos, (top + bot) / 2,
                        f"FVG [{bot:.1f}~{top:.1f}]",
                        color=color_fvg, fontsize=8, va='center', fontweight='bold',
                        bbox=dict(boxstyle='round,pad=0.2', facecolor=bbox_bg, edgecolor=color_fvg, alpha=0.8, linewidth=0.6)
                    )
            except Exception as e:
                _logger.warning("[chart_engine] SMC FVG 繪製失敗 (%s): %s", code, e)

        if harmonic:
            points = harmonic["points"]
            xs = [df.index.get_loc(pd.Timestamp(point["time"])) for point in points]
            label = f'{harmonic["pattern"]} XABCD · {harmonic["confirmed"]}'
            ax_main.plot(xs, [point["value"] for point in points], marker="o", markersize=3,
                         linewidth=1.4, color="#c084fc" if dark else "#7e22ce", label=label)

        # 7. 幾何形態標註 (三角/旗形/箱體)
        try:
            cont = pt.detect_continuation(h, l, c)
            for e in cont[:2]:
                up = e.get('upper_touch_points') or []
                dn = e.get('lower_touch_points') or []
                if len(up) >= 2:
                    xs = [i - head_abs for i, _ in up if (i - head_abs) >= 0]
                    ys = [p for i, p in up if (i - head_abs) >= 0]
                    if len(xs) >= 2:
                        ax_main.plot(xs, ys, color='#f44336', linestyle='-', linewidth=1.6, alpha=0.9)
                        ax_main.scatter(xs, ys, color='#f44336', s=24, zorder=5)
                if len(dn) >= 2:
                    xs = [i - head_abs for i, _ in dn if (i - head_abs) >= 0]
                    ys = [p for i, p in dn if (i - head_abs) >= 0]
                    if len(xs) >= 2:
                        ax_main.plot(xs, ys, color='#4caf50', linestyle='-', linewidth=1.6, alpha=0.9)
                        ax_main.scatter(xs, ys, color='#4caf50', s=24, zorder=5)
            
            # 形態名稱標籤放置於左上方圖例右側，杜絕圖例重疊
            _pat_fmt = _translate_en_tag if is_en else clean_txt
            pat_badges = [f"{_pat_fmt(e.get('type', ''))} ({_pat_fmt(e.get('dir', ''))})" for e in cont[:2] if e.get('type')]
            if pat_badges:
                ax_main.text(
                    0.18, 0.95, f"{_tr('[形態分析]', '[Patterns]')} {' | '.join(pat_badges)}",
                    transform=ax_main.transAxes, fontsize=9.5, fontweight='bold', color=text_primary,
                    va='top', ha='left',
                    bbox=dict(boxstyle='round,pad=0.35', facecolor=bbox_bg, edgecolor='#ff9800', alpha=0.85)
                )
        except Exception as e:
            _logger.warning("[chart_engine] 幾何形態標註失敗 (%s): %s", code, e)

        # 8. 智能非碰撞水平線標記管理器 (Collision-Free Right Tags)
        right_tags: List[Dict[str, Any]] = []

        raw_data = card.raw_data if hasattr(card, 'raw_data') and isinstance(card.raw_data, dict) else {}
        fair_price_val = levels['fair_price']
        bands = raw_data.get("pe_bands") if levels["valuation_scenario"] else None
        inst_cost = levels["volume_weighted_typical_20"]

        # 估值河流圖
        if show_valuation:
            if bands and 'price_bands' in bands:
                pb = bands['price_bands']
                b_pos1 = pb.get('+1sigma')
                b_neg1 = pb.get('-1sigma')
                if b_pos1:
                    ax_main.axhline(b_pos1, color='#4fc3f7', linestyle=':', linewidth=1.1, alpha=0.6)
                    right_tags.append({'price': b_pos1, 'text': f"PE +1σ ({b_pos1:.1f})", 'color': '#4fc3f7'})
                if b_neg1:
                    ax_main.axhline(b_neg1, color='#81c784', linestyle=':', linewidth=1.1, alpha=0.6)
                    right_tags.append({'price': b_neg1, 'text': f"PE -1σ ({b_neg1:.1f})", 'color': '#81c784'})

            if fair_price_val and fair_price_val > 0:
                ax_main.axhline(fair_price_val, color=fair_color, linestyle='--', linewidth=1.6, alpha=0.95)
                right_tags.append({'price': fair_price_val, 'text': f"{_tr('本益比情境', 'P/E scenario')}: {fair_price_val:.1f}", 'color': fair_color, 'bold': True})

        # 20 日成交量加權典型價
        if inst_cost and inst_cost > 0:
            ax_main.axhline(inst_cost, color=cost_color, linestyle='-.', linewidth=1.2, alpha=0.8)
            right_tags.append({'price': inst_cost, 'text': f"{_tr('20 日加權典型價', '20D typical price')}: {inst_cost:.1f}", 'color': cost_color})

        # 事件錨定 AVWAP 成本線標記
        if av_anchor_tag:
            right_tags.append(av_anchor_tag)

        # 實戰交易計畫
        if show_plan:
            if is_bearish:
                down_target = levels['down_target']
                if down_target and down_target > 0:
                    ax_main.axhline(down_target, color='#ab47bc', linestyle='--', linewidth=1.3, alpha=0.9)
                    right_tags.append({'price': down_target, 'text': f"{_tr('下跌看', 'Down Target')}: {down_target:.1f}", 'color': '#ab47bc', 'bold': True})
                if levels["stop_loss"]:
                    sl = levels["stop_loss"]
                    ax_main.axhline(sl, color='#f44336', linestyle='--', linewidth=1.4, alpha=0.9)
                    right_tags.append({'price': sl, 'text': f"{_tr('止損點', 'Stop Loss')}: {sl:.1f}", 'color': '#f44336', 'bold': True})
            else:
                # 5重共振進場帶
                if levels["entry_range"]:
                    e_lo, e_hi = levels["entry_range"]
                    ax_main.fill_between(
                        [0, len(df) - 1], [e_lo, e_lo], [e_hi, e_hi],
                        color='#66bb6a', alpha=0.18, label=f"{_tr('強共識進場區', 'Entry Zone')} [{e_lo:.1f}~{e_hi:.1f}]"
                    )
                    right_tags.append({'price': (e_lo + e_hi) / 2.0, 'text': f"{_tr('進場帶', 'Entry')}: {e_lo:.1f}~{e_hi:.1f}", 'color': '#81c784', 'bold': True})

                # 止損
                if levels["stop_loss"]:
                    sl = levels["stop_loss"]
                    ax_main.axhline(sl, color='#f44336', linestyle='--', linewidth=1.4, alpha=0.9)
                    right_tags.append({'price': sl, 'text': f"{_tr('止損點', 'Stop Loss')}: {sl:.1f}", 'color': '#f44336', 'bold': True})

                # TP1 & TP2
                tp1, tp2 = levels["tp1"], levels["tp2"]
                if tp1 and tp1 > 0:
                    ax_main.axhline(tp1, color='#29b6f6', linestyle='--', linewidth=1.3, alpha=0.9)
                    right_tags.append({'price': tp1, 'text': f"{_tr('TP1 目標', 'TP1 Target')}: {tp1:.1f}", 'color': '#29b6f6', 'bold': True})
                if tp2 and tp2 > 0 and tp2 != fair_price_val:
                    ax_main.axhline(tp2, color='#ba68c8', linestyle=':', linewidth=1.3, alpha=0.9)
                    right_tags.append({'price': tp2, 'text': f"{_tr('TP2 樂觀', 'TP2 Upside')}: {tp2:.1f}", 'color': '#ba68c8'})

        # 自適應拓展 Y 軸確保全標籤在視圖內，同時嚴格受限於 K 線主導原則 (K-Line Dominance)
        k_min = float(df['Low'].min())
        k_max = float(df['High'].max())
        k_span = max(0.1, k_max - k_min)

        safe_y_floor = max(0.1, k_min - max(k_span * 0.40, k_min * 0.08))
        safe_y_ceiling = k_max + max(k_span * 0.45, k_max * 0.08)

        valid_fit_prices = [k_min, k_max]
        for t in right_tags:
            p = t.get('price')
            if p and p > 0:
                clamped_p = max(safe_y_floor, min(safe_y_ceiling, float(p)))
                valid_fit_prices.append(clamped_p)

        span = max(0.1, max(valid_fit_prices) - min(valid_fit_prices))
        y_min_now = min(valid_fit_prices) - span * 0.04
        y_max_now = max(valid_fit_prices) + span * 0.04
        ax_main.set_ylim(y_min_now, y_max_now)

        # 智能標籤微調防碰撞演算法 (雙向避讓收斂，確保標籤在視野內且不重疊)
        visible_tags = [t for t in right_tags if y_min_now <= t['price'] <= y_max_now]
        visible_tags.sort(key=lambda x: x['price'])
        min_dist = (y_max_now - y_min_now) * 0.038  # 標籤垂直間隔至少 3.8%

        adjusted_y = []
        for i, tag in enumerate(visible_tags):
            target_y = tag['price']
            if adjusted_y and (target_y - adjusted_y[-1]) < min_dist:
                target_y = adjusted_y[-1] + min_dist
            adjusted_y.append(target_y)

        # 頂部反向回彈收斂：若標籤被推擠至主圖上方邊界，由上往下重新壓平
        if adjusted_y and adjusted_y[-1] > (y_max_now - min_dist * 0.6):
            adjusted_y[-1] = y_max_now - min_dist * 0.6
            for j in range(len(adjusted_y) - 2, -1, -1):
                if adjusted_y[j + 1] - adjusted_y[j] < min_dist:
                    adjusted_y[j] = adjusted_y[j + 1] - min_dist

        # 底部邊界保護
        if adjusted_y and adjusted_y[0] < (y_min_now + min_dist * 0.5):
            adjusted_y[0] = y_min_now + min_dist * 0.5
            for j in range(1, len(adjusted_y)):
                if adjusted_y[j] - adjusted_y[j - 1] < min_dist:
                    adjusted_y[j] = adjusted_y[j - 1] + min_dist

        # 繪製防碰撞標籤
        for tag, y_draw in zip(visible_tags, adjusted_y):
            font_w = 'bold' if tag.get('bold') else 'normal'
            ax_main.text(
                len(df) - 0.5, y_draw, f" {tag['text']}",
                color=tag['color'], fontsize=8.5, fontweight=font_w, va='center', ha='left',
                bbox=dict(boxstyle='square,pad=0.15', facecolor=bbox_bg, edgecolor='none', alpha=0.75)
            )

        # 9. Panel 1: 成交量柱與爆量標記 (台股 1 張 = 1,000 股)
        colors_vol = np.where(up_mask, '#ef5350', '#26a69a')
        ax_vol.bar(x_idx, df['Volume'] / 1000.0, width=0.65, color=colors_vol, alpha=0.85)
        ax_vol.plot(x_idx, df['VMA20'] / 1000.0, color=vma_color, linewidth=1.1, label=_tr('20MA 均量 (張)', '20MA Vol (Lots)'))
        ax_vol.set_ylabel(_tr('成交量 (張)', 'Volume (Lots)'), color=text_secondary, fontsize=8.5)

        # 標註大戶爆量日 (成交量 > 1.8x 均量)
        high_vol_mask = (df['Volume'] > df['VMA20'] * 1.8) & (df['Volume'] > 0)
        for hx in np.where(high_vol_mask)[0]:
            h_val = (df['Volume'].iloc[hx] / 1000.0)
            ax_vol.scatter(hx, h_val * 1.08, marker='^', color='#ffca28', s=28, zorder=5)

        # Both series are expressed in board lots (1,000 shares).
        ax_sec = ax_vol.twinx()
        ax_sec.plot(x_idx, df["AD"] / 1000.0, color="#00e676" if dark else "#007a48",
                    linestyle=":", linewidth=1.1, label=_tr("收盤位置加權量 A/D", "A/D · close location"))
        if flows:
            period = f"{flows['start'][5:]}–{flows['end'][5:]}"
            for field, label, color in (
                ("foreign", _tr("外資累計淨額", "Foreign net"), "#2979ff"),
                ("trust", _tr("投信累計淨額", "Trust net"), "#ff9100"),
            ):
                ax_sec.plot(x_idx, flows[field], color=color, linewidth=1.3, alpha=0.85,
                            label=f"{label} {period}")
        ax_sec.tick_params(colors=text_secondary, labelsize=8.0)
        ax_sec.spines["right"].set_color(spine_color)
        ax_sec.spines["right"].set_alpha(0.5)
        for side in ("top", "bottom", "left"):
            ax_sec.spines[side].set_visible(False)
        ax_sec.grid(False)
        ax_sec.set_ylabel(_tr("累計 (張)", "Cumulative lots"), color=text_secondary, fontsize=8.0)
        ax_sec.legend(loc="upper right", fontsize=7.5, facecolor=legend_bg, edgecolor=legend_edge,
                      labelcolor=legend_text, ncol=3)

        # 10. Panel 2: MACD 與 RSI 14 雙動能指標
        if show_macd:
            hist = df['MACD_HIST']
            colors_macd = np.where(hist >= 0, '#ef5350', '#26a69a')
            ax_macd.bar(x_idx, hist, width=0.55, color=colors_macd, alpha=0.75, label=_tr('MACD 能量柱', 'MACD Hist'))
            ax_macd.plot(x_idx, df['DIF'], color=macd_dif, linewidth=1.1, label='DIF')
            ax_macd.plot(x_idx, df['DEA'], color=macd_dea, linewidth=1.1, label='DEA')
            ax_macd.axhline(0, color=macd_zero, linestyle='-', linewidth=0.7, alpha=0.6)
            ax_macd.set_ylabel(_tr('MACD 動能', 'MACD Momentum'), color=text_secondary, fontsize=8.5)

        # 疊加 RSI 資訊文字在右側
        latest_rsi = df['RSI14'].iloc[-1]
        rsi_color = '#ef5350' if latest_rsi >= 70 else ('#26a69a' if latest_rsi <= 30 else '#ffd54f')
        bottom.text(
            0.985, 0.85, f"RSI(14): {latest_rsi:.1f}",
            transform=bottom.transAxes, color=rsi_color, fontsize=8.5, fontweight='bold', ha='right'
        )

        # X 軸日期標籤
        step = max(1, len(df) // 8)
        date_ticks = x_idx[::step]
        date_labels = [df.index[i].strftime('%m-%d') for i in date_ticks]
        bottom.set_xticks(date_ticks)
        bottom.set_xticklabels(date_labels, rotation=0, fontsize=8.5)

        # 11. 頂部三列式 HUD 機構戰情看板
        stock_name = clean_txt(card.symbol)
        price_now = card.price
        action_str = _translate_en_tag(card.action) if is_en else clean_txt(card.action)
        if FROZEN_DEMO:
            action_str = _tr("歷史研究 · 訊號不代表可開倉", "Historical study · Entry rules apply")
        conf_str = "" if is_index else (f"{card.confidence:.1f} pts" if is_en else f"{card.confidence:.1f}分")

        relative = _tr("加權指數比較資料不足", "TAIEX comparison unavailable")
        if comparison is not None:
            relative = _tr("相對加權", "vs TAIEX") + f" {comparison['excess_pp']:+.1f} pp · " + comparison["end"]
        if is_index:
            hud_line1 = f"{stock_name}  ·  {latest_date}  ·  {price_now:,.2f} " + _tr("點", "points")
        elif is_en:
            hud_line1 = f"{stock_name}  ·  {latest_date}  ·  NT$ {price_now:.2f}  |  {action_str}  ·  {conf_str}  |  {relative}"
        else:
            hud_line1 = f"{stock_name}  ·  {latest_date}  ·  NT$ {price_now:.2f}  ｜  {action_str}  ·  {conf_str}  ｜  {relative}"

        typical_label = _tr("20 日成交量加權典型價", "20D volume-weighted typical price")
        typical = f"{inst_cost:.2f}" if inst_cost else _tr("資料不足", "N/A")
        hud_line2 = f"{typical_label} {typical}"
        if is_index:
            hud_line2 = _tr("指數以點數表示，成交量採市場交易量", "Index in points · Market volume")
        if show_valuation:
            hud_line2 += "    |    " + scenario_label(levels, is_en)

        # 實戰風控矩陣 (第三列 KPI)
        hud_line3 = ""
        if show_plan and levels["entry_range"]:
            e_lo, e_hi = levels["entry_range"]
            sl_txt = f"{levels['stop_loss']:.2f}" if levels["stop_loss"] else "N/A"
            tp_txt = f"{levels['tp1']:.2f}" if levels["tp1"] else "N/A"
            hud_line3 = _tr(
                f"研究情境 ｜ 進場區間 {e_lo:.2f} – {e_hi:.2f} ｜ 停損 {sl_txt} ｜ 第一目標 {tp_txt}",
                f"Research levels  |  Entry {e_lo:.2f} – {e_hi:.2f}  |  Stop {sl_txt}  |  Target 1 {tp_txt}",
            )

        fig.suptitle(hud_line1, fontsize=12.5, fontweight='bold', color=hud1_color, y=0.988)
        fig.text(0.5, 0.946, hud_line2, fontsize=9.5, color=hud2_color, ha='center')
        if hud_line3:
            fig.text(0.5, 0.912, hud_line3, fontsize=9.0, color=text_secondary, ha='center')

        # 浮水印
        as_of_str = latest_date
        watermark = _tr(
            f"NEXUS QUANTOS  /  最後交易日 {as_of_str}  /  {n_win} 根日 K  /  研究用途，交易仍受策略及風險閘門限制",
            f"NEXUS QUANTOS  /  Last close {as_of_str}  /  {n_win} daily bars  /  Research only. Entry rules and account limits still apply.",
        )
        fig.text(0.5, 0.012, watermark, fontsize=8, color=watermark_color, ha='center')

        # 統整圖例
        ax_main.legend(loc='upper left', fontsize=8.0, facecolor=legend_bg, edgecolor=legend_edge, labelcolor=legend_text)
        ax_vol.legend(loc='upper left', fontsize=7.5, facecolor=legend_bg, edgecolor=legend_edge, labelcolor=legend_text)
        if show_macd:
            ax_macd.legend(loc='upper left', fontsize=7.5, facecolor=legend_bg, edgecolor=legend_edge, labelcolor=legend_text)

        # 12. 儲存輸出
        if output_filename is None:
            suffix = "_quant_dark.png" if dark else "_quant.png"
            output_filename = f"{code}_{as_of_str.replace('-', '')}{suffix}"
        out_path = os.path.join(self.output_dir, output_filename)
        tmp_png = f"{out_path}.{os.getpid()}.{threading.get_ident()}.tmp.png"
        try:
            metadata = {"data_date": latest_date, "bars": n_win, "comparison": comparison,
                        "subject": instrument, "unit": "points" if is_index else "TWD",
                        "trade_plan": levels if show_plan else None, "harmonic": harmonic,
                        "volume_profile": profile,
                        "anchor": {k: v for k, v in p_anchor.items() if k not in {"vp", "series"}} if p_anchor else None,
                        "investor_flows": flow_summary, "volume_line": "accumulation_distribution_shares"}
            fig.savefig(tmp_png, dpi=140, bbox_inches='tight', facecolor=fig.get_facecolor(),
                        metadata={"QuantOS": json.dumps(metadata, allow_nan=False)})
            os.replace(tmp_png, out_path)
        finally:
            plt.close(fig)
            if os.path.exists(tmp_png):
                try:
                    os.remove(tmp_png)
                except OSError:
                    pass

        # 同步生成互動式 HTML 交易儀表板 (注入 SMC FVG 與 POC 籌碼峰)
        self.generate_interactive_html(
            code, df, card, fair_price_val, inst_cost,
            active_mp=active_mp, fvgs=fvgs, poc_price=poc_price, anchor=p_anchor,
            html_filename=kwargs.get("html_filename"),
            total_bars=n_total, levels=levels, harmonic=harmonic, show_macd=show_macd,
            show_plan=show_plan, show_valuation=show_valuation,
            lang=lang,
        )

        print(f"[ChartEngine] 技術分析圖已匯出: {out_path}")
        return out_path

    def generate_interactive_html(
        self,
        code: str,
        df: pd.DataFrame,
        card: Any,
        fair_price: Optional[float],
        inst_cost: Optional[float],
        active_mp: Optional[Dict[str, Any]] = None,
        fvgs: Optional[List[Dict[str, Any]]] = None,
        poc_price: Optional[float] = None,
        html_filename: Optional[str] = None,
        total_bars: Optional[int] = None,
        lang: str = "zh-TW",
        anchor: Optional[dict] = None,
        levels: Optional[dict] = None,
        harmonic: Optional[dict] = None,
        show_macd: bool = True,
        show_plan: bool = True,
        show_valuation: bool = True,
    ) -> str:
        """使用 Lightweight Charts 產生單檔離線互動圖。"""
        is_en = str(lang or "zh-TW").strip().lower().startswith("en")
        def _t(zh: str, en: str) -> str:
            return en if is_en else zh

        html_path = os.path.join(self.output_dir, html_filename or f"{code}_interactive.html")
        
        # 1. 日 K 線數據與技術指標
        candle_records = []
        volume_records = []
        ma20_records = []
        ma60_records = []
        ma120_records = []
        macd_hist_records = []
        dif_records = []
        dea_records = []
        rsi_records = []

        for dt, row in df.iterrows():
            date_str = dt.strftime('%Y-%m-%d')
            op = round(float(row['Open']), 2)
            hi = round(float(row['High']), 2)
            lo = round(float(row['Low']), 2)
            cl = round(float(row['Close']), 2)
            vol = int(row['Volume'])
            
            candle_records.append({
                "time": date_str,
                "open": op,
                "high": hi,
                "low": lo,
                "close": cl
            })
            
            # 成交量柱 (台股紅漲綠跌)
            vol_color = "rgba(239, 83, 80, 0.65)" if cl >= op else "rgba(38, 166, 154, 0.65)"
            volume_records.append({
                "time": date_str,
                "value": vol,
                "color": vol_color
            })

            # Daily averages use history before the first visible bar.
            if 'MA20' in row and not np.isnan(row['MA20']):
                ma20_records.append({"time": date_str, "value": round(float(row['MA20']), 2)})
            if 'MA60' in row and not np.isnan(row['MA60']):
                ma60_records.append({"time": date_str, "value": round(float(row['MA60']), 2)})

            if 'MA120' in row and not np.isnan(row['MA120']):
                ma120_records.append({"time": date_str, "value": round(float(row['MA120']), 2)})

            # MACD 與 RSI
            if show_macd and 'MACD_HIST' in row and not np.isnan(row['MACD_HIST']):
                m_hist = round(float(row['MACD_HIST']), 2)
                m_col = "#ef5350" if m_hist >= 0 else "#26a69a"
                macd_hist_records.append({"time": date_str, "value": m_hist, "color": m_col})
            if show_macd and 'DIF' in row and not np.isnan(row['DIF']):
                dif_records.append({"time": date_str, "value": round(float(row['DIF']), 2)})
            if show_macd and 'DEA' in row and not np.isnan(row['DEA']):
                dea_records.append({"time": date_str, "value": round(float(row['DEA']), 2)})
            if 'RSI14' in row and not np.isnan(row['RSI14']):
                rsi_records.append({"time": date_str, "value": round(float(row['RSI14']), 1)})

        cvd_records = [{"time": dt.strftime("%Y-%m-%d"), "value": float(value)}
                       for dt, value in df["AD"].items()]

        # 2. 週 K 線數據 (客戶端即時切換日/週格局)
        weekly_records = []
        try:
            w_df = weekly_bars(df)
            for w_dt, w_row in w_df.iterrows():
                weekly_records.append({
                    "time": w_dt.strftime('%Y-%m-%d'),
                    "open": round(float(w_row['Open']), 2),
                    "high": round(float(w_row['High']), 2),
                    "low": round(float(w_row['Low']), 2),
                    "close": round(float(w_row['Close']), 2),
                    "volume": int(w_row['Volume'])
                })
        except Exception:
            weekly_records = []

        # 3. SMC 價值失衡缺口 (FVG Zones)
        fvg_records = []
        if fvgs:
            n_all = int(total_bars or len(df))
            head_abs = max(0, n_all - len(df))
            for f in fvgs[:4]:
                raw_idx = int(f.get('formed_idx', 0))
                rel_idx = raw_idx - head_abs if raw_idx >= head_abs else raw_idx
                formed_idx = max(0, min(len(df) - 1, rel_idx))
                st_date = df.index[formed_idx].strftime('%Y-%m-%d')
                end_date = df.index[-1].strftime('%Y-%m-%d')
                fvg_records.append({
                    "side": f.get('side', 'bull'),
                    "top": round(float(f.get('top', 0)), 2),
                    "bottom": round(float(f.get('bottom', 0)), 2),
                    "startDate": st_date,
                    "endDate": end_date
                })

        # 3.5. 事件錨定 AVWAP 軌道束
        avwap_records = []
        avwap_upper_records = []
        avwap_lower_records = []
        anchor_title = "AVWAP"
        if anchor:
            name = anchor["name"]
            anchor_title = _translate_en_tag(name) if is_en else clean_txt(name)
            for item in anchor["series"]:
                avwap_records.append({"time": item["time"], "value": item["vwap"]})
                avwap_upper_records.append({"time": item["time"], "value": item["upper_1s"]})
                avwap_lower_records.append({"time": item["time"], "value": item["lower_1s"]})

        candlestick_data_json = json.dumps(candle_records, ensure_ascii=False)
        weekly_data_json = json.dumps(weekly_records, ensure_ascii=False)
        volume_data_json = json.dumps(volume_records, ensure_ascii=False)
        ma20_data_json = json.dumps(ma20_records, ensure_ascii=False)
        ma60_data_json = json.dumps(ma60_records, ensure_ascii=False)
        ma120_data_json = json.dumps(ma120_records, ensure_ascii=False)
        macd_hist_json = json.dumps(macd_hist_records, ensure_ascii=False)
        dif_json = json.dumps(dif_records, ensure_ascii=False)
        dea_json = json.dumps(dea_records, ensure_ascii=False)
        rsi_json = json.dumps(rsi_records, ensure_ascii=False)
        fvg_json = json.dumps(fvg_records, ensure_ascii=False)
        cvd_json = json.dumps(cvd_records, ensure_ascii=False)
        avwap_json = json.dumps(avwap_records, ensure_ascii=False)
        avwap_upper_json = json.dumps(avwap_upper_records, ensure_ascii=False)
        avwap_lower_json = json.dumps(avwap_lower_records, ensure_ascii=False)

        # 4. 形態標記與交易計畫點位
        markers = []
        if active_mp and active_mp.get('type') and candle_records:
            p_type = active_mp.get('type')
            is_bear = (active_mp.get('direction') == 'bearish')
            markers.append({
                "time": candle_records[-1]["time"],
                "position": "aboveBar" if is_bear else "belowBar",
                "color": "#ef5350" if is_bear else "#26a69a",
                "shape": "arrowDown" if is_bear else "arrowUp",
                "text": f"{p_type}"
            })
        markers_json = json.dumps(markers, ensure_ascii=False)

        symbol_name = clean_txt(card.symbol)
        action_text = _translate_en_tag(card.action) if is_en else clean_txt(card.action)
        if FROZEN_DEMO:
            action_text = _t("歷史研究 · 訊號不代表可開倉", "Historical study · Entry rules apply")
        price_now = card.price

        last_session = df.index[-1].date().isoformat()
        if levels is None:
            levels = research_levels(card, last_session, float(df["Close"].iloc[-1]))
            if levels is None:
                raise ValueError("Research card does not match the last chart close")
        if not show_plan:
            levels = {**levels, "entry_range": None, "stop_loss": None, "tp1": None, "down_target": None}
        if not show_valuation:
            fair_price = None
            levels = {**levels, "valuation_scenario": None}
        is_bearish = levels.get("direction") == "bearish"
        down_target = levels.get("down_target") or 0
        entry_lo, entry_hi = levels.get("entry_range") or (0, 0)
        stop_loss = levels.get("stop_loss") or 0
        tp1 = levels.get("tp1") or 0
        poc_val = round(float(poc_price), 2) if (poc_price and not np.isnan(poc_price) and poc_price > 0) else 0

        # Present the assumptions alongside each line. Empty research levels
        # must not look like executable prices in an exported chart.
        descriptions = [last_session]
        if stop_loss:
            descriptions.append(_t("停損", "Stop") + f" {stop_loss:.2f}")
        target = down_target if is_bearish else tp1
        if target:
            label = _t("下方目標", "Down target") if is_bearish else _t("第一目標", "TP1")
            descriptions.append(f"{label} {target:.2f}")
        if inst_cost:
            descriptions.append(_t("20 日成交量加權典型價", "20D volume-weighted typical price")
                                + f" {inst_cost:.2f}")
        is_index = isinstance(card, IndexObservation)
        price_text = (f"{price_now:,.2f} " + _t("點", "points")) if is_index else f"${price_now:.2f}"
        if not is_index and show_valuation:
            descriptions.append(scenario_label(levels, is_en))
        sub_metrics_html = html.escape("  |  ".join(descriptions))
        _lbl_entry_hi = _t('進場上限', 'Entry Hi')
        _lbl_entry_lo = _t('進場下限', 'Entry Lo')
        _lbl_stop = _t('止損防線', 'Stop Loss')
        _lbl_tp1 = _t('第一目標', 'TP1 Target')
        _lbl_down = _t('下跌看', 'Down Target')
        _lbl_poc = _t('估算量峰', 'Est. volume peak')
        _lbl_fair = _t('本益比情境', 'P/E scenario')
        _lbl_inst = _t('20 日加權典型價', '20D typical price')
        _hud_default = _t(
            '移到 K 棒查看價量與指標。A/D 依收盤位置加權成交量，本益比情境採法定申報期限。',
            'Hover for OHLCV and indicators. A/D weights daily volume by close location. P/E scenarios use statutory reporting deadlines.',
        )
        _hud_anchor_prompt = _t(
            '選取起算日。點選 K 棒，或用方向鍵移動後按 Enter。',
            'Choose the first bar. Tap a candle or use the arrow keys and press Enter.',
        )
        _btn_anchor_idle = _t('[點擊K棒重錨定]', '[Re-Anchor AVWAP]')
        _btn_anchor_pick = _t('[點擊圖上任意K棒]', '[Click Any Bar]')

        entry_lines_js = ""
        if not is_bearish and entry_lo and entry_hi:
            entry_lines_js = f"""
        if (entryHi > 0) {{
            planPriceLines.push(candleSeries.createPriceLine({{
                price: entryHi,
                color: '#4caf50',
                lineWidth: 2,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_entry_hi)}
            }}));
        }}
        if (entryLo > 0) {{
            planPriceLines.push(candleSeries.createPriceLine({{
                price: entryLo,
                color: '#81c784',
                lineWidth: 1,
                lineStyle: LightweightCharts.LineStyle.Dotted,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_entry_lo)}
            }}));
        }}
"""

        # 5. 讀取本機 TradingView v5.2.1 實體，達成 100% 離線自包含
        vendor_path = os.path.join(BASE_DIR, "frontend", "vendor", "lightweight-charts.standalone.production.js")
        if os.path.exists(vendor_path):
            with open(vendor_path, "r", encoding="utf-8") as vf:
                lwc_engine_script = f"<script>\n/* TradingView Lightweight Charts v5.2.1 (Standalone Offline Production Bundle) */\n{vf.read()}\n</script>"
        else:
            raise FileNotFoundError("Chart rendering needs the bundled Lightweight Charts runtime")

        _html_lang_attr = "en" if is_en else "zh-TW"
        _page_title_suffix = "Nexus QuantOS · Historical chart" if is_en else "Nexus QuantOS · 歷史走勢圖"
        _escaped_sym = html.escape(str(symbol_name))
        _escaped_action = html.escape(str(action_text))
        _escaped_anchor = html.escape(str(anchor_title))

        detail_rows = [(_t("資料日期", "Last price date"), last_session)]
        if is_index:
            detail_rows.append((_t("市場指數", "Market index"), price_text))
            _hud_default = _t("指數以點數表示，成交量採市場交易量。", "Index in points. Volume covers the market.")
        elif show_valuation:
            detail_rows.append((_t("情境估值", "P/E model"), scenario_label(levels, is_en)))
        if harmonic:
            detail_rows.append((_t("諧波形態確認日", "XABCD confirmation"),
                                harmonic["pattern"] + " · " + harmonic["confirmed"]))
        model = levels.get("valuation_scenario")
        if model:
            detail_rows.append((_t("營收年增率", "Revenue growth YoY"),
                                f"{model['revenue_month']} · {model['revenue_yoy_pct']:+.2f}%"))
        for title, number in [
            (_lbl_inst, inst_cost), (_lbl_poc, poc_val), (_lbl_stop, stop_loss),
            (_lbl_entry_lo, entry_lo), (_lbl_entry_hi, entry_hi), (_lbl_tp1, tp1), (_lbl_down, down_target),
        ]:
            if number:
                detail_rows.append((title, f"{number:,.2f}"))
        detail_html = "".join(f"<div><dt>{html.escape(k)}</dt><dd>{html.escape(v)}</dd></div>"
                              for k, v in detail_rows)
        html_content = f"""<!DOCTYPE html>
<html lang="{_html_lang_attr}">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{_escaped_sym} | {_page_title_suffix}</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        {"#btnPlan,#btnAvwap,#btnFair,#btnAnchorMode,#chartDetails p:first-of-type {display:none}" if is_index else ""}
        body {{ background-color: #131722; color: #d1d4dc; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft JhengHei", Roboto, sans-serif; overflow: hidden; height: 100vh; display: flex; flex-direction: column; }}
        .header {{ background: #1e222d; border-bottom: 1px solid #2a2e39; padding: 7px 16px; display: flex; justify-content: space-between; align-items: center; flex-shrink: 0; z-index: 10; }}
        .title-group h1 {{ font-size: 15.5px; color: #ffffff; display: flex; align-items: center; gap: 8px; }}
        .badge {{ font-size: 11px; padding: 2px 7px; border-radius: 4px; background: #2a2e39; color: #ff9800; border: 1px solid #ff9800; }}
        .tv-badge {{ font-size: 10.5px; padding: 1px 6px; border-radius: 3px; background: rgba(41, 98, 255, 0.2); color: #2962ff; border: 1px solid #2962ff; font-weight: bold; }}
        .sub-metrics {{ font-size: 11.5px; color: #ffd54f; margin-top: 2px; }}
        .controls {{ display: flex; gap: 5px; align-items: center; flex-wrap: wrap; }}
        .tf-group {{ display: flex; background: #131722; padding: 2px; border-radius: 4px; border: 1px solid #363c4e; margin-right: 4px; }}
        .tf-btn {{ background: transparent; border: none; color: #848e9c; padding: 3px 8px; font-size: 11px; cursor: pointer; border-radius: 3px; }}
        .tf-btn.active {{ background: #2962ff; color: #ffffff; font-weight: bold; }}
        .btn {{ background: #2a2e39; border: 1px solid #363c4e; color: #d1d4dc; padding: 4px 9px; border-radius: 4px; font-size: 11px; cursor: pointer; transition: all 0.15s; }}
        .btn.active {{ background: #2962ff; border-color: #2962ff; color: #ffffff; }}
        .btn:hover {{ background: #363c4e; }}
        .btn-export {{ background: #1b5e20; border-color: #2e7d32; color: #e8f5e9; font-weight: bold; }}
        .btn-export:hover {{ background: #2e7d32; }}
        #chart-wrapper {{ min-height: 0; flex: 1; position: relative; width: 100%; height: 100%; background: #131722; }}
        #chart-container {{ width: 100%; height: 100%; }}
        #overlay-canvas {{ position: absolute; top: 0; left: 0; width: 100%; height: 100%; pointer-events: none; z-index: 2; }}
        .btn:focus-visible, .tf-btn:focus-visible {{ outline: 2px solid #ffc857; outline-offset: 2px; }}
        .tv-badge {{ color: #9cbaff; border-color: #476593; }}
        .title-group {{ flex: 1 1 40%; min-width: 0; }}
        .title-group h1 {{ flex-wrap: wrap; }}
        .controls {{ flex: 1 1 60%; justify-content: flex-end; }}
        .hud-bar {{ position: static; display: flex; flex-wrap: wrap; gap: 1px 17px; flex: none; width: 100%;
            background: #131722; border: 0; border-radius: 0; border-bottom: 1px solid #303646; padding: 9px 16px;
            line-height: 1.6; font-variant-numeric: tabular-nums; color: #a6b1c5; font-size: 12px; }}
        .hud-bar span {{ white-space: nowrap; }}
        .hud-bar b {{ font-weight: 600; color: #eff3fa; }}
        .btn:disabled {{ color: #aab4c7; background: #222837; cursor: default; }}
        #chart-wrapper:focus-visible {{ outline: 2px solid #ffc857; outline-offset: -2px; }}
        dialog {{ width: min(44rem, 94vw); max-height: 90dvh; margin: auto; border: 1px solid #51596c;
            padding: clamp(14px, 3vw, 25px); background: #181e2b; color: #f1f5ff; border-radius: 9px; }}
        dialog::backdrop {{ background: #080e18bc; }}
        dialog h2 {{ font-size: 1.08rem; line-height: 1.5; padding: 3px 0 10px; }}
        dialog .btn {{ float: right; margin-left: 8px; padding: 6px 12px; font-size: .86rem; }}
        dialog dl {{ clear: both; }}
        dialog dl div {{ display: grid; grid-template-columns: 2fr 3fr; gap: 10px; padding: 8px 0;
            font-size: .86rem; line-height: 1.5; border-top: 1px solid #333d50; }}
        dialog dt, dialog p {{ color: #b8c4db; }}
        dialog dd {{ text-align: right; font-variant-numeric: tabular-nums; }}
        dialog p {{ margin-top: .8rem; font-size: .85rem; line-height: 1.55; }}
        @media (max-height: 480px) {{
            .title-group .sub-metrics, .title-group .tv-badge {{ display: none; }}
            body .hud-bar {{ max-height: 3rem; }}
        }}
        @media (max-width: 880px) {{
            body {{ height: 100dvh; }}
            .header {{ display: block; padding: 9px 10px 6px; }}
            .title-group h1 {{ font-size: 14px; line-height: 1.4; }}
            .tv-badge {{ display: none; }}
            .controls {{ margin-top: 6px; overflow: auto; flex-wrap: nowrap; justify-content: flex-start; padding: 3px; }}
            .controls > *, .tf-btn {{ flex: none; white-space: nowrap; }}
            .btn, .tf-btn {{ min-height: 36px; font-size: 12px; }}
            .hud-bar {{ font-size: 12px; height: 5.3em; align-content: flex-start; padding: 4px 11px; gap: 0 10px; line-height: 1.5; overflow: auto; pointer-events: auto; }}
            .controls {{ scroll-padding-inline: 4px; scrollbar-width: thin; }}
            .sub-metrics {{ display: none; }}
            .title-group h1 {{ gap: 4px 8px; }}
            .badge {{ font-size: 10.5px; }}
        }}
    </style>
    {lwc_engine_script}
</head>
<body>
    <div class="header">
        <div class="title-group">
            <h1>{_escaped_sym} <span>{price_text}</span> <span class="badge">{_escaped_action}</span> <span class="tv-badge">TradingView v5.2</span></h1>
            <div class="sub-metrics">{sub_metrics_html}</div>
        </div>
        <div class="controls" role="group" aria-label="{_t('走勢圖設定', 'Chart settings')}">
            <div class="tf-group">
                <button class="tf-btn active" id="tfDaily" onclick="switchTF('daily')">{_t('日K', '1D')}</button>
                <button class="tf-btn" id="tfWeekly" onclick="switchTF('weekly')">{_t('週K', '1W')}</button>
            </div>
            <button class="btn" id="btnDetails" aria-haspopup="dialog" onclick="document.getElementById('chartDetails').showModal()">{_t("明細", "Details")}</button>
            <button class="btn" id="btnFit" onclick="fitView()">{_t('全期', 'Fit all')}</button>
            <button class="btn active" id="btnMa" onclick="toggleMAs()">{_t('均線 (20/60/120)', 'MA (20/60/120)')}</button>
            <button class="btn active" id="btnAvwap" onclick="toggleAvwap()">AVWAP ({_escaped_anchor})</button>
            <button class="btn active" id="btnPlan" onclick="togglePlan()">{_t('研究價位', 'Levels')}</button>
            <button class="btn active" id="btnFvg" onclick="toggleFvg()">{_t('SMC 缺口', 'SMC FVG')}</button>
            <button class="btn active" id="btnFair" onclick="toggleFair()">{_t('估值與均價', 'P/E and average')}</button>
            <button class="btn active" id="btnVol" onclick="toggleVolume()">{_t('成交量', 'Volume')}</button>
            <button class="btn" id="btnCvd" onclick="toggleCvd()">{_t('收盤位置加權量 A/D', 'A/D line')}</button>
            <button class="btn" id="btnMacd" onclick="toggleMacd()">MACD</button>
            <button class="btn" id="btnRsi" onclick="toggleRsi()">RSI(14)</button>
            <button class="btn" id="btnAnchorMode" onclick="toggleAnchorMode()">{_btn_anchor_idle}</button>
            <button class="btn btn-export" onclick="export4KChart()">{_t('匯出 4K PNG', 'Export 4K PNG')}</button>
            <button class="btn" id="btnFull" onclick="toggleFullscreen()">{_t('全螢幕', 'Fullscreen')}</button>
        </div>
    </div>
    <dialog id="chartDetails" aria-labelledby="detail-title">
        <button type="button" class="btn" onclick="this.closest('dialog').close()">{_t("關閉", "Close")}</button>
        <h2 id="detail-title">{_escaped_sym} · {_t("日線明細", "Daily chart details")}</h2>
        <dl>{detail_html}</dl>
        <p>{_t("典型價為每日最高、最低、收盤三價的平均，再依當日成交量加權。無法從日線推算法人持倉成本。情境價依年化 EPS 與假設本益比計算，採法定申報期限，未核對實際公告時點。", "Typical price averages the high, low and close of each day, weighted by daily volume. Investor cost bases are unknown. The P/E scenario uses annualized EPS, rounded multiples and statutory deadlines. Actual release dates have not been verified.")}</p>
        <p>{_t("A/D 依收盤價在當日高低之間的位置加權成交量，自本次日線首日累計。最高與最低相同時，權重為零。量峰按交易日高低區間均勻分配成交量，同價日全數計入該價位。", "A/D weights each day’s volume by where the close falls in its range. It starts on the first daily bar and assigns zero weight to flat bars. The profile allocates daily volume uniformly over each high–low range. Flat days count at their only price.")}</p>
        <p>{_t("點選 K 棒查看資料。也可以聚焦圖表，用方向鍵、Home 或 End 移動，重設錨點時按 Enter 確認。", "Tap a bar to inspect it. With chart focus, use the arrow keys, Home or End. Press Enter to apply an active AVWAP anchor.")}</p>
    </dialog>
    <div class="hud-bar" id="hud">{_hud_default}</div>
    <div id="chart-wrapper" role="region" tabindex="0" aria-label="{_t('使用左右鍵瀏覽 K 棒', 'Use arrow keys to inspect candles')}" aria-describedby="hud">
        <div id="chart-container"></div>
        <canvas id="overlay-canvas"></canvas>
    </div>

    <script>
        const dailyCandleData = {candlestick_data_json};
        const weeklyCandleData = {weekly_data_json};
        const volumeData = {volume_data_json};
        const ma20Data = {ma20_data_json};
        const ma60Data = {ma60_data_json};
        const ma120Data = {ma120_data_json};
        const xabcd = {json.dumps(harmonic, allow_nan=False)};
        const macdHistData = {macd_hist_json};
        const difData = {dif_json};
        const deaData = {dea_json};
        const rsiData = {rsi_json};
        const fvgZones = {fvg_json};
        const markersData = {markers_json};
        const avwapData = {avwap_json};
        const avwapUpperData = {avwap_upper_json};
        const avwapLowerData = {avwap_lower_json};
        const cvdData = {cvd_json};

        const wrapper = document.getElementById('chart-wrapper');
        const container = document.getElementById('chart-container');
        const overlayCanvas = document.getElementById('overlay-canvas');
        const overlayCtx = overlayCanvas.getContext('2d');
        const hud = document.getElementById('hud');

        const compact = () => container.clientWidth <= 880;
        let currentTf = 'daily';
        let showFvg = !compact();
        document.getElementById('btnFvg').classList.toggle('active',showFvg);
        document.getElementById('btnMacd').hidden = !macdHistData.length;
        let showMacd = false;
        let showRsi = false;

        // 1. 初始化 TradingView Lightweight Chart
        const chart = LightweightCharts.createChart(container, {{
            width: container.clientWidth,
            height: container.clientHeight,
            localization: {{ locale: '{_t("zh-TW", "en-US")}' }},
            layout: {{
                background: {{ type: 'solid', color: '#131722' }},
                textColor: '#d1d4dc',
                fontSize: 12,
                fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft JhengHei", Roboto, sans-serif'
            }},
            grid: {{
                vertLines: {{ color: 'rgba(42, 46, 57, 0.45)' }},
                horzLines: {{ color: 'rgba(42, 46, 57, 0.45)' }}
            }},
            crosshair: {{
                mode: LightweightCharts.CrosshairMode.Normal,
                vertLine: {{ width: 1, color: 'rgba(224, 227, 235, 0.4)', style: LightweightCharts.LineStyle.Dashed }},
                horzLine: {{ width: 1, color: 'rgba(224, 227, 235, 0.4)', style: LightweightCharts.LineStyle.Dashed }}
            }},
            rightPriceScale: {{
                borderColor: '#2a2e39',
                autoScale: true,
                scaleMargins: {{ top: 0.055, bottom: 0.22 }}
            }},
            timeScale: {{
                borderColor: '#2a2e39',
                timeVisible: false,
                secondsVisible: false
            }}
        }});

        // 2. 主圖 K 線 (紅漲綠跌 台股標準配色 — Lightweight Charts v5.2.1 API)
        const candleSeries = chart.addSeries(LightweightCharts.CandlestickSeries, {{
            upColor: '#ef5350',
            downColor: '#26a69a',
            borderUpColor: '#ef5350',
            borderDownColor: '#26a69a',
            wickUpColor: '#ef5350',
            wickDownColor: '#26a69a'
        }});
        candleSeries.setData(dailyCandleData);
        let patternMarkers;
        if (markersData.length > 0 && typeof LightweightCharts.createSeriesMarkers === 'function') {{
            patternMarkers = LightweightCharts.createSeriesMarkers(candleSeries, markersData);
        }}

        // 3. 成交量柱 (副圖置底疊加)
        const volumeSeries = chart.addSeries(LightweightCharts.HistogramSeries, {{
            priceFormat: {{ type: 'volume' }},
            priceScaleId: 'volume_scale'
        }});
        volumeSeries.priceScale().applyOptions({{
            scaleMargins: {{ top: 0.80, bottom: 0 }}
        }});
        volumeSeries.setData(volumeData);

        // 4. Daily moving averages and completed XABCD patterns
        const ma20Series = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#ff9800',
            lineWidth: 2,
            title: 'MA20'
        }});
        ma20Series.setData(ma20Data);

        const ma60Series = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#29b6f6',
            lineWidth: 2,
            title: 'MA60'
        }});
        ma60Series.setData(ma60Data);
        const ma120Series = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#c084fc', lineWidth: 1, title: 'MA120'
        }});
        ma120Series.setData(ma120Data);
        const harmonicSeries = xabcd ? chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#f0abfc', lineWidth: 2, pointMarkersVisible: true,
            lastValueVisible: false, priceLineVisible: false, title: ''
        }}) : null;
        if (harmonicSeries) harmonicSeries.setData(xabcd.points);

        // 4.5. 事件錨定 AVWAP 軌道 (黃金色 #f59e0b) 與 ±1σ 通道
        const avwapSeries = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#f59e0b',
            lineWidth: 2,
            title: 'AVWAP',
            visible: true
        }});
        avwapSeries.setData(avwapData);

        const avwapUpperSeries = chart.addSeries(LightweightCharts.LineSeries, {{
            color: 'rgba(245, 158, 11, 0.45)',
            lineWidth: 1,
            lineStyle: LightweightCharts.LineStyle.Dashed,
            title: '+1σ',
            visible: true
        }});
        avwapUpperSeries.setData(avwapUpperData);

        const avwapLowerSeries = chart.addSeries(LightweightCharts.LineSeries, {{
            color: 'rgba(245, 158, 11, 0.45)',
            lineWidth: 1,
            lineStyle: LightweightCharts.LineStyle.Dashed,
            title: '-1σ',
            visible: true
        }});
        avwapLowerSeries.setData(avwapLowerData);

        // 4.6. Accumulation/distribution line (shares)
        const cvdSeries = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#00e676',
            lineWidth: 1.5,
            priceScaleId: 'cvd_scale',
            title: 'A/D',
            visible: false
        }});
        cvdSeries.priceScale().applyOptions({{
            scaleMargins: {{ top: 0.76, bottom: 0.02 }}
        }});
        cvdSeries.setData(cvdData);

        // 5. 動能指標 (MACD & RSI)
        const macdHistSeries = chart.addSeries(LightweightCharts.HistogramSeries, {{
            priceScaleId: 'macd_scale',
            visible: false
        }});
        macdHistSeries.priceScale().applyOptions({{
            scaleMargins: {{ top: 0.75, bottom: 0.02 }}
        }});
        macdHistSeries.setData(macdHistData);

        const difSeries = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#ffd54f',
            lineWidth: 1.5,
            priceScaleId: 'macd_scale',
            title: 'DIF',
            visible: false
        }});
        difSeries.setData(difData);

        const deaSeries = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#ba68c8',
            lineWidth: 1.5,
            priceScaleId: 'macd_scale',
            title: 'DEA',
            visible: false
        }});
        deaSeries.setData(deaData);

        const rsiSeries = chart.addSeries(LightweightCharts.LineSeries, {{
            color: '#ab47bc',
            lineWidth: 1.5,
            priceScaleId: 'rsi_scale',
            title: 'RSI14',
            visible: false
        }});
        rsiSeries.priceScale().applyOptions({{
            scaleMargins: {{ top: 0.76, bottom: 0.02 }}
        }});
        rsiSeries.setData(rsiData);

        // 6. 交易計畫價格階梯 (PriceLines)
        const planPriceLines = [];
        const fairPriceLines = [];

        const entryHi = {entry_hi};
        const entryLo = {entry_lo};
        const stopLoss = {stop_loss};
        const stopVal = {stop_loss};
        const tp1 = {tp1};
        const tpVal = {tp1};
        const downTarget = {down_target};
        const fairVal = {fair_price or 0};
        const instVal = {inst_cost or 0};
        const pocVal = {poc_val};

{entry_lines_js}
        if (stopLoss > 0) {{
            planPriceLines.push(candleSeries.createPriceLine({{
                price: stopLoss,
                color: '#f44336',
                lineWidth: 2,
                lineStyle: LightweightCharts.LineStyle.Solid,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_stop)}
            }}));
        }}
        if (tp1 > 0) {{
            planPriceLines.push(candleSeries.createPriceLine({{
                price: tp1,
                color: '#2962ff',
                lineWidth: 2,
                lineStyle: LightweightCharts.LineStyle.Solid,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_tp1)}
            }}));
        }}
        if (downTarget > 0) {{
            planPriceLines.push(candleSeries.createPriceLine({{
                price: downTarget,
                color: '#ba68c8',
                lineWidth: 2,
                lineStyle: LightweightCharts.LineStyle.Solid,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_down)}
            }}));
        }}
        if (pocVal > 0) {{
            planPriceLines.push(candleSeries.createPriceLine({{
                price: pocVal,
                color: '#ff5252',
                lineWidth: 1.5,
                lineStyle: LightweightCharts.LineStyle.Dotted,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_poc)}
            }}));
        }}

        if (fairVal > 0) {{
            fairPriceLines.push(candleSeries.createPriceLine({{
                price: fairVal,
                color: '#ffd54f',
                lineWidth: 1.5,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_fair)}
            }}));
        }}
        if (instVal > 0) {{
            fairPriceLines.push(candleSeries.createPriceLine({{
                price: instVal,
                color: '#26c6da',
                lineWidth: 1.5,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true,
                title: {json.dumps(_lbl_inst)}
            }}));
        }}

        // 7. SMC Fair Value Gap (FVG) 向量覆蓋層繪製
        let captureSize = null;
        function drawSMC() {{
            const w = captureSize?.width || wrapper.clientWidth;
            const h = captureSize?.height || wrapper.clientHeight;
            const dpr = window.devicePixelRatio || 1;
            overlayCanvas.width = Math.round(w * dpr);
            overlayCanvas.height = Math.round(h * dpr);
            overlayCanvas.style.width = w + 'px';
            overlayCanvas.style.height = h + 'px';
            overlayCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
            overlayCtx.clearRect(0, 0, w, h);

            if (!showFvg || fvgZones.length === 0 || currentTf !== 'daily') return;
            const visible = chart.timeScale().width();
            const printed = [];
            overlayCtx.save();
            overlayCtx.beginPath();
            overlayCtx.rect(0,0,visible,h);
            overlayCtx.clip();

            fvgZones.forEach(f => {{
                const x1 = chart.timeScale().timeToCoordinate(f.startDate);
                let x2 = chart.timeScale().timeToCoordinate(f.endDate);
                if (x2 === null || x2 < x1) x2 = w - 65;

                const yTop = candleSeries.priceToCoordinate(f.top);
                const yBot = candleSeries.priceToCoordinate(f.bottom);

                if (x1 !== null && yTop !== null && yBot !== null) {{
                    const boxW = Math.max(16, x2 - x1);
                    const boxH = Math.abs(yBot - yTop);
                    const boxY = Math.min(yTop, yBot);

                    const isBull = f.side === 'bull';
                    overlayCtx.fillStyle = isBull ? 'rgba(255, 213, 79, 0.16)' : 'rgba(179, 157, 219, 0.16)';
                    overlayCtx.strokeStyle = isBull ? 'rgba(255, 213, 79, 0.75)' : 'rgba(179, 157, 219, 0.75)';
                    overlayCtx.lineWidth = 1;
                    overlayCtx.setLineDash([3, 3]);

                    overlayCtx.fillRect(x1, boxY, boxW, boxH);
                    overlayCtx.strokeRect(x1, boxY, boxW, boxH);
                    overlayCtx.setLineDash([]);

                    // 標籤
                    overlayCtx.fillStyle = isBull ? '#ffd54f' : '#b39ddb';
                    overlayCtx.font = '10px monospace';
                    const label = 'FVG ' + f.bottom + '–' + f.top;
                    const labelWidth = overlayCtx.measureText(label).width + 10;
                    if (w >= 760 && x1 >= 0 && x1 + labelWidth < visible && boxW >= labelWidth &&
                        boxH > 13 && !printed.some(y => Math.abs(y-boxY) < 14)) {{
                        overlayCtx.fillText(label, x1 + 4, boxY + 11);
                        printed.push(boxY);
                    }}
                }}
            }});
            overlayCtx.restore();
        }}

        for (const [id, items] of [['btnPlan', planPriceLines], ['btnFair', fairPriceLines]]) {{
            if (!items.length) {{
                document.getElementById(id).disabled = true;
                document.getElementById(id).classList.remove('active');
            }}
        }}
        chart.timeScale().subscribeVisibleTimeRangeChange(drawSMC);
        chart.timeScale().subscribeVisibleLogicalRangeChange(drawSMC);

        // 8. 即時十字準星 HUD 全維度數值聯動
        const IS_EN = {json.dumps(is_en)};
        let selectedBar = dailyCandleData.length - 1;
        const barsForView = () => currentTf === 'daily' ? dailyCandleData : weeklyCandleData;
        let activeAnchor = avwapData;
        function inspectBar(index) {{
            const c = barsForView()[index];
            if (!c) return;
            selectedBar = index;
            const day = c.time;
            const amount = currentTf === 'daily' ? volumeData[index]?.value : c.volume;
            const change = (c.close / c.open - 1) * 100;
            const entries = [];
            function add(label, value, color) {{
                if (value == null) return;
                const cell = document.createElement('span');
                const text = document.createElement('b');
                text.textContent = value;
                if (color) text.style.color = color;
                cell.append(label ? label + ' ' : '', text);
                entries.push(cell);
            }}
            add('',day);
            add(IS_EN ? 'O' : '開', c.open);
            add(IS_EN ? 'H' : '高', c.high);
            add(IS_EN ? 'L' : '低', c.low);
            add(IS_EN ? 'C' : '收', c.close, change >= 0 ? '#ff8581' : '#34d3c1');
            add(IS_EN ? 'vs open' : '相對開盤', (change > 0 ? '+' : '') + change.toFixed(2) + '%');
            if (Number.isFinite(amount)) {{
                add(IS_EN ? 'Vol' : '量', (amount/1000).toLocaleString('en-US', {{maximumFractionDigits: 3}}) + (IS_EN ? ' lots' : ' 張'));
            }}
            if (currentTf === 'daily') {{
                const field = list => list.find(bar => bar.time === day)?.value;
                if (showMa) {{
                    add('MA20',field(ma20Data)?.toFixed(2),'#ffa63c');
                    add('MA60',field(ma60Data)?.toFixed(2),'#59c9f9');
                    add('MA120',field(ma120Data)?.toFixed(2),'#c084fc');
                }}
                if (showAvwap) add('AVWAP',field(activeAnchor)?.toFixed(2),'#ffc857');
                if (showCvd && field(cvdData) != null)
                    add('A/D',(field(cvdData)/1000).toFixed(3) + (IS_EN ? ' lots' : ' 張'),'#39db99');
                if (showMacd) add('MACD',field(macdHistData)?.toFixed(2));
                if (showRsi) add('RSI',field(rsiData)?.toFixed(1));
            }}
            hud.replaceChildren(...entries);
            hud.dataset.date = day;
        }}

        chart.subscribeCrosshairMove(param => {{
            // Resizing or scrolling a narrow chart generates a crosshair event at
            // the old pixel, even if the keyboard just selected a different date.
            if (!param.sourceEvent || !param.time || anchorMode) return;
            inspectBar(barsForView().findIndex(bar => bar.time === param.time));
        }});
        wrapper.addEventListener('keydown', event => {{
            if (event.key === 'Escape' && anchorMode) {{
                toggleAnchorMode();
                inspectBar(selectedBar);
                return;
            }}
            if (event.key === 'Enter' && anchorMode) {{
                event.preventDefault();
                recalcAnchorFromIndex(selectedBar);
                return;
            }}
            const last = barsForView().length - 1;
            const next = {{ArrowLeft: selectedBar-1, ArrowRight: selectedBar+1, Home: 0, End: last}}[event.key];
            if (!Number.isFinite(next)) return;
            event.preventDefault();
            inspectBar(Math.min(last,Math.max(0,next)));
            const c = barsForView()[selectedBar];
            const range = chart.timeScale().getVisibleLogicalRange();
            if (range && (selectedBar < range.from || selectedBar > range.to)) {{
                const width = range.to - range.from;
                const start = Math.max(0, Math.min(selectedBar - width/2, last - width));
                chart.timeScale().setVisibleLogicalRange({{from: start, to: start + width}});
            }}
            requestAnimationFrame(() => {{
                if (barsForView()[selectedBar] === c) chart.setCrosshairPosition(c.close, c.time, candleSeries);
            }});
        }});

        // 9. 功能控制與多週期切換
        const dailySeries = [ma20Series, ma60Series, ma120Series, ...(harmonicSeries ? [harmonicSeries] : []),
                             avwapSeries, avwapUpperSeries, avwapLowerSeries,
                             cvdSeries, macdHistSeries, difSeries, deaSeries, rsiSeries];
        let savedSeries = [];
        function switchTF(tf) {{
            const weekly = tf === "weekly";
            if (tf === currentTf || (weekly && !weeklyCandleData.length)) return;
            currentTf = tf;
            document.getElementById('tfDaily').classList.toggle('active', !weekly);
            document.getElementById('tfWeekly').classList.toggle('active', weekly);
            if (anchorMode) toggleAnchorMode();
            for (const id of ["btnMa", "btnAvwap", "btnCvd", "btnMacd", "btnRsi", "btnFvg", "btnAnchorMode"]) {{
                document.getElementById(id).disabled = weekly ||
                    (id === 'btnFvg' && !fvgZones.length) || (id === 'btnAvwap' && !activeAnchor.length);
            }}
            // Hidden daily points still occupy time slots in Lightweight
            // Charts. Remove them while displaying the weekly candles.
            if (weekly) {{
                savedSeries = dailySeries.map(series => series.data());
                dailySeries.forEach(series => series.setData([]));
                patternMarkers?.setMarkers([]);
                candleSeries.setData(weeklyCandleData);
                volumeSeries.setData(weeklyCandleData.map(row => ({{
                    time: row.time, value: row.volume,
                    color: row.close >= row.open ? 'rgba(239, 83, 80, .65)' : 'rgba(38, 166, 154, .65)'
                }})));
            }} else {{
                candleSeries.setData(dailyCandleData);
                volumeSeries.setData(volumeData);
                patternMarkers?.setMarkers(markersData);
                dailySeries.forEach((series, i) => series.setData(savedSeries[i]));
            }}
            inspectBar(barsForView().length - 1);
            fitView();
        }}

        let showMa = true;
        function toggleMAs() {{
            showMa = !showMa;
            ma20Series.applyOptions({{ visible: showMa }});
            ma60Series.applyOptions({{ visible: showMa }});
            ma120Series.applyOptions({{ visible: showMa }});
            document.getElementById('btnMa').classList.toggle('active', showMa);
        }}

        let showAvwap = !!activeAnchor.length;
        document.getElementById('btnAvwap').disabled = !showAvwap;
        document.getElementById('btnAvwap').classList.toggle('active',showAvwap);
        document.getElementById('btnFvg').disabled = !fvgZones.length;
        function toggleAvwap() {{
            showAvwap = !showAvwap;
            avwapSeries.applyOptions({{ visible: showAvwap }});
            avwapUpperSeries.applyOptions({{ visible: showAvwap }});
            avwapLowerSeries.applyOptions({{ visible: showAvwap }});
            document.getElementById('btnAvwap').classList.toggle('active', showAvwap);
        }}

        let showCvd = false;
        function toggleCvd() {{
            showCvd = !showCvd;
            cvdSeries.applyOptions({{ visible: showCvd }});
            document.getElementById('btnCvd').classList.toggle('active', showCvd);
        }}

        let anchorMode = false;
        function toggleAnchorMode() {{
            anchorMode = !anchorMode;
            const btn = document.getElementById('btnAnchorMode');
            btn.classList.toggle('active', anchorMode);
            if (anchorMode) {{
                btn.innerText = {json.dumps(_btn_anchor_pick)};
                hud.innerHTML = '<span style="color:#f59e0b;font-weight:bold;">' + {json.dumps(_hud_anchor_prompt)} + '</span>';
            }} else {{
                btn.innerText = {json.dumps(_btn_anchor_idle)};
                inspectBar(selectedBar);
            }}
        }}

        function recalcAnchorFromIndex(startIdx) {{
            if (startIdx < 0 || startIdx >= dailyCandleData.length) return;
            let cumPV = 0, cumVol = 0, cumP2V = 0;
            const newVwap = [];
            const newUpper = [];
            const newLower = [];
            for (let i = startIdx; i < dailyCandleData.length; i++) {{
                const c = dailyCandleData[i];
                const v = volumeData[i]?.value;
                if (!Number.isFinite(v) || v <= 0 || volumeData[i].time !== c.time) return;
                const tp = (c.high + c.low + c.close) / 3;
                cumPV += tp * v;
                cumP2V += (tp * tp) * v;
                cumVol += v;
                if (cumVol > 0) {{
                    const vwap = cumPV / cumVol;
                    const variance = Math.max(0, (cumP2V / cumVol) - (vwap * vwap));
                    const sigma = Math.sqrt(variance);
                    newVwap.push({{ time: c.time, value: Number(vwap.toFixed(2)) }});
                    newUpper.push({{ time: c.time, value: Number((vwap + sigma).toFixed(2)) }});
                    newLower.push({{ time: c.time, value: Number((vwap - sigma).toFixed(2)) }});
                }}
            }}
            showAvwap = true;
            selectedBar = startIdx;
            activeAnchor = newVwap;
            if (anchorMode) toggleAnchorMode();
            document.getElementById('btnAvwap').textContent = 'AVWAP · ' + dailyCandleData[startIdx].time;
            avwapSeries.setData(newVwap);
            avwapUpperSeries.setData(newUpper);
            avwapLowerSeries.setData(newLower);
            avwapSeries.applyOptions({{ visible: true }});
            avwapUpperSeries.applyOptions({{ visible: true }});
            avwapLowerSeries.applyOptions({{ visible: true }});
            document.getElementById('btnAvwap').disabled = false;
            document.getElementById('btnAvwap').classList.add('active');
            const lastClose = dailyCandleData[dailyCandleData.length - 1].close;
            const lastVwap = newVwap[newVwap.length - 1].value;
            const devPct = ((lastClose - lastVwap) / lastVwap * 100).toFixed(1);
            hud.innerHTML = IS_EN
                ? `<span style="color:#f59e0b;font-weight:bold;">[AVWAP Anchored] From ${{dailyCandleData[startIdx].time}} | AVWAP ${{lastVwap}} (Dev ${{devPct}}%)</span>`
                : `<span style="color:#f59e0b;font-weight:bold;">起算日 ${{dailyCandleData[startIdx].time}} · AVWAP ${{lastVwap}} (現價偏離 ${{devPct}}%)</span>`;
        }}

        chart.subscribeClick(param => {{
            if (!param?.time) return;
            if (!anchorMode) {{
                inspectBar(barsForView().findIndex(bar => bar.time === param.time));
                return;
            }}
            const clickedTime = param.time;
            const idx = dailyCandleData.findIndex(c => c.time === clickedTime);
            if (idx >= 0) recalcAnchorFromIndex(idx);
        }});

        document.getElementById('btnPlan').hidden = !planPriceLines.length;
        document.getElementById('btnFair').hidden = !fairPriceLines.length;
        let showPlan = true;
        function togglePlan() {{
            showPlan = !showPlan;
            planPriceLines.forEach(pl => {{
                try {{ pl.applyOptions({{ lineVisible: showPlan, axisLabelVisible: showPlan && !compact() }}); }} catch(e){{}}
            }});
            document.getElementById('btnPlan').classList.toggle('active', showPlan);
        }}

        function toggleFvg() {{
            showFvg = !showFvg;
            document.getElementById('btnFvg').classList.toggle('active', showFvg);
            drawSMC();
        }}

        let showFair = true;
        function toggleFair() {{
            showFair = !showFair;
            fairPriceLines.forEach(pl => {{
                try {{ pl.applyOptions({{ lineVisible: showFair, axisLabelVisible: showFair && !compact() }}); }} catch(e){{}}
            }});
            document.getElementById('btnFair').classList.toggle('active', showFair);
        }}

        let showVol = true;
        function toggleVolume() {{
            showVol = !showVol;
            volumeSeries.applyOptions({{ visible: showVol }});
            document.getElementById('btnVol').classList.toggle('active', showVol);
        }}

        function toggleMacd() {{
            showMacd = !showMacd;
            macdHistSeries.applyOptions({{ visible: showMacd }});
            difSeries.applyOptions({{ visible: showMacd }});
            deaSeries.applyOptions({{ visible: showMacd }});
            document.getElementById('btnMacd').classList.toggle('active', showMacd);
        }}

        function toggleRsi() {{
            showRsi = !showRsi;
            rsiSeries.applyOptions({{ visible: showRsi }});
            document.getElementById('btnRsi').classList.toggle('active', showRsi);
        }}

        function fitView() {{
            chart.timeScale().fitContent();
            setTimeout(drawSMC, 40);
        }}

        if (!document.fullscreenEnabled || !document.documentElement.requestFullscreen) {{
            document.getElementById('btnFull').hidden = true;
        }}
        function toggleFullscreen() {{
            if (!document.fullscreenElement) {{
                document.documentElement.requestFullscreen().catch(() => {{}});
            }} else {{
                document.exitFullscreen().catch(() => {{}});
            }}
        }}

        // 10. 前端一鍵導出完整含軸標籤高解析 PNG (使用 TradingView v5 takeScreenshot API)
        function export4KChart() {{
            const originalRange = chart.timeScale().getVisibleLogicalRange();
            const dpr = window.devicePixelRatio || 1;
            const view = {{ width: container.clientWidth, height: container.clientHeight }};
            const name = document.querySelector('.title-group h1').firstChild.textContent.trim();
            const filename = name.replace(/[^0-9A-Za-z_\u4e00-\u9fff-]/g, '_');
            const visible = chart.timeScale().getVisibleRange();
            const date = visible?.to || {json.dumps(last_session)};
            const top = 112;
            try {{
                // Force a full render at the new backing resolution before
                // taking the screenshot, retaining the visible bar range.
                captureSize = {{ width: Math.ceil(3840 / dpr), height: Math.ceil((2160 - top) / dpr) }};
                chart.resize(captureSize.width, captureSize.height, true);
                chart.applyOptions({{ layout: {{ fontSize: Math.max(12, Math.round(22 / dpr)) }} }});
                if (originalRange) chart.timeScale().setVisibleLogicalRange(originalRange);
                const photo = chart.takeScreenshot();
                drawSMC();
                const out = document.createElement('canvas');
                out.width = 3840;
                out.height = 2160;
                const ctx = out.getContext('2d');
                ctx.fillStyle = '#181e2b';
                ctx.fillRect(0, 0, out.width, top);
                ctx.fillStyle = '#ffc857';
                ctx.fillRect(0, 0, 12, top);
                ctx.textBaseline = 'middle';
                ctx.font = 'bold 42px sans-serif';
                ctx.fillStyle = '#f1f5ff';
                ctx.fillText('Nexus QuantOS   /   ' + name, 54, top/2);
                const tf = currentTf === 'daily' ? (IS_EN ? 'Daily' : '日線') : (IS_EN ? 'Weekly' : '週線');
                const interval = visible ? visible.from + '    –    ' + date : date;
                ctx.textAlign = 'right';
                ctx.fillStyle = '#c1ccdf';
                ctx.font = '34px sans-serif';
                ctx.fillText(tf + '    ·    ' + interval + (IS_EN ? '    ·    Historical study' : '    ·    歷史研究'), out.width-54, top/2);
                ctx.drawImage(photo, 0, top, out.width, out.height-top);
                ctx.drawImage(overlayCanvas, 0, top, out.width, out.height-top);
                const link = document.createElement('a');
                link.download = filename + '_' + date + '_' + currentTf + '_3840x2160.png';
                link.href = out.toDataURL('image/png');
                link.click();
            }} finally {{
                captureSize = null;
                chart.applyOptions({{ layout: {{ fontSize: 12 }} }});
                chart.resize(view.width, view.height, true);
                if (originalRange) chart.timeScale().setVisibleLogicalRange(originalRange);
                drawSMC();
            }}
        }}

        function updateLabels() {{
            for (const item of [...dailySeries, volumeSeries]) {{
                item.applyOptions({{lastValueVisible: false, priceLineVisible: false, title:''}});
            }}
            for (const [lines, enabled] of [[planPriceLines,showPlan],[fairPriceLines,showFair]]) {{
                for (const line of lines) line.applyOptions({{axisLabelVisible: enabled && !compact()}});
            }}
        }}
        const buttons = document.querySelectorAll('.controls .tf-btn, .controls button[id]:not(#btnDetails):not(#btnFit):not(#btnFull)');
        for (const btn of buttons) {{
            const update = () => btn.setAttribute('aria-pressed', String(btn.classList.contains('active')));
            new MutationObserver(() => {{
                update();
                if (!anchorMode) inspectBar(selectedBar);
            }}).observe(btn, {{attributes:true, attributeFilter:['class']}});
            update();
        }}
        new ResizeObserver(() => {{
            if (captureSize || !container.clientWidth || !container.clientHeight) return;
            chart.resize(container.clientWidth, container.clientHeight, true);
            updateLabels();
            drawSMC();
        }}).observe(container);
        updateLabels();
        inspectBar(selectedBar);
        if (compact() && dailyCandleData.length > 55) {{
            const last = dailyCandleData.length - 1;
            chart.timeScale().setVisibleLogicalRange({{from: last-50, to: last+3}});
        }} else fitView();
        drawSMC();
    </script>
</body>
</html>"""
        tmp_html = f"{html_path}.{os.getpid()}.{threading.get_ident()}.tmp.html"
        with open(tmp_html, "w", encoding="utf-8") as f:
            f.write(html_content)
        os.replace(tmp_html, html_path)
        print(f"[ChartEngine] 離線互動圖已匯出: {html_path}")
        return html_path


def plot_stock(code: str, days: int = 90, out: Optional[str] = None) -> Optional[str]:
    """快捷呼叫入口"""
    engine = InstitutionalChartEngine()
    return engine.generate_chart(code, days=days, output_filename=out)


ChartEngine = InstitutionalChartEngine


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "2330"
    n_days = int(sys.argv[2]) if len(sys.argv) > 2 else 90
    plot_stock(target, days=n_days)
