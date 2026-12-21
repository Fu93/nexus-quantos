# -*- coding: utf-8 -*-
"""
core/funding_rate_term_structure.py
加密貨幣資金費率期限結構分析引擎 (Funding Rate Term Structure Engine)
================================================================================
純 Python 標準庫實作，零外部 C/C++ 重型依賴。

理論背景：
加密永續合約資金費率（Funding Rate）是市場情緒的即時晴雨表：
1. 資金費率期限結構斜率（Term Structure Slope）：
   - 短端（8h）至長端（72h）費率趨勢若持續攀升，代表多頭過度擁擠，
     空頭回補或市場清算壓力將越來越大。
   - 斜率陡峭正向 → Contango 過熱（多頭擁擠）
   - 斜率轉負或平坦 → Backwardation（空頭傾向，潛在逼空信號）

2. 跨幣種 Z-Score 排名（Cross-Asset Normalized Funding）：
   識別相對於全幣池哪個幣種資金費率最異常（最多擁擠或最空）。

3. 現貨-永續基差年化率（Spot-Perp Implied Annual Basis）：
   Basis = (Perp_Price - Spot_Price) / Spot_Price * (365 * 24 / hours) * 100
   當年化基差 > 15%，代表高槓桿期望形成，潛在 Long Squeeze 風險。
"""

import math
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, field, asdict


# ── 閾值常數（依統計與實戰依據設定）──
FUNDING_CROWDED_LONG_THRESHOLD = 0.05    # 8h 費率 > 0.05% 為多頭過度擁擠（年化 ~21.9%）
FUNDING_CROWDED_SHORT_THRESHOLD = -0.05  # 8h 費率 < -0.05% 為空頭過度擁擠（做空擠壓信號）
SLOPE_CONTANGO_THRESHOLD = 0.01          # 斜率 > 0.01%/day 為危險 Contango 陡坡
SLOPE_BACKWARDATION_THRESHOLD = -0.005   # 斜率 < -0.005%/day 為 Backwardation（逼空預警）
BASIS_LONG_SQUEEZE_THRESHOLD = 15.0      # 年化基差 > 15% 觸發 Long Squeeze 風險警示
ZSCORE_EXTREME_THRESHOLD = 2.0           # 跨幣種 Z-Score |z| > 2.0 為極端異常


@dataclass
class FundingTermStructureResult:
    """資金費率期限結構分析結果物件"""
    symbol: str
    latest_rate_8h: float              # 最新 8h 資金費率 (%)
    latest_rate_24h: float             # 24h 平均費率 (%)
    latest_rate_72h: float             # 72h 平均費率 (%)
    term_slope: float                  # 期限結構斜率（費率/天，正=Contango）
    structure_state: str               # 'CONTANGO' | 'BACKWARDATION' | 'FLAT'
    crowd_signal: str                  # 'LONG_CROWDED' | 'SHORT_CROWDED' | 'NEUTRAL'
    zscore: float                      # 跨幣種標準化排名 Z-Score
    ann_basis_pct: float               # 年化基差（%）
    long_squeeze_risk: bool            # 年化基差是否超過 Long Squeeze 閾值
    signal: str                        # 動作信號：'SHORT_LEAN' | 'LONG_LEAN' | 'NEUTRAL'
    confidence: float                  # 信號置信度 (0.0 ~ 100.0)
    narrative: str                     # 人類可讀分析報告
    raw_rates: List[float] = field(default_factory=list)  # 原始費率序列（最舊至最新）
    diagnostics: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def calc_slope_ols(x_vals: List[float], y_vals: List[float]) -> float:
    """純 OLS 線性回歸斜率計算（β₁），用於費率時間序列趨勢。"""
    n = len(x_vals)
    if n < 2:
        return 0.0
    mean_x = sum(x_vals) / n
    mean_y = sum(y_vals) / n
    ss_xx = sum((x - mean_x) ** 2 for x in x_vals)
    ss_xy = sum((x_vals[i] - mean_x) * (y_vals[i] - mean_y) for i in range(n))
    if abs(ss_xx) < 1e-12:
        return 0.0
    return ss_xy / ss_xx


def zscore_normalize(value: float, values: List[float]) -> float:
    """計算 value 相對於 values 集合的 Z-Score。"""
    if len(values) < 3:
        return 0.0
    mean_v = sum(values) / len(values)
    var_v = sum((x - mean_v) ** 2 for x in values) / (len(values) - 1)
    std_v = math.sqrt(max(1e-12, var_v))
    return (value - mean_v) / std_v


class FundingRateTermStructureEngine:
    """資金費率期限結構與市場情緒分析引擎"""

    @staticmethod
    def analyze_single(
        symbol: str,
        rate_history: List[float],    # 歷史 8h 費率序列（最舊至最新），單位 %（如 0.01 表示 0.01%）
        spot_price: Optional[float] = None,
        perp_price: Optional[float] = None,
        all_symbols_latest_rates: Optional[List[float]] = None  # 全幣池最新費率，用於跨幣 Z-Score
    ) -> FundingTermStructureResult:
        """
        分析單一幣種資金費率期限結構。

        參數:
            symbol: 幣種代號（如 'BTCUSDT'）
            rate_history: 歷史 8h 費率列表（最多取最近 9 期 = 72h）
            spot_price: 現貨價格（用於基差計算，可選）
            perp_price: 永續合約價格（用於基差計算，可選）
            all_symbols_latest_rates: 全幣池最新 8h 費率列表（用於 Z-Score 排名，可選）
        """
        diagnostics = []

        if not rate_history or len(rate_history) < 3:
            return FundingTermStructureResult(
                symbol=symbol,
                latest_rate_8h=0.0,
                latest_rate_24h=0.0,
                latest_rate_72h=0.0,
                term_slope=0.0,
                structure_state='FLAT',
                crowd_signal='NEUTRAL',
                zscore=0.0,
                ann_basis_pct=0.0,
                long_squeeze_risk=False,
                signal='NEUTRAL',
                confidence=30.0,
                narrative='費率歷史數據不足，維持中性',
                raw_rates=rate_history,
                diagnostics=['費率序列長度不足（需 ≥ 3 期）']
            )

        # ── 1. 費率期限結構計算 ──
        # 2026-09-29 修復(debug-deep9): 長度檢查用原始序列, NaN 全濾後可能剩 0 筆 →
        #   clean_rates[-1] IndexError, 被呼叫端 except 吞成 None(該幣資金面訊號靜默消失)。
        clean_rates = [float(r) for r in rate_history if r is not None and not math.isnan(r)]
        n = len(clean_rates)
        if n < 3:
            return FundingTermStructureResult(
                symbol=symbol,
                latest_rate_8h=0.0,
                latest_rate_24h=0.0,
                latest_rate_72h=0.0,
                term_slope=0.0,
                structure_state='FLAT',
                crowd_signal='NEUTRAL',
                zscore=0.0,
                ann_basis_pct=0.0,
                long_squeeze_risk=False,
                signal='NEUTRAL',
                confidence=30.0,
                narrative='費率歷史全為無效值(NaN), 維持中性',
                raw_rates=rate_history,
                diagnostics=['NaN 過濾後序列長度不足（需 ≥ 3 期）']
            )

        # 取最近 9 期（72h），以 3 個窗口聚合
        rates_72h = clean_rates[-9:] if n >= 9 else clean_rates
        rates_24h = clean_rates[-3:] if n >= 3 else clean_rates
        latest_8h = clean_rates[-1]
        avg_24h = sum(rates_24h) / len(rates_24h) if rates_24h else latest_8h
        avg_72h = sum(rates_72h) / len(rates_72h) if rates_72h else latest_8h

        # OLS 斜率：以 8h 為 x 單位，轉換為 per-day（×3）
        if len(rates_72h) >= 3:
            x_vals = list(range(len(rates_72h)))  # 時間軸（期數）
            raw_slope = calc_slope_ols(x_vals, rates_72h)
            # 3 個 8h 期 = 1 天，轉換為每日斜率
            term_slope = raw_slope * 3.0
        else:
            term_slope = (latest_8h - avg_72h) / max(1, len(rates_72h) - 1) * 3.0

        # ── 2. 期限結構狀態判定 ──
        if term_slope > SLOPE_CONTANGO_THRESHOLD:
            structure_state = 'CONTANGO'
        elif term_slope < SLOPE_BACKWARDATION_THRESHOLD:
            structure_state = 'BACKWARDATION'
        else:
            structure_state = 'FLAT'

        # ── 3. 多空擁擠度判定 ──
        if latest_8h > FUNDING_CROWDED_LONG_THRESHOLD:
            crowd_signal = 'LONG_CROWDED'
        elif latest_8h < FUNDING_CROWDED_SHORT_THRESHOLD:
            crowd_signal = 'SHORT_CROWDED'
        else:
            crowd_signal = 'NEUTRAL'

        # ── 4. 跨幣種 Z-Score 排名 ──
        zscore = 0.0
        if all_symbols_latest_rates and len(all_symbols_latest_rates) >= 5:
            zscore = round(zscore_normalize(latest_8h, all_symbols_latest_rates), 2)

        # ── 5. 現貨-永續基差年化率 ──
        ann_basis_pct = 0.0
        long_squeeze_risk = False
        if spot_price and perp_price and spot_price > 0:
            raw_basis = (perp_price - spot_price) / spot_price
            # 2026-09-29 修復(debug-deep8): ×3×365 是「8h 資金費率」的年化係數, 但現貨-
            #   永續「價差」是一次性收斂收益, 不是每 8h 重賺 — 舊碼 ×1095 使 0.0137% 的
            #   微小溢價就觸發 15% squeeze 門檻 → long_squeeze 幾乎常駐, live 選幣持續被
            #   扣 8×w_fund。價差年化改 ×365(每日化)。
            ann_basis_pct = round(raw_basis * 365 * 100.0, 2)
            long_squeeze_risk = ann_basis_pct > BASIS_LONG_SQUEEZE_THRESHOLD

        # ── 6. 綜合動作信號與置信度計算 ──
        signal_score = 0.0  # 正值 = 空頭傾向，負值 = 多頭傾向

        # 費率絕對水平
        if crowd_signal == 'LONG_CROWDED':
            signal_score += min(3.0, latest_8h / FUNDING_CROWDED_LONG_THRESHOLD)
        elif crowd_signal == 'SHORT_CROWDED':
            signal_score -= min(3.0, abs(latest_8h) / abs(FUNDING_CROWDED_SHORT_THRESHOLD))

        # 斜率加成
        if structure_state == 'CONTANGO':
            signal_score += 2.0
        elif structure_state == 'BACKWARDATION':
            signal_score -= 2.0

        # Z-Score 極端加成
        if zscore > ZSCORE_EXTREME_THRESHOLD:
            signal_score += 1.5  # 極端多頭擁擠
        elif zscore < -ZSCORE_EXTREME_THRESHOLD:
            signal_score -= 1.5  # 極端空頭擁擠

        # 長空擠壓風險
        if long_squeeze_risk:
            signal_score += 2.0

        # 信號分類與置信度
        if signal_score >= 3.0:
            signal = 'SHORT_LEAN'
            confidence = min(90.0, 50.0 + signal_score * 8.0)
        elif signal_score >= 1.5:
            signal = 'SHORT_LEAN'
            confidence = min(75.0, 45.0 + signal_score * 8.0)
        elif signal_score <= -3.0:
            signal = 'LONG_LEAN'
            confidence = min(85.0, 50.0 + abs(signal_score) * 8.0)
        elif signal_score <= -1.5:
            signal = 'LONG_LEAN'
            confidence = min(70.0, 45.0 + abs(signal_score) * 8.0)
        else:
            signal = 'NEUTRAL'
            confidence = 40.0

        # ── 7. 人類可讀報告生成 ──
        narrative_parts = [
            f"【{symbol} 資金費率期限結構分析】",
            f"當前8h費率: {latest_8h:+.4f}% ｜ 24h均值: {avg_24h:+.4f}% ｜ 72h均值: {avg_72h:+.4f}%",
            f"期限結構: {structure_state}（每日斜率 {term_slope:+.5f}%/天）",
            f"多空情緒: {crowd_signal} ｜ 跨幣 Z-Score: {zscore:+.2f}",
        ]
        if ann_basis_pct != 0.0:
            squeeze_flag = " [警告] 【Long Squeeze 風險！】" if long_squeeze_risk else ""
            narrative_parts.append(f"年化基差: {ann_basis_pct:+.1f}%{squeeze_flag}")
        narrative_parts.append(f"▶ 信號: {signal} (置信度 {confidence:.0f}%)")

        if signal == 'SHORT_LEAN':
            if crowd_signal == 'LONG_CROWDED':
                narrative_parts.append("→ 多頭槓桿過度擁擠，資金費率持續墊高，市場存在清算壓力，適合布局防禦性做空。")
            if long_squeeze_risk:
                narrative_parts.append("→ 現貨-永續年化基差過高，Long Squeeze 風險顯著，建議縮減多頭敞口。")
        elif signal == 'LONG_LEAN':
            if crowd_signal == 'SHORT_CROWDED':
                narrative_parts.append("→ 空頭過度擁擠，費率轉負，空頭回補動能積聚，潛在逼空行情。")
            if structure_state == 'BACKWARDATION':
                narrative_parts.append("→ 期限結構轉 Backwardation，市場機構看空意願下降，可關注反彈機會。")

        narrative = "\n".join(narrative_parts)

        return FundingTermStructureResult(
            symbol=symbol,
            latest_rate_8h=round(latest_8h, 4),
            latest_rate_24h=round(avg_24h, 4),
            latest_rate_72h=round(avg_72h, 4),
            term_slope=round(term_slope, 5),
            structure_state=structure_state,
            crowd_signal=crowd_signal,
            zscore=zscore,
            ann_basis_pct=ann_basis_pct,
            long_squeeze_risk=long_squeeze_risk,
            signal=signal,
            confidence=round(confidence, 1),
            narrative=narrative,
            raw_rates=clean_rates[-9:],
            diagnostics=diagnostics
        )

    @classmethod
    def analyze_portfolio(
        cls,
        symbols_rate_history: Dict[str, List[float]],
        spot_prices: Optional[Dict[str, float]] = None,
        perp_prices: Optional[Dict[str, float]] = None,
        top_k: int = 5
    ) -> Dict[str, Any]:
        """
        批量分析幣池資金費率期限結構，輸出整體情緒熱力圖與 Top-K 異常排名。

        參數:
            symbols_rate_history: {'BTCUSDT': [rate_t-9, ..., rate_t], ...}
            spot_prices: {'BTCUSDT': 65000.0, ...}（可選，用於基差計算）
            perp_prices: {'BTCUSDT': 65050.0, ...}（可選）
            top_k: 返回最異常的前 K 個幣種

        回傳:
            {
                'market_avg_rate_8h': 市場平均費率,
                'market_structure': 整體期限結構狀態,
                'long_squeeze_alert': 是否存在 Long Squeeze 風險,
                'top_crowded_longs': 最擁擠多頭幣種列表,
                'top_crowded_shorts': 最擁擠空頭幣種列表,
                'results': {symbol: FundingTermStructureResult.to_dict()},
                'narrative': 整體市場資金費率報告
            }
        """
        if not symbols_rate_history:
            return {
                'market_avg_rate_8h': 0.0,
                'market_structure': 'FLAT',
                'long_squeeze_alert': False,
                'top_crowded_longs': [],
                'top_crowded_shorts': [],
                'results': {},
                'narrative': '無幣種資金費率數據'
            }

        # 取各幣種最新 8h 費率用於 Z-Score 計算
        all_latest_rates = []
        for sym, hist in symbols_rate_history.items():
            if hist:
                all_latest_rates.append(float(hist[-1]))

        # 批量分析
        results: Dict[str, FundingTermStructureResult] = {}
        for sym, hist in symbols_rate_history.items():
            sp = (spot_prices or {}).get(sym)
            pp = (perp_prices or {}).get(sym)
            results[sym] = cls.analyze_single(
                symbol=sym,
                rate_history=hist,
                spot_price=sp,
                perp_price=pp,
                all_symbols_latest_rates=all_latest_rates
            )

        # 整體市場摘要
        market_avg = sum(all_latest_rates) / len(all_latest_rates) if all_latest_rates else 0.0

        # 市場整體期限結構判定
        all_slopes = [r.term_slope for r in results.values()]
        avg_slope = sum(all_slopes) / len(all_slopes) if all_slopes else 0.0
        if avg_slope > SLOPE_CONTANGO_THRESHOLD:
            market_structure = 'CONTANGO'
        elif avg_slope < SLOPE_BACKWARDATION_THRESHOLD:
            market_structure = 'BACKWARDATION'
        else:
            market_structure = 'FLAT'

        # Long Squeeze 警示
        squeeze_symbols = [sym for sym, r in results.items() if r.long_squeeze_risk]
        long_squeeze_alert = len(squeeze_symbols) > 0

        # Top-K 最擁擠排名
        sorted_by_rate = sorted(results.items(), key=lambda x: x[1].latest_rate_8h, reverse=True)
        top_crowded_longs = [
            {'symbol': sym, 'rate_8h': r.latest_rate_8h, 'signal': r.signal, 'zscore': r.zscore}
            for sym, r in sorted_by_rate[:top_k]
            if r.crowd_signal == 'LONG_CROWDED'
        ]
        top_crowded_shorts = [
            {'symbol': sym, 'rate_8h': r.latest_rate_8h, 'signal': r.signal, 'zscore': r.zscore}
            for sym, r in reversed(sorted_by_rate)
            if r.crowd_signal == 'SHORT_CROWDED'
        ][:top_k]

        # 整體敘述
        narrative_lines = [
            f"【加密市場資金費率期限結構全景】",
            f"市場平均8h費率: {market_avg:+.4f}% ｜ 整體期限結構: {market_structure} (斜率 {avg_slope:+.5f}%/天)",
        ]
        if long_squeeze_alert:
            narrative_lines.append(f"[警告] Long Squeeze 高風險幣種: {', '.join(squeeze_symbols)}")
        if top_crowded_longs:
            longs_str = ', '.join(f"{d['symbol']}({d['rate_8h']:+.3f}%)" for d in top_crowded_longs[:3])
            narrative_lines.append(f"多頭最擁擠: {longs_str}")
        if top_crowded_shorts:
            shorts_str = ', '.join(f"{d['symbol']}({d['rate_8h']:+.3f}%)" for d in top_crowded_shorts[:3])
            narrative_lines.append(f"空頭最擁擠 (潛在逼空): {shorts_str}")

        return {
            'market_avg_rate_8h': round(market_avg, 4),
            'market_structure': market_structure,
            'market_slope_pct_per_day': round(avg_slope, 5),
            'long_squeeze_alert': long_squeeze_alert,
            'long_squeeze_symbols': squeeze_symbols,
            'top_crowded_longs': top_crowded_longs,
            'top_crowded_shorts': top_crowded_shorts,
            'results': {sym: r.to_dict() for sym, r in results.items()},
            'narrative': '\n'.join(narrative_lines)
        }
