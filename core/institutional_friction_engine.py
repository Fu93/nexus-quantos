# -*- coding: utf-8 -*-
"""
core/institutional_friction_engine.py
================================================================================
台灣市場機構級交易摩擦力模型與多重檢驗統計校正引擎
(Taiwan Institutional Execution Friction & Statistical Correction Engine)
================================================================================
1. 台灣法定交易稅與多階層券商手續費折讓:
   - 普通股賣出 0.30% / 當沖賣出 0.15%
   - 指數型 ETF 賣出 0.10%
   - 可轉換公司債 (CB) 買賣停徵 0.00% (證券交易稅條例第 2-1 條，停徵至 2036/12/31)
   - 台指期貨 (TXF/MTX) 0.002% (十萬分之二)
   - 券商折讓矩陣: 法定 0.1425%，DMA VIP 1.5折 至 零售 6.0折
   - 融券/借券賣出 (SBL) 逐日計息費率與借券規費
2. 價格跳動檔位 (Tick Size Table) 與 Almgren-Chriss 平方根市場衝擊定律:
   - Cost_slippage = HalfTick + eta * sigma * sqrt(Q / ADV) + 0.5 * gamma * sigma * (Q / ADV)
3. 雙時態 Point-in-Time (PIT) 監管日曆守門員:
   - 嚴格比對 knowledge_timestamp <= simulation_time
   - 違反時觸發 LookaheadBiasException，杜絕任何前視偏誤
4. Bailey & López de Prado (2014) Deflated Sharpe Ratio (DSR) 檢驗:
   - 結合回報率偏態 (Skewness) 與超額峰態 (Kurtosis) 之 Probabilistic Sharpe Ratio (PSR)
   - 透過 Euler-Mascheroni 常數校正 K 次試驗之虛無假設最大夏普值 E[max SR]
   - Benjamini-Hochberg 錯誤發現率 (FDR) 控制
5. 100% 嚴格零 Emoji 規範。
"""

import sys
import math
from enum import Enum
from typing import Dict, Any, List, Optional, Tuple
import numpy as np

# 2026-10-20 (成本數學 SSOT): 法定費率與衝擊係數只有一份定義，在 core.trading_constants。
#   本引擎反向 import（trading_constants 不 import 本模組，僅在函式內延遲 import），
#   因此不存在循環依賴，且稅表與常數不可能再各自漂移。
from core.trading_constants import (
    DEFAULT_BROKER_DISCOUNT,
    STATUTORY_COMMISSION_RATE as _SSOT_COMMISSION_RATE,
    SWING_TAX_RATE as _SSOT_SWING_TAX_RATE,
    DAY_TRADE_TAX_RATE as _SSOT_DAY_TRADE_TAX_RATE,
    ETF_TAX_RATE as _SSOT_ETF_TAX_RATE,
    CONVERTIBLE_BOND_TAX_RATE as _SSOT_CB_TAX_RATE,
    INDEX_FUTURES_TAX_RATE as _SSOT_FUTURES_TAX_RATE,
    MIN_COMMISSION_TWD as _SSOT_MIN_COMMISSION_TWD,
    IMPACT_ETA as _SSOT_IMPACT_ETA,
    IMPACT_GAMMA as _SSOT_IMPACT_GAMMA,
)

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


class InstrumentType(str, Enum):
    STOCK = "stock"
    ETF = "etf"
    CONVERTIBLE_BOND = "cb"
    INDEX_FUTURES = "futures"


class CommissionTier(float, Enum):
    RETAIL_100 = 1.00
    ACTIVE_60 = 0.60
    INSTITUTIONAL_28 = 0.28
    DMA_VIP_15 = 0.15


class LookaheadBiasException(Exception):
    """Raised when simulation timestamp violates Point-in-Time knowledge constraint."""
    pass


class TaiwanFrictionEngine:
    """
    台灣市場全摩擦力執行模擬器
    """
    # 千分之 1.425（數值定義在 core.trading_constants，此處只為相容類別屬性名）
    STATUTORY_COMMISSION_RATE = _SSOT_COMMISSION_RATE
    # 單筆手續費低消（權威定義在 core/trading_constants.MIN_COMMISSION_TWD）
    MIN_COMMISSION_TWD = _SSOT_MIN_COMMISSION_TWD

    def __init__(
        self,
        tier: CommissionTier = CommissionTier(DEFAULT_BROKER_DISCOUNT),
        sbl_annual_rate: float = 0.025,
        impact_eta: float = _SSOT_IMPACT_ETA,
        impact_gamma: float = _SSOT_IMPACT_GAMMA
    ):
        self.tier = tier
        self.commission_rate = self.STATUTORY_COMMISSION_RATE * tier.value
        self.sbl_annual_rate = sbl_annual_rate
        self.impact_eta = impact_eta
        self.impact_gamma = impact_gamma

    @staticmethod
    def get_tick_size(price: float, *, instrument: InstrumentType = InstrumentType.STOCK) -> float:
        from core.tick_mesh import get_tick_size

        return get_tick_size(price, is_etf=instrument == InstrumentType.ETF,
                             is_futures=instrument == InstrumentType.INDEX_FUTURES)

    @staticmethod
    def calculate_transaction_tax(
        instrument: InstrumentType,
        is_sell: bool,
        is_day_trade: bool = False
    ) -> float:
        """
        計算台灣法定證券 / 期貨交易稅率
        依《期貨交易稅條例》第 2 條，股價類期貨契約買賣雙邊皆課徵十萬分之二 (0.002%)。
        """
        if instrument == InstrumentType.INDEX_FUTURES:
            return _SSOT_FUTURES_TAX_RATE
        if not is_sell:
            return 0.0
        if instrument == InstrumentType.STOCK:
            return _SSOT_DAY_TRADE_TAX_RATE if is_day_trade else _SSOT_SWING_TAX_RATE
        elif instrument == InstrumentType.ETF:
            return _SSOT_ETF_TAX_RATE
        elif instrument == InstrumentType.CONVERTIBLE_BOND:
            # 依證券交易稅條例第 2 條之 1，公司債及可轉債停徵至 2036 年 12 月 31 日
            return _SSOT_CB_TAX_RATE
        return _SSOT_SWING_TAX_RATE

    def calculate_market_impact_slippage(
        self,
        price: float,
        order_shares: float,
        adv_shares: float,
        daily_volatility: float,
        *,
        instrument: InstrumentType = InstrumentType.STOCK,
    ) -> float:
        """
        Almgren-Chriss 平方根市場衝擊模型
        返回每股滑價金額 (NT$)
        """
        half_tick = 0.5 * self.get_tick_size(price, instrument=instrument)
        participation_ratio = order_shares / max(adv_shares, 1.0)
        temp_impact = self.impact_eta * daily_volatility * math.sqrt(participation_ratio) * price
        perm_impact = self.impact_gamma * daily_volatility * participation_ratio * price
        return half_tick + temp_impact + 0.5 * perm_impact

    def evaluate_order_cost(
        self,
        instrument: InstrumentType,
        is_sell: bool,
        price: float,
        shares: float,
        adv_shares: float,
        daily_vol: float,
        is_day_trade: bool = False,
        holding_days: int = 0,
        is_short: bool = False,
        contracts: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        完整評估單筆訂單的執行總摩擦成本 (含稅、佣金、滑價與借券融通成本)
        """
        notional = price * shares
        # 2026-10-12 修復(數學 U4): 佣金原本完全缺「單筆低消 20 元」，小額單的
        #   friction_bps 因此被低估數千倍（例：100 元 × 1 股 → 舊碼收 0.06 元，
        #   券商實收 20 元 = 2000 bps）。本 repo 其餘三條計費路徑
        #   (broker_shioaji._calc_buy_fee / oms.risk_gate / trading_friction.calculate_net_rr)
        #   一律在「折讓後」套用低消，此處對齊同一口徑。
        #   notional <= 0（零股/空單）維持 0，不憑空產生 20 元低消。
        if instrument == InstrumentType.INDEX_FUTURES:
            # 期貨依口數計收固定手續費（每口約 NT$50），而非現股比例佣金 0.1425%
            # 優先使用呼叫端顯式傳入的 contracts（消除 4 口小台 shares=200 與 1 口大台撞值歧義）
            if contracts is not None:
                n_contracts = max(1, int(contracts))
            elif shares >= 200 and abs(shares % 200) < 1e-6:
                n_contracts = max(1, int(round(shares / 200.0)))
            elif shares >= 50 and abs(shares % 50) < 1e-6:
                n_contracts = max(1, int(round(shares / 50.0)))
            else:
                n_contracts = max(1, int(round(shares)))
            commission = max(self.MIN_COMMISSION_TWD, n_contracts * 50.0) if notional > 0 else 0.0
        else:
            commission = (
                max(self.MIN_COMMISSION_TWD, notional * self.commission_rate)
                if notional > 0 else 0.0
            )
        tax = notional * self.calculate_transaction_tax(instrument, is_sell, is_day_trade)
        slippage_per_share = self.calculate_market_impact_slippage(
            price, shares, adv_shares, daily_vol, instrument=instrument
        )
        total_slippage = slippage_per_share * shares

        # 2026-10-13 修復(P1 做空閉環): 借券融通成本僅適用於做空/借券賣出(is_short=True)
        # 嚴禁一般現貨多頭在持有 holding_days 後賣出平倉時被誤課借券費。
        borrow_cost = 0.0
        if is_short and holding_days > 0 and instrument in (InstrumentType.STOCK, InstrumentType.ETF):
            # 借券賣出按日計息 (現股與 ETF 受益憑證皆須計收 SBL 借券費)
            borrow_cost = notional * (self.sbl_annual_rate / 365.0) * holding_days

        total_friction = commission + tax + total_slippage + borrow_cost
        friction_bps = (total_friction / max(notional, 1.0)) * 10000.0

        # 2026-10-10 修復(deep-audit N6): effective_price 以 shares 為除數, 原碼未防
        #   shares<=0 → ZeroDivisionError。加入明確防護: shares 非正時 effective_price
        #   退為原始價格(無摩擦可分攤), 不讓整筆成本評估因一格 0 股而崩潰。
        if shares > 0:
            eff_price = (price - total_friction / shares) if is_sell else (price + total_friction / shares)
        else:
            eff_price = price

        return {
            "notional": round(notional, 2),
            "commission": round(commission, 2),
            "tax": round(tax, 2),
            "slippage": round(total_slippage, 2),
            "borrow_cost": round(borrow_cost, 2),
            "total_friction": round(total_friction, 2),
            "friction_bps": round(friction_bps, 2),
            "effective_price": round(eff_price, 4)
        }

    def evaluate_market_order_cost(
        self,
        market: str,
        price: float,
        shares: float,
        is_sell: bool,
        adv_shares: float = 1_000_000.0,
        daily_vol: float = 0.02,
        *,
        is_etf: bool = False,
        is_day_trade: bool = False,
        is_futures: bool = False,
        futures_point_value: float = 200.0,
        is_maker: bool = False,
    ) -> Dict[str, Any]:
        """Cross-market friction evaluation delegating statutory rules to core.market_spec (TWSE/LSE/US/BINANCE_PERP)."""
        from core.market_spec import evaluate_cross_market_cost, get_market_spec

        adv_f = float(adv_shares)
        vol_f = float(daily_vol)
        if not math.isfinite(adv_f) or adv_f <= 0.0:
            raise ValueError("adv_shares must be a finite positive number")
        if not math.isfinite(vol_f) or vol_f < 0.0:
            raise ValueError("daily_vol must be a finite non-negative number")

        spec = get_market_spec(market)
        tw_override = self.commission_rate if spec.code == "TWSE" else None
        base = evaluate_cross_market_cost(
            market=spec.code,
            price=price,
            shares=shares,
            is_sell=is_sell,
            is_etf=is_etf,
            is_day_trade=is_day_trade,
            is_futures=is_futures,
            futures_point_value=futures_point_value,
            is_maker=is_maker,
            commission_rate_override=tw_override,
        )
        notional = base["notional"]
        if notional <= 0.0:
            return {**base, "slippage": 0.0, "total_friction": 0.0, "friction_bps": 0.0}
        if spec.code == "TWSE" and is_futures:
            # 台指期 / 小台法定跳動為 1 指數點；曝險乘數為 notional / price (= point_value * n_contracts)
            # 避免直接乘以 OMS 慣例 shares=1000 造成 5x–200x 滑價量綱錯位
            qty_f = float(shares)
            n_contracts = (
                max(1, int(round(qty_f / 1000.0)))
                if (qty_f >= 1000.0 and abs(qty_f % 1000.0) < 1e-6)
                else max(1, int(round(qty_f)))
            )
            half_tick = 0.5 * float(base["tick_size"])
            part = float(n_contracts) / max(adv_f, 1.0)
            slip_per_pt = (
                half_tick
                + self.impact_eta * vol_f * math.sqrt(part) * float(price)
                + 0.5 * self.impact_gamma * vol_f * part * float(price)
            )
            effective_units = notional / max(float(price), 1e-9)
            total_slip = slip_per_pt * effective_units
        else:
            half_tick = 0.5 * float(base["tick_size"])
            part = float(shares) / max(adv_f, 1.0)
            slip_per_sh = (
                half_tick
                + self.impact_eta * vol_f * math.sqrt(part) * float(price)
                + 0.5 * self.impact_gamma * vol_f * part * float(price)
            )
            total_slip = slip_per_sh * float(shares)
        total_friction = base["total_statutory_cost"] + total_slip
        return {
            **base,
            "slippage": round(total_slip, 4),
            "total_friction": round(total_friction, 4),
            "friction_bps": round((total_friction / notional) * 10000.0, 3),
        }


class PointInTimeCalendarGuard:
    """
    雙時態 Point-in-Time 監管日曆守門員
    防止財報與每月 10 號營收發布產生前視偏誤
    """
    @staticmethod
    def validate_disclosure(
        knowledge_timestamp_str: str,
        simulation_timestamp_str: str,
        symbol: str = "UNKNOWN",
        field_name: str = "fundamentals"
    ) -> bool:
        """
        若知識時戳晚於回測時點，拋出 LookaheadBiasException
        格式支援 ISO 8601 或 'YYYY-MM-DD HH:MM:SS'
        """
        kt = str(knowledge_timestamp_str).replace("T", " ")[:19]
        st = str(simulation_timestamp_str).replace("T", " ")[:19]
        if kt > st:
            raise LookaheadBiasException(
                f"Lookahead bias detected for {symbol} ({field_name}): "
                f"knowledge_timestamp {kt} is in the future relative to simulation_time {st}."
            )
        return True


class DeflatedSharpeEngine:
    """
    Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio (DSR)
    與多重假設測試檢定引擎

    2026-10-20 (統計 SSOT): 本類別只負責把「收益率陣列 / 試驗夏普陣列」轉成
    core.deflated_sharpe 的 (SR, K, V, n, γ3, γ4) 參數，公式本身不再在此重導。
    """

    @classmethod
    def compute_psr(
        cls,
        returns: np.ndarray,
        benchmark_sr: float = 0.0,
        annualization_factor: float = 252.0
    ) -> float:
        """
        計算單一策略考慮偏態與超額峰態之 Probabilistic Sharpe Ratio (PSR)
        底層委託 core.deflated_sharpe (SSOT)
        """
        from core.deflated_sharpe import probabilistic_sharpe_ratio
        returns = np.asarray(returns, dtype=float).ravel()
        m = cls._annualized_moments(returns, annualization_factor)
        return float(probabilistic_sharpe_ratio(
            observed_sr=m["annualized_sharpe"],
            benchmark_sr=benchmark_sr,
            n_samples=m["n"],
            skewness=m["skewness"],
            kurtosis=m["kurtosis"],
            periods_per_year=int(annualization_factor)
        ))

    @staticmethod
    def _annualized_moments(returns: np.ndarray, annualization_factor: float) -> Dict[str, Any]:
        """以 SSOT 的 calc_moments 取得 (n, 偏態, 原始峰態, 年化夏普)，供 PSR/DSR 共用。"""
        from core.deflated_sharpe import calc_moments
        rets = np.asarray(returns, dtype=float).ravel()
        if rets.size and not np.all(np.isfinite(rets)):
            raise ValueError("INVALID_RETURNS: 收益率序列含 NaN/inf，無法計算 DSR")
        m = calc_moments(rets.tolist())
        return {
            "n": int(m["n"]),
            "skewness": float(m["skewness"]),
            "kurtosis": float(m["kurtosis"]),
            "annualized_sharpe": float(m["sharpe_ratio"]) * math.sqrt(annualization_factor),
        }

    @classmethod
    def expected_maximum_sr(
        cls,
        trials_sr: np.ndarray
    ) -> float:
        """
        計算 K 次試驗下，純雜訊所產生的期望最大夏普值 E[max SR] = √V·c(K)

        虛無假設為「所有試驗皆零期望夏普」，故 SR*_0 只取試驗間的**離散度**
        (V = 樣本變異數)，不含試驗夏普的平均值 —— 平均值是待檢定的訊號。
        底層委託 core.deflated_sharpe (SSOT)。
        """
        from core.deflated_sharpe import expected_max_sharpe
        trials = np.asarray(trials_sr, dtype=float).ravel()
        k = int(trials.size)
        if k == 0:
            raise ValueError("INVALID_TRIALS: all_trials_sr 不可為空")
        if not np.all(np.isfinite(trials)):
            raise ValueError("INVALID_TRIALS: all_trials_sr 含 NaN/inf")
        if k == 1:
            return 0.0  # 只試一次 → 無選擇偏誤
        var_trials = float(np.var(trials, ddof=1))
        # 數值誤差容差：完全相同的一組試驗應視為零離散度（np.var 會留下 1e-17 級噪點）
        if var_trials <= 1e-24:
            return 0.0
        return float(expected_max_sharpe(k, var_trials))

    @classmethod
    def compute_dsr(
        cls,
        best_returns: np.ndarray,
        all_trials_sr: np.ndarray,
        annualization_factor: float = 252.0
    ) -> Dict[str, Any]:
        """
        計算 Deflated Sharpe Ratio (DSR) = PSR(SR*_0)
        若 DSR >= 0.95，則統計顯著拒絕過度擬合虛無假設
        """
        from core.deflated_sharpe import probabilistic_sharpe_ratio

        emax_sr = cls.expected_maximum_sr(all_trials_sr)
        m = cls._annualized_moments(np.asarray(best_returns, dtype=float), annualization_factor)
        observed_sr = m["annualized_sharpe"]
        psr_val = probabilistic_sharpe_ratio(
            observed_sr=observed_sr,
            benchmark_sr=emax_sr,
            n_samples=m["n"],
            skewness=m["skewness"],
            kurtosis=m["kurtosis"],
            periods_per_year=int(annualization_factor)
        )

        return {
            "observed_sharpe": round(observed_sr, 4),
            "expected_max_noise_sharpe": round(emax_sr, 4),
            "deflated_sharpe_ratio": round(psr_val, 4),
            "is_statistically_significant": bool(psr_val >= 0.95),
            "num_trials": int(np.asarray(all_trials_sr).ravel().size),
            "skewness": round(m["skewness"], 4),
            "kurtosis": round(m["kurtosis"], 4)
        }

    @staticmethod
    def benjamini_hochberg_correction(
        p_values: np.ndarray,
        alpha_fdr: float = 0.05
    ) -> np.ndarray:
        """
        Benjamini-Hochberg (BH) 錯誤發現率 (FDR) 控制程序
        輸入: p 值陣列
        輸出: 布林遮罩 (True 代表顯著通過，控制整體 FDR <= alpha_fdr)
        """
        p_vals = np.asarray(p_values, dtype=float)
        m = len(p_vals)
        if m == 0:
            return np.array([], dtype=bool)

        sorted_indices = np.argsort(p_vals)
        sorted_p = p_vals[sorted_indices]

        threshold = (np.arange(1, m + 1) / m) * alpha_fdr
        significant = sorted_p <= threshold

        accepted = np.zeros(m, dtype=bool)
        if np.any(significant):
            max_k = np.max(np.where(significant)[0])
            accepted[sorted_indices[:max_k + 1]] = True
        return accepted
