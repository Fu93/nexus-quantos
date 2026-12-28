# -*- coding: utf-8 -*-
"""
core/regime_sizing_engine.py
Taiwan Stock Market Regime Detection & Volatility-Adaptive Sizing Engine

Apply a market-dependent risk ceiling to new simulated positions.
A zero ceiling is a strategy rule. It says nothing about exchange trading hours.
"""

import json
import logging
import math
import os
import time
from typing import Dict, Any, List, Optional, Tuple
from dataclasses import dataclass
from datetime import date
#: 單一標的名目部位上限（佔帳戶權益比例）。
#: 2026-10-12 SSOT: 改由單一事實來源取用 (與 risk_control.py 同一常數), 不再本地硬編 0.20
#:   —— 兩處漂移時, 風險預算反推的股數會產生超出上限的單一名目曝險。
from core.market_beta import directional_beta, finite, fit_returns, paired_closes
from core.trading_constants import MAX_SINGLE_POSITION_PCT

logger = logging.getLogger("regime_sizing_engine")


class SizingInputUnavailable(ValueError):
    """Beta / R² 無法由真實序列測得時的明確狀態。

    2026-10-21 (靜默失效 BUILD): 舊碼在這條路徑上回傳 beta=1.0 / r_squared=0.5，
    以及各口避險建議。那些數字不是「保守預設」，而是憑空的市場曝險：
    避險口數 = 部位 x beta x 避險率，beta 造出來的，口數就是造出來的。
    reason 為 machine-readable 代碼，呼叫端必須轉成 DATA_UNAVAILABLE 並自行決定
    「不避險」或「人工介入」，不得當成 beta=1.0 繼續算下去。
    """

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)

# 2026-10-12 修復(P0, 深度審計): TWII_index.json 的預設路徑原本是 cwd 相對
#   ("data/tw_cache/TWII_index.json") —— 只要行程不是在 repo 根目錄啟動, os.path.exists
#   就會失敗 → _twii_data={} → detect_regime 落入「資料不足」分支。故一律錨定 repo 根。
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_TWII_PATH = os.path.join(_BASE_DIR, "data", "tw_cache", "TWII_index.json")
#: 判定體制所需的最少 TWII 根數 (需 ma60 再加緩衝)
MIN_TWII_BARS = 65
#: 「未知體制」的部位乘數。未知 ≠ 無風險(不得用 1.0 滿倉), 也 ≠ 必然崩盤(不直接熔斷),
#:   故取防禦級 1/3。此為政策值: 若要改成完全停手請設 0.0 (並同步 is_circuit_breaker)。
UNKNOWN_REGIME_RISK_MULTIPLIER = 0.33
#: 自癒節流 (秒): 序列缺失時最多每 15 分鐘嘗試一次線上重抓, 避免熱路徑反覆打網路
TWII_HEAL_MIN_INTERVAL = 900.0
_TWII_HEAL_STATE = {"ts": 0.0}

@dataclass
class MarketRegimeState:
    as_of_date: str
    twii_close: Optional[float]
    twii_ma20: Optional[float]
    twii_ma60: Optional[float]
    twii_atr20: Optional[float]
    atr_percentile: Optional[float]
    regime_name: str          # "BULL_EXPANSION", "BULL_NORMAL", "RANGE_CHOP", "DEFENSIVE_CORRECTION", "PANIC_MELTDOWN"
    risk_multiplier: float    # 1.0 (Full), 0.66 (Moderate), 0.33 (Defensive), 0.0 (Circuit Breaker)
    is_circuit_breaker: bool
    rationale: str
    pause: Optional[dict] = None

@dataclass
class PositionSizeResult:
    symbol: str
    regime_name: str
    base_risk_pct: float      # e.g. 1.0%
    effective_risk_pct: float # e.g. 0.33%
    max_loss_twd: float
    entry_price: float
    stop_loss_price: float
    risk_per_share: float
    recommended_shares: int
    recommended_lots: int     # 1 lot = 1,000 shares
    odd_shares: int
    total_capital_twd: float
    capital_allocation_pct: float
    tail_risk_level: str = "NORMAL"
    cvar_multiplier: float = 1.0
    event_risk_multiplier: float = 1.0

def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _pause(as_of, close, ma20, ma60, rank):
    """Retain pre-rounding inputs. Either threshold can pause a below-MA20 session."""
    if not (all(_positive(x) for x in (close, ma20, ma60))
            and type(rank) in (int, float) and 0 <= rank <= 100 and close < ma20):
        return None
    deep, volatile = close < ma60 * .96, rank > 92.
    if not (deep or volatile) or not math.isfinite((close / ma60 - 1) * 100.):
        return None
    return {
        "as_of": as_of, "close": close, "ma20": ma20, "ma60": ma60, "atr_percentile": rank,
        "distance_pct": (close / ma60 - 1) * 100., "deep": deep, "volatile": volatile,
    }


def verified_pause(raw):
    """Expose only a dated, reproducible explanation of an actual paper veto."""
    from core.decision_policy import MARKET_PAUSE

    info = raw.get("market_pause")
    day, plan = raw.get("data_date"), raw.get("plan")
    if (not isinstance(info, dict) or not isinstance(plan, dict)
            or plan.get("entry_allowed") is not False or not isinstance(plan.get("reasons"), list)
            or MARKET_PAUSE not in plan["reasons"] or not isinstance(day, str)
            or info.get("as_of") != day or plan.get("as_of") != day):
        return None
    try:
        if date.fromisoformat(day).isoformat() != day:
            return None
        return _pause(day, info.get("close"), info.get("ma20"), info.get("ma60"), info.get("atr_percentile"))
    except (ValueError, OverflowError):
        return None


def pause_explanation(pause):
    if not pause:
        return ""
    triggers = []
    if pause["deep"]:
        gap = abs(pause["distance_pct"])
        text = f"{gap:.2f}%（門檻 > 4%）" if round(gap, 2) > 4 else "超過 4%"
        triggers.append(f"較 60 日均線 {pause['ma60']:,.2f} 低 {text}")
    if pause["volatile"]:
        rank = pause["atr_percentile"]
        text = f"{rank:.2f}（門檻 > 92）" if round(rank, 2) > 92 else "高於 92"
        triggers.append(f"20 日 ATR 百分位 {text}")
    return (f"加權指數 {pause['close']:,.2f} 低於 20 日均線 {pause['ma20']:,.2f}，"
            + "，".join(triggers) + "。")


def _unknown_state(as_of_date, reason):
    return MarketRegimeState(
        as_of_date=as_of_date or "UNKNOWN", twii_close=None, twii_ma20=None, twii_ma60=None,
        twii_atr20=None, atr_percentile=None, regime_name="UNKNOWN_REGIME",
        risk_multiplier=UNKNOWN_REGIME_RISK_MULTIPLIER,
        is_circuit_breaker=False, rationale=reason,
    )


def _index_path(path=None):
    """The seeder can run from a checkout while its private workspace lives elsewhere."""
    if path is not None:
        return os.fspath(path)
    if os.getenv("QUANTOS_FROZEN_DEMO") == "1":
        root = os.environ.get("QUANT_HOME", "")
        if not root or not os.path.isdir(root):
            raise SizingInputUnavailable("INVALID_DEMO_WORKSPACE")
        return os.path.join(os.path.abspath(root), "data", "tw_cache", "TWII_index.json")
    return DEFAULT_TWII_PATH


class RegimeSizingEngine:
    """Market Regime & Volatility-Adaptive Capital Allocator"""

    def __init__(self, twii_path: Optional[str] = None, allow_network_heal: bool = True):
        self.twii_path = _index_path(twii_path)
        self._demo_index = twii_path is None and os.getenv("QUANTOS_FROZEN_DEMO") == "1"
        self.allow_network_heal = (allow_network_heal and os.getenv("QUANTOS_FROZEN_DEMO") != "1"
                                   and os.getenv("QUANTOS_OFFLINE") != "1")
        self._twii_data = None

    def load_twii(self):
        try:
            if os.path.exists(self.twii_path):
                with open(self.twii_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self._twii_data = data if isinstance(data, dict) else {}
            else:
                self._twii_data = {}
        except Exception as e:
            # 讀不到/壞檔不得靜默變空 — 先留痕再降級
            logger.warning("TWII 快取讀取失敗 (%s): %s", self.twii_path, e)
            self._twii_data = {}

    def _twii_bar_count(self) -> int:
        c = (self._twii_data or {}).get("c") or []
        return sum(1 for x in c if _positive(x)) if isinstance(c, list) else 0

    def ensure_twii_history(self) -> bool:
        """序列不足時核對五個月證交所指數四價與全市場成交股數，成功則重新載入。

        重用 core.market_data_sync.MarketDataSync._heal_twii_index() —— 同一份權威抓取
        與原子寫入, 不另寫第二套抓取邏輯。回傳是否已具備可用序列。
        """
        if self._twii_bar_count() >= MIN_TWII_BARS:
            return True
        if not self.allow_network_heal:
            logger.warning("TWII 歷史不足 (%d 根) 且已停用線上自癒", self._twii_bar_count())
            return False
        now = time.time()
        if now - _TWII_HEAL_STATE["ts"] < TWII_HEAL_MIN_INTERVAL:
            return False                     # 節流: 近期已嘗試過, 不再打網路
        _TWII_HEAL_STATE["ts"] = now
        try:
            from core.market_data_sync import MarketDataSync
            ok = bool(MarketDataSync()._heal_twii_index())
        except Exception as e:
            logger.warning("TWII 線上自癒失敗: %s", e)
            return False
        if ok:
            self.load_twii()
        bars = self._twii_bar_count()
        if bars < MIN_TWII_BARS:
            logger.warning("TWII 自癒後仍不足 (%d 根)", bars)
        return bars >= MIN_TWII_BARS

    def detect_regime(self, as_of_date: Optional[str] = None) -> MarketRegimeState:
        """
        Evaluate TWII trend and ATR volatility regime.
        """
        if self._twii_data is None:
            self.load_twii()

        # 2026-10-12 修復(P0, 深度審計): 序列不足時先「自癒」(線上重抓 ^TWII 歷史),
        #   補到才照常判定; 真的補不到才降級 —— 且降級必須是縮手, 不是滿倉。
        if self._demo_index and not self._twii_data and not os.path.exists(self.twii_path):
            return _unknown_state(as_of_date, "歷史示範缺少加權指數每日高低價，無法計算 ATR 與市場體制")
        if self._twii_bar_count() < MIN_TWII_BARS:
            self.ensure_twii_history()

        # Filter on the requested date *before* the minimum history test. A
        # later observation cannot complete an earlier 60-day moving average.
        try:
            cutoff = date.fromisoformat(str(as_of_date)).isoformat() if as_of_date is not None else None
        except ValueError:
            return _unknown_state(None, "TWII 評估日期無效")
        series = [self._twii_data.get(k) for k in ("dates", "c", "h", "l")]
        if not all(isinstance(s, list) for s in series) or len({len(s) for s in series}) != 1:
            return _unknown_state(cutoff, "TWII 日期與收高低價缺失或長度不符")
        dates, c, h, l = series
        try:
            dates = [date.fromisoformat(str(day)).isoformat() for day in dates]
        except ValueError:
            return _unknown_state(cutoff, "TWII 日期格式錯誤")
        if any(a >= b for a, b in zip(dates, dates[1:])):
            return _unknown_state(cutoff, "TWII 日期重複或不遞增")
        end = len(dates) if cutoff is None else sum(day <= cutoff for day in dates)
        if end < MIN_TWII_BARS:
            return _unknown_state(cutoff, f"TWII 評估日以前的歷史不足 ({end} < {MIN_TWII_BARS})")

        # Only the last 250 true ranges and the first preceding close are used.
        start = max(0, end - 251)
        dates, c, h, l = (s[start:end] for s in (dates, c, h, l))
        if not all(_positive(close) and _positive(high) and _positive(low) and low <= close <= high
                   for close, high, low in zip(c, h, l)):
            return _unknown_state(cutoff, "TWII 收高低價無效")
        target_idx = len(dates) - 1
        curr_c = c[target_idx]
        eval_d = dates[target_idx]

        # Moving Averages
        sub_c20 = c[max(0, target_idx - 20 + 1) : target_idx + 1]
        ma20 = sum(sub_c20) / float(len(sub_c20)) if sub_c20 else curr_c
        sub_c60 = c[max(0, target_idx - 60 + 1) : target_idx + 1]
        ma60 = sum(sub_c60) / float(len(sub_c60)) if sub_c60 else curr_c

        # ATR 20
        tr_list = []
        for i in range(1, target_idx + 1):
            tr = max(h[i] - l[i], abs(h[i] - c[i-1]), abs(l[i] - c[i-1]))
            tr_list.append(tr)

        curr_atr20 = sum(tr_list[-20:]) / 20.0 if len(tr_list) >= 20 else (h[target_idx] - l[target_idx])

        # Historical ATR 20 percentile (over past 250 bars)
        lookback_tr = tr_list[max(0, len(tr_list)-250):]
        historical_atr20s = []
        for i in range(20, len(lookback_tr)):
            historical_atr20s.append(sum(lookback_tr[i-20:i]) / 20.0)

        if historical_atr20s:
            rank = sum(1 for x in historical_atr20s if x <= curr_atr20)
            atr_pctile = (rank / len(historical_atr20s)) * 100.0
        else:
            atr_pctile = 50.0

        pause = _pause(eval_d, curr_c, ma20, ma60, atr_pctile)
        # Regime Decision Logic
        if curr_c > ma20 and ma20 > ma60 and atr_pctile < 70.0:
            regime = "BULL_EXPANSION"
            mult = 1.0
            cb = False
            desc = f"大盤多頭排列 (C>{ma20:.0f}>{ma60:.0f}) 且波動平穩 (ATR {atr_pctile:.1f}%)，全速進攻。"
        elif curr_c > ma20:
            regime = "BULL_NORMAL"
            mult = 1.0
            cb = False
            desc = f"大盤守於 20MA 之上，維持標準 1.0% 風險部位。"
        elif curr_c < ma20 and (curr_c < ma60 or atr_pctile > 80.0):
            if pause:
                regime = "PANIC_MELTDOWN"
                mult = 0.0
                cb = True
                desc = pause_explanation(pause) + "策略暫停新增模擬部位。"
            else:
                regime = "DEFENSIVE_CORRECTION"
                mult = 0.33
                cb = False
                desc = f"大盤跌破月線進入修正期 (ATR {atr_pctile:.1f}%)，啟動減震模式，部位降額至 0.33%。"
        else:
            regime = "RANGE_CHOP"
            mult = 0.66
            cb = False
            desc = f"大盤處於均線糾結震盪帶 (20MA~60MA)，部位調降至 0.66% 審慎操作。"

        return MarketRegimeState(
            as_of_date=eval_d,
            twii_close=round(curr_c, 2),
            twii_ma20=round(ma20, 2),
            twii_ma60=round(ma60, 2),
            twii_atr20=round(curr_atr20, 2),
            atr_percentile=round(atr_pctile, 1),
            regime_name=regime,
            risk_multiplier=mult,
            is_circuit_breaker=cb,
            rationale=desc, pause=pause,
        )

    def calculate_position_size(
        self,
        symbol: str,
        account_equity: float,
        entry_price: float,
        stop_loss_price: float,
        base_risk_pct: float = 1.0,
        as_of_date: Optional[str] = None,
        asset_returns: Optional[List[float]] = None,
        is_event_imminent: bool = False,
        **kwargs
    ) -> PositionSizeResult:
        """
        Dynamically calculates legal discrete share quantity based on regime multiplier,
        CVaR tail risk, and binary event risk.
        """
        if not all(_positive(x) for x in (account_equity, entry_price, stop_loss_price)) or (
            type(base_risk_pct) not in (int, float) or not math.isfinite(base_risk_pct)
            or not 0 <= base_risk_pct <= 100
        ):
            raise SizingInputUnavailable("INVALID_SIZING_INPUT")
        if asset_returns is not None and not all(
            type(r) in (int, float) and math.isfinite(r) and r >= -1 for r in asset_returns
        ):
            raise SizingInputUnavailable("INVALID_RETURN_HISTORY")
        regime_state = self.detect_regime(as_of_date)

        # Tail risk evaluation via CVaR
        tail_risk_level = "NORMAL"
        cvar_mult = 1.0
        if asset_returns and len(asset_returns) >= 10:
            sorted_rets = sorted(asset_returns)
            cutoff_k = max(1, int(len(sorted_rets) * 0.05))
            cvar_loss = -sum(sorted_rets[:cutoff_k]) / cutoff_k
            if cvar_loss >= 0.08:
                tail_risk_level = "EXTREME"
                cvar_mult = 0.40
            elif cvar_loss >= 0.05:
                tail_risk_level = "ELEVATED"
                cvar_mult = 0.50
            else:
                tail_risk_level = "NORMAL"
                cvar_mult = 1.0

        # Binary event risk halving
        event_mult = 0.5 if is_event_imminent else 1.0

        eff_risk_pct = base_risk_pct * regime_state.risk_multiplier * cvar_mult * event_mult

        if (stop_loss_price >= entry_price or regime_state.regime_name == "UNKNOWN_REGIME"
                or regime_state.is_circuit_breaker):
            return PositionSizeResult(
                symbol=symbol,
                regime_name=regime_state.regime_name,
                base_risk_pct=base_risk_pct,
                effective_risk_pct=0.0,
                max_loss_twd=0.0,
                entry_price=entry_price,
                stop_loss_price=stop_loss_price,
                risk_per_share=0.0,
                recommended_shares=0,
                recommended_lots=0,
                odd_shares=0,
                total_capital_twd=0.0,
                capital_allocation_pct=0.0,
                tail_risk_level=tail_risk_level,
                cvar_multiplier=cvar_mult,
                event_risk_multiplier=event_mult
            )

        risk_per_share = entry_price - stop_loss_price
        max_loss_twd = account_equity * (eff_risk_pct / 100.0)

        if regime_state.is_circuit_breaker or eff_risk_pct <= 0:
            shares = 0
        else:
            shares = int(math.floor(max_loss_twd / risk_per_share))

        # 2026-10-11 修復(P1-6, 深度審計): 舊碼僅以「風險預算/每股風險」反推股數，
        #   capital_allocation_pct 只計算、從不強制 → 停損越窄部位越爆。
        #   實測 equity=1,000,000 / entry=100 / stop=99 / base_risk_pct=1.0 時
        #   shares=10,000 → capital=1,000,000 = 權益 100%，為 20% 硬上限的 5 倍。
        #   補上單一標的 20% 名目上限鉗制(與 core/risk_control.py:340 口徑一致)。
        if account_equity > 0 and entry_price > 0:
            max_shares_by_cap = int(math.floor(account_equity * MAX_SINGLE_POSITION_PCT / entry_price))
            shares = min(shares, max(0, max_shares_by_cap))

        lots = shares // 1000
        odd_shares = shares % 1000
        capital = shares * entry_price
        alloc_pct = (capital / account_equity * 100.0) if account_equity > 0 else 0.0

        return PositionSizeResult(
            symbol=symbol,
            regime_name=regime_state.regime_name,
            base_risk_pct=base_risk_pct,
            effective_risk_pct=round(eff_risk_pct, 2),
            max_loss_twd=round(max_loss_twd, 0),
            entry_price=entry_price,
            stop_loss_price=stop_loss_price,
            risk_per_share=round(risk_per_share, 2),
            recommended_shares=shares,
            recommended_lots=lots,
            odd_shares=odd_shares,
            total_capital_twd=round(capital, 0),
            capital_allocation_pct=round(alloc_pct, 2),
            tail_risk_level=tail_risk_level,
            cvar_multiplier=cvar_mult,
            event_risk_multiplier=event_mult
        )

    @staticmethod
    def calculate_fractional_kelly_multiplier(
        confidence_score: float,
        empirical_win_rate: Optional[float] = None,
        empirical_rr: Optional[float] = None,
        fraction: float = 0.5
    ) -> Dict[str, Any]:
        """Return a fractional Kelly scenario only for supplied outcome statistics.

        Keep the score parameter for callers on earlier versions. A score carries
        no probability calibration. A missing observation cannot imply an edge.
        Win rates may be supplied as fractions in [0, 1] or percentages in (1, 100].
        """
        if empirical_win_rate is None or empirical_rr is None:
            return {
                "status": "DATA_UNAVAILABLE", "win_rate_prior": None, "payoff_ratio_prior": None,
                "edge": None, "full_kelly": None, "half_kelly": None,
                "kelly_risk_multiplier": None, "label": "缺少實測勝率或盈虧比，未套用 Kelly",
            }
        if (any(type(x) not in (int, float) or not math.isfinite(x)
                for x in (empirical_win_rate, empirical_rr, fraction))
                or not 0 <= empirical_win_rate <= 100 or empirical_rr <= 0 or not 0 <= fraction <= 1):
            raise ValueError("Kelly requires a valid win rate, positive payoff and fraction in [0, 1]")
        p = empirical_win_rate / 100.0 if empirical_win_rate > 1.0 else empirical_win_rate
        b = empirical_rr
        edge = p * b - (1.0 - p)
        if edge <= 0:
            full_kelly = 0.0
            kelly_mult = 0.0
        else:
            full_kelly = edge / b
            kelly_mult = full_kelly * fraction

        # Standardize multiplier: 0.15 half-kelly maps to 1.0x baseline
        norm_mult = max(0.0, min(1.5, round(kelly_mult / 0.15, 2)))
        return {
            'status': 'MEASURED',
            'fraction': fraction,
            'win_rate_prior': p,
            'payoff_ratio_prior': b,
            'edge': round(edge, 3),
            'full_kelly': round(full_kelly, 3),
            'half_kelly': round(kelly_mult, 3),
            'kelly_risk_multiplier': norm_mult,
            'label': f"Kelly({norm_mult:.2f}x [p={p*100:.0f}%, b={b:.1f}:1])"
        }

    @staticmethod
    def calculate_stock_beta_and_hedge(
        stock_closes: List[float],
        twii_closes: Optional[List[float]] = None,
        position_value_twd: float = 1_000_000.0,
        twii_path: Optional[str] = None,
        regime_name: str = "BULL_NORMAL",
        stock_dates: Optional[List[str]] = None,
        twii_dates: Optional[List[str]] = None,
        as_of_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        資深操盤手/自營部專用：個股 Beta 係數拆解、純 Alpha 提取與台指期動態宏觀避險口數精算
        --------------------------------------------------------------------------------
        1. 滾動計算個股與大盤加權指數 (TWII) 收益率之共變異數與變異數，得出 Beta 係數
        2. 剝離個股殘差 Alpha (年化超額收益率)
        3. 依據大盤體制計算動態對沖避險期貨合約口數 (TXF 大台、MTX 小台、微台)

        2026-10-21 (靜默失效 BUILD): 任何輸入不足以測出 beta / r² 的情況一律拋出
        SizingInputUnavailable，不再回傳 beta=1.0 / r_squared=0.5。舊行為讓一張
        「Beta 1.00、期指對沖 0 口」的卡看起來像量測結果，實際上是資料缺口。
        """
        if not finite(position_value_twd) or position_value_twd < 0:
            raise SizingInputUnavailable("INVALID_POSITION_VALUE")
        if twii_closes is None:
            twii_path = _index_path(twii_path)
            if not os.path.isabs(twii_path):
                twii_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), twii_path)
            try:
                with open(twii_path, "r", encoding="utf-8") as stream:
                    data = json.load(stream)
                twii_closes = data.get("c")
                twii_dates = data.get("dates")
            except (OSError, ValueError, AttributeError) as exc:
                raise SizingInputUnavailable("INSUFFICIENT_ALIGNED_OBSERVATIONS", "Missing index history") from exc
        try:
            s_sub, m_sub, dates = paired_closes(
                stock_closes, twii_closes, asset_dates=stock_dates, benchmark_dates=twii_dates, through=as_of_date,
            )
            r_s = [b / a - 1. for a, b in zip(s_sub, s_sub[1:])]
            r_m = [b / a - 1. for a, b in zip(m_sub, m_sub[1:])]
            fit = fit_returns(r_s, r_m, require_variance=True)
            beta_down_raw, beta_down_status, down_n = directional_beta(r_s, r_m, downside=True)
            beta_up_raw, beta_up_status, up_n = directional_beta(r_s, r_m, downside=False)
        except (ValueError, TypeError, OverflowError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) and str(exc).isupper() else "INVALID_BETA_HISTORY"
            raise SizingInputUnavailable(reason, "Require paired asset and market closes") from exc

        # The sizing cap is a policy, independent of the measured slope and intercept.
        def sizing_beta(raw, cap):
            if raw is None:
                return None
            return round(raw, 2) if raw <= 0 else max(0.05, min(cap, round(raw, 2)))

        beta_raw = fit.beta
        beta = sizing_beta(beta_raw, 3.50)
        beta_down = sizing_beta(beta_down_raw, 4.00)
        beta_up = sizing_beta(beta_up_raw, 4.00)
        r2 = round(fit.r_squared, 4)
        alpha_ann = round(fit.intercept * 252.0 * 100.0, 1)
        twii_curr = m_sub[-1]
        if "PANIC" in regime_name:
            hedge_ratio = 1.00  # 100% 全面避險
            # 下行 Beta 只有在真的測得（>=5 個下跌日且變異不為零）時才能進 max()。
            # 舊碼在樣本不足時以整體 beta 填回，讀者無法分辨「量到的」與「填的」。
            effective_beta = max(beta, beta_down) if beta_down is not None else beta
            effective_beta_source = (
                "MAX_OF_OVERALL_AND_DOWNSIDE_BETA" if beta_down is not None
                else f"OVERALL_BETA_ONLY ({beta_down_status})"
            )
            regime_desc = (
                f"崩盤恐慌熔斷 (採下行Beta {effective_beta:.2f})" if beta_down is not None
                else f"崩盤恐慌熔斷 (下行Beta 不可得，採整體Beta {effective_beta:.2f})"
            )
        elif "DEFENSIVE" in regime_name:
            hedge_ratio = 0.80  # 80% 高強度避險
            effective_beta = max(beta, beta_down) if beta_down is not None else beta
            effective_beta_source = (
                "MAX_OF_OVERALL_AND_DOWNSIDE_BETA" if beta_down is not None
                else f"OVERALL_BETA_ONLY ({beta_down_status})"
            )
            regime_desc = (
                f"弱勢防守修正 (採下行Beta {effective_beta:.2f})" if beta_down is not None
                else f"弱勢防守修正 (下行Beta 不可得，採整體Beta {effective_beta:.2f})"
            )
        elif "RANGE" in regime_name:
            hedge_ratio = 0.50  # 50% 震盪中性避險
            effective_beta = beta
            effective_beta_source = "OVERALL_BETA"
            regime_desc = "震盪糾結盤"
        else:
            effective_beta = beta
            effective_beta_source = "OVERALL_BETA"
            if beta > 1.35:
                hedge_ratio = 0.20  # 高 Beta 標的預防性微幅避險
                regime_desc = "多頭高Beta適度對沖"
            else:
                hedge_ratio = 0.00  # 多頭順風無須避險
                regime_desc = "多頭擴張順風"

        # 針對當前 position_value_twd 計算 (以 effective_beta 計算真實避險曝險)
        hedge_available = regime_name in {
            "PANIC_MELTDOWN", "DEFENSIVE_CORRECTION", "RANGE_CHOP", "BULL_NORMAL", "BULL_EXPANSION",
        }
        if not hedge_available or effective_beta <= 0:
            hedge_ratio = 0.
        hedge_exp = position_value_twd * max(0., effective_beta) * hedge_ratio
        if not finite(hedge_exp):
            raise SizingInputUnavailable("INVALID_HEDGE_EXPOSURE")
        txf_val = twii_curr * 200.0
        mtx_val = twii_curr * 50.0
        micro_val = twii_curr * 10.0

        txf_cnt = int(round(hedge_exp / txf_val))
        mtx_cnt = int(round(hedge_exp / mtx_val))
        micro_cnt = int(round(hedge_exp / micro_val))

        # 標稱 100 萬與 200 萬部位速查表
        exp_100w = 1_000_000.0 * effective_beta * hedge_ratio
        exp_200w = 2_000_000.0 * effective_beta * hedge_ratio
        m100 = int(round(exp_100w / mtx_val))
        u100 = int(round(exp_100w / micro_val))
        m200 = int(round(exp_200w / mtx_val))
        u200 = int(round(exp_200w / micro_val))

        if not hedge_available:
            regime_desc = "市場狀態不可得"
            h100_desc = "市場狀態不可得，未估算期貨口數。"
        elif effective_beta <= 0:
            h100_desc = "有效 Beta 非正，本模型不增加空頭曝險。"
        elif hedge_ratio <= 0.0:
            h100_desc = f"【{regime_desc}】按目前政策，模擬避險比率為零。"
        else:
            h100_desc = f"【{regime_desc}】避險率 {hedge_ratio*100:.0f}%：每 100萬 部位建議放空 {u100} 口微台 (或 {m100} 口小台)；每 200萬 建議放空 {u200} 口微台 (或 {m200} 口小台)。"

        return {
            # 量測值。beta_raw 是未鉗位的 OLS 斜率（鉗位為風險上限政策），
            # beta_down/up 為 None 代表「樣本不足，未量測」，不是 0 也不是整體 beta。
            "status": "success",
            "reason": None,
            "beta": beta,
            "beta_raw": beta_raw,
            "beta_se": fit.beta_se,
            "beta_up_raw": beta_up_raw,
            "down_observations": down_n,
            "up_observations": up_n,
            "first_close_date": dates[0] if dates else None,
            "last_close_date": dates[-1] if dates else None,
            "hedge_size_available": hedge_available,
            "beta_down": beta_down,
            "beta_down_raw": beta_down_raw,
            "beta_down_status": beta_down_status,
            "beta_up": beta_up,
            "beta_up_status": beta_up_status,
            "effective_beta": effective_beta,
            "effective_beta_source": effective_beta_source,
            "alpha_ann_pct": alpha_ann,
            "r_squared": r2,
            "observations": len(s_sub),
            "return_count": fit.observations,
            "regime_name": regime_name,
            "regime_desc": regime_desc,
            "hedge_ratio_pct": round(hedge_ratio * 100.0, 1),
            "hedge_exposure_twd": round(hedge_exp, 2),
            "txf_contracts": txf_cnt,
            "mtx_contracts": mtx_cnt,
            "micro_contracts": micro_cnt,
            "mtx_100w": m100,
            "micro_100w": u100,
            "mtx_200w": m200,
            "micro_200w": u200,
            "hedge_100w_desc": h100_desc,
            "summary": f"Beta: {beta:.2f} (R^2 {r2:.2f}) ｜ 殘差年化Alpha: {alpha_ann:+.1f}% ｜ 期指對沖: {regime_desc} (避險率 {hedge_ratio*100:.0f}%)"
        }

    @classmethod
    def calculate_portfolio_macro_hedge(
        cls,
        positions: List[Dict[str, Any]],
        total_equity: float,
        twii_path: Optional[str] = None,
        as_of_date: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        機構級多資產投資組合加權系統性風險與台指期貨宏觀動態避險口數精算
        --------------------------------------------------------------
        :param positions: 持倉清單，每筆包含 'symbol', 'capital' (或 'shares'+'price')，可選 'beta', 'beta_down'
        :param total_equity: 帳戶總資金 (TWD)
        :param twii_path: 大盤指數快取路徑
        :param as_of_date: 指定結算日期
        :return: 包含組合加權Beta、體制避險比率、台指期貨(大台/小台/微台)空單口數與對沖指引字典
        """
        if not isinstance(positions, list) or not finite(total_equity) or total_equity <= 0:
            raise SizingInputUnavailable("INVALID_PORTFOLIO")
        can_fetch = (as_of_date is None and twii_path in (None, DEFAULT_TWII_PATH)
                     and os.getenv("QUANTOS_FROZEN_DEMO") != "1" and os.getenv("QUANTOS_OFFLINE") != "1")
        engine = cls(twii_path=twii_path, allow_network_heal=can_fetch)
        regime_state = engine.detect_regime(as_of_date)
        
        # 2026-10-11 修復(合成值剔除 / 不變量 4):
        #   舊碼在大盤指數不可得時以合成 23000.0 換算，直接捏造期指避險口數
        #   (實測: 若實際加權為 27000，建議空單口數將被高估約 17%；20000 則低估約 13%)。
        #   改為: 取不到真實指數 → twii_curr=None，口數回 0 並標記 hedge_size_available=False。
        twii_curr: Optional[float] = None
        if _positive(regime_state.twii_close):
            twii_curr = float(regime_state.twii_close)
        elif can_fetch:
            try:
                from core.data_provider import UnifiedDataProvider
                kline = UnifiedDataProvider.get_kline('^TWII')
                if kline and kline.closes:
                    _last = float(kline.closes[-1])
                    if _positive(_last) and regime_state.regime_name != "UNKNOWN_REGIME":
                        twii_curr = _last
            except Exception as exc:
                logger.warning(
                    "[RegimeSizing] 取用 ^TWII 大盤指數失敗，期指避險口數將標記為不可得: %s", exc
                )
        
        total_invested = 0.0
        enriched_positions = []
        
        for p in positions:
            if not isinstance(p, dict) or not isinstance(p.get("symbol"), str) or not p["symbol"].strip():
                raise SizingInputUnavailable("INVALID_POSITION_SYMBOL")
            sym = p["symbol"].split()[0].upper()
            cap = p.get("capital")
            if "capital" not in p and _positive(p.get("shares")) and _positive(p.get("price")):
                cap = p["shares"] * p["price"]
            if not finite(cap) or cap < 0:
                raise SizingInputUnavailable("INVALID_POSITION_VALUE", sym)
            if cap == 0:
                continue
            cap = float(cap)
            total_invested += cap
            if not finite(total_invested):
                raise SizingInputUnavailable("INVALID_POSITION_VALUE", sym)
            
            # 若傳入已有 beta 則直接採用（呼叫端聲稱那是量測值），否則嘗試線上提取。
            # 2026-10-21 (靜默失效 BUILD): 舊碼在取不到時一律 beta=1.0 / beta_down=1.0，
            #   等於替一檔沒有 beta 的持股假設它跟大盤同步 —— 組合避險口數因此「算得出來」。
            #   現在取不到就是 None + beta_status，下面的 unavailable 分支會拒絕出單。
            beta = p.get("beta")
            beta_down = p.get("beta_down")
            if any(v is not None and not finite(v) for v in (beta, beta_down)):
                raise SizingInputUnavailable("INVALID_SUPPLIED_BETA", sym)
            beta_status = "CALLER_SUPPLIED" if beta is not None else None
            if beta is None:
                try:
                    import tw_technical as ta
                    clean_code = sym.replace(".TWO", "").replace(".TW", "").strip()
                    if not clean_code.isdigit():
                        # 舊碼直接 continue → 這筆部位從組合中蒸發，但它的資金仍在
                        # total_invested 裡，等於靜默低報避險需求。改為明確不可得。
                        raise SizingInputUnavailable(
                            "NON_NUMERIC_SYMBOL",
                            f"無法由代碼推導歷史序列: {sym!r}",
                        )
                    try:
                        import scanner as sc
                        pref_b = sc.board_of(clean_code)
                    except Exception:
                        pref_b = ".TWO" if int(clean_code) >= 6000 and clean_code != "8046" else ".TW"
                    other_b = ".TW" if pref_b == ".TWO" else ".TWO"
                    boards = [pref_b, other_b]
                    s_c = []
                    s_dt = []
                    for b in boards:
                        d, _, _, _, c, _ = ta.fetch_ohlcv(clean_code + b)
                        if c and len(c) >= 20:
                            s_c = c
                            s_dt = d
                            break
                    if s_c:
                        beta_res = cls.calculate_stock_beta_and_hedge(
                            stock_closes=s_c,
                            stock_dates=s_dt,
                            twii_path=twii_path,
                            regime_name=regime_state.regime_name,
                            as_of_date=regime_state.as_of_date,
                        )
                        beta = beta_res["beta_raw"]
                        beta_down = beta_res["beta_down_raw"]
                        beta_status = "MEASURED"
                    else:
                        beta = None
                        beta_down = None
                        beta_status = "PRICE_SERIES_UNAVAILABLE"
                except SizingInputUnavailable as exc:
                    beta = None
                    beta_down = None
                    beta_status = exc.reason
                    logger.warning("[RegimeSizing] %s beta 不可得 (%s): %s", sym, exc.reason, exc.detail)
                except Exception as exc:
                    beta = None
                    beta_down = None
                    beta_status = f"BETA_LOOKUP_ERROR:{type(exc).__name__}"
                    logger.warning("[RegimeSizing] %s beta 提取失敗: %s: %s", sym, type(exc).__name__, exc)
            else:
                beta = float(beta)
                # 呼叫端只給整體 beta時，下行 beta 仍屬「未提供」——不冒充。
                beta_down = float(beta_down) if beta_down is not None else None
                if beta_down is None:
                    beta_status = "CALLER_SUPPLIED_NO_DOWNSIDE"
                
            enriched_positions.append({
                "symbol": sym,
                "capital": cap,
                "beta": beta,
                "beta_down": beta_down,
                "beta_status": beta_status,
            })

        # 零曝險部位（capital=0）不需 beta：它不影響組合加權，不列為缺口。
        beta_unavailable = [
            ep["symbol"] for ep in enriched_positions
            if ep.get("beta") is None and ep["capital"] > 0
        ]
        if beta_unavailable:
            # 組合 beta 是加權平均；任一權重項缺值，整體就是不可得。
            # 寧可回「不可得」，也不以 beta=1.0 補位後交出看起來合理的空單口數。
            logger.warning(
                "[RegimeSizing] 組合避險不可得：%s 缺少可量測 beta；不產生期指口數",
                ", ".join(beta_unavailable),
            )
            return {
                "status": "DATA_UNAVAILABLE",
                "reason": "BETA_UNAVAILABLE",
                "beta_unavailable_symbols": beta_unavailable,
                "total_invested_twd": round(total_invested, 2),
                "total_equity_twd": round(total_equity, 2),
                "portfolio_beta": None,
                "portfolio_beta_down": None,
                "effective_portfolio_beta": None,
                "regime_name": regime_state.regime_name,
                "regime_desc": "組合 Beta 不可得",
                "hedge_ratio_pct": 0.0,
                "hedge_exposure_twd": 0.0,
                "txf_contracts": 0,
                "mtx_contracts": 0,
                "micro_contracts": 0,
                "hedge_size_available": False,
                "twii_level": None,
                "positions": enriched_positions,
                "hedge_guide": (
                    "組合加權 Beta 不可得：" + ", ".join(beta_unavailable) +
                    " 缺少可量測的 beta。不以 beta=1.0 估算，故不提供期指避險口數；"
                    "請補齊個股/大盤歷史序列或由呼叫端提供已量測的 beta。"
                ),
                "summary": "組合加權Beta: 不可得 ｜ 期指避險口數不可得（缺可量測 beta）",
            }
            
        if total_invested <= 0:
            # 空倉的 beta 確實是 0（無曝險），這是定義而非替代值。
            return {
                "status": "success",
                "reason": None,
                "beta_unavailable_symbols": [],
                "total_invested_twd": 0.0,
                "total_equity_twd": round(total_equity, 2),
                "portfolio_beta": 0.0,
                "portfolio_beta_down": 0.0,
                "effective_portfolio_beta": 0.0,
                "regime_name": regime_state.regime_name,
                "regime_desc": "空倉無曝險",
                "hedge_ratio_pct": 0.0,
                "hedge_exposure_twd": 0.0,
                "txf_contracts": 0,
                "mtx_contracts": 0,
                "micro_contracts": 0,
                "positions": [],
                "hedge_size_available": True,
                "summary": "組合目前無多頭持倉，無須建立期貨對沖。"
            }
            
        # 計算組合加權 Beta（上面的 beta_unavailable 分支已保証每檔 beta 都是量測值）
        weighted_beta = 0.0
        weighted_beta_down = 0.0
        down_missing = []
        
        for ep in enriched_positions:
            w = ep["capital"] / total_invested
            ep["weight_pct"] = round(w * 100.0, 2)
            weighted_beta += w * ep["beta"]
            if ep.get("beta_down") is None:
                down_missing.append(ep["symbol"])
            else:
                weighted_beta_down += w * ep["beta_down"]
            
        # 任一檔缺下行 beta → 加權下行 beta 不可得（不以整體 beta 充數）
        weighted_beta_down = None if down_missing else weighted_beta_down
        
        # 依宏觀體制動態設定避險比率與極端非對稱下行貝塔
        regime_name = regime_state.regime_name
        if "PANIC" in regime_name:
            hedge_ratio = 1.00
            effective_beta = (max(weighted_beta, weighted_beta_down)
                              if weighted_beta_down is not None else weighted_beta)
            effective_beta_source = (
                "MAX_OF_PORTFOLIO_AND_DOWNSIDE_BETA" if weighted_beta_down is not None
                else "PORTFOLIO_BETA_ONLY (downside unavailable for: " + ", ".join(down_missing) + ")"
            )
            regime_desc = (
                f"大盤崩盤恐慌熔斷 (採組合下行Beta {effective_beta:.2f})" if weighted_beta_down is not None
                else f"大盤崩盤恐慌熔斷 (下行Beta 不可得，採組合Beta {effective_beta:.2f})"
            )
        elif "DEFENSIVE" in regime_name:
            hedge_ratio = 0.80
            effective_beta = (max(weighted_beta, weighted_beta_down)
                              if weighted_beta_down is not None else weighted_beta)
            effective_beta_source = (
                "MAX_OF_PORTFOLIO_AND_DOWNSIDE_BETA" if weighted_beta_down is not None
                else "PORTFOLIO_BETA_ONLY (downside unavailable for: " + ", ".join(down_missing) + ")"
            )
            regime_desc = (
                f"弱勢防守修正 (採組合下行Beta {effective_beta:.2f})" if weighted_beta_down is not None
                else f"弱勢防守修正 (下行Beta 不可得，採組合Beta {effective_beta:.2f})"
            )
        elif "RANGE" in regime_name:
            hedge_ratio = 0.50
            effective_beta = weighted_beta
            effective_beta_source = "PORTFOLIO_BETA"
            regime_desc = "震盪糾結中性避險"
        else:
            effective_beta = weighted_beta
            effective_beta_source = "PORTFOLIO_BETA"
            if weighted_beta > 1.35:
                hedge_ratio = 0.20
                regime_desc = "多頭高Beta組合適度對沖"
            else:
                hedge_ratio = 0.00
                regime_desc = "多頭順風無須避險"
                
        if effective_beta <= 0:
            hedge_ratio = 0.
            regime_desc = "組合有效 Beta 非正"
        hedge_exp = total_invested * max(0., effective_beta) * hedge_ratio
        if not finite(hedge_exp):
            raise SizingInputUnavailable("INVALID_HEDGE_EXPOSURE")
        
        # 合約規格 (僅在取得真實大盤指數時換算；否則口數不可得，不以合成指數捏造)
        hedge_size_available = bool(twii_curr and twii_curr > 0)
        if hedge_size_available:
            txf_val = twii_curr * 200.0   # 大台 200元/點
            mtx_val = twii_curr * 50.0    # 小台 50元/點
            micro_val = twii_curr * 10.0  # 微台 10元/點
            txf_cnt = int(round(hedge_exp / txf_val))
            mtx_cnt = int(round(hedge_exp / mtx_val))
            micro_cnt = int(round(hedge_exp / micro_val))
        else:
            txf_cnt = mtx_cnt = micro_cnt = 0

        if hedge_ratio <= 0.0:
            guide = f"【{regime_desc}】組合加權 Beta 為 {weighted_beta:.2f}，本情境不新增空頭避險。"
        elif not hedge_size_available:
            guide = (
                f"【{regime_desc}】避險比率 {hedge_ratio*100:.0f}%：組合多頭曝險 ${total_invested:,.0f} "
                f"(加權Beta {weighted_beta:.2f})，對沖需求額度為 ${hedge_exp:,.0f}。\n"
                f"  • 大盤指數 (TWII) 不可得，無法換算期指避險口數 —— 拒絕以合成指數估算；"
                f"請補齊大盤資料後重算。"
            )
        else:
            guide = (
                f"【{regime_desc}】避險比率 {hedge_ratio*100:.0f}%：組合多頭曝險 ${total_invested:,.0f} "
                f"(加權Beta {weighted_beta:.2f})，對沖需求額度為 ${hedge_exp:,.0f}。\n"
                f"建議配置方案：\n"
                f"  • 精密微調方案: 放空 {micro_cnt} 口微台 (Micro-TXF)；或\n"
                f"  • 標準小台方案: 放空 {mtx_cnt} 口小台 (MTX)；或\n"
                f"  • 大額資產方案: 放空 {txf_cnt} 口大台 (TXF)。"
            )
            
        return {
            "status": "success",
            "reason": None,
            "beta_unavailable_symbols": [],
            "total_invested_twd": round(total_invested, 2),
            "total_equity_twd": round(total_equity, 2),
            "invested_pct": round((total_invested / max(1.0, total_equity)) * 100.0, 2),
            "portfolio_beta": weighted_beta,
            "portfolio_beta_down": weighted_beta_down,
            "effective_portfolio_beta": round(effective_beta, 2),
            "effective_beta_source": effective_beta_source,
            "regime_name": regime_name,
            "regime_desc": regime_desc,
            "hedge_ratio_pct": round(hedge_ratio * 100.0, 1),
            "hedge_exposure_twd": round(hedge_exp, 2),
            "txf_contracts": txf_cnt,
            "mtx_contracts": mtx_cnt,
            "micro_contracts": micro_cnt,
            "hedge_size_available": hedge_size_available,
            "twii_level": round(twii_curr, 2) if hedge_size_available else None,
            "positions": enriched_positions,
            "hedge_guide": guide,
            "summary": (
                f"組合加權Beta: {weighted_beta:.2f} ｜ 體制: {regime_desc} ｜ 避險率: {hedge_ratio*100:.0f}% "
                f"｜ 建議放空 {mtx_cnt} 口小台 (或 {micro_cnt} 口微台)"
                if hedge_size_available else
                f"組合加權Beta: {weighted_beta:.2f} ｜ 體制: {regime_desc} ｜ 避險率: {hedge_ratio*100:.0f}% "
                f"｜ 期指避險口數不可得 (缺大盤指數 TWII)"
            )
        }


