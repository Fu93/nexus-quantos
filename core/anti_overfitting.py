# -*- coding: utf-8 -*-
"""
core/anti_overfitting.py
================================================================================
金融機器學習防過擬合與多重檢定驗證引擎 (Anti-Overfitting & DSR Engine)
================================================================================
量化原理與架構：
1. 組合清洗交叉驗證 (Combinatorial Purged Cross-Validation, CPCV - Marcos López de Prado, 2018):
   - 藉由 C(N, k) 組合生成多條回測路徑，徹底解決傳統 K-Fold 的時間序列資訊洩漏。
   - Purging (樣本清洗): 移除訓練集中標籤持有期跨入測試集的樣本。
   - Embargoing (冷卻隔離): 在測試集後插入自相關阻斷冷卻期。
2. 降幅夏普率檢驗 (Deflated Sharpe Ratio, DSR):
   校正策略試錯次數 (K 次多重檢定)、偏態 (Skewness) 與峰態 (Kurtosis)：
   PSR(SR*) = Phi( (SR - SR*) * sqrt(T - 1) / sqrt(1 - gamma_3 * SR + (gamma_4 - 1)/4 * SR^2) )
   若 PSR < 0.95，判定為統計無效之過擬合偽 Alpha。
3. 輸出符合機構級終端規範，零 Emoji 裝飾。
"""

import sys
import math
import itertools
import numpy as np
from typing import Dict, Any, List, Optional, Tuple, Generator
from scipy.stats import norm

# 2026-10-20 (統計 SSOT): PSR / DSR / E[max SR] 一律委託 core.deflated_sharpe，
#   本檔不再持有任何統計常數或近似式；預設 V 也只取該模組的單一常數。
from core.deflated_sharpe import (
    DEFAULT_TRIAL_VARIANCE,
    expected_max_sharpe,
    probabilistic_sharpe_ratio,
    sharpe_standard_error,
)

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


class CombinatorialPurgedCV:
    """
    CPCV: 組合清洗交叉驗證器
    """

    def __init__(self, n_splits: int = 6, n_test_splits: int = 2, embargo_pct: float = 0.01):
        assert n_splits > n_test_splits >= 1
        self.n_splits = n_splits
        self.n_test_splits = n_test_splits
        self.embargo_pct = embargo_pct

    def split(
        self,
        event_times: np.ndarray,
        label_end_times: np.ndarray
    ) -> Generator[Tuple[np.ndarray, np.ndarray], None, None]:
        """
        生成滿足 Purging 與 Embargoing 約束的 (train_indices, test_indices)
        """
        n_samples = len(event_times)
        indices = np.arange(n_samples)
        unique_times = np.unique(event_times)
        # 多標的橫斷面面板若存在重複交易日，按唯一日曆日切塊，確保同一交易日不會同時橫跨訓練集與測試集
        if len(unique_times) >= self.n_splits and len(unique_times) < n_samples:
            time_bounds = np.linspace(0, len(unique_times), self.n_splits + 1, dtype=int)
            chunks = [
                np.where((event_times >= unique_times[time_bounds[i]]) & (event_times <= unique_times[time_bounds[i + 1] - 1]))[0]
                for i in range(self.n_splits)
                if time_bounds[i + 1] > time_bounds[i]
            ]
        else:
            split_bounds = np.linspace(0, n_samples, self.n_splits + 1, dtype=int)
            chunks = [indices[split_bounds[i]:split_bounds[i + 1]] for i in range(self.n_splits)]

        test_combinations = list(itertools.combinations(range(len(chunks)), self.n_test_splits))
        embargo_size = int(n_samples * self.embargo_pct)

        for combo in test_combinations:
            test_indices = np.concatenate([chunks[i] for i in combo])
            test_indices.sort()

            # 初始訓練遮罩 (排除測試集本身)
            train_mask = np.ones(n_samples, dtype=bool)
            train_mask[test_indices] = False

            # 針對每一個測試分塊個別執行 Purging 與 Embargoing
            for c in combo:
                c_indices = chunks[c]
                if len(c_indices) == 0:
                    continue
                # 取整個測試分塊之真實最小起點與最大標籤終點（避免多標的面板末列標籤較短而漏清洗）
                c_start = np.min(event_times[c_indices])
                c_end = np.max(label_end_times[c_indices])

                # 1. Purging: 清除標籤持有期與該測試分塊重疊之訓練樣本
                purged_chunk = (label_end_times >= c_start) & (event_times <= c_end)
                train_mask[purged_chunk] = False

                # 2. Embargoing: 在測試分塊結束點之後插入冷卻期 (c_indices[-1] 本身屬於測試分塊，故從 +1 起算)
                embargo_start = int(np.max(c_indices)) + 1
                embargo_end = min(n_samples, embargo_start + embargo_size)
                train_mask[embargo_start:embargo_end] = False

            train_indices = np.where(train_mask)[0]
            if len(train_indices) > 0 and len(test_indices) > 0:
                yield train_indices, test_indices


class DeflatedSharpeRatio:
    """
    降幅夏普率 (Deflated Sharpe Ratio, DSR) 多重檢定校驗引擎
    底層數學委託 core.deflated_sharpe (SSOT)；本類別只做參數轉接，不自行推導公式。
    """

    @staticmethod
    def expected_maximum_sharpe(
        n_trials: int,
        variance_sr: float = DEFAULT_TRIAL_VARIANCE
    ) -> float:
        """
        E[max_K {SR}] = √V · c(K)  (Bailey & López de Prado 2014)
        variance_sr: 試驗夏普的變異數，量綱同 observed_sharpe 的平方。
        """
        return float(expected_max_sharpe(n_trials=n_trials, var_trials=variance_sr))

    @classmethod
    def test_dsr(
        cls,
        observed_sharpe: float,
        n_periods: int,
        n_trials: int = 100,
        skewness: float = 0.0,
        kurtosis: float = 3.0,
        periods_per_year: int = 252,
        benchmark_sr: Optional[float] = None,
        variance_sr: float = DEFAULT_TRIAL_VARIANCE
    ) -> Dict[str, Any]:
        """
        執行 DSR 統計檢驗 (嚴格遵循 Bailey & López de Prado 2014 頻率一致性定理)
        observed_sharpe: 年化夏普比率 (若 periods_per_year=1 則為單期夏普)
        n_periods: 樣本觀測期數 T (例如日頻天數)
        n_trials: 試錯參數組合總數 K
        periods_per_year: 年化頻率 (日頻=252, 週頻=52, 單期=1)
        variance_sr: 年化試驗夏普變異數 V (K>1 且未給 benchmark_sr 時才使用)
        """
        sr_ann = float(observed_sharpe)
        q = max(1, periods_per_year)

        # 1. 決定基準年化夏普比率 SR*：呼叫端指定，或由 SSOT 的 E[max SR] 導出
        if benchmark_sr is None:
            sr_benchmark = cls.expected_maximum_sharpe(n_trials, variance_sr)
        else:
            sr_benchmark = float(benchmark_sr)

        # 2. 委託 SSOT 計算精確 Probabilistic Sharpe Ratio
        psr_p_value = probabilistic_sharpe_ratio(
            observed_sr=sr_ann,
            benchmark_sr=sr_benchmark,
            n_samples=n_periods,
            skewness=skewness,
            kurtosis=kurtosis,
            periods_per_year=q
        )

        # 3. z 統計量：與 PSR 使用同一條標準誤公式 (SSOT)，確保兩者永不分歧
        se_ann = sharpe_standard_error(
            observed_sr=sr_ann,
            n_samples=n_periods,
            skewness=skewness,
            kurtosis=kurtosis,
            periods_per_year=q
        )
        z = (sr_ann - sr_benchmark) / se_ann

        is_stat_sig = psr_p_value >= 0.95
        is_overfit_rejected = not is_stat_sig

        return {
            "observed_sharpe": round(sr_ann, 3),
            "expected_max_sharpe_benchmark": round(sr_benchmark, 3),
            "n_trials": n_trials,
            "sample_periods": n_periods,
            "periods_per_year": q,
            "skewness": round(skewness, 2),
            "kurtosis": round(kurtosis, 2),
            "z_statistic": round(z, 3),
            "prob_sharpe_ratio": round(psr_p_value, 4),
            "is_stat_significant": is_stat_sig,
            "is_overfit_rejected": is_overfit_rejected,
            "verdict": "PASS_TRUE_ALPHA" if is_stat_sig else "REJECT_P_HACKED_OVERFIT",
            "comment": (
                f"在試錯 {n_trials} 次參數後，夏普率 {sr_ann:.2f} "
                f"{'通過' if is_stat_sig else '未通過'} 統計顯著性檢驗 "
                f"(基準閥值: {sr_benchmark:.2f}, 信心水準: {psr_p_value:.1%})。"
            )
        }


class ProbabilityOfBacktestOverfitting:
    """
    過擬合機率 (Probability of Backtest Overfitting, PBO)
    依據 Bailey, Borwein, López de Prado & Zhu (2016) 實作
    """

    @classmethod
    def calculate_pbo(
        cls,
        returns_matrix: np.ndarray,
        n_splits: int = 6,
        n_test_splits: int = 2
    ) -> Dict[str, Any]:
        """
        returns_matrix: 形狀 (T, N_configs)，各參數配置在 T 個時期的收益率
        """
        if returns_matrix.ndim != 2:
            raise ValueError("returns_matrix 必須為 2D 數組 (T, N_configs)")

        T, N = returns_matrix.shape
        if T < 20 or N < 2:
            return {"pbo": 0.5, "status": "INSUFFICIENT_CONFIGS_OR_SAMPLES"}

        cpcv = CombinatorialPurgedCV(n_splits=n_splits, n_test_splits=n_test_splits)
        dummy_events = np.arange(T)

        logits = []
        for train_idx, test_idx in cpcv.split(dummy_events, dummy_events):
            r_is = returns_matrix[train_idx]
            r_oos = returns_matrix[test_idx]

            # 樣本內最優策略索引 n*
            std_is = np.std(r_is, axis=0)
            sharpe_is = np.mean(r_is, axis=0) / np.where(std_is > 1e-8, std_is, 1e-8)
            n_star = int(np.argmax(sharpe_is))

            # 樣本外夏普
            std_oos = np.std(r_oos, axis=0)
            sharpe_oos = np.mean(r_oos, axis=0) / np.where(std_oos > 1e-8, std_oos, 1e-8)

            # 樣本外百分比排名 (Bailey et al. 2016: 1-indexed midrank / (N + 1)，消除 N=2 偏誤)
            less_cnt = float(np.sum(sharpe_oos < sharpe_oos[n_star]))
            eq_cnt = float(np.sum(sharpe_oos == sharpe_oos[n_star]))
            rank_oos = (less_cnt + 0.5 * eq_cnt + 0.5) / float(N + 1)
            w_bar = max(1e-4, min(1.0 - 1e-4, rank_oos))
            logit = math.log(w_bar / (1.0 - w_bar))
            logits.append(logit)

        if not logits:
            return {"pbo": 0.5, "status": "NO_SPLITS"}

        pbo = float(np.mean(np.array(logits) < 0.0))
        return {
            "pbo": round(pbo, 4),
            "n_combinations": len(logits),
            "is_overfit": pbo > 0.5,
            "verdict": "HIGH_OVERFIT_RISK" if pbo > 0.5 else "ROBUST_SELECTION"
        }
