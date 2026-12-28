# -*- coding: utf-8 -*-
"""
core/macd_strategy_engine.py
================================================================================
MACD 技術分析、候選訊號與台股現貨模擬

核心設計原則與不變量 (Quant Invariants):
1. 嚴禁未來函數 (No Lookahead Bias):
   - 擺動低點 (Swing Pivot Low) 延遲 k 根因果確認 (Causal Window)，回測在 t+k 根後方可標記。
   - 進場訊號於 t 根收盤後確認，模擬委託只能在 t+1 根開盤時成交。
2. 關鍵 K 線機制 (Key Bar Confirmation & Invalidation):
   - 候選訊號形成當根 K 線之 High/Low 設為 key_high / key_low。
   - 收盤確認突破 key_high 始得進場；收盤跌破 key_low 或超過 5 根 (max_signal_bars) 未突破即刻作廢。
3. 交易狀態機架構 (Trading State Machine):
   - FLAT -> SIGNAL_PENDING -> LONG -> EXIT -> FLAT，避免每根 K 線重複洗訊號。
4. 五大獨立策略族:
   - 策略 A: 順勢回檔 (MACD Pullback v1)
   - 策略 B: 零軸突破 (MACD Zero Cross v1)
   - 策略 C: MACD 因果底背離 (MACD Divergence v1)
   - 策略 D: MACD + KD 反彈 (MACD KD Reversal v1)
   - 策略 E: MACD + 布林通道順勢突破 (MACD Bollinger Pullback v1)
5. 台股現貨部位與成本
   - 每筆預設風險預算為淨值的 0.5%，另套用單一標的上限。整數股數不足一股就放棄。
   - 買賣採不利方向的跳動單位與滑價。預估停損含雙邊手續費與賣出稅，跳空可能超出預算。
   - 依比例計費，各筆費稅獨立四捨五入至分。未計最低手續費與現股當沖優惠。
6. 逐日回測與基準
   - 以收盤價評估未賣出的股票，另列已平倉交易。週轉倍數為總成交金額除以起始資金。
   - 三組基準採全額現金、次日開盤成交與相同費稅假設，不套用策略的部位上限。
================================================================================
"""

import math
from numbers import Real
from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import List, Dict, Any, Optional, Tuple

# 2026-10-20 (成本數學 SSOT): 手續費率只有一份定義 (core.trading_constants)。
from core.tick_mesh import ceil_to_tick, floor_to_tick, ordinary_equity_band, tw_tick_flags
from core.trading_constants import (
    MAX_SINGLE_POSITION_PCT, RISK_PER_TRADE_CAP_PCT, STATUTORY_COMMISSION_RATE,
    TW_EQUITY_DAILY_LIMIT, sell_tax_rate,
)


def _measured(value) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and abs(value) <= 10**16


def _positive(value) -> bool:
    return _measured(value) and value > 0


def _charge(notional: float, rate: float) -> float:
    # Proportional research costs. No per-ticket minimum is assumed.
    from core.oms.settlements import twse_charge
    return twse_charge(notional, rate)


def _opening_band(reference, session, flags):
    if flags["is_etf"]:
        return (ceil_to_tick(reference * (1 - TW_EQUITY_DAILY_LIMIT), **flags),
                floor_to_tick(reference * (1 + TW_EQUITY_DAILY_LIMIT), **flags))
    return ordinary_equity_band(reference, session=session)


def _affordable_quantity(equity, entry, commission, *, cap=1., risk=None, exit_price=0., tax=0.):
    """Integer sizing under both the post-fee exposure and planned stop-loss caps."""
    low, high = 0, int(equity * cap / entry)
    while low < high:
        size = (low + high + 1) // 2
        value = round(entry * size, 2)
        fee = _charge(value, commission)
        fits = value <= cap * (equity - fee)
        if fits and risk is not None:
            sale = round(exit_price * size, 2)
            loss = round(value - sale + fee + _charge(sale, commission) + _charge(sale, tax), 2)
            fits = loss <= equity * risk
        if fits:
            low = size
        else:
            high = size - 1
    return low


# ==============================================================================
# 1. 基礎指標與輔助工具 (Indicators & Helpers)
# ==============================================================================

def ema_calc(series: List[float], period: int) -> List[Optional[float]]:
    """計算指數移動平均線 (EMA)，返回等長列表。"""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if n < period or period <= 0:
        return out
    
    alpha = 2.0 / (period + 1.0)
    # 第一筆 EMA 採用前 period 根的 SMA 作為種子
    seed = sum(series[:period]) / period
    out[period - 1] = seed
    for i in range(period, n):
        prev = out[i - 1]
        if prev is not None:
            out[i] = alpha * series[i] + (1.0 - alpha) * prev
    return out


def sma_calc(series: List[float], period: int) -> List[Optional[float]]:
    """計算簡單移動平均線 (SMA)。"""
    n = len(series)
    out: List[Optional[float]] = [None] * n
    if n < period or period <= 0:
        return out
    cur_sum = sum(series[:period])
    out[period - 1] = cur_sum / period
    for i in range(period, n):
        cur_sum += series[i] - series[i - period]
        out[i] = cur_sum / period
    return out


def atr_rma_calc(
    high: List[float],
    low: List[float],
    close: List[float],
    period: int = 14
) -> List[Optional[float]]:
    """
    計算 Wilder's ATR (RMA / Wilder's Smoothing)，符合規格書 3.3。
    TR_t = max(high_t - low_t, abs(high_t - close_{t-1}), abs(low_t - close_{t-1}))
    """
    n = len(close)
    out: List[Optional[float]] = [None] * n
    if n < period + 1:
        return out
    
    tr: List[float] = [high[0] - low[0]]
    for i in range(1, n):
        hl = high[i] - low[i]
        hc = abs(high[i] - close[i - 1])
        lc = abs(low[i] - close[i - 1])
        tr.append(max(hl, hc, lc))
    
    # 初始 ATR 為前 period 根 TR 的平均
    seed = sum(tr[:period]) / period
    out[period - 1] = seed
    for i in range(period, n):
        prev = out[i - 1]
        if prev is not None:
            out[i] = (prev * (period - 1.0) + tr[i]) / period
    return out


def compute_standard_macd(
    close: List[float],
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
    use_double_hist: bool = False
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """
    計算標準 MACD：
      macd_line = EMA(close, fast) - EMA(close, slow)
      signal_line = EMA(macd_line, signal)
      histogram = macd_line - signal_line (規格書 3.2: 預設單倍柱; 支援台股習慣雙倍柱)
    """
    n = len(close)
    macd_out: List[Optional[float]] = [None] * n
    sig_out: List[Optional[float]] = [None] * n
    hist_out: List[Optional[float]] = [None] * n

    ema_fast = ema_calc(close, fast)
    ema_slow = ema_calc(close, slow)

    valid_indices = []
    valid_macd_vals = []
    for i in range(n):
        ef = ema_fast[i]
        es = ema_slow[i]
        if ef is not None and es is not None:
            val = ef - es
            macd_out[i] = val
            valid_indices.append(i)
            valid_macd_vals.append(val)

    if len(valid_macd_vals) >= signal:
        sig_ema = ema_calc(valid_macd_vals, signal)
        for sub_idx, orig_idx in enumerate(valid_indices):
            s_val = sig_ema[sub_idx]
            sig_out[orig_idx] = s_val
            m_val = macd_out[orig_idx]
            if m_val is not None and s_val is not None:
                diff = m_val - s_val
                hist_out[orig_idx] = (2.0 * diff) if use_double_hist else diff

    return macd_out, sig_out, hist_out


def compute_kdj(
    high: List[float],
    low: List[float],
    close: List[float],
    n_period: int = 9,
    m1: int = 3,
    m2: int = 3
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """計算標準 KDJ 指標，預設 (9, 3, 3)。"""
    n = len(close)
    k_out: List[Optional[float]] = [None] * n
    d_out: List[Optional[float]] = [None] * n
    j_out: List[Optional[float]] = [None] * n
    if n < n_period:
        return k_out, d_out, j_out

    cur_k = 50.0
    cur_d = 50.0
    for i in range(n_period - 1, n):
        sub_h = high[i - n_period + 1 : i + 1]
        sub_l = low[i - n_period + 1 : i + 1]
        hn = max(sub_h)
        ln = min(sub_l)
        rsv = 50.0 if hn == ln else ((close[i] - ln) / (hn - ln)) * 100.0
        cur_k = (1.0 / m1) * rsv + ((m1 - 1.0) / m1) * cur_k
        cur_d = (1.0 / m2) * cur_k + ((m2 - 1.0) / m2) * cur_d
        cur_j = 3.0 * cur_k - 2.0 * cur_d
        k_out[i] = cur_k
        d_out[i] = cur_d
        j_out[i] = cur_j
    return k_out, d_out, j_out


def compute_bollinger_bands(
    close: List[float],
    period: int = 20,
    multiplier: float = 2.0
) -> Tuple[List[Optional[float]], List[Optional[float]], List[Optional[float]]]:
    """計算布林通道 (Middle, Upper, Lower)，規格書 9.1。"""
    n = len(close)
    mid = sma_calc(close, period)
    upper: List[Optional[float]] = [None] * n
    lower: List[Optional[float]] = [None] * n

    for i in range(period - 1, n):
        m = mid[i]
        if m is not None:
            sub = close[i - period + 1 : i + 1]
            var = sum((x - m) ** 2 for x in sub) / period
            std = math.sqrt(var)
            upper[i] = m + multiplier * std
            lower[i] = m - multiplier * std
    return mid, upper, lower


# ==============================================================================
# 2. 資料結構與狀態機定義 (Data Structures & FSM Enums)
# ==============================================================================

class StrategyState(str, Enum):
    FLAT = "FLAT"                       # 空倉 / 無有效訊號
    SIGNAL_PENDING = "SIGNAL_PENDING"   # 候選訊號觸發，等待關鍵 K 線突破確認
    LONG = "LONG"                       # 多頭持倉中
    EXIT = "EXIT"                       # 觸發出場 (觸損或滿足平倉條件)


@dataclass
class KeyBar:
    """關鍵 K 線資料結構 (規格書 4.5)"""
    bar_index: int
    timestamp: str
    key_high: float
    key_low: float
    signal_type: str
    stop_reference: float
    age: int = 0                         # 自訊號成立以來的 K 棒計數


@dataclass
class MACDSignalCandidate:
    """每個訊號物件保存規範 (規格書 11 節 JSON 規格)"""
    strategy_id: str
    symbol: str
    timeframe: str
    signal_time: str
    key_high: float
    key_low: float
    entry_trigger: float
    stop_price: float
    status: str                         # "pending" | "active" | "invalidated" | "expired" | "closed"
    reason: str
    parameters: Dict[str, Any] = field(default_factory=dict)
    age: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ==============================================================================
# 3. 因果背離確認器 (Causal Divergence Detector - 嚴禁 Lookahead Bias)
# ==============================================================================

@dataclass
class PivotPoint:
    bar_index: int
    confirmed_at_bar: int
    price: float
    macd_val: float
    hist_val: float


class CausalDivergenceDetector:
    """
    因果擺動低點與底背離檢測器 (規格書 7.2 ~ 7.3)。
    
    因果律保證：
      標準 Pivot Low 需要前後 k 根低點確認：
        pivot_low(t) = low[t] < min(low[t-k : t-1]) AND low[t] <= min(low[t+1 : t+k])
      在回測與實盤中，只有當價格行進到第 t + k 根收盤時，系統才被允許判定第 t 根為有效低點！
      嚴禁在第 t 根時預知該點為 Pivot。
    """
    def __init__(self, k_window: int = 3):
        self.k = k_window
        self.confirmed_pivots: List[PivotPoint] = []

    def process_bar(
        self,
        curr_idx: int,
        lows: List[float],
        macds: List[Optional[float]],
        hists: List[Optional[float]]
    ) -> Optional[Dict[str, Any]]:
        """
        在第 curr_idx 根收盤時檢查是否有因果確認的 Pivot Low，並檢驗底背離條件。
        返回背離成立事件（若有）。
        """
        k = self.k
        target_idx = curr_idx - k
        if target_idx < k:
            return None

        # 檢驗 target_idx 是否為區域低點
        t_low = lows[target_idx]
        left_lows = lows[target_idx - k : target_idx]
        right_lows = lows[target_idx + 1 : curr_idx + 1]

        if not left_lows or not right_lows:
            return None

        is_pivot = (t_low < min(left_lows)) and (t_low <= min(right_lows))
        if not is_pivot:
            return None

        m_val, h_val = macds[target_idx], hists[target_idx]
        if not _measured(m_val) or not _measured(h_val):
            return None
        new_pivot = PivotPoint(
            bar_index=target_idx,
            confirmed_at_bar=curr_idx,
            price=t_low,
            macd_val=m_val,
            hist_val=h_val
        )
        self.confirmed_pivots.append(new_pivot)

        # 檢查最近兩筆確認的 Pivot Low 是否形成底背離
        if len(self.confirmed_pivots) >= 2:
            p1 = self.confirmed_pivots[-2] # 較舊的低點
            p2 = self.confirmed_pivots[-1] # 最新確認的低點

            # 兩低點間隔必須合理 (至少大於 k+1 根，且小於 60 根)
            span = p2.bar_index - p1.bar_index
            if k < span <= 60:
                # 價格創新低，但 MACD 或 Histogram 未創新低 (動能背離)
                price_lower = p2.price < p1.price
                macd_higher = p2.macd_val > p1.macd_val
                hist_higher = p2.hist_val > p1.hist_val

                if price_lower and (macd_higher or hist_higher):
                    return {
                        "p1_bar": p1.bar_index,
                        "p1_price": p1.price,
                        "p2_bar": p2.bar_index,
                        "p2_price": p2.price,
                        "confirmed_bar": curr_idx,
                        "divergence_type": "MACD_LINE" if macd_higher else "HISTOGRAM",
                        "p1_macd": p1.macd_val,
                        "p2_macd": p2.macd_val
                    }
        return None


# ==============================================================================
# 4. 五大策略規則評估器 (Strategy Rules Evaluators)
# ==============================================================================

class MACDStrategyRules:
    """
    封裝規格書中定義的五大策略訊號條件。
    所有規則皆為純函數式，無狀態副作用。
    """

    @staticmethod
    def evaluate_strategy_a_pullback(
        idx: int,
        close: List[float],
        high: List[float],
        low: List[float],
        macd: List[Optional[float]],
        hist: List[Optional[float]],
        ema50: List[Optional[float]],
        pullback_lookback: int = 10
    ) -> bool:
        """
        策略 A：順勢回檔 (規格書 5.2)
        條件：
          1. close > EMA(50)
          2. macd_line > 0
          3. 最近 pullback_lookback 根中曾出現 hist < 0 (代表有拉回)
          4. hist 重新轉強 (收腳 abs 縮小或站上 0)
        """
        if idx < pullback_lookback:
            return False
        c = close[idx]
        e50 = ema50[idx]
        m = macd[idx]
        h = hist[idx]
        h_prev = hist[idx - 1]

        if e50 is None or m is None or h is None or h_prev is None:
            return False

        # 1 & 2. 順勢濾網
        if not (c > e50 and m > 0):
            return False

        # 3. 最近 N 根曾出現回檔 (hist < 0)
        recent_hists = [hist[i] for i in range(idx - pullback_lookback, idx) if hist[i] is not None]
        had_pullback = any((x is not None and x < 0) for x in recent_hists)
        if not had_pullback:
            return False

        # 4. hist 重新轉強 (負值縮短 或 重新站上 0 或 正值擴大)
        momentum_recovery = (h > h_prev) or (h_prev <= 0 and h > 0)
        return momentum_recovery

    @staticmethod
    def evaluate_strategy_b_zero_cross(
        idx: int,
        close: List[float],
        macd: List[Optional[float]],
        hist: List[Optional[float]],
        ema50: List[Optional[float]]
    ) -> bool:
        """
        策略 B：零軸突破 (規格書 6.1)
        條件：
          1. macd_line_prev <= 0
          2. macd_line > 0
          3. hist > hist_prev
          4. close > EMA(50)
        """
        if idx < 1:
            return False
        m = macd[idx]
        m_prev = macd[idx - 1]
        h = hist[idx]
        h_prev = hist[idx - 1]
        c = close[idx]
        e50 = ema50[idx]

        if None in (m, m_prev, h, h_prev, e50):
            return False

        return (m_prev <= 0 and m > 0 and h > h_prev and c > e50)

    @staticmethod
    def evaluate_strategy_c_divergence(
        idx: int,
        div_events: Optional[Dict[int, Any]] = None,
        lookback_bars: int = 3
    ) -> bool:
        """
        策略 C：因果底背離 (規格書 7.2)
        條件：當前或最近 lookback_bars 根內確認了因果底背離事件。
        """
        if not div_events:
            return False
        for b in range(max(0, idx - lookback_bars + 1), idx + 1):
            if b in div_events:
                return True
        return False

    @staticmethod
    def evaluate_strategy_d_kd_reversal(
        idx: int,
        close: List[float],
        hist: List[Optional[float]],
        k_line: List[Optional[float]],
        lookback: int = 10
    ) -> bool:
        """
        策略 D：MACD + KD 反彈 (規格書 8.2)
        條件：
          1. 最近 lookback 根中 K 值曾低於 20 (短期超跌)
          2. MACD hist 由負值開始縮短 或 重新轉強/站上 0
        """
        if idx < lookback:
            return False
        h = hist[idx]
        h_prev = hist[idx - 1]
        if h is None or h_prev is None:
            return False

        # 1. K 值曾低於 20
        recent_ks = [k_line[i] for i in range(idx - lookback, idx + 1) if k_line[i] is not None]
        had_oversold = any((k is not None and k < 20.0) for k in recent_ks)
        if not had_oversold:
            return False

        # 2. hist 縮短或轉強
        momentum_recovery = (h > h_prev)
        return momentum_recovery

    @staticmethod
    def evaluate_strategy_e_bollinger(
        idx: int,
        close: List[float],
        macd: List[Optional[float]],
        hist: List[Optional[float]],
        mid_band: List[Optional[float]],
        up_band: List[Optional[float]],
        lookback: int = 15
    ) -> bool:
        """
        策略 E：MACD + 布林通道順勢突破 (規格書 9.2)
        條件：
          1. MACD line > 0
          2. 過去 lookback 根內 close 曾突破 upper band
          3. 當前回測時 close 未跌破 middle band
          4. MACD hist 沒有轉為嚴重負值 (hist >= -0.5 * std 或 hist 近似 >= 0)
        """
        if idx < lookback:
            return False
        m = macd[idx]
        h = hist[idx]
        c = close[idx]
        mid = mid_band[idx]

        if None in (m, h, mid):
            return False

        if not (m > 0 and c >= mid):
            return False

        # 過去曾突破 upper band
        broke_upper = False
        for i in range(idx - lookback, idx):
            c_past = close[i]
            ub_past = up_band[i]
            if ub_past is not None and c_past > ub_past:
                broke_upper = True
                break

        if not broke_upper:
            return False

        # hist 未大幅惡化
        return h >= 0 or (h is not None and h > -0.1)


# ==============================================================================
# 5. 交易狀態機與風控執行引擎 (State Machine & Risk Engine)
# ==============================================================================

@dataclass
class TradeRecord:
    """單筆成交與平倉記錄 (規格書 12 節)"""
    entry_bar: int
    entry_time: str
    entry_price: float
    exit_bar: int
    exit_time: str
    exit_price: float
    position_size: int
    pnl: float
    return_pct: float
    stop_price: float
    exit_reason: str
    bars_held: int
    entry_commission: float
    gross_pnl: float
    costs: float
    exit_fills: List[Dict[str, Any]]
    confirmation_time: str


class MACDTradingStateMachine:
    """
    MACD 完整交易狀態機 (規格書 10 節)。
    避免每根 K 線重複洗訊號，提供嚴密的生命週期管理。
    """

    def __init__(
        self,
        symbol: str = "TICKER",
        strategy_id: str = "macd_pullback_v1",
        max_signal_bars: int = 5,
        stop_atr_multiple: float = 1.0,
        risk_per_trade: float = 0.005,       # 0.5% 淨值風險預算
        max_total_exposure: float = 0.50,    # 50% 總曝險
        slippage_rate: float = 0.0005,       # 0.05% 滑價
        commission_rate: float = STATUTORY_COMMISSION_RATE,   # 0.1425% 法定手續費 (SSOT)
        volume_confirmation_ratio: float = 1.20, # 突破當根成交量 >= 1.2x MA20 (微觀結構防假突破)
        enable_multi_stage: bool = True     # 啟用 1.5R 減半倉保本 + 2.5R 追蹤停損
    ):
        if (type(max_signal_bars) is not int or max_signal_bars < 1 or not _positive(stop_atr_multiple)
                or not _measured(risk_per_trade) or not 0 <= risk_per_trade <= RISK_PER_TRADE_CAP_PCT
                or not _measured(max_total_exposure) or not 0 <= max_total_exposure <= 1
                or not _measured(slippage_rate) or not 0 <= slippage_rate < 1
                or not _measured(commission_rate) or not 0 <= commission_rate < 1
                or not _measured(volume_confirmation_ratio) or volume_confirmation_ratio < 0
                or type(enable_multi_stage) is not bool):
            raise ValueError("Invalid MACD execution settings")
        if not isinstance(symbol, str) or not symbol.strip() or tw_tick_flags(symbol)["is_futures"]:
            raise ValueError("MACD cash simulation requires a stock or ETF")
        self.symbol = symbol
        self.flags = tw_tick_flags(symbol)
        self.tax_rate = sell_tax_rate(code=symbol)
        if commission_rate + self.tax_rate >= 1:
            raise ValueError("Sale costs exceed the available proceeds")
        self.strategy_id = strategy_id
        self.max_signal_bars = max_signal_bars
        self.stop_atr_multiple = stop_atr_multiple
        self.risk_per_trade = risk_per_trade
        self.max_total_exposure = max_total_exposure
        self.slippage_rate = slippage_rate
        self.commission_rate = commission_rate
        self.volume_confirmation_ratio = volume_confirmation_ratio
        self.enable_multi_stage = enable_multi_stage

        self.state = StrategyState.FLAT
        self.active_candidate: Optional[MACDSignalCandidate] = None
        self.current_position: Dict[str, Any] = {}
        self.trade_history: List[TradeRecord] = []
        self.last_rejection: Optional[str] = None
        self._prior_close = None
        self._last_close = None
        self.cash_delta = 0.0
        self.paid_costs = 0.0
        self.traded_value = 0.0

    def _post(self, gross_cash, costs):
        self.cash_delta = round(self.cash_delta + gross_cash - costs, 2)
        self.paid_costs = round(self.paid_costs + costs, 2)
        self.traded_value = round(self.traded_value + abs(gross_cash), 2)

    def _cancel(self, reason):
        self.last_rejection = reason
        if self.active_candidate is not None:
            self.active_candidate.status = "rejected"
            self.active_candidate.reason = reason
        self.active_candidate = None
        self.current_position = {}
        self.state = StrategyState.FLAT

    def _sell(self, index, day, reference, quantity, reason) -> Optional[TradeRecord]:
        """Settle one exit leg. A partial sale never counts as a completed position."""
        pos = self.current_position
        price = floor_to_tick(reference * (1 - self.slippage_rate), **self.flags)
        if price <= 0 or not 0 < quantity <= pos["position_size"]:
            raise ValueError("Invalid MACD sale")
        amount = round(price * quantity, 2)
        fee = _charge(amount, self.commission_rate)
        tax = _charge(amount, self.tax_rate)
        pos["exit_fills"].append({
            "time": day, "bar": index, "reference": reference, "price": price,
            "shares": quantity, "commission": fee, "tax": tax,
            "proceeds": round(amount - fee - tax, 2), "reason": reason,
        })
        self._post(amount, fee + tax)
        pos["position_size"] -= quantity
        if pos["position_size"]:
            return None

        legs = pos["exit_fills"]
        opening = round(pos["entry_price"] * pos["initial_size"], 2)
        debit = round(opening + pos["entry_commission"], 2)
        gross = round(sum(x["price"] * x["shares"] for x in legs) - opening, 2)
        pnl = round(sum(x["proceeds"] for x in legs) - debit, 2)
        record = TradeRecord(
            entry_bar=pos["entry_bar"], entry_time=pos["entry_time"], entry_price=pos["entry_price"],
            exit_bar=index, exit_time=day, exit_price=price, position_size=pos["initial_size"],
            pnl=pnl, return_pct=round(pnl / debit * 100, 2), stop_price=pos["actual_stop"],
            exit_reason=reason, bars_held=max(1, index - pos["entry_bar"]),
            entry_commission=pos["entry_commission"], gross_pnl=gross, costs=round(gross - pnl, 2),
            exit_fills=legs, confirmation_time=pos["confirmation_time"],
        )
        self.trade_history.append(record)
        self.state = StrategyState.FLAT
        self.current_position = {}
        self.active_candidate = None
        return record

    def on_bar_close(
        self,
        bar_idx: int,
        timestamp: str,
        o: float,
        h: float,
        l: float,
        c: float,
        v: Optional[float] = None,
        atr_val: Optional[float] = None,
        vol_ma20_val: Optional[float] = None,
        is_candidate_signal: bool = False,
        exit_trigger_condition: bool = False
    ) -> Optional[MACDSignalCandidate]:
        """
        收盤時推進狀態機 (整合微觀結構量能驗證與多階梯停利推進)：
        """
        if not all(_positive(x) for x in (o, h, l, c)) or not l <= min(o, c) <= max(o, c) <= h:
            raise ValueError("Invalid daily bar")
        from datetime import date

        if (type(bar_idx) is not int or bar_idx < 0 or not isinstance(timestamp, str) or not timestamp
                or date.fromisoformat(timestamp).isoformat() != timestamp
                or (self._last_close is not None and (
                    bar_idx != self._last_close[0] + 1 or timestamp <= self._last_close[1]
                ))):
            raise ValueError("Non-consecutive closing event")
        self._last_close = (bar_idx, timestamp)
        previous_close = self._prior_close
        self._prior_close = c
        atr = atr_val if _positive(atr_val) else None

        if self.state == StrategyState.FLAT:
            if is_candidate_signal and atr is not None:
                stop_price = floor_to_tick(l - atr * self.stop_atr_multiple, **self.flags)
                if not 0 < stop_price < l:
                    return None
                self.last_rejection = None
                self.active_candidate = MACDSignalCandidate(
                    strategy_id=self.strategy_id,
                    symbol=self.symbol,
                    timeframe="1d",
                    signal_time=timestamp,
                    key_high=h,
                    key_low=l,
                    entry_trigger=h,
                    stop_price=round(stop_price, 2),
                    status="pending",
                    reason="momentum_trigger",
                    parameters={"atr": atr, "stop_atr_multiple": self.stop_atr_multiple},
                    age=0
                )
                self.state = StrategyState.SIGNAL_PENDING
                return self.active_candidate

        elif self.state == StrategyState.SIGNAL_PENDING:
            if self.active_candidate is not None:
                self.active_candidate.age += 1
                # 檢驗失效 1: 結構破位 (收盤跌破 key_low)
                if c < self.active_candidate.key_low:
                    self.active_candidate.status = "invalidated"
                    self.state = StrategyState.FLAT
                    cand = self.active_candidate
                    self.active_candidate = None
                    return cand

                # 檢驗失效 2: 逾時過期
                if (self.active_candidate.age > self.max_signal_bars or
                        (self.active_candidate.age == self.max_signal_bars and c <= self.active_candidate.key_high)):
                    self.active_candidate.status = "expired"
                    self.state = StrategyState.FLAT
                    cand = self.active_candidate
                    self.active_candidate = None
                    return cand

                # 量能檢定啟用時，缺少當日成交量或實測均量都不能確認突破。
                if c > self.active_candidate.key_high:
                    if self.volume_confirmation_ratio > 0 and (
                        not _positive(vol_ma20_val) or not _positive(v) or int(v) != v
                        or v < vol_ma20_val * self.volume_confirmation_ratio
                    ):
                        self.active_candidate.status = "invalidated_volume_trap"
                        self.state = StrategyState.FLAT
                        cand = self.active_candidate
                        self.active_candidate = None
                        return cand

                    self.active_candidate.status = "active"
                    self.state = StrategyState.LONG
                    # 記錄待在次根開盤成交的意向
                    self.current_position = {
                        "entry_bar": bar_idx + 1, # 次根
                        "signal_bar": bar_idx,
                        "confirmation_time": timestamp,
                        "key_high": self.active_candidate.key_high,
                        "stop_price": self.active_candidate.stop_price,
                        "pending_fill": True,
                        "highest_seen": c,
                        "stage1_taken": False,
                        "trailing_active": False
                    }
                    return self.active_candidate

        elif self.state == StrategyState.LONG:
            pos = self.current_position
            if pos["pending_fill"]:
                self._cancel("missed_entry_open")
                return None

            # Only the stop already active at the open can act on today's low.
            # It takes precedence over a target, including on the entry bar.
            if l <= pos["stop_price"]:
                reference = min(o, pos["stop_price"])
                lower, _ = _opening_band(previous_close, timestamp, self.flags)
                if reference <= lower:
                    self.state = StrategyState.EXIT
                    pos["exit_reason"] = "locked_stop"
                else:
                    self._sell(bar_idx, timestamp, reference, pos["position_size"], "stop_loss")
            elif exit_trigger_condition:
                self.state = StrategyState.EXIT
                pos["exit_reason"] = "strategy_exit"
            elif self.enable_multi_stage:
                price = pos["entry_price"]
                risk = price - pos["actual_stop"]
                pos["highest_seen"] = max(pos["highest_seen"], h)
                if not pos["stage1_taken"] and h >= price + 1.5 * risk:
                    # The confirmed high schedules a reduction at the next open.
                    # Advance protection only for subsequent bars.
                    pos["reduce_next"] = True
                    net = (1 - self.slippage_rate) * (1 - self.commission_rate - self.tax_rate)
                    protect = ceil_to_tick(price * (1 + self.commission_rate) / net, **self.flags)
                    pos["stop_price"] = max(pos["stop_price"], protect)
                if h >= price + 2.5 * risk:
                    pos["trailing_active"] = True
                if pos["trailing_active"] and atr is not None:
                    trail = floor_to_tick(pos["highest_seen"] - 2 * atr, **self.flags)
                    pos["stop_price"] = max(pos["stop_price"], trail)

        return self.active_candidate

    def on_bar_open(
        self,
        bar_idx: int,
        timestamp: str,
        open_price: float,
        equity: float
    ) -> Optional[TradeRecord]:
        """
        次根開盤時執行撮合 (符合規格書 2 節與 11 節真實跳空撮合):
        1. 若有 pending_fill -> 撮合進場，計算滑價與部位大小
        2. 若在 EXIT 狀態 -> 撮合出場，若跳空低開則以實際開盤價結算
        """
        self.last_rejection = None
        if self.state == StrategyState.LONG and self.current_position.get("pending_fill"):
            # 進場成交
            pos = self.current_position
            from datetime import date
            from core.trading_calendar import next_trading_day

            expected = next_trading_day(date.fromisoformat(pos["confirmation_time"]))
            if type(bar_idx) is not int or bar_idx != pos["entry_bar"] or timestamp != expected.isoformat():
                self._cancel("missed_entry_open")
                return None
            if not _positive(open_price) or not _positive(equity):
                self._cancel("invalid_open_or_capital")
                return None
            stop_price = pos["stop_price"]
            if open_price <= stop_price:
                self._cancel("gap_through_stop")
                return None
            lower, upper = _opening_band(self._prior_close, timestamp, self.flags)
            if open_price >= upper or open_price < lower:
                self._cancel("unverified_opening_price_or_priority")
                return None
            actual_entry = ceil_to_tick(open_price * (1.0 + self.slippage_rate), **self.flags)
            adverse_stop = floor_to_tick(stop_price * (1 - self.slippage_rate), **self.flags)
            if not 0 < adverse_stop < actual_entry:
                self._cancel("invalid_stop")
                return None
            shares = _affordable_quantity(
                equity, actual_entry, self.commission_rate,
                cap=min(self.max_total_exposure, MAX_SINGLE_POSITION_PCT),
                risk=self.risk_per_trade, exit_price=adverse_stop, tax=self.tax_rate,
            )
            if not shares:
                self._cancel("insufficient_cash_or_risk_budget")
                return None
            cost = round(actual_entry * shares, 2)
            commission = _charge(cost, self.commission_rate)
            self._post(-cost, commission)
            sale = round(adverse_stop * shares, 2)
            pos.update({
                "pending_fill": False,
                "entry_time": timestamp,
                "entry_price": actual_entry,
                "entry_commission": commission,
                "initial_size": shares,
                "position_size": shares,
                "highest_seen": open_price,
                "actual_stop": stop_price,
                "budget_exit": adverse_stop,
                "budget_loss": round(cost + commission - sale + _charge(sale, self.commission_rate)
                                     + _charge(sale, self.tax_rate), 2),
                "exit_fills": [],
            })
            return None

        if self.state in (StrategyState.LONG, StrategyState.EXIT):
            pos = self.current_position
            if (not _positive(open_price) or not isinstance(timestamp, str)
                    or bar_idx != self._last_close[0] + 1 or timestamp <= self._last_close[1]
                    or bar_idx <= pos["entry_bar"] or timestamp <= pos["entry_time"]):
                raise ValueError("Invalid opening event for held position")
            lower, _ = _opening_band(self._prior_close, timestamp, self.flags)
            if self.state == StrategyState.EXIT or open_price <= pos["stop_price"]:
                if open_price <= lower:
                    # A daily print at the floor cannot establish queue priority.
                    self.state = StrategyState.EXIT
                    pos["exit_reason"] = "locked_stop"
                    return None
                reason = pos.get("exit_reason", "stop_gap")
                return self._sell(bar_idx, timestamp, open_price, pos["position_size"], reason)
            if pos.pop("reduce_next", False):
                pos["stage1_taken"] = True
                half = pos["position_size"] // 2
                if half:
                    return self._sell(bar_idx, timestamp, open_price, half, "stage1_next_open")
        return None


# ==============================================================================
# 6. 事件驅動回測與逐日對帳 (Event-Driven Backtester & Metrics)
# ==============================================================================

@dataclass
class BacktestMetricsReport:
    """Daily marked equity and closed-position statistics. Undefined ratios stay null."""
    strategy_id: str
    symbol: str
    timeframe: str
    trade_count: int
    win_rate: Optional[float]
    average_win: Optional[float]
    average_loss: Optional[float]
    expectancy: Optional[float]
    profit_factor: Optional[float]
    max_drawdown_pct: float
    max_consecutive_losses: int
    turnover: float
    total_return_pct: float
    benchmark_buy_hold_return: float
    benchmark_ema50_return: float
    benchmark_macd_cross_return: float
    trades: List[Dict[str, Any]] = field(default_factory=list)
    equity_curve: List[Dict[str, Any]] = field(default_factory=list)
    open_position: Optional[Dict[str, Any]] = None
    pending_order: Optional[str] = None
    rejections: List[Dict[str, Any]] = field(default_factory=list)
    setup_events: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _history_issue(dates, opens, highs, lows, closes, volumes):
    from datetime import date

    columns = (opens, highs, lows, closes, volumes)
    if len(dates) != len(closes) or any(len(col) != len(dates) for col in columns):
        return "INVALID_HISTORY"
    previous = ""
    for day in dates:
        try:
            if date.fromisoformat(day).isoformat() != day or day <= previous:
                return "INVALID_HISTORY"
        except (TypeError, ValueError):
            return "INVALID_HISTORY"
        previous = day
    for o, h, low, c, v in zip(*columns):
        if (not all(_positive(x) for x in (o, h, low, c, v)) or int(v) != v
                or not low <= min(o, c) <= max(o, c) <= h):
            return "INVALID_BAR"
    return None


def _validate_test_calendar(dates):
    from datetime import date
    from core.forming_bar_fix import settled_session
    from core.trading_calendar import has_calendar_coverage, is_trading_day, next_trading_day

    cutoff = settled_session()
    previous = None
    for text in dates:
        day = date.fromisoformat(text)
        if (not has_calendar_coverage(day) or day > cutoff or not is_trading_day(day)
                or (previous is not None and next_trading_day(previous) != day)):
            raise ValueError(f"Missing or unsettled MACD evaluation session near {text}")
        previous = day


def _benchmark_return(dates, opens, closes, capital, model, decision):
    """Full-cash comparator. Submit at the close and value the unsold shares at the end."""
    shares = 0
    cash = capital
    for i in range(51, len(closes)):
        target = decision(i - 1)
        if target is None or bool(target) == bool(shares):
            continue
        lower, upper = _opening_band(closes[i - 1], dates[i], model.flags)
        if target and lower <= opens[i] < upper:
            price = ceil_to_tick(opens[i] * (1 + model.slippage_rate), **model.flags)
            shares = _affordable_quantity(cash, price, model.commission_rate)
            value = round(price * shares, 2)
            cash = round(cash - value - _charge(value, model.commission_rate), 2)
        elif not target and lower < opens[i] <= upper:
            price = floor_to_tick(opens[i] * (1 - model.slippage_rate), **model.flags)
            value = round(price * shares, 2)
            cash = round(cash + value - _charge(value, model.commission_rate) - _charge(value, model.tax_rate), 2)
            shares = 0
    return round((cash + shares * closes[-1] - capital) / capital * 100, 2)


class MACDEventDrivenBacktester:
    """
    嚴格事件驅動回測器 (規格書 12 ~ 13 節)。
    收盤確認後按次日開盤模擬進場，列出費稅、滑價及三組對照。
    """

    @staticmethod
    def run_backtest(
        dates: List[str],
        opens: List[float],
        highs: List[float],
        lows: List[float],
        closes: List[float],
        volumes: List[float],
        strategy_name: str = "strategy_a",
        initial_capital: float = 1_000_000.0,
        risk_per_trade: float = 0.005,
        slippage_rate: float = 0.0005,
        commission_rate: float = STATUTORY_COMMISSION_RATE,
        symbol: str = "BACKTEST",
    ) -> BacktestMetricsReport:
        n = len(closes)
        if not isinstance(strategy_name, str) or strategy_name not in (
            "strategy_a", "strategy_b", "strategy_c", "strategy_d", "strategy_e",
        ):
            raise ValueError("Unknown MACD rule")
        if not _positive(initial_capital) or round(initial_capital, 2) != initial_capital:
            raise ValueError("Invalid initial capital")
        initial_capital = float(initial_capital)
        if n < 60:
            raise ValueError("Insufficient MACD history")
        error = _history_issue(dates, opens, highs, lows, closes, volumes)
        if error:
            raise ValueError(error)
        _validate_test_calendar(dates[49:])

        macd, sig, hist = compute_standard_macd(closes)
        ema50 = ema_calc(closes, 50)
        atr = atr_rma_calc(highs, lows, closes, 14)
        k_line, _, _ = compute_kdj(highs, lows, closes)
        mid_b, up_b, _ = compute_bollinger_bands(closes)
        div_detector = CausalDivergenceDetector(k_window=3)

        fsm = MACDTradingStateMachine(
            symbol=symbol, strategy_id=strategy_name,
            risk_per_trade=risk_per_trade,
            slippage_rate=slippage_rate,
            commission_rate=commission_rate
        )

        equity_curve = []
        rejections = []
        setup_events = []
        vol_ma20 = sma_calc(volumes, 20)
        div_events = {}
        for i in range(10, n):
            event = div_detector.process_bar(i, lows, macd, hist)
            if event is not None:
                div_events[i] = event
            if i < 50:
                continue
            fsm.on_bar_open(i, dates[i], opens[i], round(initial_capital + fsm.cash_delta, 2))
            if fsm.last_rejection:
                rejections.append({"date": dates[i], "open": opens[i], "confirmation_time": dates[i - 1],
                                   "reason": fsm.last_rejection})

            is_candidate = False
            exit_cond = False

            if strategy_name == "strategy_a": # 順勢回檔
                is_candidate = MACDStrategyRules.evaluate_strategy_a_pullback(
                    i, closes, highs, lows, macd, hist, ema50
                )
                # A2 趨勢出場: close < EMA50 或 macd < 0
                if ema50[i] is not None and macd[i] is not None:
                    exit_cond = (closes[i] < ema50[i]) or (macd[i] < 0)

            elif strategy_name == "strategy_b": # 零軸突破
                is_candidate = MACDStrategyRules.evaluate_strategy_b_zero_cross(
                    i, closes, macd, hist, ema50
                )
                if ema50[i] is not None and macd[i] is not None:
                    exit_cond = (closes[i] < ema50[i]) or (macd[i] < 0)

            elif strategy_name == "strategy_c": # 底背離反轉
                is_candidate = MACDStrategyRules.evaluate_strategy_c_divergence(i, div_events)
                if ema50[i] is not None:
                    exit_cond = (closes[i] < ema50[i])

            elif strategy_name == "strategy_d": # MACD + KD 反彈
                is_candidate = MACDStrategyRules.evaluate_strategy_d_kd_reversal(
                    i, closes, hist, k_line
                )
                exit_cond = (hist[i] is not None and hist[i - 1] is not None and hist[i] < hist[i - 1])

            elif strategy_name == "strategy_e": # MACD + 布林
                is_candidate = MACDStrategyRules.evaluate_strategy_e_bollinger(
                    i, closes, macd, hist, mid_b, up_b
                )
                if mid_b[i] is not None:
                    exit_cond = (closes[i] < mid_b[i])

            previous_state = fsm.state
            candidate = fsm.on_bar_close(
                i, dates[i], opens[i], highs[i], lows[i], closes[i],
                volumes[i], atr[i], vol_ma20[i], is_candidate, exit_cond
            )

            # Record transitions at the time they became knowable. An active
            # candidate is a confirmed setup, not evidence of an opening fill.
            if candidate and (previous_state == StrategyState.FLAT or (
                    previous_state == StrategyState.SIGNAL_PENDING and candidate.status != "pending")):
                setup_events.append({
                    "date": dates[i], "key_date": candidate.signal_time,
                    "event": "confirmed" if candidate.status == "active" else candidate.status,
                    "key_high": candidate.key_high, "key_low": candidate.key_low,
                    "stop": candidate.stop_price, "close": closes[i],
                    "volume": volumes[i], "volume_ma20": vol_ma20[i],
                })

            # Posting a stop at the close and an exit at the open both change
            # the same cash account. A pending buy has no inventory or value.
            pos = fsm.current_position
            shares = pos.get("position_size", 0)
            cash = round(initial_capital + fsm.cash_delta, 2)
            mark = round(closes[i] * shares, 2)
            equity_curve.append({
                "date": dates[i], "cash": cash, "shares": shares, "market_value": mark,
                "paid_costs": fsm.paid_costs, "total_equity": round(cash + mark, 2),
            })

        trades = fsm.trade_history
        trade_count = len(trades)
        wins = [t.pnl for t in trades if t.pnl > 0]
        losses = [-t.pnl for t in trades if t.pnl < 0]
        peak = initial_capital
        max_dd = 0.0
        for row in equity_curve:
            peak = max(peak, row["total_equity"])
            max_dd = max(max_dd, 1 - row["total_equity"] / peak)
        worst_streak = streak = 0
        for trade in trades:
            streak = streak + 1 if trade.pnl < 0 else 0
            worst_streak = max(worst_streak, streak)

        def ema_target(i):
            return None if closes[i] == ema50[i] else closes[i] > ema50[i]

        def macd_target(i):
            if macd[i - 1] <= sig[i - 1] and macd[i] > sig[i]:
                return True
            if macd[i - 1] >= sig[i - 1] and macd[i] < sig[i]:
                return False
            return None

        def benchmark(target):
            return _benchmark_return(dates, opens, closes, initial_capital, fsm, target)

        pending = None
        if pos.get("pending_fill"):
            pending = "BUY"
        elif fsm.state == StrategyState.EXIT:
            pending = "EXIT"
        elif pos.get("reduce_next"):
            pending = "REDUCE"

        return BacktestMetricsReport(
            strategy_id=strategy_name, symbol=symbol, timeframe="1d", trade_count=trade_count,
            win_rate=round(len(wins) / trade_count * 100, 2) if trade_count else None,
            average_win=round(sum(wins) / len(wins), 2) if wins else None,
            average_loss=round(sum(losses) / len(losses), 2) if losses else None,
            expectancy=round(sum(t.pnl for t in trades) / trade_count, 2) if trades else None,
            profit_factor=round(sum(wins) / sum(losses), 2) if losses else None,
            max_drawdown_pct=round(max_dd * 100, 2), max_consecutive_losses=worst_streak,
            turnover=round(fsm.traded_value / initial_capital, 8),
            total_return_pct=round((equity_curve[-1]["total_equity"] / initial_capital - 1) * 100, 2),
            benchmark_buy_hold_return=benchmark(lambda i: True),
            benchmark_ema50_return=benchmark(ema_target),
            benchmark_macd_cross_return=benchmark(macd_target),
            trades=[asdict(t) for t in trades], equity_curve=equity_curve,
            open_position=pos if shares else None, pending_order=pending, rejections=rejections,
            setup_events=setup_events,
        )


# ==============================================================================
# 7. 統一整合外觀介面 (Unified Engine Facade)
# ==============================================================================

class MACDStrategyEngine:
    """
    對外暴露之統一外觀介面。
    供 tradeplan.py, scanner.py, decision_card_builder.py, unified_engine.py 調用。
    """

    @staticmethod
    def scan_symbol(
        dates: List[str],
        opens: List[float],
        highs: List[float],
        lows: List[float],
        closes: List[float],
        volumes: List[float],
        lookback_bars: int = 10
    ) -> Dict[str, Any]:
        """
        掃描單一標的最新狀態，評估五大策略是否有當前有效訊號或剛觸發關鍵突破。
        """
        n = len(closes)
        if n < 50:
            return {"status": "INSUFFICIENT_DATA", "signals": []}

        error = _history_issue(dates, opens, highs, lows, closes, volumes)
        if error:
            return {"status": error, "signals": []}

        macd, sig, hist = compute_standard_macd(closes)
        ema50 = ema_calc(closes, 50)
        atr = atr_rma_calc(highs, lows, closes, 14)
        k_line, _, _ = compute_kdj(highs, lows, closes)
        mid_b, up_b, _ = compute_bollinger_bands(closes)
        vol_ma20 = sma_calc(volumes, 20)

        # 預先計算因果底背離事件 (策略 C)
        div_detector = CausalDivergenceDetector(k_window=3)
        div_events: Dict[int, Any] = {}
        for i in range(10, n):
            ev = div_detector.process_bar(i, lows, macd, hist)
            if ev:
                div_events[i] = ev

        def eval_strats(bar_idx: int) -> List[str]:
            matched = []
            if MACDStrategyRules.evaluate_strategy_a_pullback(
                bar_idx, closes, highs, lows, macd, hist, ema50, lookback_bars
            ):
                matched.append("MACD_PULLBACK_V1")
            if MACDStrategyRules.evaluate_strategy_b_zero_cross(
                bar_idx, closes, macd, hist, ema50
            ):
                matched.append("MACD_ZERO_CROSS_V1")
            if MACDStrategyRules.evaluate_strategy_c_divergence(
                bar_idx, div_events, lookback_bars=3
            ):
                matched.append("MACD_DIVERGENCE_V1")
            if MACDStrategyRules.evaluate_strategy_d_kd_reversal(
                bar_idx, closes, hist, k_line
            ):
                matched.append("MACD_KD_REVERSAL_V1")
            if MACDStrategyRules.evaluate_strategy_e_bollinger(
                bar_idx, closes, macd, hist, mid_b, up_b
            ):
                matched.append("MACD_BOLLINGER_V1")
            return matched

        curr_i = n - 1
        curr_atr = atr[curr_i]
        if curr_atr is None or not math.isfinite(curr_atr) or curr_atr <= 0:
            return {"status": "NO_MEASURED_ATR", "signals": []}

        # A fresh match cannot move an existing breakout threshold. Observe
        # the five closes *after* its key bar. LONG reports confirmation on
        # this session only, never ownership of shares or a simulated fill.
        active_status = "FLAT"
        cand_strats: List[str] = []
        cand_age = 0
        key_index: Optional[int] = None
        for b in range(49, n):
            if active_status == "LONG":
                active_status = "FLAT"
            if active_status == "SIGNAL_PENDING" and key_index is not None:
                cand_age = b - key_index
                if closes[b] < lows[key_index]:
                    active_status = "FLAT"
                elif closes[b] > highs[key_index]:
                    mean = vol_ma20[b]
                    active_status = ("LONG" if mean is not None and mean > 0
                                     and volumes[b] >= 1.2 * mean else "FLAT")
                elif cand_age >= 5:
                    active_status = "FLAT"
                continue

            matches = eval_strats(b)
            if not matches:
                continue
            b_atr = atr[b]
            if b_atr is None or not math.isfinite(b_atr) or b_atr <= 0:
                continue
            cand_stop_price = round(lows[b] - b_atr, 2)
            if not 0 < cand_stop_price < lows[b]:
                continue
            key_index = b
            cand_strats = matches
            active_status = "SIGNAL_PENDING"
            cand_age = 0

        if active_status in ("SIGNAL_PENDING", "LONG") and key_index is not None:
            key_high = highs[key_index]
            key_low = lows[key_index]
            stop_price = round(key_low - atr[key_index], 2)
            matched_strategies = cand_strats
            age = cand_age
        else:
            key_high = highs[curr_i]
            key_low = lows[curr_i]
            stop_price = round(key_low - (curr_atr * 1.0), 2)
            matched_strategies = []
            age = 0

        entry_trigger = round(key_high, 2)
        r_unit = entry_trigger - stop_price
        tp1_1_5r = round(entry_trigger + 1.5 * r_unit, 2)
        tp2_2_5r = round(entry_trigger + 2.5 * r_unit, 2)

        inv_cond = f"若收盤跌破關鍵K低點 {round(key_low, 2)} 或逾 5 根未突破，立即作廢。"
        hint = (
            f"收盤突破關鍵K高點 {entry_trigger} 且成交量達 1.2x MA20 成立多頭進場；"
            f"若收盤跌破 {round(key_low, 2)} 立即失效作廢。"
            if active_status == "SIGNAL_PENDING"
            else ("收盤價與成交量已確認突破，尚未模擬成交" if active_status == "LONG" else "常態運行，等待信號")
        )

        return {
            "symbol_status": active_status,
            "as_of_date": dates[curr_i],
            "key_date": dates[key_index] if matched_strategies else None,
            "volume_ratio": volumes[curr_i] / vol_ma20[curr_i] if vol_ma20[curr_i] else None,
            "active_strategies": matched_strategies,
            "key_high": round(key_high, 2),
            "key_low": round(key_low, 2),
            "entry_trigger": entry_trigger,
            "stop_price": stop_price,
            "atr": round(curr_atr, 2),
            "key_atr": round(atr[key_index], 2) if matched_strategies else None,
            "current_close": round(closes[curr_i], 2),
            "age": age,
            "max_age": 5,
            "tp1_1_5r": tp1_1_5r,
            "tp2_2_5r": tp2_2_5r,
            "invalidation_condition": inv_cond,
            "confirmation_hint": hint,
            "macd": round(macd[curr_i] or 0.0, 3),
            "signal": round(sig[curr_i] or 0.0, 3),
            "histogram": round(hist[curr_i] or 0.0, 3),
            "ema50": round(ema50[curr_i] or 0.0, 2)
        }
