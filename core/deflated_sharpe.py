# -*- coding: utf-8 -*-
"""
core/deflated_sharpe.py
Marcos López de Prado Deflated Sharpe Ratio (DSR) & Probabilistic Sharpe Ratio (PSR) Engine
==========================================================================================
Paper: Bailey, D. H., & López de Prado, M. (2014).
"The Deflated Sharpe Ratio: Correcting for Selection Bias, Backtest Overfitting and Non-Normality."
Journal of Portfolio Management, 40(5), 94-107.

本模組是 PSR / DSR 的**唯一實作處 (SSOT)**。`core/anti_overfitting.py`
(`DeflatedSharpeRatio`) 與 `core/institutional_friction_engine.py`
(`DeflatedSharpeEngine`) 只做參數轉接，不得再自行推導公式。

實作的三條閉式解 (全部以「單期」量綱定義，年化由 periods_per_year 正規換算)：

1. 機率夏普比率 (PSR, Bailey & López de Prado 2012, "The Sharpe Ratio Efficient Frontier")
       PSR(SR*) = Φ( (ŜR − SR*) / σ̂(ŜR) )
       σ̂(ŜR)   = √( (1 − γ₃·ŜR + ((γ₄−1)/4)·ŜR²) / (n−1) )
   其中 ŜR 為單期夏普、γ₃ 偏態、γ₄ **原始**峰態 (常態 = 3)。

2. 虛無假設下 K 次試驗的最大夏普期望 (Bailey & López de Prado 2014, 附錄)
       SR*₀ = √V · c(K)
       c(K) = (1 − γ)·Φ⁻¹(1 − 1/K) + γ·Φ⁻¹(1 − 1/(K·e)),  γ = Euler–Mascheroni
   推導前提是「K 個試驗在虛無假設下皆為零期望夏普、變異數同為 V 的獨立常態」，
   即 SR_k ~ N(0, V)。因此 SR*₀ 只用**試驗間離散度** V，不含試驗夏普的平均值
   (平均值正是被檢定的訊號，不是虛無假設的一部分)。
   c(K) 的性質 (理論要求，測試已釘死)：c(1) = 0、c(K) 對 K 嚴格單調遞增、
   0 < c(K) < √(2·ln K)，且 c(K)/√(2·ln K) → 1 (次線性、無上界但緩慢成長)。

3. 降幅夏普比率
       DSR = PSR(SR*₀)

V (trial variance) **必須由呼叫端明確提供**：本模組不提供隱含預設值，因為
V 的語義是「這輪研究實際嘗試過的策略夏普分散度」，無法由 (K, n) 反推。
V 的單位 = observed_sr 的平方 (年化觀測 → 年化變異數；日頻觀測 → 日頻變異數)。
"""

import math
from typing import List, Dict, Any, Tuple, Optional

EULER_MASCHERONI = 0.57721566490153286

# 唯一允許的「邊界預設值」：給仍保有舊簽名的轉接層 (anti_overfitting / 終端 API /
#   empirical_tracker) 在呼叫端未提供 V 時使用。2026-10-20 之前各處分別硬寫 0.5 與
#   1.0，導致同一組輸入 (SR=2.0, n=1000, K=100) 同時得到 DSR=0.9999 (顯著) 與
#   0.1463 (拒絕) 的矛盾結論。現在只有這一個數字，且僅存在於轉接層。
#   取 1.0 而非 0.5：基準夏普較高 → DSR 較低，屬 fail-closed 方向。
DEFAULT_TRIAL_VARIANCE = 1.0


def norm_cdf(x: float) -> float:
    """標準常態分佈累積機率函數 Φ(x)"""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def norm_ppf(p: float) -> float:
    """
    標準常態分佈分位數函數 (Inverse CDF / Probit)
    採用 Peter J. Acklam 演算法 (精確度絕對誤差 < 1.15e-9)，純原生 Python 實現
    """
    if p <= 0.0:
        return -8.0
    if p >= 1.0:
        return 8.0
    if p == 0.5:
        return 0.0

    # 系數常數表
    a = [-3.969683028665376e+01, 2.209460984245205e+02,
         -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02,
         -1.556989798598866e+02, 6.680131188771972e+01,
         -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01,
         -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01,
         2.445134137142996e+00, 3.754408661907416e+00]

    p_low = 0.02425
    p_high = 1.0 - p_low

    if p_low <= p <= p_high:
        q = p - 0.5
        r = q * q
        return (((((a[0]*r + a[1])*r + a[2])*r + a[3])*r + a[4])*r + a[5])*q / \
               (((((b[0]*r + b[1])*r + b[2])*r + b[3])*r + b[4])*r + 1.0)
    elif p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / \
               ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)
    else:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0]*q + c[1])*q + c[2])*q + c[3])*q + c[4])*q + c[5]) / \
                ((((d[0]*q + d[1])*q + d[2])*q + d[3])*q + 1.0)


# =============================================================================
# 輸入驗證 (fail closed: NaN / inf / 非法試驗數一律報錯，不默默夾值)
# =============================================================================
def _require_finite(name: str, value: Any, minimum: Optional[float] = None) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} 必須為實數，收到布林值 {value!r}")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必須為實數，收到 {value!r}")
    if not math.isfinite(v):
        raise ValueError(f"{name} 必須為有限實數，收到 {value!r}")
    if minimum is not None and v < minimum:
        raise ValueError(f"{name} 必須 >= {minimum}，收到 {value!r}")
    return v


def _require_trial_count(n_trials: Any) -> int:
    if isinstance(n_trials, bool):
        raise ValueError(f"n_trials 必須為正整數，收到布林值 {n_trials!r}")
    try:
        f = float(n_trials)
    except (TypeError, ValueError):
        raise ValueError(f"n_trials 必須為正整數，收到 {n_trials!r}")
    if not math.isfinite(f) or f != int(f) or int(f) < 1:
        raise ValueError(f"n_trials 必須為 >= 1 的整數，收到 {n_trials!r}")
    return int(f)


def _require_sample_count(n_samples: Any) -> int:
    if isinstance(n_samples, bool):
        raise ValueError(f"n_samples 必須為非負整數，收到布林值 {n_samples!r}")
    try:
        f = float(n_samples)
    except (TypeError, ValueError):
        raise ValueError(f"n_samples 必須為非負整數，收到 {n_samples!r}")
    if not math.isfinite(f) or f != int(f) or int(f) < 0:
        raise ValueError(f"n_samples 必須為 >= 0 的整數，收到 {n_samples!r}")
    return int(f)


def _require_periods(periods_per_year: Optional[Any]) -> float:
    if periods_per_year is None:
        return 1.0
    q = _require_finite("periods_per_year", periods_per_year)
    if q < 1.0:
        raise ValueError(f"periods_per_year 必須 >= 1，收到 {periods_per_year!r}")
    return q


# =============================================================================
# 統計矩
# =============================================================================
def calc_moments(returns: List[float], periods_per_year: int = 252) -> Dict[str, float]:
    """
    計算收益率序列之高階統計矩 (Mean, Variance, Skewness, Kurtosis, Sharpe Ratio)
    """
    q = max(1, int(periods_per_year))
    clean_r: List[float] = []
    for x in returns:
        if x is None or isinstance(x, bool):
            continue
        try:
            fx = float(x)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fx):
            clean_r.append(fx)
    n = len(clean_r)
    if n < 3:
        return {
            "n": n, "mean": 0.0, "std": 0.0, "skewness": 0.0,
            "kurtosis": 3.0, "excess_kurtosis": 0.0, "sharpe_ratio": 0.0,
            "annualized_sharpe_ratio": 0.0
        }

    mean = sum(clean_r) / n
    diffs = [x - mean for x in clean_r]
    var = sum(d * d for d in diffs) / (n - 1)
    if var <= 1e-18:
        # 零波動常數報酬序列不得以 1e-6 分母偽造數萬倍夏普比率
        return {
            "n": n,
            "mean": mean,
            "std": 0.0,
            "skewness": 0.0,
            "kurtosis": 3.0,
            "excess_kurtosis": 0.0,
            "sharpe_ratio": 0.0,
            "annualized_sharpe_ratio": 0.0
        }
    std = math.sqrt(var)

    # 標準化矩 (以一致的母體二階矩標準化偏態與峰態)
    m2 = sum(d * d for d in diffs) / n
    std_pop = math.sqrt(max(1e-18, m2))
    m3 = sum(d ** 3 for d in diffs) / n
    m4 = sum(d ** 4 for d in diffs) / n

    skewness = m3 / (std_pop ** 3) if std_pop > 0 else 0.0
    kurtosis = m4 / (std_pop ** 4) if std_pop > 0 else 3.0
    excess_kurt = kurtosis - 3.0

    sr = (mean / std) if std > 0 else 0.0
    sr_ann = sr * math.sqrt(q)

    return {
        "n": n,
        "mean": mean,
        "std": std,
        "skewness": round(skewness, 4),
        "kurtosis": round(kurtosis, 4),
        "excess_kurtosis": round(excess_kurt, 4),
        "sharpe_ratio": round(sr, 4),
        "annualized_sharpe_ratio": round(sr_ann, 4)
    }


# =============================================================================
# 夏普比率漸近標準誤 (PSR / DSR / 轉接層共用的唯一公式)
# =============================================================================
def sharpe_standard_error(
    observed_sr: float,
    n_samples: int,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    periods_per_year: Optional[float] = None
) -> float:
    """
    σ̂(ŜR) = √( (1 − γ₃·ŜR + ((γ₄−1)/4)·ŜR²) / (n−1) )，以 observed_sr 的量綱回傳。

    年化 (periods_per_year=q>1) 時：先換算單期 ŜR = SR/√q 代入封閉解，
    再乘回 √q —— 即 se_ann = √(q·term/(n−1))，與單期口徑完全等價。
    term <= 0 代表輸入的 (偏態, 峰態, 夏普) 使漸近變異數非正定，屬無效輸入。
    """
    sr = _require_finite("observed_sr", observed_sr)
    n = _require_sample_count(n_samples)
    sk = _require_finite("skewness", skewness)
    ku = _require_finite("kurtosis", kurtosis, minimum=0.0)
    q = _require_periods(periods_per_year)

    sr_period = sr / math.sqrt(q) if q > 1.0 else sr
    term = 1.0 - sk * sr_period + ((ku - 1.0) / 4.0) * (sr_period ** 2)
    if not math.isfinite(term) or term <= 0.0:
        raise ValueError(
            "INVALID_MOMENT_CONFIGURATION: 1 - skewness*SR + ((kurtosis-1)/4)*SR^2 <= 0，"
            f"漸近變異數非正定 (sr={observed_sr!r}, skew={skewness!r}, kurt={kurtosis!r})"
        )
    return math.sqrt(q * term / max(1, n - 1))


# =============================================================================
# E[max SR] 的無量綱核心項 c(K)
# =============================================================================
def expected_max_unit_z(n_trials: int) -> float:
    """
    c(K) = (1 − γ)·Φ⁻¹(1 − 1/K) + γ·Φ⁻¹(1 − 1/(K·e))

    這是「K 個獨立標準常態最大值」的期望 (Euler–Mascheroni 展開)，
    亦即單位變異數下的 E[max SR]。K=1 時無選擇偏誤，定義為 0。
    """
    k = _require_trial_count(n_trials)
    if k <= 1:
        return 0.0
    q1 = norm_ppf(1.0 - (1.0 / k))
    q2 = norm_ppf(1.0 - (1.0 / (k * math.e)))
    return (1.0 - EULER_MASCHERONI) * q1 + EULER_MASCHERONI * q2


def expected_max_sharpe(n_trials: int, var_trials: float) -> float:
    """
    SR*₀ = √V · c(K)   (Bailey & López de Prado 2014, 附錄；虛無假設 E[SR_k] = 0)

    var_trials 必須明確提供，且與 observed_sr 同量綱的平方：
      - 年化觀測 → 年化夏普變異數
      - 日頻觀測 → 日頻夏普變異數
    K=1 或 V=0 時無選擇偏誤，回傳 0.0 (不再以 0.001 下限默默夾值)。
    """
    k = _require_trial_count(n_trials)
    v = _require_finite("var_trials", var_trials, minimum=0.0)
    if k <= 1 or v == 0.0:
        return 0.0
    return math.sqrt(v) * expected_max_unit_z(k)


# =============================================================================
# PSR / DSR
# =============================================================================
def probabilistic_sharpe_ratio(
    observed_sr: float,
    benchmark_sr: float = 0.0,
    n_samples: int = 100,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    periods_per_year: Optional[int] = None
) -> float:
    """
    PSR(SR*) = P(True SR > SR*) = Φ((ŜR − SR*) / σ̂(ŜR))

    n_samples <= 2 時無法定義漸近標準誤，回傳中性 0.5 (「證據不足，不得宣稱顯著」)。
    """
    sr = _require_finite("observed_sr", observed_sr)
    bench = _require_finite("benchmark_sr", benchmark_sr)
    n = _require_sample_count(n_samples)
    if n <= 2:
        return 0.5

    se = sharpe_standard_error(
        observed_sr=sr,
        n_samples=n,
        skewness=skewness,
        kurtosis=kurtosis,
        periods_per_year=periods_per_year
    )
    return round(norm_cdf((sr - bench) / se), 4)


def deflated_sharpe_ratio(
    observed_sr: float,
    n_trials: int,
    var_trials: float,
    n_samples: int = 100,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    periods_per_year: Optional[int] = None
) -> Dict[str, Any]:
    """
    Deflated Sharpe Ratio (DSR) 核心檢驗
    -----------------------------------
    DSR = PSR(SR*₀)，SR*₀ = √V·c(K)。評估在 K 次策略試驗與非常態分佈下，
    觀測夏普比率是否具有統計顯著性 (DSR >= 0.95 為真顯著)。

    var_trials 為**必要參數** (無預設)：它描述這輪研究實際嘗試過的策略夏普
    分散度，無法由 (K, n) 推出；給錯值等於給錯檢定。

    periods_per_year 未給定 (None) 表示 observed_sr / var_trials 皆為**單期**量；
    給定 q (>1) 則兩者皆為年化量。頻率不明講就會把年化 SR 當單期 SR 而高估顯著性。
    """
    k = _require_trial_count(n_trials)
    v = _require_finite("var_trials", var_trials, minimum=0.0)

    sr_benchmark = expected_max_sharpe(k, v)
    dsr = probabilistic_sharpe_ratio(
        observed_sr=observed_sr,
        benchmark_sr=sr_benchmark,
        n_samples=n_samples,
        skewness=skewness,
        kurtosis=kurtosis,
        periods_per_year=periods_per_year
    )

    is_significant = dsr >= 0.95
    verdict = (
        f"[通過] 統計真顯著 (DSR={dsr*100:.1f}% >= 95%門檻，克服 {k} 次試驗資料窺探偏誤)"
        if is_significant else
        f"[警告] 偽發現警告 (DSR={dsr*100:.1f}% < 95%門檻，在 {k} 次試驗下高機率為過度擬合噪聲)"
    )

    return {
        "observed_sr": round(float(observed_sr), 4),
        "n_trials": k,
        "trial_variance": round(v, 4),
        "expected_max_null_sr": round(sr_benchmark, 4),
        "deflated_sharpe_ratio": dsr,
        "is_significant": is_significant,
        "verdict": verdict
    }


def analyze_returns_dsr(
    returns: List[float],
    n_trials: int = 1,
    var_trials: float = DEFAULT_TRIAL_VARIANCE,
    annualized: bool = True,
    periods_per_year: int = 252
) -> Dict[str, Any]:
    """
    一鍵對收益率序列執行完整矩計算與 DSR 檢定。

    量綱契約：observed_sr 由 calc_moments 的單期夏普乘 √periods_per_year 得到，
    因此 var_trials 必須是**同一口徑** (年化) 的試驗夏普變異數。本函式不對
    var_trials 做任何年化縮放 (乘 252 會把基準夏普膨脹到 17+，使所有策略被拒)。
    var_trials 無預設值以外的隱含假設；轉接層請顯式傳入。
    """
    m = calc_moments(returns, periods_per_year=periods_per_year)
    obs_sr = m["sharpe_ratio"]
    if annualized:
        obs_sr = obs_sr * math.sqrt(periods_per_year)

    res = deflated_sharpe_ratio(
        observed_sr=obs_sr,
        n_trials=n_trials,
        var_trials=var_trials,
        n_samples=m["n"],
        skewness=m["skewness"],
        kurtosis=m["kurtosis"],
        periods_per_year=periods_per_year if annualized else None
    )
    merged = dict(m)
    merged.update(res)
    if annualized:
        merged["annualized_sharpe_ratio"] = m["annualized_sharpe_ratio"]
    return merged


__all__ = [
    "EULER_MASCHERONI",
    "DEFAULT_TRIAL_VARIANCE",
    "norm_cdf",
    "norm_ppf",
    "calc_moments",
    "sharpe_standard_error",
    "expected_max_unit_z",
    "expected_max_sharpe",
    "probabilistic_sharpe_ratio",
    "deflated_sharpe_ratio",
    "analyze_returns_dsr",
]
