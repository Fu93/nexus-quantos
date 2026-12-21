# -*- coding: utf-8 -*-
"""
tests/test_deflated_sharpe_ssot.py
================================================================================
DSR / PSR 單一事實來源 (SSOT) 與數學性質的釘死測試。

背景（2026-10-20 審計）：
    同一組輸入 observed_sr=2.0, n=1000, K=100 在兩個入口得到相反結論：
      core.deflated_sharpe.deflated_sharpe_ratio (隱含 V=0.5) → 0.9999 / 顯著
      core.anti_overfitting.test_dsr            (隱含 V=1.0) → 0.1463 / 拒絕
    差別純粹來自「沒人說清楚的預設試驗變異數」。本檔固定三件事：
      1. E[max SR] 與 PSR/DSR 只有一份實作，V 必須顯式提供；
      2. 同一組 (SR, n, K, V, γ3, γ4) 在三個入口得到相同機率；
      3. c(K) 與 DSR 的單調性／上下界符合 Bailey & López de Prado (2014)。
"""

import inspect
import math

import numpy as np
import pytest

from core.deflated_sharpe import (
    DEFAULT_TRIAL_VARIANCE,
    EULER_MASCHERONI,
    analyze_returns_dsr,
    calc_moments,
    deflated_sharpe_ratio,
    expected_max_sharpe,
    expected_max_unit_z,
    norm_ppf,
    probabilistic_sharpe_ratio,
    sharpe_standard_error,
)
from core.anti_overfitting import DeflatedSharpeRatio
from core.institutional_friction_engine import DeflatedSharpeEngine

Q = 252


def _returns(n: int = 500) -> np.ndarray:
    """確定性、輕微左偏的日報酬序列（不用隨機種子，測試可重現）。"""
    return np.array([0.0013 if i % 3 else -0.0008 for i in range(n)], dtype=float)


def _moments(rets) -> dict:
    m = calc_moments(list(rets))
    return {
        "observed_sr": m["sharpe_ratio"] * math.sqrt(Q),
        "n_samples": m["n"],
        "skewness": m["skewness"],
        "kurtosis": m["kurtosis"],
    }


def _trials_with_variance(k: int, variance: float) -> np.ndarray:
    """K 個零均值、樣本變異數 (ddof=1) 恰為 variance 的試驗夏普。"""
    if k < 2:
        return np.zeros(max(1, k), dtype=float)
    a = math.sqrt(variance * (k - 1) / k)
    half = k // 2
    return np.array([-a] * half + [a] * (k - half), dtype=float)


# =============================================================================
# 1. 簽名契約：V 是必要參數，不是隱含預設值
# =============================================================================
class TestRequiredTrialVariance:
    def test_primitives_have_no_default_trial_variance(self):
        for fn in (expected_max_sharpe, deflated_sharpe_ratio):
            params = inspect.signature(fn).parameters
            assert "var_trials" in params
            assert params["var_trials"].default is inspect.Parameter.empty, (
                f"{fn.__name__} 不得為 var_trials 提供隱含預設值"
            )

    def test_missing_variance_is_a_type_error(self):
        with pytest.raises(TypeError):
            expected_max_sharpe(100)  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            deflated_sharpe_ratio(observed_sr=2.0, n_trials=100)  # type: ignore[call-arg]

    def test_legacy_wrappers_share_one_default(self):
        """兩個舊入口的預設值必須是同一個常數，否則同一輸入會再現矛盾結論。"""
        sig_anti = inspect.signature(DeflatedSharpeRatio.test_dsr).parameters
        assert sig_anti["variance_sr"].default == DEFAULT_TRIAL_VARIANCE
        sig_analyze = inspect.signature(analyze_returns_dsr).parameters
        assert sig_analyze["var_trials"].default == DEFAULT_TRIAL_VARIANCE


# =============================================================================
# 2. 三個入口數值一致
# =============================================================================
class TestThreeEntryPointsAgree:
    @pytest.mark.parametrize("variance", [0.0, 0.25, 0.5, 1.0, 4.0])
    @pytest.mark.parametrize("k", [1, 2, 100])
    def test_same_inputs_same_probability(self, k, variance):
        rets = _returns()
        m = _moments(rets)
        trials = _trials_with_variance(k, variance)

        core = deflated_sharpe_ratio(
            observed_sr=m["observed_sr"],
            n_trials=k,
            var_trials=variance,
            n_samples=m["n_samples"],
            skewness=m["skewness"],
            kurtosis=m["kurtosis"],
            periods_per_year=Q,
        )
        anti = DeflatedSharpeRatio.test_dsr(
            observed_sharpe=m["observed_sr"],
            n_periods=m["n_samples"],
            n_trials=k,
            skewness=m["skewness"],
            kurtosis=m["kurtosis"],
            periods_per_year=Q,
            variance_sr=variance,
        )
        engine = DeflatedSharpeEngine.compute_dsr(
            best_returns=rets,
            all_trials_sr=trials,
            annualization_factor=Q,
        )

        assert anti["prob_sharpe_ratio"] == pytest.approx(
            core["deflated_sharpe_ratio"], abs=1e-9)
        assert engine["deflated_sharpe_ratio"] == pytest.approx(
            core["deflated_sharpe_ratio"], abs=1e-9)
        # 兩個轉接層的基準只保留 3 位小數，容許半個末位的進位
        assert anti["expected_max_sharpe_benchmark"] == pytest.approx(
            core["expected_max_null_sr"], abs=1.5e-3)
        assert engine["expected_max_noise_sharpe"] == pytest.approx(
            core["expected_max_null_sr"], abs=1.5e-3)
        assert engine["observed_sharpe"] == pytest.approx(
            core["observed_sr"], abs=1e-3)

    def test_psr_entry_points_agree(self):
        rets = _returns(300)
        m = _moments(rets)
        for benchmark in (0.0, 0.5, 1.5):
            core = probabilistic_sharpe_ratio(
                observed_sr=m["observed_sr"],
                benchmark_sr=benchmark,
                n_samples=m["n_samples"],
                skewness=m["skewness"],
                kurtosis=m["kurtosis"],
                periods_per_year=Q,
            )
            engine = DeflatedSharpeEngine.compute_psr(
                rets, benchmark_sr=benchmark, annualization_factor=Q)
            assert engine == pytest.approx(core, abs=1e-9)

    def test_audit_case_no_longer_contradicts_itself(self):
        """
        審計案例：SR=2.0 (年化), n=1000, K=100。

        舊碼的「0.9999 vs 0.1463」是兩個缺陷疊加：
          a) deflated_sharpe_ratio 未收到 periods_per_year，把年化 SR=2.0 當成單期 SR
             （se≈0.055 而非 0.504）——光這一項就足以得到 0.9999；
          b) 兩邊的試驗變異數預設值不同 (0.5 vs 1.0)，在正確頻率下把 0.662 壓到 0.146。
        現在 V 必須明說，頻率也必須明說；同一口徑下三個入口只會有一個答案。
        """
        kw = dict(observed_sr=2.0, n_samples=1000, periods_per_year=Q)
        v_half = deflated_sharpe_ratio(n_trials=100, var_trials=0.5, **kw)
        v_one = deflated_sharpe_ratio(n_trials=100, var_trials=1.0, **kw)
        assert v_half["deflated_sharpe_ratio"] == pytest.approx(0.6619, abs=2e-4)
        assert v_one["deflated_sharpe_ratio"] == pytest.approx(0.1463, abs=2e-4)
        # 光是 V 從 0.5 換成 1.0，就把結論從「顯著」翻成「拒絕」——
        # 這正是 V 不能有隱含預設值的原因。
        assert v_half["is_significant"] is False
        assert v_one["is_significant"] is False

        default_anti = DeflatedSharpeRatio.test_dsr(2.0, 1000, 100)
        explicit_core = deflated_sharpe_ratio(
            n_trials=100, var_trials=DEFAULT_TRIAL_VARIANCE, **kw)
        assert default_anti["prob_sharpe_ratio"] == pytest.approx(
            explicit_core["deflated_sharpe_ratio"], abs=1e-9)

        # 第三條舊入口 (analyze_returns_dsr) 的預設值也必須是同一個常數
        rets = _returns(1000)
        implied = analyze_returns_dsr(rets, n_trials=100)
        explicit = analyze_returns_dsr(
            rets, n_trials=100, var_trials=DEFAULT_TRIAL_VARIANCE)
        assert implied["trial_variance"] == DEFAULT_TRIAL_VARIANCE
        assert implied["deflated_sharpe_ratio"] == explicit["deflated_sharpe_ratio"]

    def test_frequency_must_be_stated(self):
        """同一數字在「單期」與「年化」下是不同量，不得期待同一答案。"""
        per_period = deflated_sharpe_ratio(
            observed_sr=2.0, n_trials=100, var_trials=1.0, n_samples=1000)
        annualized = deflated_sharpe_ratio(
            observed_sr=2.0, n_trials=100, var_trials=1.0, n_samples=1000,
            periods_per_year=Q)
        assert per_period["deflated_sharpe_ratio"] == 0.0
        assert annualized["deflated_sharpe_ratio"] == pytest.approx(0.1463, abs=2e-4)


# =============================================================================
# 3. E[max SR] 的理論性質：c(K) 單調、有界、次線性
# =============================================================================
class TestExpectedMaximumTerm:
    def test_unit_term_matches_closed_form(self):
        for k in (2, 5, 10, 100, 1000):
            expected = (
                (1.0 - EULER_MASCHERONI) * norm_ppf(1.0 - 1.0 / k)
                + EULER_MASCHERONI * norm_ppf(1.0 - 1.0 / (k * math.e))
            )
            assert expected_max_unit_z(k) == pytest.approx(expected, abs=1e-12)

    def test_k1_has_no_selection_term(self):
        assert expected_max_unit_z(1) == 0.0
        assert expected_max_sharpe(1, 1.0) == 0.0
        assert expected_max_sharpe(1, 0.5) == 0.0

    def test_scales_linearly_with_dispersion(self):
        c100 = expected_max_unit_z(100)
        assert expected_max_sharpe(100, 4.0) == pytest.approx(2.0 * c100, abs=1e-12)
        assert expected_max_sharpe(100, 0.25) == pytest.approx(0.5 * c100, abs=1e-12)

    def test_monotone_and_bounded_by_sqrt_two_log_k(self):
        prev = 0.0
        prev_ratio = 0.0
        for k in (2, 3, 5, 10, 50, 100, 1000, 10_000, 1_000_000):
            c = expected_max_unit_z(k)
            upper = math.sqrt(2.0 * math.log(k))
            assert c > prev, f"c(K) 在 K={k} 未嚴格遞增"
            assert c < upper, f"c(K) 在 K={k} 超過 sqrt(2 ln K) 上界"
            ratio = c / upper
            assert ratio > prev_ratio, "c(K)/sqrt(2 ln K) 應單調趨近 1"
            prev, prev_ratio = c, ratio
        assert prev_ratio > 0.85  # 次線性成長，緩慢逼近上界

    def test_zero_dispersion_means_no_deflation(self):
        assert expected_max_sharpe(10_000, 0.0) == 0.0


# =============================================================================
# 4. 機率對 (K, V) 單調
# =============================================================================
class TestMonotonicity:
    def test_dsr_strictly_decreases_with_trial_count(self):
        values = [deflated_sharpe_ratio(
            observed_sr=1.0, n_trials=k, var_trials=0.25,
            n_samples=1000, periods_per_year=Q
        )["deflated_sharpe_ratio"] for k in (1, 2, 5, 10, 50, 100, 500, 2000)]
        assert all(b < a for a, b in zip(values, values[1:])), values

    def test_dsr_strictly_decreases_with_trial_dispersion(self):
        values = [deflated_sharpe_ratio(
            observed_sr=1.0, n_trials=100, var_trials=v,
            n_samples=1000, periods_per_year=Q
        )["deflated_sharpe_ratio"] for v in (0.01, 0.05, 0.1, 0.25, 0.5)]
        assert all(b < a for a, b in zip(values, values[1:])), values

    def test_expected_max_monotone_in_variance(self):
        vals = [expected_max_sharpe(100, v) for v in (0.0, 0.1, 0.5, 1.0, 2.0)]
        assert vals == sorted(vals)
        assert len(set(vals)) == len(vals)

    def test_observed_sr_above_dispersion_passes_otherwise_fails(self):
        strong = deflated_sharpe_ratio(
            observed_sr=5.0, n_trials=10, var_trials=0.25,
            n_samples=1000, periods_per_year=Q)
        weak = deflated_sharpe_ratio(
            observed_sr=0.2, n_trials=10, var_trials=0.25,
            n_samples=1000, periods_per_year=Q)
        assert strong["is_significant"] is True
        assert weak["is_significant"] is False


# =============================================================================
# 5. 邊界與非法輸入
# =============================================================================
class TestEdges:
    @pytest.mark.parametrize("n_samples", [0, 1, 2])
    def test_insufficient_samples_stay_neutral(self, n_samples):
        assert probabilistic_sharpe_ratio(3.0, 0.0, n_samples=n_samples) == 0.5

    def test_zero_sharpe_is_coin_flip(self):
        assert probabilistic_sharpe_ratio(0.0, 0.0, n_samples=500) == 0.5

    def test_negative_sharpe_below_half(self):
        assert probabilistic_sharpe_ratio(-1.0, 0.0, n_samples=500) < 0.5

    def test_variance_zero_is_allowed(self):
        res = deflated_sharpe_ratio(
            observed_sr=2.0, n_trials=100, var_trials=0.0, n_samples=1000)
        assert res["expected_max_null_sr"] == 0.0
        assert res["deflated_sharpe_ratio"] > 0.95

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.5])
    def test_bad_variance_rejected(self, bad):
        with pytest.raises(ValueError):
            expected_max_sharpe(10, bad)
        with pytest.raises(ValueError):
            deflated_sharpe_ratio(
                observed_sr=2.0, n_trials=10, var_trials=bad, n_samples=100)

    @pytest.mark.parametrize("bad_k", [0, -3, 2.5, float("nan"), float("inf"), True])
    def test_bad_trial_count_rejected(self, bad_k):
        with pytest.raises(ValueError):
            expected_max_sharpe(bad_k, 1.0)
        with pytest.raises(ValueError):
            deflated_sharpe_ratio(
                observed_sr=2.0, n_trials=bad_k, var_trials=1.0, n_samples=100)

    @pytest.mark.parametrize("field,value", [
        ("observed_sr", float("nan")),
        ("observed_sr", float("inf")),
        ("benchmark_sr", float("nan")),
        ("skewness", float("nan")),
        ("kurtosis", float("nan")),
        ("kurtosis", -1.0),
    ])
    def test_nan_and_invalid_moments_rejected(self, field, value):
        kw = dict(observed_sr=1.0, benchmark_sr=0.0, n_samples=500,
                  skewness=0.0, kurtosis=3.0)
        kw[field] = value
        with pytest.raises(ValueError):
            probabilistic_sharpe_ratio(**kw)

    def test_non_positive_variance_of_sr_is_rejected_not_coerced(self):
        # 1 - 3*SR + ((3-1)/4)*SR^2 在 SR=1, γ3=3 時為負 → 不得默默夾成 1e-6
        with pytest.raises(ValueError):
            probabilistic_sharpe_ratio(
                1.0, 0.0, n_samples=500, skewness=3.0, kurtosis=3.0)

    def test_bad_periods_rejected(self):
        with pytest.raises(ValueError):
            probabilistic_sharpe_ratio(1.0, 0.0, n_samples=500, periods_per_year=0)


# =============================================================================
# 6. 標準誤公式單一化（頻率一致性）
# =============================================================================
class TestStandardError:
    def test_matches_closed_form_annually(self):
        sr, n, sk, ku = 2.0, 1000, -0.3, 4.0
        expected = math.sqrt(
            Q * (1.0 - sk * (sr / math.sqrt(Q)) + ((ku - 1.0) / 4.0) * (sr / math.sqrt(Q)) ** 2)
            / (n - 1)
        )
        assert sharpe_standard_error(sr, n, sk, ku, Q) == pytest.approx(expected, rel=1e-12)

    def test_scale_invariance(self):
        """年化標準誤 = 單期標準誤 × √q。"""
        daily = 0.126
        se_daily = sharpe_standard_error(daily, 500, -0.2, 3.5)
        se_ann = sharpe_standard_error(daily * math.sqrt(Q), 500, -0.2, 3.5, Q)
        assert se_ann == pytest.approx(se_daily * math.sqrt(Q), rel=1e-12)

    def test_z_statistic_consistent_with_psr(self):
        res = DeflatedSharpeRatio.test_dsr(
            observed_sharpe=2.0, n_periods=500, n_trials=20, variance_sr=0.5)
        z_from_psr = norm_ppf(res["prob_sharpe_ratio"])
        assert res["z_statistic"] == pytest.approx(z_from_psr, abs=5e-3)


# =============================================================================
# 7. 陣列入口以「離散度」而非「平均值」代入虛無假設
# =============================================================================
class TestEngineUsesDispersion:
    def test_equals_scalar_formula_with_sample_variance(self):
        for trials in (
            np.array([-1.0, -0.5, 0.0, 0.5, 1.0]),
            np.array([0.0, 0.0, 0.0, 2.0]),
            np.array([3.0, 3.2, 2.8]),
        ):
            k = trials.size
            var = float(np.var(trials, ddof=1))
            assert DeflatedSharpeEngine.expected_maximum_sr(trials) == pytest.approx(
                expected_max_sharpe(k, var), rel=1e-12)

    def test_shift_invariant_because_null_mean_is_zero(self):
        """把所有試驗夏普同時平移，不得改變 SR*₀（平均值不是虛無假設的一部分）。"""
        base = np.array([-0.6, -0.2, 0.2, 0.6])
        assert DeflatedSharpeEngine.expected_maximum_sr(base) == pytest.approx(
            DeflatedSharpeEngine.expected_maximum_sr(base + 5.0), rel=1e-12)

    def test_single_trial_has_no_deflation(self):
        assert DeflatedSharpeEngine.expected_maximum_sr(np.array([1.7])) == 0.0

    def test_degenerate_trials_have_zero_variance_and_no_benchmark(self):
        assert DeflatedSharpeEngine.expected_maximum_sr(np.full(20, 0.4)) == 0.0

    def test_empty_or_nonfinite_trials_rejected(self):
        with pytest.raises(ValueError):
            DeflatedSharpeEngine.expected_maximum_sr(np.array([]))
        with pytest.raises(ValueError):
            DeflatedSharpeEngine.expected_maximum_sr(np.array([0.1, float("nan")]))

    def test_nonfinite_returns_rejected(self):
        with pytest.raises(ValueError):
            DeflatedSharpeEngine.compute_dsr(
                best_returns=np.array([0.01, float("nan"), 0.02]),
                all_trials_sr=np.array([0.1, 0.2]),
            )
