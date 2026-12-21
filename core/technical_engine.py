import os, sys, math
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass, field

# Add project root to path (動態計算，支援 QUANT_HOME 環境變數覆寫)
_root = (
    os.environ.get("QUANT_HOME") or
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
if _root not in sys.path:
    sys.path.insert(0, _root)
import patterns as pt
import structure_filter as sf
import smc_cvd

@dataclass
class TechnicalAnalysisResult:
    score: float                        # 總技術評分 0.0 ~ 100.0
    rating: str                         # 評級: " 強勢多頭共振", " 偏多格局", "多空拉鋸震盪", "[WARN] 空頭破位警戒"
    # 四大子維度評分
    score_trend: float                  # 趨勢動能得分 (max 30)
    score_smc: float                    # SMC 市場結構得分 (max 30)
    score_vcp: float                    # VCP 波動與量能收斂得分 (max 20)
    score_pattern: float                # 經典幾何與反轉形態得分 (max 20)
    formula_detail: str                 # 追溯公式明細
    # 指標狀態與診斷明細
    trend_state: str                    # e.g. "EMA多頭排列 (C > EMA20 > EMA50 > EMA200)"
    adx_desc: str                       # e.g. "ADX 28.4 (強多頭動能 | +DI > -DI)"
    smc_desc: str                       # e.g. "多頭結構完好 (HH+HL) | 守於未補FVG 50% CE之上"
    vcp_desc: str                       # e.g. "三波次梯級收斂 (T1: 15% > T2: 8% > T3: 3.5%) | 量能窒息洗淨 (0.62x 50MAV)"
    pattern_desc: str                   # e.g. "【上升三角形】(收斂中, 接近頂點80%) | 觸點 3↑/3↓"
    harmonic_desc: str                  # 和諧形態純視覺參考標籤 (權重0)
    summary_desc: str                   # 整合分析摘要
    # 第六階段新增：自適應均線與週線宏觀欄位 (預設可選，確保 100% 向下相容)
    kama_val: Optional[float] = None    # Kaufman 自適應均線最新值
    er_val: Optional[float] = None      # 價格效率比 ER (0.0 ~ 1.0)
    kama_desc: str = ""                 # 自適應均線描述
    weekly_trend_desc: str = ""         # 週線宏觀趨勢描述
    # 第七階段新增：TTM 擠壓爆發指標與處女 POC 磁吸目標
    ttm_squeeze: Optional[Dict[str, Any]] = None
    virgin_poc: Optional[Dict[str, Any]] = None
    # 第八階段新增：威科夫 Phase A~E 狀態機分析
    wyckoff: Optional[Dict[str, Any]] = None
    wyckoff_desc: str = ""


class WeeklyKLineAggregator:
    """本機週線聚合器 (Local Monday-Anchored Weekly Aggregator)
    零外部網路開銷，單趟 O(N) 記憶體聚合日線為標準週線。
    WeekKey(D) = D - timedelta(days=D.weekday())
    """
    _WEEK_KEY_CACHE: Dict[str, str] = {}

    @classmethod
    def _get_week_key(cls, d_str: str) -> str:
        k = d_str[:10]
        cached = cls._WEEK_KEY_CACHE.get(k)
        if cached is not None:
            return cached
        from datetime import date, timedelta
        try:
            y, m, d = int(k[:4]), int(k[5:7]), int(k[8:10])
            dt = date(y, m, d)
            w_start = dt - timedelta(days=dt.weekday())
            res = w_start.strftime("%Y-%m-%d")
        except Exception:
            res = d_str[:7]
        cls._WEEK_KEY_CACHE[k] = res
        return res

    @classmethod
    def aggregate(cls, dates: List[str], o: List[float], h: List[float], l: List[float], c: List[float], v: List[float]) -> Dict[str, List[Any]]:
        if not dates or len(dates) != len(c):
            return {"dates": [], "o": [], "h": [], "l": [], "c": [], "v": []}

        week_buckets = {}
        for d_str, oi, hi, li, ci, vi in zip(dates, o, h, l, c, v):
            w_key = cls._get_week_key(d_str)

            if w_key not in week_buckets:
                week_buckets[w_key] = {"o": oi, "h": hi, "l": li, "c": ci, "v": vi or 0.0}
            else:
                b = week_buckets[w_key]
                if hi > b["h"]: b["h"] = hi
                if li < b["l"]: b["l"] = li
                b["c"] = ci
                b["v"] += (vi or 0.0)

        w_dates = list(week_buckets.keys())
        w_o = [week_buckets[k]["o"] for k in w_dates]
        w_h = [week_buckets[k]["h"] for k in w_dates]
        w_l = [week_buckets[k]["l"] for k in w_dates]
        w_c = [week_buckets[k]["c"] for k in w_dates]
        w_v = [week_buckets[k]["v"] for k in w_dates]
        return {"dates": w_dates, "o": w_o, "h": w_h, "l": w_l, "c": w_c, "v": w_v}


class AdaptiveKAMAEngine:
    """
    Kaufman's Adaptive Moving Average (KAMA) & Efficiency Ratio (ER)
    ER = |P_t - P_{t-n}| / sum(|P_i - P_{i-1}|)
    Fast = 2/(2+1) = 0.6667, Slow = 2/(30+1) = 0.0645
    SC = [ER * (Fast - Slow) + Slow]^2
    KAMA_t = KAMA_{t-1} + SC * (P_t - KAMA_{t-1})
    """
    @staticmethod
    def calc_kama(prices: List[float], period: int = 10, fast_p: int = 2, slow_p: int = 30) -> Tuple[List[float], List[float]]:
        n = len(prices)
        if n == 0:
            return [], []
        if n <= period:
            return prices[:], [0.5] * n

        fast_sc = 2.0 / (fast_p + 1.0)
        slow_sc = 2.0 / (slow_p + 1.0)

        er_list = [0.0] * n
        kama = [prices[0]] * n

        # Initial seed using SMA
        kama[period - 1] = sum(prices[:period]) / period

        for i in range(period, n):
            direction = abs(prices[i] - prices[i - period])
            volatility = sum(abs(prices[j] - prices[j - 1]) for j in range(i - period + 1, i + 1))
            er = direction / (volatility + 1e-9)
            er_list[i] = er

            sc = (er * (fast_sc - slow_sc) + slow_sc) ** 2
            kama[i] = kama[i - 1] + sc * (prices[i] - kama[i - 1])

        # Backfill initial window
        for i in range(period):
            kama[i] = kama[period - 1]
            er_list[i] = er_list[period]

        return kama, er_list


class TechnicalAnalysisEngine:
    def __init__(self):
        pass

    @staticmethod
    def _calc_ema(values: List[float], period: int) -> List[float]:
        n = len(values)
        if n == 0: return []
        if n < period: return [values[-1]] * n
        k = 2.0 / (period + 1.0)
        ema = [0.0] * n
        ema[period - 1] = sum(values[:period]) / period
        for i in range(period, n):
            ema[i] = values[i] * k + ema[i - 1] * (1.0 - k)
        for i in range(period - 1):
            ema[i] = ema[period - 1]
        return ema

    @staticmethod
    def _calc_adx(h: List[float], l: List[float], c: List[float], period: int = 14) -> Tuple[float, float, float]:
        n = len(c)
        if n < period * 2:
            return 20.0, 25.0, 20.0
        tr = [0.0] * n
        pdm = [0.0] * n
        ndm = [0.0] * n
        for i in range(1, n):
            hl = h[i] - l[i]
            hpc = abs(h[i] - c[i - 1])
            lpc = abs(l[i] - c[i - 1])
            tr[i] = max(hl, hpc, lpc)
            up = h[i] - h[i - 1]
            down = l[i - 1] - l[i]
            pdm[i] = up if (up > down and up > 0) else 0.0
            ndm[i] = down if (down > up and down > 0) else 0.0

        def wilder(vals):
            out = [0.0] * n
            out[period] = sum(vals[1:period + 1])
            for i in range(period + 1, n):
                out[i] = out[i - 1] - (out[i - 1] / period) + vals[i]
            return out

        atr = wilder(tr)
        pdm_s = wilder(pdm)
        ndm_s = wilder(ndm)

        pdi = [0.0] * n
        ndi = [0.0] * n
        dx = [0.0] * n
        for i in range(period, n):
            pdi[i] = 100.0 * pdm_s[i] / (atr[i] + 1e-9)
            ndi[i] = 100.0 * ndm_s[i] / (atr[i] + 1e-9)
            den = pdi[i] + ndi[i]
            dx[i] = 100.0 * abs(pdi[i] - ndi[i]) / (den + 1e-9)

        adx_val = sum(dx[-period:]) / period
        return round(adx_val, 1), round(pdi[-1], 1), round(ndi[-1], 1)

    def analyze(self, o: List[float], h: List[float], l: List[float], c: List[float], v: List[float],
                supertrend: Optional[float] = None, chandelier: Optional[float] = None,
                dates: Optional[List[str]] = None, **kwargs) -> TechnicalAnalysisResult:
        n = len(c)
        if n == 0:
            return TechnicalAnalysisResult(
                score=0.0,
                rating="資料不足",
                score_trend=0.0,
                score_smc=0.0,
                score_vcp=0.0,
                score_pattern=0.0,
                formula_detail="K線長度為0，無法進行技術面分析",
                trend_state="無數據",
                adx_desc="無數據",
                smc_desc="無數據",
                vcp_desc="無數據",
                pattern_desc="無數據",
                harmonic_desc="",
                summary_desc="K線資料長度不足"
            )
        price = c[-1]
        v_clean = [x or 0.0 for x in v]

        # ── 防禦性參數相容處理 (防止按位置傳入 dates 或傳入序列) ──
        if isinstance(supertrend, (list, tuple)):
            if supertrend and isinstance(supertrend[0], str):
                if dates is None:
                    dates = list(supertrend)
                supertrend = None
            elif supertrend and isinstance(supertrend[0], (int, float)):
                supertrend = float(supertrend[-1])
            else:
                supertrend = None

        if isinstance(chandelier, (list, tuple)):
            if chandelier and isinstance(chandelier[0], (int, float)):
                chandelier = float(chandelier[-1])
            else:
                chandelier = None


        # ── 1. 經典趨勢與動能 (Trend & Momentum, 正交化滿分 30 分) ──
        # (A) 跨週期均線共振 (Cross-Timeframe Ribbon, 10分: 日EMA 6分 + 週EMA 4分)
        ema20 = self._calc_ema(c, 20)
        ema50 = self._calc_ema(c, 50)
        ema200 = self._calc_ema(c, 200)
        e20, e50, e200 = ema20[-1], ema50[-1], ema200[-1]

        if price >= e20 >= e50 >= e200:
            score_ema = 6.0
            trend_state = f"完美多頭排列 (現價 {price:.2f} > EMA20 {e20:.2f} > EMA50 {e50:.2f} > EMA200 {e200:.2f})"
        elif price >= e20 >= e50:
            score_ema = 4.8
            trend_state = f"短多中整格局 (現價 > EMA20 > EMA50，承壓於長線均線)"
        elif price >= e200 and (price >= e20 or price >= e50):
            score_ema = 3.6
            trend_state = f"季線上方整理 (均線糾結，等待放量表態)"
        elif price < e20 < e50 < e200:
            score_ema = 1.2
            trend_state = f"空頭排列破位 (現價 {price:.2f} < EMA20 < EMA50 < EMA200)"
        else:
            score_ema = 2.4
            trend_state = f"弱勢反彈格局 (價格跌破多週期均線防守)"

        # 週線宏觀濾網 (4分)
        score_weekly = 2.5
        weekly_trend_desc = ""
        if dates and len(dates) == len(c):
            w_data = WeeklyKLineAggregator.aggregate(dates, o, h, l, c, v_clean)
            w_c = w_data["c"]
            if len(w_c) >= 50:
                we20 = self._calc_ema(w_c, 20)[-1]
                we50 = self._calc_ema(w_c, 50)[-1]
                if price >= we20 >= we50:
                    score_weekly = 4.0
                    weekly_trend_desc = f"週線強多排列 (現價 {price:.2f} > 週EMA20 {we20:.2f} > 週EMA50 {we50:.2f})"
                elif price >= we50:
                    score_weekly = 3.0
                    weekly_trend_desc = f"週線宏觀支撐 (現價 {price:.2f} > 週EMA50 {we50:.2f})"
                elif we20 < we50 and price < we50:
                    score_weekly = 0.8
                    weekly_trend_desc = f"週線空頭排列 (現價承壓於週EMA50 {we50:.2f} 之下)"
                else:
                    score_weekly = 2.0
                    weekly_trend_desc = f"週線中性整理 (週EMA50: {we50:.2f})"
            elif len(w_c) >= 10:
                we10 = self._calc_ema(w_c, 10)[-1]
                if price >= we10:
                    score_weekly = 3.2
                    weekly_trend_desc = f"週線短多格局 (現價 > 週EMA10 {we10:.2f})"
                else:
                    score_weekly = 1.4
                    weekly_trend_desc = f"週線承壓 (現價 < 週EMA10 {we10:.2f})"
            else:
                score_weekly = 2.5
                weekly_trend_desc = "週線樣本不足，採常態權重"
        else:
            if price >= e200:
                score_weekly = 3.2
                weekly_trend_desc = f"長線多頭防守 (現價 > EMA200 {e200:.2f})"
            else:
                score_weekly = 1.2
                weekly_trend_desc = f"長線空頭壓制 (現價 < EMA200 {e200:.2f})"

        score_ribbon = min(10.0, max(0.0, score_ema + score_weekly))

        # (B) 自適應均線與價格效率比 (Adaptive KAMA & ER, 8分: KAMA 5分 + ER 3分)
        kama_series, er_series = AdaptiveKAMAEngine.calc_kama(c, period=10, fast_p=2, slow_p=30)
        kama_val = round(kama_series[-1], 2) if kama_series else price
        er_val = round(er_series[-1], 3) if er_series else 0.5

        if price >= kama_val:
            score_kama = 5.0
            kama_pos_str = f"站穩KAMA({kama_val:.2f})"
        else:
            score_kama = 1.5
            kama_pos_str = f"失守KAMA({kama_val:.2f})"

        if er_val >= 0.55:
            score_er = 3.0
            er_str = f"強單邊趨勢 (ER {er_val:.2f} | 噪聲極低)"
        elif er_val >= 0.30:
            score_er = 2.2
            er_str = f"有效趨勢推進 (ER {er_val:.2f})"
        elif er_val >= 0.15:
            score_er = 1.5
            er_str = f"溫和震盪整理 (ER {er_val:.2f})"
        else:
            score_er = 1.0
            er_str = f"無序雜訊洗盤 (ER {er_val:.2f} | KAMA自動平滑抗噪)"

        score_adaptive = min(8.0, max(0.0, score_kama + score_er))
        kama_desc = f"{kama_pos_str} | {er_str}"

        # (C) ADX(14) 趨勢強度與發散 (7分)
        adx_val, pdi_val, ndi_val = self._calc_adx(h, l, c, 14)
        if adx_val >= 25.0:
            if pdi_val > ndi_val:
                score_adx = 7.0
                adx_desc = f"ADX {adx_val:.1f} (強多頭動能 | +DI {pdi_val:.1f} > -DI {ndi_val:.1f})"
            else:
                score_adx = 1.0
                adx_desc = f"ADX {adx_val:.1f} (強空頭動能 | -DI {ndi_val:.1f} > +DI {pdi_val:.1f})"
        elif adx_val >= 18.0:
            if pdi_val > ndi_val:
                score_adx = 5.2
                adx_desc = f"ADX {adx_val:.1f} (溫和多頭動能 | +DI > -DI)"
            else:
                score_adx = 2.5
                adx_desc = f"ADX {adx_val:.1f} (溫和偏空動能 | -DI > +DI)"
        else:
            score_adx = 3.5
            adx_desc = f"ADX {adx_val:.1f} (無明顯方向 | 盤整震盪市)"

        # (D) 動態 ATR 止損防線 (5分: SuperTrend 2.5分 + Chandelier 2.5分)
        trail_parts = []
        if supertrend is not None:
            if price >= supertrend:
                score_st = 2.5
                trail_parts.append(f"站穩SuperTrend({supertrend:.2f})")
            else:
                score_st = 0.5
                trail_parts.append(f"跌破SuperTrend({supertrend:.2f})")
        else:
            score_st = 1.5

        if chandelier is not None:
            if price >= chandelier:
                score_ce = 2.5
                trail_parts.append(f"守住吊燈線({chandelier:.2f})")
            else:
                score_ce = 0.5
                trail_parts.append(f"失守吊燈線({chandelier:.2f})")
        else:
            score_ce = 1.5

        score_trail = min(5.0, max(0.0, score_st + score_ce))
        score_trend = round(min(30.0, max(0.0, score_ribbon + score_adaptive + score_adx + score_trail)), 1)

        # ── 2. 市場結構學 (Smart Money Concepts, 滿分 30 分) ──
        # (A) 擺點結構 BOS / CHoCH (12分)
        mss_res = smc_cvd.detect_mss(h, l, lookback=40)
        struct_dir = mss_res.get('direction', '盤整')
        if struct_dir == '多頭結構':
            score_bos = 12.0
            bos_desc = "多頭結構推進 (Higher Highs + Higher Lows 完好)"
        elif struct_dir == '轉多' or struct_dir == '看漲':
            score_bos = 10.0
            bos_desc = "市場結構轉變 (MSS 看漲突破前高)"
        elif struct_dir == '轉空' or struct_dir == '看跌':
            score_bos = 3.0
            bos_desc = "市場結構破位 (Bearish BOS 跌破前低支撐)"
        else:
            score_bos = 7.0
            bos_desc = "結構區間震盪 (未形成單邊突破)"

        # (B) FVG 活性缺口與 50% CE 反應 (10分)
        active_fvgs = sf.fvg_zone(h, l, c, lookback=120, need_active=True)
        bull_fvgs = [g for g in active_fvgs if g['side'] == 'bull']
        bear_fvgs = [g for g in active_fvgs if g['side'] == 'bear']

        if bull_fvgs:
            top_fvg = bull_fvgs[0]
            f_bot, f_top = top_fvg['bottom'], top_fvg['top']
            f_ce = (f_bot + f_top) / 2.0
            if price >= f_ce:
                score_fvg = 10.0
                fvg_desc = f"守於多頭 FVG 50% CE ({f_ce:.2f}) 之上 (下限 {f_bot:.2f})"
            elif price >= f_bot:
                score_fvg = 7.0
                fvg_desc = f"深入多頭 FVG 回踩區間 ({f_bot:.2f} ~ {f_ce:.2f})"
            else:
                score_fvg = 3.0
                fvg_desc = f"失守近期多頭 FVG 下限 ({f_bot:.2f})"
        elif bear_fvgs:
            top_bear = bear_fvgs[0]
            score_fvg = 4.0
            fvg_desc = f"承壓於上方空頭 FVG 阻力區 ({top_bear['bottom']:.2f} ~ {top_bear['top']:.2f})"
        else:
            score_fvg = 6.0
            fvg_desc = "無鄰近活性 FVG 缺口，籌碼自然換手"

        # (C) 流動性掃除 Liquidity Sweep (8分)
        sweep_res = sf.detect_sweep(h, l, c, window=20)
        if sweep_res and sweep_res.get('bull_sweep'):
            score_sweep = 8.0
            sweep_lvl = sweep_res.get('level') or sweep_res.get('price_level', price)
            sweep_desc = f" 觸發多頭獵殺反轉 (Bull Sweep @ {sweep_lvl:.2f})"
        elif sweep_res and sweep_res.get('bear_sweep'):
            score_sweep = 2.0
            sweep_lvl = sweep_res.get('level') or sweep_res.get('price_level', price)
            sweep_desc = f"[WARN] 觸發空頭誘多掃除 (Bear Sweep @ {sweep_lvl:.2f})"
        else:
            score_sweep = 5.0
            sweep_desc = "未見極端流動性獵殺插針"

        score_smc = round(score_bos + score_fvg + score_sweep, 1)
        smc_desc_str = f"{bos_desc} | {fvg_desc} | {sweep_desc}"

        # ── 3. 波動收斂 (True VCP & Volume Dry-up, 滿分 20 分) ──
        # (A) 多波次震幅遞減 (10分)
        if n >= 40:
            t1 = (max(h[-40:-20]) - min(l[-40:-20])) / (max(h[-40:-20]) + 1e-9)
            t2 = (max(h[-20:-10]) - min(l[-20:-10])) / (max(h[-20:-10]) + 1e-9)
            t3 = (max(h[-10:]) - min(l[-10:])) / (max(h[-10:]) + 1e-9)
            if t3 < t2 < t1:
                score_vcp_wave = 10.0
                vcp_wave_desc = f"正統三波次階梯收斂 (T1: {t1*100:.1f}% > T2: {t2*100:.1f}% > T3: {t3*100:.1f}%)"
            elif t3 < t2:
                score_vcp_wave = 8.0
                vcp_wave_desc = f"次級波動收斂 (T2: {t2*100:.1f}% > T3: {t3*100:.1f}%)"
            elif abs(t3 - t2) / (t2 + 1e-9) < 0.20:
                score_vcp_wave = 5.0
                vcp_wave_desc = f"波動持平整理 (近10日振幅 {t3*100:.1f}%)"
            else:
                score_vcp_wave = 3.0
                vcp_wave_desc = f"波動發散擴張 (近10日振幅 {t3*100:.1f}% 放大)"
        else:
            score_vcp_wave = 5.0
            vcp_wave_desc = "歷史K線不足40根，採常態波動"

        # (B) 量能窒息驗證 Volume Dry-up (10分)
        v5 = sum(v_clean[-5:]) / 5.0 if n >= 5 else 1.0
        v50 = sum(v_clean[-50:]) / 50.0 if n >= 50 else (sum(v_clean) / (n + 1e-9))
        v_ratio = v5 / (v50 + 1e-9)

        if v_ratio <= 0.70:
            score_vcp_vol = 10.0
            vol_dry_desc = f"量能顯著窒息 (近5日均量 {v_ratio:.2f}x 50MAV，浮額清洗乾淨)"
        elif v_ratio <= 1.05:
            score_vcp_vol = 7.0
            vol_dry_desc = f"量能維持中性常態 ({v_ratio:.2f}x 50MAV)"
        elif price > (c[-5] if n >= 5 else price):
            score_vcp_vol = 8.0
            vol_dry_desc = f"放量攻擊上漲 ({v_ratio:.2f}x 50MAV，買盤主動表態)"
        else:
            score_vcp_vol = 3.0
            vol_dry_desc = f"放量下殺沉重 ({v_ratio:.2f}x 50MAV，特定賣壓派發)"

        score_vcp = round(score_vcp_wave + score_vcp_vol, 1)
        vcp_desc_str = f"{vcp_wave_desc} | {vol_dry_desc}"

        # ── 3b. TTM Squeeze 爆發評分修正 (John Carter Squeeze) ──
        # 在計算形態前先呼叫 pattern_facade 取得 TTM Squeeze 結果
        _pat_report_early = None
        _ttm_bonus = 0.0
        _ttm_bonus_desc = ""
        try:
            from core.pattern_facade import UnifiedPatternEngine
            _pat_report_early = UnifiedPatternEngine.analyze(
                opens=o, highs=h, lows=l, closes=c, volumes=v, dates=dates
            )
        except Exception:
            _pat_report_early = None

        _ttm_sq = getattr(_pat_report_early, 'ttm_squeeze', None) if _pat_report_early else None
        _wyckoff_early = getattr(_pat_report_early, 'wyckoff', None) if _pat_report_early else None

        if _ttm_sq:
            sq_status = _ttm_sq.get("squeeze_status", "")
            sq_dir = _ttm_sq.get("momentum_direction", "")
            # 2026-10-04 修復(debug-deep12): sq_dir (channel_squeeze.detect_ttm_squeeze
            #   的 momentum_direction) 一直是被讀出來卻完全沒用到的變數, 而註解寫的
            #   「動量方向與主趨勢一致」實際上執行的是「現價 >= 前一根收盤」——
            #   那是單根 K 棒的漲跌, 不是動量方向。動量加速向上的多頭引爆卻只因
            #   最後一根小跌就從 4.0 分砍到 2.0 分, 這是量測對象錯置而非風控。
            #   改為優先採用來源端已算好的動量方向; 方向值未知(如 NEUTRAL/第三方
            #   格式)時才退回舊的單根 K 棒判斷, 保持既有行為。
            if sq_dir in ("ACCELERATING_UP", "DECELERATING_UP"):
                _mom_aligned_up = True
            elif sq_dir in ("ACCELERATING_DOWN", "DECELERATING_DOWN"):
                _mom_aligned_up = False
            else:
                _mom_aligned_up = (price >= c[-2]) if n >= 2 else True
            if sq_status == "FIRED_BULL":
                if _mom_aligned_up:
                    _ttm_bonus = 4.0
                    _ttm_bonus_desc = f"TTM擠壓引爆多頭突破 (+{_ttm_bonus:.1f} VCP)"
                else:
                    _ttm_bonus = 2.0
                    _ttm_bonus_desc = f"TTM擠壓多頭引爆 (+{_ttm_bonus:.1f} VCP)"
            elif sq_status == "SQUEEZE_ON":
                _ttm_bonus = 2.5
                _ttm_bonus_desc = f"TTM能量壓縮蓄勢 (+{_ttm_bonus:.1f} VCP)"
            elif sq_status == "FIRED_BEAR":
                _ttm_bonus = -4.0
                _ttm_bonus_desc = f"TTM擠壓引爆空頭假突破警示 ({_ttm_bonus:.1f} VCP)"

        score_vcp = round(min(20.0, max(0.0, score_vcp + _ttm_bonus)), 1)
        if _ttm_bonus_desc:
            vcp_desc_str = f"{vcp_desc_str} | {_ttm_bonus_desc}"

        # ── 3c. Wyckoff FSM SMC / Trend 評分修正 ──
        _wyckoff_smc_bonus = 0.0
        _wyckoff_trend_bonus = 0.0
        _wyckoff_bonus_desc = ""

        if _wyckoff_early:
            wyck_phase = _wyckoff_early.get("current_phase", "")
            wyck_action = _wyckoff_early.get("action_signal", "")
            wyck_conf = float(_wyckoff_early.get("confidence_score", 50.0))
            conf_weight = wyck_conf / 100.0  # 以置信度加權

            if wyck_phase in ("PHASE_C_SPRING",):
                # Spring 破底翻 = SMC Bull Sweep 高品質版，加強 SMC 分
                _wyckoff_smc_bonus = round(6.0 * conf_weight, 1)
                _wyckoff_bonus_desc = f"威科夫Spring破底翻確認 (+{_wyckoff_smc_bonus:.1f} SMC)"
            elif wyck_phase in ("PHASE_D_SOS",):
                # SOS 強勢信號 = 趨勢動能強化
                _wyckoff_smc_bonus = round(4.5 * conf_weight, 1)
                _wyckoff_trend_bonus = round(3.0 * conf_weight, 1)
                _wyckoff_bonus_desc = (
                    f"威科夫SOS強勢信號 (+{_wyckoff_smc_bonus:.1f} SMC, +{_wyckoff_trend_bonus:.1f} Trend)"
                )
            elif wyck_phase in ("PHASE_E_MARKUP",):
                # Phase E 主升段開展
                _wyckoff_trend_bonus = round(4.0 * conf_weight, 1)
                _wyckoff_bonus_desc = f"威科夫Phase E主升段展開 (+{_wyckoff_trend_bonus:.1f} Trend)"
            elif wyck_phase in ("PHASE_C_UTAD",):
                # UTAD 假突破真出貨 = SMC Bear Sweep，空頭信號
                _wyckoff_smc_bonus = round(-5.0 * conf_weight, 1)
                _wyckoff_trend_bonus = round(-3.0 * conf_weight, 1)
                _wyckoff_bonus_desc = (
                    f"威科夫UTAD假突破真出貨 ({_wyckoff_smc_bonus:.1f} SMC, {_wyckoff_trend_bonus:.1f} Trend)"
                )
            elif wyck_phase in ("PHASE_D_SOW", "PHASE_E_MARKDOWN"):
                # 主跌段展開
                _wyckoff_trend_bonus = round(-4.5 * conf_weight, 1)
                _wyckoff_smc_bonus = round(-2.5 * conf_weight, 1)
                _wyckoff_bonus_desc = (
                    f"威科夫{_wyckoff_early.get('phase_name','主跌段')} ({_wyckoff_trend_bonus:.1f} Trend, {_wyckoff_smc_bonus:.1f} SMC)"
                )

        score_smc = round(min(30.0, max(0.0, score_smc + _wyckoff_smc_bonus)), 1)
        score_trend = round(min(30.0, max(0.0, score_trend + _wyckoff_trend_bonus)), 1)
        if _wyckoff_bonus_desc:
            smc_desc_str = f"{smc_desc_str} | {_wyckoff_bonus_desc}"

        # ── 4. 形態學大一統 (Unified Pattern Facade: 大師形態 + 經典幾何 + 反轉) ──
        master_pat = None
        # 重用上方已計算的 _pat_report_early，避免重複呼叫（節省運算）
        pat_report = _pat_report_early
        if pat_report is None:
            try:
                from core.pattern_facade import UnifiedPatternEngine
                pat_report = UnifiedPatternEngine.analyze(
                    opens=o, highs=h, lows=l, closes=c, volumes=v, dates=dates
                )
            except Exception:
                pat_report = None
        if pat_report and pat_report.best_pattern:
            master_pat = pat_report.best_pattern

        cont_list = []
        for lb in [40, 60]:
            if n >= lb:
                for cp in pt.detect_continuation(h, l, c, v, lookback=lb):
                    if cp['type'] not in [x['type'] for x in cont_list]:
                        cont_list.append(cp)

        rev_patterns = pt.analyze_reversal(h, l, c, v)
        pat_top = cont_list[0] if cont_list else None

        if master_pat:
            score_pattern = pat_report.composite_score
            pattern_desc_str = pat_report.summary_desc
            if pat_report.candlestick_patterns:
                top_cp = pat_report.candlestick_patterns[0]
                pattern_desc_str += f" | {top_cp.name} (評分 {top_cp.quality_score:.0f})"
        elif pat_top:
            c_type = pat_top.get('type', '幾何形態')
            c_status = pat_top.get('status', '收斂中')
            c_bk = pat_top.get('breakout')
            c_target = pat_top.get('target')
            c_stop = pat_top.get('stop')
            c_th_hi = pat_top.get('touches_hi', 0)
            c_th_lo = pat_top.get('touches_lo', 0)
            is_done = pat_top.get('done', False) or ('放量確認' in c_status)

            # 觸點品質
            if c_th_hi >= 3 and c_th_lo >= 3:
                s_touch = 6.0
            elif c_th_hi >= 2 and c_th_lo >= 2:
                s_touch = 4.0
            else:
                s_touch = 2.0

            # 突破狀態與多空方向精準判定 (徹底修復「上升楔形看跌被誤判為多頭、下降楔形看漲被誤判為空頭」之字串盲區)
            p_dir = pat_top.get('dir', '')
            is_bull_pat = any(k in p_dir for k in ['看漲', '看多', '上漲']) or c_type in ['上升三角形', '下降楔形', '上漲旗形', '上升旗形', '矩形底']
            is_bear_pat = any(k in p_dir for k in ['看跌', '看空', '下跌']) or c_type in ['下降三角形', '上升楔形', '下跌旗形', '矩形頂']

            if is_bull_pat:
                s_break = 14.0 if is_done else 10.0
            elif is_bear_pat:
                s_break = 1.0 if is_done else 3.0
            elif '對稱' in c_type:
                s_break = 10.0 if pat_top.get('_dir_up', True) else 4.0
            else:
                s_break = 7.0

            score_pattern = round(min(20.0, s_touch + s_break), 1)
            bk_str = f"關鍵突破位: {c_bk:.2f}" if c_bk is not None else "突破位待定"
            tgt_str = f"  量幅目標: {c_target:.2f}" if c_target is not None else ""
            stp_str = f" (防線: {c_stop:.2f})" if c_stop is not None else ""
            pattern_desc_str = f"【{c_type}】({c_status}) | 觸點 {c_th_hi}↑/{c_th_lo}↓ | {bk_str}{tgt_str}{stp_str}"
        elif rev_patterns:
            p_top = rev_patterns[0]
            p_type = p_top.get('type', '反轉形態')
            p_done = p_top.get('done', False)
            if '底' in p_type or '反轉' in p_type:
                score_pattern = 17.0 if p_done else 13.0
            else:
                score_pattern = 3.0 if p_done else 6.0
            pattern_desc_str = f"古典反轉: 【{p_type}】({'突破確認' if p_done else '築底中'}) | 頸線: {p_top.get('neck')}  目標: {p_top.get('target')}"
        else:
            score_pattern = 10.0
            pattern_desc_str = "當前無顯著幾何整理或古典反轉形態 (常態價格運行)"

        # ── 5. 和諧形態 (Harmonics, 純視覺標記，嚴格 0 權重) ──
        # 輸出附 VISUAL_REF_ONLY 警語 (與 crypto_futures/tw_technical 諧波輸出同一防呆合約)，
        # 明確告知使用者: 和諧形態不計入任何評分，僅供視覺參考。
        import harmonic as hm
        harmonic_desc_str = "無特定和諧反轉信號 [VISUAL_REF_ONLY | 和諧形態純視覺參考，不計入分數]"
        try:
            harmonics = hm.detect_harmonic(h, l, c)
            if harmonics:
                latest_h = harmonics[-1]
                h_name = latest_h.get('pattern', '和諧形態')
                h_dir = "看漲" if latest_h.get('direction') == 'bullish' else "看跌"
                h_prz = latest_h.get('prz', price)
                prz_dist_pct = round(abs(h_prz - price) / (price + 1e-9) * 100.0, 1)
                if prz_dist_pct <= 12.0:
                    harmonic_desc_str = f"【{h_name} ({h_dir})】PRZ: {h_prz:.2f} (距離現價 {prz_dist_pct:.1f}%) [VISUAL_REF_ONLY | 純視覺參考，不計入分數]"
                else:
                    harmonic_desc_str = "無近期有效和諧反轉信號 (歷史結構距離過遠) [VISUAL_REF_ONLY | 純視覺參考，不計入分數]"
        except Exception as e:
            # 諧波為 0 權重純視覺層，失敗不影響評分，但不可無聲 (否則永遠不知道諧波層壞了)
            harmonic_desc_str = f"諧波掃描異常 ({type(e).__name__}) [VISUAL_REF_ONLY | 純視覺參考，不計入分數]"

        # 總分整合 (滿分 100 分)
        total_score = round(score_trend + score_smc + score_vcp + score_pattern, 1)

        if total_score >= 82.0:
            rating = " 強勢多頭共振 (趨勢、SMC與形態高度偏多)"
        elif total_score >= 70.0:
            rating = " 偏多推進格局 (技術結構健康)"
        elif total_score >= 55.0:
            rating = "多空拉鋸震盪 (等待結構突破與量能指引)"
        else:
            rating = "[WARN] 空頭破位警戒 (均線失守或市場結構轉空)"

        formula_detail = (
            f"趨勢動能({score_trend:.1f}/30) + SMC結構({score_smc:.1f}/30) + "
            f"VCP壓縮({score_vcp:.1f}/20) + 幾何形態({score_pattern:.1f}/20) = {total_score:.1f}"
        )
        # 附加 Wyckoff / TTM Squeeze 加成追溯
        _bonus_notes = []
        if _wyckoff_bonus_desc:
            _bonus_notes.append(f"Wyckoff: {_wyckoff_bonus_desc}")
        if _ttm_bonus_desc:
            _bonus_notes.append(f"TTM: {_ttm_bonus_desc}")
        if _bonus_notes:
            formula_detail += " [加成: " + " | ".join(_bonus_notes) + "]"

        summary_lines = [
            f"    ↳ 趨勢動能 [{score_trend:.1f}/30]: {trend_state} | {adx_desc}",
        ]
        if kama_desc:
            summary_lines.append(f"       • 自適應均線: {kama_desc}")
        summary_lines.extend([
            f"    ↳ 市場結構 [{score_smc:.1f}/30]: {smc_desc_str}",
            f"    ↳ 波動壓縮 [{score_vcp:.1f}/20]: {vcp_desc_str}",
            f"    ↳ 幾何形態 [{score_pattern:.1f}/20]: {pattern_desc_str}",
            f"    ↳ 諧波標記 [0分]: {harmonic_desc_str}"
        ])
        ttm_squeeze_val = getattr(pat_report, 'ttm_squeeze', None) if pat_report else None
        virgin_poc_val = getattr(pat_report, 'virgin_poc', None) if pat_report else None
        wyckoff_val = getattr(pat_report, 'wyckoff', None) if pat_report else None
        wyckoff_desc_str = wyckoff_val.get('phase_name', '') if wyckoff_val else ''

        if ttm_squeeze_val and ttm_squeeze_val.get("squeeze_status") in ("SQUEEZE_ON", "FIRED_BULL", "FIRED_BEAR"):
            summary_lines.append(f"       • TTM擠壓: {ttm_squeeze_val.get('summary')}")
        if virgin_poc_val and virgin_poc_val.get("magnet_target"):
            summary_lines.append(f"       • 處女POC: {virgin_poc_val.get('summary')}")
        if wyckoff_desc_str and wyckoff_val and wyckoff_val.get('current_phase') != 'NEUTRAL':
            summary_lines.append(f"       • 威科夫階段: {wyckoff_desc_str}")

        summary_desc = "\n".join(summary_lines)

        return TechnicalAnalysisResult(
            score=total_score,
            rating=rating,
            score_trend=score_trend,
            score_smc=score_smc,
            score_vcp=score_vcp,
            score_pattern=score_pattern,
            formula_detail=formula_detail,
            trend_state=trend_state,
            adx_desc=adx_desc,
            smc_desc=smc_desc_str,
            vcp_desc=vcp_desc_str,
            pattern_desc=pattern_desc_str,
            harmonic_desc=harmonic_desc_str,
            summary_desc=summary_desc,
            kama_val=kama_val,
            er_val=er_val,
            kama_desc=kama_desc,
            weekly_trend_desc=weekly_trend_desc,
            ttm_squeeze=ttm_squeeze_val,
            virgin_poc=virgin_poc_val,
            wyckoff=wyckoff_val,
            wyckoff_desc=wyckoff_desc_str
        )

if __name__ == "__main__":
    pass
