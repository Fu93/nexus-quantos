# -*- coding: utf-8 -*-
"""
tests/test_core_invariants.py
================================================================================
核心決策與回測路徑的「機構級不變量」測試（pytest 可收集）。

存在的理由
--------------------------------------------------------------------------------
本專案文件長期宣稱有 800+ 測試，但實測 `pytest tests/` 只收集到 6 項，且
CI 的 hygiene job 引用了 4 個不存在的測試檔（從未變綠）。也就是說決策路徑
其實沒有回歸防護。本檔把「說得出口、可以機械驗證、且失敗就代表財務上不成立」
的不變量固定下來（對應 .agents/skills/quant-audit-invariants）：

  I-1 資產守恆 (Asset Conservation)      : 帳戶現金流與已實現損益一致，沒有無中生有的錢
  I-2 禁止裸賣 (No Naked Short)          : 未持有部位不得賣出，賣超額必須被拒
  I-3 摩擦真實性 (Friction Realism)      : 證交稅個股 0.3% / ETF 0.1%，買進不課稅
  I-4 頻率一致性 (Frequency Consistency) : 日頻與年化夏普嚴禁混用（DSR/PSR）
  I-5 偽發現控制 (DSR)                    : 多重試驗必須單調地折損顯著性

這些測試刻意使用「真實模組、零 mock」——mock 掉被測邏輯只會製造綠色假象。
"""

import math

import numpy as np
import pandas as pd
import pytest

from core.oms.router import PaperBrokerClient
from core.deflated_sharpe import (
    analyze_returns_dsr,
    calc_moments,
    deflated_sharpe_ratio,
    expected_max_sharpe,
    probabilistic_sharpe_ratio,
)
from core.backtest_score_validator import validate_strategy_dsr

# 法定費率（與 core/oms/router.py 預設一致）
COMMISSION_RATE = 0.001425
BROKER_DISCOUNT = 0.60
STOCK_TAX = 0.003
ETF_TAX = 0.001
MIN_COMMISSION = 20.0


def _commission(notional: float) -> float:
    return max(MIN_COMMISSION, notional * COMMISSION_RATE * BROKER_DISCOUNT)


# =============================================================================
# I-1 資產守恆與現金約束
# =============================================================================
class TestAssetConservation:
    def test_buy_only_never_creates_cash(self):
        b = PaperBrokerClient(initial_cash=10_000_000.0)
        init = b.cash
        res = b.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
        assert res["status"] == "FILLED"
        notional = 1000.0 * 1000
        assert res["commission_twd"] == pytest.approx(_commission(notional), abs=1e-6)
        assert res["tax_twd"] == 0.0  # 買進不課證交稅
        # 現金恰好減少「名目本金 + 手續費」，不得更多或更少
        assert b.cash == pytest.approx(init - notional - res["commission_twd"], abs=1e-6)
        assert b.get_held_shares("2330") == 1000

    def test_round_trip_realized_pnl_equals_net_cash_change(self):
        """平倉後（無持倉）：現金淨變動 == 已實現損益（容許 avg_cost 進位誤差）。"""
        b = PaperBrokerClient(initial_cash=10_000_000.0)
        init = b.cash
        b.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
        sell = b.submit_order(symbol="2330", action="SELL", price=1050.0, lots=1)
        assert sell["status"] == "FILLED"
        assert "2330" not in b.positions  # 已完全平倉

        net_cash_change = b.cash - init
        # avg_cost 以 2 位小數進位，最大誤差 = 股數 * 0.005
        tol = 1000 * 0.01 + 1e-6
        assert net_cash_change == pytest.approx(b.realized_pnl_twd, abs=tol)

    def test_multi_lot_round_trip_conservation(self):
        b = PaperBrokerClient(initial_cash=50_000_000.0)
        init = b.cash
        b.submit_order(symbol="2454", action="BUY", price=1200.0, lots=3)
        sell = b.submit_order(symbol="2454", action="SELL", price=1250.0, lots=3)
        assert sell["status"] == "FILLED"
        assert "2454" not in b.positions
        assert (b.cash - init) == pytest.approx(b.realized_pnl_twd, abs=3000 * 0.01 + 1e-6)

    def test_partial_exit_keeps_cost_basis_conserved(self):
        b = PaperBrokerClient(initial_cash=50_000_000.0)
        init = b.cash
        buy = b.submit_order(symbol="2317", action="BUY", price=100.0, lots=2)
        assert buy["status"] == "FILLED"
        avg_cost = b.positions["2317"]["avg_cost"]
        sell = b.submit_order(symbol="2317", action="SELL", price=110.0, lots=1)
        assert sell["status"] == "FILLED"
        assert b.get_held_shares("2317") == 1000
        # 剩餘部位成本基數必須等於原始成本基數（不得因賣出而歸零／縮水）
        assert b.positions["2317"]["avg_cost"] == pytest.approx(avg_cost, abs=1e-9)


# =============================================================================
# I-2 禁止裸賣（現貨嚴禁無中生有的賣壓）
# =============================================================================
class TestNoNakedShort:
    def test_sell_without_position_is_rejected(self):
        b = PaperBrokerClient(initial_cash=10_000_000.0)
        res = b.submit_order(symbol="2454", action="SELL", price=1200.0, lots=1)
        assert res["status"] == "REJECTED"
        assert "NAKED_SHORT" in res["error_reason"]
        # 被拒的賣單不得憑空產生現金或已實現損益
        assert b.cash == 10_000_000.0
        assert b.realized_pnl_twd == 0.0

    def test_sell_more_than_held_is_rejected(self):
        b = PaperBrokerClient(initial_cash=10_000_000.0)
        b.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
        res = b.submit_order(symbol="2330", action="SELL", price=1000.0, lots=2)
        assert res["status"] == "REJECTED"
        assert "NAKED_SHORT" in res["error_reason"]
        assert b.get_held_shares("2330") == 1000  # 持倉未被動到

    def test_holdings_never_negative(self):
        b = PaperBrokerClient(initial_cash=10_000_000.0)
        b.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
        b.submit_order(symbol="2330", action="SELL", price=1010.0, lots=1)
        b.submit_order(symbol="2330", action="SELL", price=1010.0, lots=1)  # 再賣一次
        assert b.get_held_shares("2330") == 0
        for sym, pos in b.positions.items():
            assert pos["shares"] >= 0, f"{sym} 持倉為負: {pos}"


# =============================================================================
# I-3 摩擦成本（法定稅費）
# =============================================================================
class TestFrictionRealism:
    def test_stock_sell_tax_is_statutory_0_3pct(self):
        b = PaperBrokerClient(initial_cash=10_000_000.0)
        b.submit_order(symbol="2330", action="BUY", price=1000.0, lots=1)
        sell = b.submit_order(symbol="2330", action="SELL", price=1000.0, lots=1)
        assert sell["tax_twd"] == pytest.approx(round(1_000_000 * STOCK_TAX, 2), abs=1e-6)

    def test_etf_sell_tax_is_0_1pct(self):
        b = PaperBrokerClient(initial_cash=10_000_000.0)
        b.submit_order(symbol="0050", action="BUY", price=200.0, lots=1)
        sell = b.submit_order(symbol="0050", action="SELL", price=200.0, lots=1)
        assert sell["tax_twd"] == pytest.approx(round(200_000 * ETF_TAX, 2), abs=1e-6)

    def test_minimum_commission_floor(self):
        b = PaperBrokerClient(initial_cash=1_000_000.0)
        res = b.submit_order(symbol="2330", action="BUY", price=1.0, lots=1)
        assert res["status"] == "FILLED"
        assert res["commission_twd"] == pytest.approx(MIN_COMMISSION, abs=1e-6)


# =============================================================================
# I-4 量綱／頻率一致性（日頻 vs 年化嚴禁混用）
# =============================================================================
def _noisy_returns(n=100):
    return [0.008 if i % 2 == 0 else -0.004 for i in range(n)]


class TestFrequencyConsistency:
    def test_annualized_sharpe_is_daily_times_sqrt252(self):
        m = calc_moments(_noisy_returns())
        assert m["annualized_sharpe_ratio"] == pytest.approx(
            m["sharpe_ratio"] * math.sqrt(252), abs=1e-3)

    def test_psr_period_alignment_is_scale_invariant(self):
        """同時以「年化 SR + periods_per_year」與「日頻 SR」計算 PSR 必須一致。

        這是不變量 3 的核心：若年化基準配上日頻 SR（或反之），z 值會差 sqrt(252)
        倍，讓所有策略看起來都「顯著」。
        """
        m = calc_moments(_noisy_returns())
        daily = m["sharpe_ratio"]
        ann = daily * math.sqrt(252)
        psr_daily = probabilistic_sharpe_ratio(
            daily, 0.0, m["n"], m["skewness"], m["kurtosis"])
        psr_ann = probabilistic_sharpe_ratio(
            ann, 0.0, m["n"], m["skewness"], m["kurtosis"], periods_per_year=252)
        assert psr_daily == pytest.approx(psr_ann, abs=1e-6)

    def test_analyze_returns_dsr_does_not_inflate_trial_variance(self):
        """回歸測試: var_trials 不得再被乘上年化因子 (252)，否則基準夏普虛高至 ~17+。"""
        res = analyze_returns_dsr(
            _noisy_returns(), n_trials=10, var_trials=1.0, annualized=True)
        assert 0.0 < res["expected_max_null_sr"] < 3.0

    def test_analyze_returns_annualized_flag_is_consistent(self):
        """annualized=True 的觀測夏普，必須等於日頻夏普乘上 sqrt(252)。

        以 abs=0.01 容忍小數第 4 位的進位差異（calc_moments 的年化欄位以未進位
        的夏普計算，而 res.update(m) 會覆蓋 analyze_returns_dsr 先前寫入的值）。
        """
        rets = _noisy_returns()
        r_ann = analyze_returns_dsr(rets, n_trials=1, var_trials=1.0, annualized=True)
        r_daily = analyze_returns_dsr(rets, n_trials=1, var_trials=1.0, annualized=False)
        assert r_daily["sharpe_ratio"] * math.sqrt(252) == pytest.approx(
            r_ann["annualized_sharpe_ratio"], abs=0.01)
        # 年化欄位本身須與 calc_moments 同源，不得各自計算而漂移
        assert r_ann["annualized_sharpe_ratio"] == calc_moments(rets)["annualized_sharpe_ratio"]

    def test_backtest_metrics_sharpe_matches_definition(self):
        from taiwan_strategy.backtest.engine import compute_backtest_metrics

        rets = pd.Series(_noisy_returns(60))
        equity = pd.DataFrame({
            "daily_return": rets,
            "total_equity": 1_000_000.0 * (1.0 + rets).cumprod(),
        })
        m = compute_backtest_metrics(equity)
        expected = rets.mean() / rets.std() * np.sqrt(252)
        assert m["sharpe"] == pytest.approx(round(expected, 2), abs=0.01)


# =============================================================================
# I-5 偽發現控制（DSR）
# =============================================================================
class TestDeflatedSharpe:
    def test_expected_max_sharpe_monotone_in_trials(self):
        assert expected_max_sharpe(1, 1.0) == 0.0
        e5 = expected_max_sharpe(5, 1.0)
        e50 = expected_max_sharpe(50, 1.0)
        e500 = expected_max_sharpe(500, 1.0)
        assert 0.0 < e5 < e50 < e500

    def test_dsr_deflates_as_trials_grow(self):
        d1 = deflated_sharpe_ratio(
            observed_sr=2.0, n_trials=1, var_trials=1.0, n_samples=100)
        d50 = deflated_sharpe_ratio(
            observed_sr=2.0, n_trials=50, var_trials=1.0, n_samples=100)
        assert d1["expected_max_null_sr"] == 0.0
        assert d50["expected_max_null_sr"] > 0.0
        assert d1["deflated_sharpe_ratio"] >= d50["deflated_sharpe_ratio"]

    def test_strong_strategy_passes_and_many_trials_lower_dsr(self):
        rets = _noisy_returns()
        one = validate_strategy_dsr(rets, num_trials=1)
        many = validate_strategy_dsr(rets, num_trials=200)
        assert one["observed_sharpe"] > 0.0
        assert one["pass_dsr"] is True
        assert many["dsr"] <= one["dsr"]

    def test_zero_mean_strategy_fails(self):
        rets = [0.01 if i % 2 == 0 else -0.01 for i in range(100)]
        res = validate_strategy_dsr(rets, num_trials=1)
        assert res["pass_dsr"] is False


# =============================================================================
# 邊界條件（verify-real：空 / 過短 / NaN 不得崩潰或吐假成功）
# =============================================================================
class TestBoundaries:
    @pytest.mark.parametrize("rets", [[], [0.01], [0.01, -0.005]])
    def test_short_or_empty_returns_do_not_crash(self, rets):
        m = calc_moments(rets)
        assert m["n"] == len(rets)
        res = validate_strategy_dsr(rets, num_trials=1)
        assert res["pass_dsr"] is False  # 樣本不足不得宣稱通過

    def test_nan_is_filtered_not_propagated(self):
        m = calc_moments([0.01, float("nan"), -0.005, None, 0.003])
        assert m["n"] == 3  # NaN 與 None 被剔除
        assert not math.isnan(m["sharpe_ratio"])

    def test_psr_insufficient_sample_returns_neutral(self):
        assert probabilistic_sharpe_ratio(1.0, 0.0, n_samples=0) == 0.5
