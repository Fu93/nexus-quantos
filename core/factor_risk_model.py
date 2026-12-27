# -*- coding: utf-8 -*-
"""
core/factor_risk_model.py
Barra-Style Multi-Factor Risk Model & Portfolio Variance Decomposition Engine
=============================================================================
Decomposes portfolio risk into systematic factor risk (Market, Momentum, Volatility,
Liquidity, Quality) and idiosyncratic asset-specific alpha risk.

Mathematical formulation:
r_i = sum_k (X_{i, k} * f_k) + epsilon_i
Sigma_portfolio = w^T * X * Omega_F * X^T * w + w^T * Delta_epsilon * w
"""

import math
from typing import List, Dict, Any, Tuple, Optional

STYLE_FACTORS = ["BETA", "MOMENTUM", "VOLATILITY", "LIQUIDITY", "QUALITY"]

class FactorRiskEngine:
    """Barra-Style Cross-Sectional Risk Factor Engine"""

    # 基準因子常態日化協方差矩陣 (年化波動率約 15%~25%, 日化 0.01~0.015)
    # 行列順序: [BETA, MOMENTUM, VOLATILITY, LIQUIDITY, QUALITY]
    DEFAULT_FACTOR_COV = [
        [0.000150, 0.000020, 0.000045, -0.000015,  0.000010],  # BETA
        [0.000020, 0.000180, -0.000030, 0.000010,  0.000040],  # MOMENTUM
        [0.000045, -0.000030, 0.000220, -0.000040, -0.000025], # VOLATILITY
        [-0.000015, 0.000010, -0.000040, 0.000130,  0.000015], # LIQUIDITY
        [0.000010, 0.000040, -0.000025, 0.000015,  0.000140],  # QUALITY
    ]

    @staticmethod
    def winsorize_and_standardize(raw_values: List[float], clip_std: float = 3.0) -> List[float]:
        """截尾去極值 (Winsorization) 與橫斷面 Z-Score 標準化"""
        n = len(raw_values)
        if n < 2:
            return [0.0] * n
        mean = sum(raw_values) / n
        var = sum((x - mean) ** 2 for x in raw_values) / (n - 1)
        std = math.sqrt(max(1e-9, var))

        z_scores = []
        for x in raw_values:
            z = (x - mean) / std if std > 0 else 0.0
            clipped_z = max(-clip_std, min(clip_std, z))
            z_scores.append(round(clipped_z, 4))
        return z_scores

    @classmethod
    def compute_asset_factor_exposures(
        cls,
        beta: Optional[float] = None,
        momentum_return_pct: Optional[float] = None,
        volatility_ann_pct: Optional[float] = None,
        adv_shares: Optional[float] = None,
        roe_pct: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        將單檔資產指標映射至 5 大標準風格因子曝險 (-3.0 ~ +3.0)

        2026-10-12 修復(深度審計): 舊碼把缺值預設成 beta=1.0 / mom=5.0 / vol=25.0 /
        adv=1e7 / roe=15.0 —— 這些不是中性值, 會合成出「貌似合理」的非中性曝險
        (MOMENTUM +0.20 / VOLATILITY +0.375 / LIQUIDITY +1.25 / QUALITY +0.375),
        讓「不知道」被當成「已知」。改為預設 None = 中性 0.0, 並以 data_ok 標記。
        """
        data_ok = all(v is not None for v in
                      (beta, momentum_return_pct, volatility_ann_pct, adv_shares, roe_pct))

        # 標準化錨點 (台股基準分佈); 缺值一律 0.0 (中性), 絕不以錨點值冒充
        z_beta = 0.0 if beta is None else max(-3.0, min(3.0, (beta - 1.0) / 0.35))
        z_mom = 0.0 if momentum_return_pct is None else max(-3.0, min(3.0, (momentum_return_pct - 3.0) / 10.0))
        z_vol = 0.0 if volatility_ann_pct is None else max(-3.0, min(3.0, (volatility_ann_pct - 22.0) / 8.0))

        # 流動性: ADV 越大，缺乏流動性越低 (負向流動性風險)
        if adv_shares is None:
            z_liq = 0.0
        else:
            log_adv = math.log10(max(1000.0, adv_shares))
            z_liq = max(-3.0, min(3.0, (log_adv - 6.0) / 0.8))

        # 品質: ROE
        z_qual = 0.0 if roe_pct is None else max(-3.0, min(3.0, (roe_pct - 12.0) / 8.0))

        return {
            "BETA": round(z_beta, 3),
            "MOMENTUM": round(z_mom, 3),
            "VOLATILITY": round(z_vol, 3),
            "LIQUIDITY": round(z_liq, 3),
            "QUALITY": round(z_qual, 3),
            "data_ok": data_ok
        }

    @classmethod
    def decompose_portfolio_risk(
        cls,
        assets: List[Dict[str, Any]],
        factor_cov: Optional[List[List[float]]] = None,
        factor_returns_matrix: Optional[List[List[float]]] = None
    ) -> Dict[str, Any]:
        """
        投資組合 Barra 方差結構拆解 (Portfolio Variance Decomposition)
        -------------------------------------------------------------
        :param assets: 每筆包含 'symbol', 'weight', 'exposures' (dict), 可選 'specific_var'
        :param factor_cov: 5x5 因子協方差矩陣 (若為 None 則採用基準協方差)
        :param factor_returns_matrix: 歷史因子收益率矩陣 (若提供則動態以 Ledoit-Wolf 收縮估算)
        :return: 組合總波動、風格因子風險佔比、特異風險佔比與因子曝險傾斜
        """
        if not assets:
            return {
                "total_portfolio_vol_ann_pct": 0.0,
                "factor_risk_pct": 0.0,
                "specific_risk_pct": 0.0,
                "portfolio_factor_exposures": {},
                "data_ok": False,
                "summary": "無有效持倉"
            }

        is_ledoit_wolf = False
        shrinkage_intensity = None
        if factor_returns_matrix and len(factor_returns_matrix) >= 2:
            cov, alpha = ledoit_wolf_shrinkage_cov(factor_returns_matrix)
            is_ledoit_wolf = True
            shrinkage_intensity = round(alpha, 4)
        else:
            cov = factor_cov or cls.DEFAULT_FACTOR_COV

        k_factors = STYLE_FACTORS
        k_len = len(k_factors)

        # 1. 計算組合在各因子上的有效曝險 X_P = sum(w_i * X_i)
        # 2026-10-12 修復(數學 U2): 舊碼把傳入權重「重新正規化」為 Σw=1，使未滿倉
        #   （持有現金）的組合風險被放大 1/Σw 倍 —— w=[0.3,0.2] 的 50% 現金組合
        #   會報出等同滿倉 w=[0.6,0.4] 的年化波動，即真實值的 2 倍。
        #   上游契約本來就是「資本比例」：portfolio_optimizer 刻意輸出 Σw<1 並附
        #   cash_weight（tests/test_optimizer_invariants.py 斷言 Σw+cash_weight==1），
        #   現金風險為 0，故 w=[0.3,0.2] 的正確答案就是 w=[0.6,0.4] 的 0.5 倍。
        cap_weights = [float(a.get("weight", 0.0)) for a in assets]
        if sum(cap_weights) <= 0:
            # 全部權重為 0/負 → 這是「無效組合」，不是「零風險組合」。舊碼令
            #   total_w=1 後輸出 vol 0% 與 specific_risk_pct=100%，等於把無效輸入
            #   報成零風險（fail-open）。改為誠實拒答；數值欄位用 None（0.0 會被
            #   下游誤讀成「零風險」）。
            return {
                "total_portfolio_vol_ann_pct": None,
                "factor_risk_pct": None,
                "specific_risk_pct": None,
                "portfolio_factor_exposures": {},
                "data_ok": False,
                "error": "[INVALID_WEIGHTS] 組合權重總和 <= 0，拒絕以零風險回報無效組合",
                "summary": "[INVALID_WEIGHTS] 組合權重總和 <= 0，無法計算風險拆解"
            }

        p_exposures = {k: 0.0 for k in k_factors}
        for i, a in enumerate(assets):
            w = cap_weights[i]
            exp = a.get("exposures", {})
            for k in k_factors:
                p_exposures[k] += w * float(exp.get(k, 0.0))

        # 2. 計算因子方差: V_factor = X_P^T * Omega_F * X_P
        x_vec = [p_exposures[k] for k in k_factors]
        v_factor = 0.0
        for r in range(k_len):
            for c in range(k_len):
                v_factor += x_vec[r] * cov[r][c] * x_vec[c]
        v_factor = max(0.0, v_factor)

        # 3. 計算特異特異風險方差: V_specific = sum(w_i^2 * sigma_eps_i^2)
        v_specific = 0.0
        for i, a in enumerate(assets):
            w = cap_weights[i]
            # 預設單檔年化特異波動約 20% (日化方差 0.00016)
            s_var = float(a.get("specific_var", 0.000160))
            v_specific += (w ** 2) * s_var

        # 4. 組合總日化方差與年化波動率
        v_total = v_factor + v_specific
        vol_daily = math.sqrt(v_total)
        vol_ann_pct = round(vol_daily * math.sqrt(252.0) * 100.0, 2)

        factor_pct = round((v_factor / max(1e-12, v_total)) * 100.0, 1)
        specific_pct = round(max(0.0, 100.0 - factor_pct), 1)

        # 因子傾斜解析
        tilts = []
        for k in k_factors:
            val = p_exposures[k]
            if abs(val) >= 0.5:
                direction = "正向暴露 (High)" if val > 0 else "負向防禦 (Low)"
                tilts.append(f"{k}: {val:+.2f} ({direction})")

        lw_suffix = f" [Ledoit-Wolf 收縮估算 α={shrinkage_intensity:.2f}]" if is_ledoit_wolf else ""
        summary_str = (
            f"組合預期年化波動 {vol_ann_pct}% "
            f"(結構性因子風險 {factor_pct}% ｜ 個股特異 Alpha 風險 {specific_pct}%){lw_suffix}"
        )

        return {
            "total_portfolio_vol_ann_pct": vol_ann_pct,
            "factor_variance_daily": round(v_factor, 8),
            "specific_variance_daily": round(v_specific, 8),
            "factor_risk_pct": factor_pct,
            "specific_risk_pct": specific_pct,
            "portfolio_factor_exposures": {k: round(v, 3) for k, v in p_exposures.items()},
            "notable_tilts": tilts,
            "is_ledoit_wolf": is_ledoit_wolf,
            "shrinkage_intensity": shrinkage_intensity,
            "data_ok": True,
            "summary": summary_str
        }

    @classmethod
    def decompose_with_barra(
        cls,
        assets: List[Dict[str, Any]],
        barra_model: Optional[Any] = None
    ) -> Dict[str, Any]:
        """Report measured historical risk at the supplied weights, retaining cash."""
        from core.barra_risk_model import BarraRiskModel

        missing = {
            "source": None, "total_portfolio_vol_ann_pct": None,
            "factor_risk_pct": None, "specific_risk_pct": None, "residual_risk_pct": None,
            "portfolio_factor_exposures": {}, "data_ok": False,
        }
        if (not isinstance(assets, list) or not assets or not all(
                isinstance(a, dict) and isinstance(a.get("symbol"), str) and "weight" in a
                for a in assets)):
            return {**missing, "reason": "INVALID_PORTFOLIO"}
        bm = barra_model or BarraRiskModel()
        res = bm.evaluate_live_portfolio_risk(
            symbols=[a["symbol"] for a in assets], weights=[a["weight"] for a in assets],
        )
        decomp = res.get("risk_decomposition")
        if not res.get("available") or not decomp:
            return {**missing, "reason": res.get("reason", "DATA_UNAVAILABLE")}
        return {
            "source": "matched_return_regression",
            "total_portfolio_vol_ann_pct": decomp["total_volatility_pct"],
            "factor_risk_pct": decomp["factor_risk_pct"],
            "specific_risk_pct": None, "residual_risk_pct": decomp["residual_risk_pct"],
            "portfolio_factor_exposures": decomp["portfolio_factor_exposures"],
            "data_ok": True,
            "barra_details": res,
        }


def ledoit_wolf_shrinkage_cov(
    returns_matrix: List[List[float]],
    shrinkage_target: Optional[str] = "diagonal"
) -> Tuple[List[List[float]], float]:
    """
    Ledoit-Wolf (2004) Optimal Shrinkage Covariance Estimator
    Sigma* = (1 - alpha) * S + alpha * F
    where S is sample covariance, F is structured shrinkage target (scalar identity / average variance).
    Returns (shrunk_cov, alpha) where alpha in [0.0, 1.0].
    """
    t_obs = len(returns_matrix)
    if t_obs < 2:
        p = len(returns_matrix[0]) if returns_matrix else 5
        eye = [[1e-4 if i == j else 0.0 for j in range(p)] for i in range(p)]
        return eye, 1.0

    p_assets = len(returns_matrix[0])
    # 1. 中心化 (demean)
    means = [sum(returns_matrix[t][i] for t in range(t_obs)) / t_obs for i in range(p_assets)]
    y = [[returns_matrix[t][i] - means[i] for i in range(p_assets)] for t in range(t_obs)]

    # 2. 樣本協方差矩陣 S
    s = [[0.0] * p_assets for _ in range(p_assets)]
    for i in range(p_assets):
        for j in range(i, p_assets):
            cov_ij = sum(y[t][i] * y[t][j] for t in range(t_obs)) / (t_obs - 1)
            s[i][j] = cov_ij
            s[j][i] = cov_ij

    # 3. 收縮目標 F (Ledoit & Wolf: 支援 diagonal 或 scalar_identity 收縮目標)
    trace_s = sum(s[i][i] for i in range(p_assets))
    mu = trace_s / p_assets
    f = [[0.0] * p_assets for _ in range(p_assets)]
    for i in range(p_assets):
        for j in range(p_assets):
            if i == j:
                f[i][j] = s[i][i] if shrinkage_target == "diagonal" else mu
            else:
                f[i][j] = 0.0

    # 4. 計算 Frobenius 範數平方 delta^2 = ||S - F||_F^2
    delta_sq = 0.0
    for i in range(p_assets):
        for j in range(p_assets):
            delta_sq += (s[i][j] - f[i][j]) ** 2

    # 5. 計算漸近方差和 b^2 = sum_t ||y_t y_t^T - S||_F^2 / t_obs^2
    b_sq = 0.0
    for t in range(t_obs):
        for i in range(p_assets):
            for j in range(p_assets):
                dev = y[t][i] * y[t][j] - s[i][j]
                b_sq += dev ** 2
    b_sq /= (t_obs ** 2)

    # 6. 最優收縮係數 alpha = min(1.0, max(0.0, b^2 / delta^2))
    if delta_sq > 1e-15:
        alpha = max(0.0, min(1.0, b_sq / delta_sq))
    else:
        alpha = 0.0

    # 7. 合成收縮協方差矩陣 Sigma* = (1 - alpha) * S + alpha * F
    shrunk_cov = [[0.0] * p_assets for _ in range(p_assets)]
    # 確保微小數值正定性
    eps = 1e-7
    for i in range(p_assets):
        for j in range(p_assets):
            val = (1.0 - alpha) * s[i][j] + alpha * f[i][j]
            if i == j:
                val += eps
            shrunk_cov[i][j] = val

    # 保持嚴格對稱
    for i in range(p_assets):
        for j in range(i + 1, p_assets):
            avg_c = (shrunk_cov[i][j] + shrunk_cov[j][i]) / 2.0
            shrunk_cov[i][j] = avg_c
            shrunk_cov[j][i] = avg_c

    return shrunk_cov, float(alpha)


def calc_residual_momentum(
    asset_returns: List[float],
    benchmark_returns: List[float],
    window: int = 20
) -> Dict[str, Any]:
    """
    純特異殘差動能計算 (Residual Momentum):
    剔除大盤系統性 Beta 影響，衡量資產特異 Alpha 累積動能
    r_i = alpha + beta * r_m + epsilon
    """
    n = min(len(asset_returns), len(benchmark_returns))
    if n < 5:
        return {
            "beta": 1.0,
            "alpha": 0.0,
            "residual_momentum_score": 0.0,
            "is_true_alpha": False
        }

    # 2026-09-29 修復(debug-deep9): 先截齊共同尾段再取窗 — 舊碼 y/x 各自取窗,
    #   兩序列長度不同時(例 10 vs 100 根) mean_x 被高估 k 倍、zip 配對時間軸錯位 10 根,
    #   beta/alpha/殘差動能全錯。
    _a = asset_returns[-n:]
    _b = benchmark_returns[-n:]
    y = _a[-window:]
    x = _b[-window:]
    k = min(len(y), len(x))
    y, x = y[-k:], x[-k:]

    mean_x = sum(x) / k
    mean_y = sum(y) / k

    var_x = sum((xi - mean_x) ** 2 for xi in x) / (k - 1) if k > 1 else 1e-6
    cov_xy = sum((xi - mean_x) * (yi - mean_y) for xi, yi in zip(x, y)) / (k - 1) if k > 1 else 0.0

    beta = cov_xy / var_x if var_x > 1e-9 else 1.0
    alpha = mean_y - beta * mean_x

    # 殘差序列
    residuals = [yi - beta * xi for xi, yi in zip(x, y)]
    mean_res = sum(residuals) / k
    res_var = sum((r - mean_res) ** 2 for r in residuals) / (k - 1) if k > 1 else 0.0
    res_std = math.sqrt(max(0.0, res_var))

    if abs(mean_res) < 1e-4:
        score = 0.0
    elif res_std < 1e-5:
        score = mean_res * 100.0
    else:
        score = (mean_res / res_std) * math.sqrt(k)

    score = round(score, 2)
    is_true_alpha = bool(score >= 1.0)

    return {
        "beta": round(beta, 2),
        "alpha": round(alpha, 4),
        "residual_momentum_score": score,
        "is_true_alpha": is_true_alpha
    }

