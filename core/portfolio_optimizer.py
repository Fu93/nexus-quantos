# -*- coding: utf-8 -*-
"""
core/portfolio_optimizer.py
Black-Litterman 貝葉斯組合優化引擎 (Bayesian Portfolio Optimizer)
================================================================================
主求解路徑使用 NumPy + SciPy SLSQP 結合 Condat (2016) 精確 KKT 有界單純形投影；
當環境未安裝 SciPy 時，自動降級為純 Python Cholesky + 投影梯度求解器 (Projected Gradient)。

理論背景：
Black & Litterman (1992) 貝葉斯混合方法解決了 Markowitz 均值-方差優化的三大根本缺陷：
1. 「意見極端化」（Opinion Dominance）：分析師看多一檔股，優化器便將 100% 預算投入，
   完全無視其他資產的均衡回報。
2. 「估計誤差放大」（Error Maximization）：對預期回報的微小輸入誤差會被槓桿放大。
3. 「集中度風險」（Concentration Risk）：傳統 MVO 輸出高度集中的非直覺組合。

Black-Litterman 的關鍵洞見：
- 以市場資本加權組合（市場均衡）作為 Prior（無資訊先驗）
- 以分析師 Views（系統信心分）作為 Likelihood 修正項
- 透過 Bayesian 更新得到混合 Posterior 預期回報：
  μ_BL = [(τΣ)⁻¹ + P'Ω⁻¹P]⁻¹ [(τΣ)⁻¹ μ_eq + P'Ω⁻¹q]
- 最終以 MVO 或風險平價對 μ_BL 求最優組合權重

本實作採梯度投影法（Projected Gradient）逼近最優解，
支援最大夏普、最小方差與等風險貢獻（Risk Parity）三種目標函數。
"""

import math
from typing import List, Dict, Any, Optional, Tuple
from dataclasses import dataclass, field, asdict


# ── 矩陣計算輔助函數（純 Python 標準庫）──

def _mat_mul(A: List[List[float]], B: List[List[float]]) -> List[List[float]]:
    """矩陣乘法 A × B"""
    n, m, p = len(A), len(A[0]), len(B[0])
    C = [[0.0] * p for _ in range(n)]
    for i in range(n):
        for k in range(m):
            if A[i][k] == 0.0:
                continue
            for j in range(p):
                C[i][j] += A[i][k] * B[k][j]
    return C


def _mat_add(A: List[List[float]], B: List[List[float]]) -> List[List[float]]:
    """矩陣加法"""
    return [[A[i][j] + B[i][j] for j in range(len(A[0]))] for i in range(len(A))]


def _mat_scalar(A: List[List[float]], s: float) -> List[List[float]]:
    """矩陣數乘"""
    return [[A[i][j] * s for j in range(len(A[0]))] for i in range(len(A))]


def _transpose(A: List[List[float]]) -> List[List[float]]:
    """矩陣轉置"""
    if not A:
        return []
    return [[A[i][j] for i in range(len(A))] for j in range(len(A[0]))]


def _identity(n: int) -> List[List[float]]:
    """生成 n×n 單位矩陣"""
    return [[1.0 if i == j else 0.0 for j in range(n)] for i in range(n)]


def _mat_inv_sym_pd(A: List[List[float]]) -> List[List[float]]:
    """
    Cholesky-Banachiewicz 分解對稱正定矩陣求逆。
    A = L L' → A⁻¹ = (L')⁻¹ L⁻¹
    對小規模矩陣（n ≤ 50）高效精確。
    """
    n = len(A)
    eps = 1e-9
    L = [[0.0] * n for _ in range(n)]

    # Cholesky 分解
    # 2026-09-29 修復(debug-deep8): 舊碼把負 diag clamp 成 eps → 永不 raise, 呼叫端
    #   的 except → Ridge 正則化 fallback 全部不可達; 奇異協方差(如 funnel 對無資料
    #   標的填常數序列)會靜默產生 ~1e8 級垃圾反矩陣。非正定應明確 raise。
    for i in range(n):
        for j in range(i + 1):
            s = sum(L[i][k] * L[j][k] for k in range(j))
            if i == j:
                diag = A[i][i] - s
                # 相對容差: off-diagonal 的 /(L+eps) 會把奇異矩陣的 diag 墊到 ~2e-9,
                # 絕對 eps=1e-9 剛好放行(實測 [[1,1],[1,1]] 得 5e8 垃圾反矩陣)。
                # 1e-7 相對門檻對日常共變異數(var≈1e-4 量級)足夠保守, 誤判方向=Ridge 正則化。
                _tol = 1e-7 * max(1.0, abs(A[i][i]))
                if diag < _tol:
                    raise ValueError("matrix not positive definite (diag=%g, tol=%g)" % (diag, _tol))
                L[i][j] = math.sqrt(diag)
            else:
                L[i][j] = (A[i][j] - s) / (L[j][j] + eps)

    # L 的逆 (前向代換)
    Linv = [[0.0] * n for _ in range(n)]
    for i in range(n):
        Linv[i][i] = 1.0 / (L[i][i] + eps)
        for j in range(i - 1, -1, -1):
            Linv[i][j] = -sum(L[i][k] * Linv[k][j] for k in range(j, i)) / (L[i][i] + eps)

    # A⁻¹ = (L')⁻¹ × L⁻¹ = Linv' × Linv
    Lt = _transpose(Linv)
    return _mat_mul(Lt, Linv)


def _covariance_matrix(returns_matrix: List[List[float]]) -> List[List[float]]:
    """
    從 returns_matrix（列表：每行=一資產，每列=一期）計算協方差矩陣。
    返回 n×n 樣本協方差矩陣（/ n-1 Bessel 修正）。
    當期數不足 (n_obs < max(2*n_assets, 10)) 或樣本矩陣病態 (cond > 1e6) 時，
    自動套用 Ledoit-Wolf 常數變異數對角收縮 (Constant-Variance Shrinkage) 以防反矩陣爆裂。
    優先採用 NumPy C/BLAS 高度向量化運算 (>900x 加速)；環境無 numpy 時平滑降級純 Python。
    """
    n_assets = len(returns_matrix)
    n_obs = len(returns_matrix[0]) if len(returns_matrix) > 0 else 0
    if n_obs < 3:
        return [[1.0 if i == j else 0.0 for j in range(n_assets)] for i in range(n_assets)]

    try:
        import numpy as np
        arr = np.array(returns_matrix, dtype=float)
        cov_np = np.cov(arr, ddof=1)
        if cov_np.ndim == 0:
            return [[float(cov_np)]]
        elif cov_np.ndim == 1:
            return [[float(x) for x in cov_np]]
        # Ledoit-Wolf shrinkage guard when sample is rank-deficient or ill-conditioned
        if n_assets >= 2:
            eigvals = np.linalg.eigvalsh(cov_np)
            min_eig = float(np.min(eigvals))
            max_eig = float(np.max(eigvals))
            ill_cond = (min_eig <= 1e-10) or (max_eig / max(min_eig, 1e-18) > 1e6)
            if n_obs <= n_assets + 1 or ill_cond:
                avg_var = float(np.mean(np.diag(cov_np)))
                if not math.isfinite(avg_var) or avg_var <= 0.0:
                    avg_var = 1e-4
                target = avg_var * np.eye(n_assets)
                # Shrinkage intensity scales smoothly up when n_obs <= n_assets
                alpha = min(0.75, max(0.15, float(n_assets) / max(1.0, float(n_assets + n_obs))))
                cov_np = (1.0 - alpha) * cov_np + alpha * target
        return cov_np.tolist()
    except Exception:
        pass

    means = [sum(returns_matrix[i]) / n_obs for i in range(n_assets)]
    denom = max(1, n_obs - 1)
    cov = [[0.0] * n_assets for _ in range(n_assets)]
    for i in range(n_assets):
        ri = returns_matrix[i]
        mi = means[i]
        cov_i = cov[i]
        for j in range(i, n_assets):
            rj = returns_matrix[j]
            mj = means[j]
            c_ij = sum((a - mi) * (b - mj) for a, b in zip(ri, rj)) / denom
            cov_i[j] = c_ij
            cov[j][i] = c_ij

    return cov


def _project_bounded_simplex(
    y: List[float],
    bounds: List[Tuple[float, float]],
    target_sum: float = 1.0,
    max_iter: int = 50,
    tol: float = 1e-9
) -> List[float]:
    """
    精確歐氏投影至有界單純形 (Exact Euclidean Projection onto Bounded Simplex):
      min_w 0.5 * ||w - y||_2^2  s.t.  sum(w) = target_sum,  l_i <= w_i <= u_i
    依據 KKT 條件與雙水位折射原理解 (Condat 2016 / Duchi et al. 2008)。
    徹底根除傳統「先 clip 再除以 sum」破壞上限約束的嚴重漏洞。
    """
    n = len(y)
    if n == 0:
        return []
    lows = [float(b[0]) for b in bounds]
    highs = [float(b[1]) for b in bounds]
    min_sum = sum(lows)
    max_sum = sum(highs)

    if target_sum <= min_sum:
        return lows
    if target_sum >= max_sum:
        return highs

    lo = min(y[i] - highs[i] for i in range(n))
    hi = max(y[i] - lows[i] for i in range(n))

    for _ in range(max_iter):
        mid = (lo + hi) * 0.5
        val = sum(max(lows[i], min(highs[i], y[i] - mid)) for i in range(n))
        diff = val - target_sum
        if abs(diff) < tol:
            lo = hi = mid
            break
        if diff > 0:
            lo = mid
        else:
            hi = mid

    mid = (lo + hi) * 0.5
    w = [max(lows[i], min(highs[i], y[i] - mid)) for i in range(n)]

    # 數值微調確保 sum(w) == target_sum
    rem = target_sum - sum(w)
    if abs(rem) > 1e-7:
        free_indices = [i for i in range(n) if lows[i] < w[i] < highs[i]]
        if free_indices:
            adj = rem / len(free_indices)
            for i in free_indices:
                w[i] = max(lows[i], min(highs[i], w[i] + adj))

    return w


@dataclass
class PortfolioOptimizationResult:
    """投資組合優化結果"""
    objective: str                           # 'MAX_SHARPE' | 'MIN_VARIANCE' | 'RISK_PARITY'
    symbols: List[str]
    weights: List[float]                     # 資產權重與現金合計為 1.0
    bl_expected_returns: List[float]         # Black-Litterman 混合預期回報（年化 %）
    expected_portfolio_return: float         # 組合年化預期回報 (%)
    expected_portfolio_volatility: float     # 組合年化波動率 (%)
    expected_sharpe_ratio: float             # 組合夏普比率（假設無風險利率 2%）
    diversification_ratio: float             # 多元化比率 DR = Σwᵢσᵢ / σ_portfolio
    max_weight: float                        # 最大單一資產權重
    min_weight: float                        # 最小單一資產權重
    herfindahl_index: float                  # HHI 集中度指數（0=完全分散，1=完全集中）
    summary: str                             # 一行摘要
    weight_table: List[Dict[str, Any]] = field(default_factory=list)
    cash_weight: float = 0.0                 # 無風險現金緩衝權重 (0.0 ~ 1.0)
    hedging_overlay: Optional[Dict[str, Any]] = None  # 宏觀避險覆蓋字典
    diagnostics: List[str] = field(default_factory=list)
    sector_allocations: Dict[str, float] = field(default_factory=dict)  # 產業權重分佈 (%)
    solver_name: str = "scipy_slsqp"         # 求解器名稱 ('scipy_slsqp' | 'projected_gradient')

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class BlackLittermanOptimizer:
    """
    Black-Litterman 貝葉斯組合優化引擎

    使用方法:
        optimizer = BlackLittermanOptimizer(
            symbols=['2330', '2454', '3035'],
            historical_returns=[[r1_t1, r1_t2, ...], [r2_t1, ...], ...],  # 各資產日收益率
            market_caps=[2_000_000, 800_000, 300_000],  # 各資產市值（用於均衡先驗）
            confidence_scores=[82.0, 65.0, 55.0],       # 系統決策信心分
            tau=0.05,                                     # 不確定性縮放參數
            risk_free_rate=None                          # 省略即取 SSOT (core.macro_params)
        )
        result = optimizer.optimize(objective='MAX_SHARPE')
    """

    def __init__(
        self,
        symbols: List[str],
        historical_returns: List[List[float]],   # 各資產歷史日收益率序列（等長）
        market_caps: Optional[List[float]] = None,  # 市值（用於均衡先驗）
        confidence_scores: Optional[List[float]] = None,  # 系統信心分 (0-100)
        tau: float = 0.05,                       # 不確定性縮放因子（Idzorek 建議 0.025 ~ 0.1）
        risk_free_rate: Optional[float] = None,            # 年化無風險利率
        risk_aversion: float = 2.5,              # 風險厭惡係數 δ（Ang 2014: 標準約 2.5）
        track_types: Optional[List[str]] = None, # 標的賽道軌道 ('ALPHA_MOMENTUM' | 'DEFENSIVE')
        asset_bounds: Optional[List[Tuple[float, float]]] = None, # 個別標的權重約束 [(min_w, max_w), ...]
        sector_map: Optional[Dict[str, str]] = None, # 台股產業別映射 {'2330': '半導體', ...}
        max_sector_weight: float = 0.40          # 產業中性化上限 (單一產業最大配置上限, e.g. 40%)
    ):
        self.symbols = symbols
        self.n = len(symbols)
        # 2026-10-10 (bugfix): 非有限報酬（NaN/inf/None，損毀快取可產生）曾靜默
        # 污染協方差矩陣，最終以「成功」姿態回傳 NaN 權重與 NaN 夏普（實證）。
        #  fail-loud：呼叫端（orchestrator/funnel）皆已有誠實降級路徑。
        _bad_syms = []
        for _s, _rs in zip(symbols, historical_returns or []):
            if not _rs or any(
                r is None or not isinstance(r, (int, float)) or r != r
                or r in (float("inf"), float("-inf"))
                for r in _rs
            ):
                _bad_syms.append(_s)
        if _bad_syms:
            raise ValueError(
                f"歷史報酬序列含非有限值 (NaN/inf/None/空序列)，拒絕優化: {_bad_syms}")
        _bad_caps = [s for s, c in zip(symbols, market_caps or [])
                     if c is None or not isinstance(c, (int, float)) or c != c
                     or c in (float("inf"), float("-inf"))]
        if _bad_caps:
            raise ValueError(f"市值含非有限值，拒絕優化: {_bad_caps}")
        self.historical_returns = historical_returns
        self.market_caps = market_caps or ([1.0 / self.n] * self.n if self.n > 0 else [])
        self.confidence_scores = confidence_scores or ([50.0] * self.n if self.n > 0 else [])
        self.tau = tau
        if risk_free_rate is None:
            from core.macro_params import get_macro_params
            risk_free_rate = get_macro_params()["risk_free_rate"]
        self.risk_free_rate = risk_free_rate / 252.0  # 轉換為日利率
        self.risk_aversion = risk_aversion
        self.track_types = track_types or ['ALPHA_MOMENTUM'] * self.n
        self.diagnostics: List[str] = []
        self.sector_map = sector_map
        self.max_sector_weight = max_sector_weight
        self.solver_name = "scipy_slsqp"

        # 構建硬約束邊界 (DEFENSIVE 標的強制鎖定上限 7.0%)
        if asset_bounds:
            self.asset_bounds = asset_bounds
        else:
            self.asset_bounds = []
            for t in self.track_types:
                if t == 'DEFENSIVE':
                    self.asset_bounds.append((0.01, 0.07))
                elif t == 'HEDGE_SHORT':
                    self.asset_bounds.append((-0.30, 0.0))  # 允許最高 30% 負權重空頭避險
                else:
                    self.asset_bounds.append((0.02, 0.40))

        # 計算協方差矩陣
        n_obs = min(len(r) for r in historical_returns) if historical_returns else 0
        aligned = [r[-n_obs:] for r in historical_returns] if n_obs > 0 else historical_returns
        self.Sigma = _covariance_matrix(aligned)

    def _market_equilibrium_returns(self) -> List[float]:
        """
        計算市場均衡隱含「總預期回報」(Market Equilibrium Total Returns)：
        μ_eq = r_f + δ × Σ × w_mkt
        其中 w_mkt 為市值加權組合權重；加上日無風險利率 r_f 以確保後續計算
        Sharpe = (w'μ - r_f) / σ_p 時不會對超額回報重複扣除兩次無風險利率。
        """
        total_cap = sum(self.market_caps) or 1.0
        w_mkt = [cap / total_cap for cap in self.market_caps]

        # μ_eq = r_f + δ × Σ × w
        mu_eq = []
        for i in range(self.n):
            row_sum = sum(self.Sigma[i][j] * w_mkt[j] for j in range(self.n))
            mu_eq.append(self.risk_free_rate + self.risk_aversion * row_sum)

        return mu_eq

    def _build_views(self) -> Tuple[List[List[float]], List[float], List[List[float]]]:
        """
        從系統信心分構建 Black-Litterman Views：
        - P 矩陣（K×N）：每行代表一個 View，以絕對 View 形式表達（對角為 1）
        - q 向量（K）：View 的總預期回報 (r_f + expected_excess)
        - Omega 矩陣（K×K）：Idzorek 單調校準之 View 不確定性協方差
          Ω_ii = ((1 - c) / c) * τ_ref * Σ_ii，其中 c = clip(conf/100, 0.01, 0.99)。
          使 τ 不再於公式中代數消去，且信心趨近 100% 時後驗平滑收斂至觀點而非封頂於 50%。

        信心分映射邏輯：
          做多: 信心分 >= 75 → +18%, 60-75 → +10%, 50-60 → +4% (超額年化)
          做空(HEDGE_SHORT): 信心分 >= 75 → -18%, 60-75 → -10%, 50-60 → -4%
          信心分 < 50  → 不包含在 Views 中（視為無觀點）
        """
        P_rows = []
        q_vals = []
        omega_diag = []
        tau_ref = 0.05

        for i, (sym, conf) in enumerate(zip(self.symbols, self.confidence_scores)):
            is_short = (self.track_types[i] == 'HEDGE_SHORT')
            mult_dir = -1.0 if is_short else 1.0
            c = min(0.99, max(0.01, float(conf) / 100.0))
            if conf >= 75.0:
                expected_excess = (0.18 * mult_dir) / 252.0  # 年化18%超額轉日
            elif conf >= 60.0:
                expected_excess = (0.10 * mult_dir) / 252.0
            elif conf >= 50.0:
                expected_excess = (0.04 * mult_dir) / 252.0
            else:
                # 低信心不納入 Views（無觀點）
                continue

            omega_val = ((1.0 - c) / c) * tau_ref * max(1e-10, float(self.Sigma[i][i]))
            row = [0.0] * self.n
            row[i] = 1.0
            P_rows.append(row)
            q_vals.append(self.risk_free_rate + expected_excess)
            omega_diag.append(max(1e-12, omega_val))

        if not P_rows:
            self.diagnostics.append("無高信心 View，回退到純市場均衡組合")
            return [], [], []

        k = len(P_rows)
        Omega = [[omega_diag[i] if i == j else 0.0 for j in range(k)] for i in range(k)]
        return P_rows, q_vals, Omega

    def black_litterman_returns(self) -> List[float]:
        """
        計算 Black-Litterman 混合預期回報向量 μ_BL：
        μ_BL = [(τΣ)⁻¹ + P'Ω⁻¹P]⁻¹ [(τΣ)⁻¹ μ_eq + P'Ω⁻¹q]
        優先採用 NumPy 高性能矩陣算子求解，並在反矩陣前檢驗條件數 (cond > 1e8 時啟用自適應 Ridge)。
        若無特定觀點，後驗預期回報嚴格等於市場均衡先驗 μ_eq。
        """
        mu_eq = self._market_equilibrium_returns()
        P, q, Omega = self._build_views()
        if not P or len(P) == 0:
            return mu_eq
        k = len(P)

        try:
            import numpy as np
            Sigma_np = np.array(self.Sigma, dtype=float)
            mu_eq_np = np.array(mu_eq, dtype=float)
            P_np = np.array(P, dtype=float)
            q_np = np.array(q, dtype=float)
            Omega_np = np.array(Omega, dtype=float)

            tau_Sigma = self.tau * Sigma_np
            diag_mean = float(np.mean(np.diag(tau_Sigma))) if self.n > 0 else 1e-6
            ridge_eps = max(1e-6, 1e-4 * abs(diag_mean))
            cond_ts = float(np.linalg.cond(tau_Sigma))
            min_eig_ts = float(np.min(np.linalg.eigvalsh(tau_Sigma)))
            if not math.isfinite(cond_ts) or cond_ts > 1e8 or min_eig_ts <= 1e-12:
                self.diagnostics.append(f"協方差矩陣病態 (cond={cond_ts:.2e})，自動啟用自適應 Ridge 正則化")
                tau_Sigma = tau_Sigma + ridge_eps * np.eye(self.n)
            try:
                tau_Sigma_inv = np.linalg.inv(tau_Sigma)
            except np.linalg.LinAlgError:
                self.diagnostics.append("協方差矩陣奇異，改用Ridge正則化")
                tau_Sigma_inv = np.linalg.inv(tau_Sigma + ridge_eps * np.eye(self.n))

            try:
                Omega_inv = np.linalg.inv(Omega_np)
            except np.linalg.LinAlgError:
                diag_om = np.diag(Omega_np)
                Omega_inv = np.diag(1.0 / np.maximum(1e-12, diag_om))

            POmegaP = P_np.T @ Omega_inv @ P_np
            A = tau_Sigma_inv + POmegaP
            cond_a = float(np.linalg.cond(A))
            if not math.isfinite(cond_a) or cond_a > 1e10:
                A = A + max(1e-8, 1e-6 * float(np.mean(np.abs(np.diag(A))))) * np.eye(self.n)
            try:
                A_inv = np.linalg.inv(A)
            except np.linalg.LinAlgError:
                A_inv = np.linalg.inv(A + 1e-6 * np.eye(self.n))

            b1 = tau_Sigma_inv @ mu_eq_np
            b2 = P_np.T @ (Omega_inv @ q_np)
            b = b1 + b2
            mu_bl = (A_inv @ b).tolist()
            return mu_bl
        except Exception:
            pass

        # τΣ (純 Python 備援路徑)
        tau_Sigma = _mat_scalar(self.Sigma, self.tau)
        try:
            tau_Sigma_inv = _mat_inv_sym_pd(tau_Sigma)
        except Exception:
            self.diagnostics.append("協方差矩陣奇異，改用Ridge正則化")
            reg = _mat_add(tau_Sigma, _mat_scalar(_identity(self.n), 1e-6))
            tau_Sigma_inv = _mat_inv_sym_pd(reg)

        Pt = _transpose(P)
        try:
            Omega_inv = _mat_inv_sym_pd(Omega)
        except Exception:
            Omega_inv = [[1.0 / max(1e-10, Omega[i][i]) if i == j else 0.0
                          for j in range(k)] for i in range(k)]

        # P'Ω⁻¹P
        POmega = _mat_mul(Pt, Omega_inv)
        POmegaP = _mat_mul(POmega, P)

        # A = (τΣ)⁻¹ + P'Ω⁻¹P
        A = _mat_add(tau_Sigma_inv, POmegaP)
        try:
            A_inv = _mat_inv_sym_pd(A)
        except Exception:
            A_reg = _mat_add(A, _mat_scalar(_identity(self.n), 1e-8))
            A_inv = _mat_inv_sym_pd(A_reg)

        # (τΣ)⁻¹ μ_eq
        b1 = [sum(tau_Sigma_inv[i][j] * mu_eq[j] for j in range(self.n)) for i in range(self.n)]

        # P'Ω⁻¹q
        Omega_q = [sum(Omega_inv[i][j] * q[j] for j in range(k)) for i in range(k)]
        b2 = [sum(Pt[i][j] * Omega_q[j] for j in range(k)) for i in range(self.n)]

        # b = b1 + b2
        b = [b1[i] + b2[i] for i in range(self.n)]

        # μ_BL = A⁻¹ × b
        mu_bl = [sum(A_inv[i][j] * b[j] for j in range(self.n)) for i in range(self.n)]
        return mu_bl

    def _portfolio_stats(self, w: List[float], mu: List[float]) -> Tuple[float, float, float]:
        """計算組合年化回報、波動率與夏普比率"""
        cash = max(0.0, 1.0 - sum(w))
        port_ret = (sum(w[i] * mu[i] for i in range(self.n)) + cash * self.risk_free_rate) * 252.0
        port_var = sum(
            w[i] * w[j] * self.Sigma[i][j]
            for i in range(self.n) for j in range(self.n)
        ) * 252.0
        port_vol = math.sqrt(max(1e-9, port_var))
        rf_ann = self.risk_free_rate * 252.0
        sharpe = (port_ret - rf_ann) / (port_vol + 1e-9)
        return round(port_ret * 100, 2), round(port_vol * 100, 2), round(sharpe, 3)

    def _projected_gradient_max_sharpe(
        self, mu: List[float], max_iter: int = 5000, lr: float = 0.05
    ) -> List[float]:
        """
        投影梯度上升求最大夏普比率組合。
        ∇_w Sharpe ≈ (μ - r_f) / σ_p - (Sharpe) × Σw / σ_p
        約束：Σw = 1, w ≥ 0（純多頭無空頭）
        """
        # 初始化：按 BL 回報比例分配
        has_short = any(b[0] < 0 for b in self.asset_bounds)
        if not has_short:
            mu_excess = [max(0.0, m - self.risk_free_rate) for m in mu]
            total_excess = sum(mu_excess) or 1.0
            w = [me / total_excess for me in mu_excess]
            w_sum = sum(w)
            w = [1.0 / self.n] * self.n if w_sum <= 0 else [wi / w_sum for wi in w]
        else:
            w = []
            for i, b in enumerate(self.asset_bounds):
                if b[0] < 0:
                    w.append(max(b[0], -0.05))
                else:
                    w.append(max(0.01, b[0]))
            w_long_sum = sum(wi for i, wi in enumerate(w) if self.asset_bounds[i][0] >= 0) or 1.0
            w_short_sum = sum(wi for i, wi in enumerate(w) if self.asset_bounds[i][0] < 0)
            target_long = 1.0 - w_short_sum
            w = [wi * (target_long / w_long_sum) if self.asset_bounds[i][0] >= 0 else wi for i, wi in enumerate(w)]

        # 單一資產硬上限: 防外部傳入寬鬆 asset_bounds 時單檔權重失控
        # (2026-09-28 修復: 原算出 min_w/max_w_single 卻從未套用; min_w 會破壞 Σw=1
        #  正規化, 屬半成品, 移除; max_w_single 為實質風控約束, 接入下方投影)
        max_w_single = float(getattr(self, '_max_single_weight', 0.60) or 0.60)

        max_tot_allowed = sum(b[1] for b in self.asset_bounds)

        for iteration in range(max_iter):
            # 組合統計
            port_ret = sum(w[i] * mu[i] for i in range(self.n))
            port_var = sum(
                w[i] * w[j] * self.Sigma[i][j]
                for i in range(self.n) for j in range(self.n)
            )
            port_vol = math.sqrt(max(1e-10, port_var))
            sharpe = (port_ret - self.risk_free_rate) / port_vol

            # 梯度: ∂Sharpe/∂w_i = [(μᵢ - rf) × σ - (r_p - rf) × (Σw)_i] / σ²
            Sigma_w = [sum(self.Sigma[i][j] * w[j] for j in range(self.n)) for i in range(self.n)]
            grad = [
                ((mu[i] - self.risk_free_rate) * port_vol - sharpe * Sigma_w[i]) / (port_vol ** 2 + 1e-10)
                for i in range(self.n)
            ]

            # 自適應學習率衰減
            curr_lr = lr / (1.0 + iteration * 0.001)

            # 更新
            w_new = [w[i] + curr_lr * grad[i] for i in range(self.n)]

            # 約束投影：遵守個別資產 bounds + 單檔 max_w_single 硬上限
            eff_bounds = [
                (float(b[0]), float(min(b[1], max_w_single)))
                for b in self.asset_bounds
            ]
            w_new = _project_bounded_simplex(w_new, eff_bounds, target_sum=1.0)

            # 收斂判定
            delta = sum(abs(w_new[i] - w[i]) for i in range(self.n))
            w = w_new
            if delta < 1e-8:
                break

        # 最終清洗：嚴格遵守邊界約束與單純形總和
        eff_bounds = [
            (float(b[0]), float(min(b[1], max_w_single)))
            for b in self.asset_bounds
        ]
        w = _project_bounded_simplex(w, eff_bounds, target_sum=1.0)
        return [round(wi, 6) for wi in w]

    def _min_variance_weights(self) -> List[float]:
        """最小化組合方差：w = Σ⁻¹ 1 / (1'Σ⁻¹1) 結合有界單純形精確投影"""
        try:
            Sigma_inv = _mat_inv_sym_pd(self.Sigma)
        except Exception:
            reg = _mat_add(self.Sigma, _mat_scalar(_identity(self.n), 1e-6))
            Sigma_inv = _mat_inv_sym_pd(reg)

        ones = [1.0] * self.n
        Sigma_inv_ones = [sum(Sigma_inv[i][j] for j in range(self.n)) for i in range(self.n)]
        denom = sum(Sigma_inv_ones)
        if denom <= 0:
            raw_w = [1.0 / self.n] * self.n
        else:
            raw_w = [s / denom for s in Sigma_inv_ones]

        w_proj = _project_bounded_simplex(raw_w, self.asset_bounds, target_sum=1.0)
        return [round(x, 6) for x in w_proj]

    def _risk_parity_weights(self, max_iter: int = 3000) -> List[float]:
        """
        等風險貢獻（Risk Parity）：各資產邊際風險貢獻相等
        優先採用 NumPy 向量化算子求解（>100x 加速），失敗時平滑降級至純 Python。
        """
        try:
            import numpy as np
            Sigma_arr = np.array(self.Sigma, dtype=float)
            w_arr = np.full(self.n, 1.0 / self.n, dtype=float)
            target_rc_mult = 1.0 / self.n

            for _ in range(max_iter):
                Sigma_w = Sigma_arr @ w_arr
                port_var = float(w_arr @ Sigma_w)
                port_vol = math.sqrt(max(1e-10, port_var))

                mrc = Sigma_w / port_vol
                rc = w_arr * mrc
                target_rc = port_vol * target_rc_mult

                adj = target_rc / np.maximum(1e-10, rc)
                w_new = w_arr * adj
                w_sum = float(w_new.sum()) or 1.0
                w_new /= w_sum

                delta = float(np.abs(w_new - w_arr).sum())
                w_arr = w_new
                if delta < 1e-7:
                    break

            w_list = [float(x) for x in w_arr]
            w_proj = _project_bounded_simplex(w_list, self.asset_bounds, target_sum=1.0)
            return [round(float(wi), 6) for wi in w_proj]
        except Exception:
            pass

        w = [1.0 / self.n] * self.n
        for _ in range(max_iter):
            Sigma_w = [sum(self.Sigma[i][j] * w[j] for j in range(self.n)) for i in range(self.n)]
            port_var = sum(w[i] * Sigma_w[i] for i in range(self.n))
            port_vol = math.sqrt(max(1e-10, port_var))

            # 邊際風險貢獻 MRC_i = Σw_i / σ_p
            mrc = [Sigma_w[i] / port_vol for i in range(self.n)]
            # 風險貢獻 RC_i = w_i × MRC_i
            rc = [w[i] * mrc[i] for i in range(self.n)]
            target_rc = port_vol / self.n  # 等風險貢獻目標

            # 比例調整
            adj = [target_rc / max(1e-10, rc[i]) for i in range(self.n)]
            w_new = [w[i] * adj[i] for i in range(self.n)]
            w_sum = sum(w_new) or 1.0
            w_new = [wi / w_sum for wi in w_new]

            delta = sum(abs(w_new[i] - w[i]) for i in range(self.n))
            w = w_new
            if delta < 1e-7:
                break

        w_proj = _project_bounded_simplex(w, self.asset_bounds, target_sum=1.0)
        return [round(float(wi), 6) for wi in w_proj]

    def _compute_feasible_bounds_and_target(
        self,
        max_single_weight: float,
        force_non_negative: bool = False,
    ) -> Tuple[List[Tuple[float, float]], float, Dict[str, List[int]]]:
        """計算同時滿足單檔上下界與產業中性化上限之可行權重界限與最大可配置比例 (其餘進現金緩衝)。"""
        eff_bounds = [
            (0.0 if force_non_negative else float(b[0]), float(min(b[1], max_single_weight)))
            for b in self.asset_bounds
        ]
        sec_groups: Dict[str, List[int]] = {}
        unmapped_indices: List[int] = []
        if self.sector_map:
            for i, sym in enumerate(self.symbols):
                sec = self.sector_map.get(sym)
                if sec:
                    sec_groups.setdefault(sec, []).append(i)
                else:
                    unmapped_indices.append(i)
            # 若同一產業內預設下限加總超過產業上限，等比例調降下限以維持可行性
            for sec, idx_list in sec_groups.items():
                pos_lo_sum = sum(max(0.0, eff_bounds[i][0]) for i in idx_list)
                if pos_lo_sum > self.max_sector_weight and pos_lo_sum > 0:
                    scale = self.max_sector_weight / pos_lo_sum
                    for i in idx_list:
                        if eff_bounds[i][0] > 0:
                            eff_bounds[i] = (eff_bounds[i][0] * scale, eff_bounds[i][1])

            sector_max_sum = sum(
                min(sum(eff_bounds[i][1] for i in idx_list), float(self.max_sector_weight))
                for idx_list in sec_groups.values()
            ) + sum(eff_bounds[i][1] for i in unmapped_indices)
        else:
            sector_max_sum = sum(b[1] for b in eff_bounds)

        box_max_sum = sum(b[1] for b in eff_bounds)
        target_sum = min(1.0, box_max_sum, sector_max_sum)
        return eff_bounds, max(0.0, float(target_sum)), sec_groups

    def _enforce_sector_caps(
        self,
        w: List[float],
        eff_bounds: List[Tuple[float, float]],
        sec_groups: Dict[str, List[int]],
        target_sum: float,
    ) -> List[float]:
        """Project disjoint sector groups once per binding constraint.

        A global shift to redistribute excess can only increase the other
        groups' totals. Freeze each binding group at its cap, then solve for
        the remaining names. This avoids counting a shared sector's headroom
        once per constituent, even when many boxes are tight.
        """
        out = list(w)
        cap = float(self.max_sector_weight)
        free = set(range(len(out)))
        remaining = target_sum

        def project(indices, total):
            values = _project_bounded_simplex(
                [w[i] for i in indices], [eff_bounds[i] for i in indices], target_sum=total, tol=1e-12
            )
            for i, value in zip(indices, values):
                out[i] = value

        while free:
            binding = [group for group in sec_groups.values()
                       if group and group[0] in free and sum(out[i] for i in group) > cap + 1e-9]
            if not binding:
                break
            for group in binding:
                project(group, cap)
                remaining -= sum(out[i] for i in group)
                free.difference_update(group)
            if free:
                project(sorted(free), remaining)
        return out

    def _solve_scipy_slsqp(
        self,
        objective: str,
        mu: List[float],
        max_single_weight: float
    ) -> Optional[List[float]]:
        """
        採用 SciPy 現代凸優化器 (SLSQP / Sequential Least Squares Programming) 求解最優權重，
        支援一般線性約束與台股產業中性化上限 (Sector Neutrality Constraints)；
        當產業上限總和小於 100% 時自動將目標投入縮減為最大可行總權重並將餘額轉入現金緩衝。
        """
        try:
            import numpy as np
            from scipy.optimize import minimize
        except ImportError:
            return None

        n = self.n
        if n == 0:
            return []

        Sigma_np = np.array(self.Sigma, dtype=float)
        mu_np = np.array(mu, dtype=float)
        rf = self.risk_free_rate

        _eff_bounds, target_sum, sec_groups = self._compute_feasible_bounds_and_target(max_single_weight)

        constraints = [{'type': 'eq', 'fun': lambda w, ts=target_sum: np.sum(w) - ts}]

        # 產業中性化約束 (Sector Neutrality Constraint)
        for sec, idx_list in sec_groups.items():
            min_sec_req = sum(_eff_bounds[i][0] for i in idx_list)
            allowed_sec_cap = max(float(self.max_sector_weight), min_sec_req)
            constraints.append({
                'type': 'ineq',
                'fun': lambda w, idx=idx_list, cap=allowed_sec_cap: cap - np.sum(w[idx])
            })

        # 建構滿足單檔與產業上限的可行起始點 w0
        w0_raw = [max(0.01, b[0]) for b in _eff_bounds]
        w0_proj = _project_bounded_simplex(w0_raw, _eff_bounds, target_sum=target_sum)
        w0_proj = self._enforce_sector_caps(w0_proj, _eff_bounds, sec_groups, target_sum)
        w0 = np.array(w0_proj, dtype=float)

        if objective == 'MAX_SHARPE':
            def obj(w):
                port_ret = np.dot(w, mu_np)
                port_var = np.dot(w, np.dot(Sigma_np, w))
                port_vol = np.sqrt(max(1e-12, port_var))
                excess_ret = port_ret - rf * np.sum(w)
                if excess_ret < 0:
                    # 連續光滑過渡：在 excess_ret = 0 處保持 C0 連續 (極限均為 0)，
                    # 消除階躍跳變以滿足 SLSQP 平滑梯度假設，並對負超額收益與方差施加正向懲罰
                    return -excess_ret * port_vol + 0.5 * port_var * (-excess_ret)
                return -excess_ret / port_vol

        elif objective == 'MIN_VARIANCE':
            def obj(w):
                return 0.5 * np.dot(w, np.dot(Sigma_np, w))

        elif objective == 'RISK_PARITY':
            def obj(w):
                port_var = np.dot(w, np.dot(Sigma_np, w))
                port_vol = np.sqrt(max(1e-12, port_var))
                mrc = np.dot(Sigma_np, w) / port_vol
                rc = w * mrc
                target_rc = port_vol / n
                return np.sum((rc - target_rc) ** 2)
        else:
            return None

        res = minimize(
            obj,
            w0,
            method='SLSQP',
            bounds=_eff_bounds,
            constraints=constraints,
            options={'maxiter': 500, 'ftol': 1e-9}
        )

        if res.success and res.x is not None:
            raw_w = [float(x) for x in res.x]
            return raw_w
        else:
            self.diagnostics.append(f"SciPy SLSQP 求解未完全收斂: {getattr(res, 'message', '')}，切換至梯度投影備援")
            return None

    def optimize(
        self,
        objective: str = 'MAX_SHARPE',
        max_single_weight: float = 0.60,
        **kwargs
    ) -> PortfolioOptimizationResult:
        """
        執行 Black-Litterman 組合優化。
        (2026-09-29 debug-deep9: max_single_weight 參數接通 — 舊碼宣告後從未使用,
         投影步驟內部寫死 0.60, 呼叫端傳 0.30 會靜默無效。)

        參數:
            objective: 目標函數 'MAX_SHARPE' | 'MIN_VARIANCE' | 'RISK_PARITY' | 'HRP'
            max_single_weight: 單一資產最大權重上限（預設 60%）
        """
        # 邊界保護：若傳入空資產池，安全返回空結果
        if self.n == 0:
            return PortfolioOptimizationResult(
                objective=objective,
                symbols=[],
                weights=[],
                bl_expected_returns=[],
                expected_portfolio_return=0.0,
                expected_portfolio_volatility=0.0,
                expected_sharpe_ratio=0.0,
                diversification_ratio=0.0,
                max_weight=0.0,
                min_weight=0.0,
                herfindahl_index=0.0,
                summary="資產池為空，無可優化配置"
            )

        # 1. 計算 BL 混合預期回報
        self._max_single_weight = max_single_weight   # debug-deep9: 讓參數真正生效
        mu_bl = self.black_litterman_returns()

        # 2. 依目標求最優權重 (支援 HRP 階層風險平價與 SciPy SLSQP 現代凸優化求解器)
        w = None
        obj_norm = str(objective or 'MAX_SHARPE').upper()
        if obj_norm == 'HRP':
            if self.n >= 2:
                from core.hrp_optimizer import HierarchicalRiskParityOptimizer

                hrp_bounds = [
                    (0.0, min(float(_hi), float(max_single_weight)))
                    for (_, _hi) in self.asset_bounds
                ]
                hrp_engine = HierarchicalRiskParityOptimizer(
                    symbols=self.symbols,
                    cov_matrix=self.Sigma,
                    linkage_method=str(kwargs.get('linkage_method', 'single')),
                )
                hrp_res = hrp_engine.optimize(
                    max_single_weight=max_single_weight,
                    asset_bounds=hrp_bounds,
                )
                w = list(hrp_res.weights)
                self.solver_name = hrp_res.solver_name
                self.diagnostics.extend(hrp_res.diagnostics)
                if self.sector_map:
                    self.diagnostics.append(
                        "HRP_SECTOR_CAP_INFO: HRP allocates via correlation-tree recursive bisection "
                        "followed by projection onto the single-name and sector limits"
                    )
            else:
                w = [1.0]
                self.solver_name = 'hrp_single_asset'
        else:
            try:
                w_scipy = self._solve_scipy_slsqp(obj_norm, mu_bl, max_single_weight)
                if w_scipy is not None:
                    w = w_scipy
                    self.solver_name = 'scipy_slsqp'
            except Exception as e:
                self.diagnostics.append(f"SciPy 求解異常: {e}，啟動梯度投影備援")

            if w is None:
                self.solver_name = 'projected_gradient'
                if obj_norm == 'MAX_SHARPE':
                    w = self._projected_gradient_max_sharpe(mu_bl)
                elif obj_norm == 'MIN_VARIANCE':
                    w = self._min_variance_weights()
                elif obj_norm == 'RISK_PARITY':
                    w = self._risk_parity_weights()
                else:
                    self.diagnostics.append(f"未知目標函數 {objective}，改用 MAX_SHARPE")
                    w = self._projected_gradient_max_sharpe(mu_bl)

        # 3. 後處理：基於 KKT 精確有界單純形投影 + 強制產業中性化上限驗證
        # 當單檔上限或產業上限使可行總權重 < 100% 時，餘額自動留存為無風險現金緩衝 (cash_weight)。
        _eff_bounds, _target_sum, _sec_groups = self._compute_feasible_bounds_and_target(
            max_single_weight, force_non_negative=(obj_norm == 'HRP')
        )
        w_proj = _project_bounded_simplex(w, _eff_bounds, target_sum=_target_sum, tol=1e-12)
        if _sec_groups:
            w_proj = self._enforce_sector_caps(w_proj, _eff_bounds, _sec_groups, _target_sum)
        w = [round(float(wi), 12) for wi in w_proj]
        allocated = sum(w)
        cash_weight = max(0.0, round(1.0 - allocated, 12))

        # 3.5 流動性容量約束與溢出再分配 (Liquidity Constraints & Spillover)
        prices = kwargs.get('prices')
        adv_20 = kwargs.get('adv_20_shares')
        capital = float(kwargs.get('portfolio_capital', 1_000_000.0))
        # 2026-10-20: 衝擊模型只吃實測波動。Sigma 對角線是日變異數；無法取得時傳 None，
        #   讓 ExecutionCostEngine 回 DATA_UNAVAILABLE，而不是替使用者假設 2.2%。
        daily_vols = [
            math.sqrt(self.Sigma[i][i])
            if self.Sigma[i][i] is not None and self.Sigma[i][i] > 0
            else None
            for i in range(self.n)
        ]
        if prices and adv_20 and len(prices) == self.n and len(adv_20) == self.n:
            try:
                from core.execution_cost_engine import ExecutionCostEngine
                liquid, liq_info = ExecutionCostEngine.apply_portfolio_liquidity_constraints(
                    symbols=self.symbols,
                    weights=w,
                    prices=prices,
                    adv_20_shares=adv_20,
                    portfolio_capital=capital,
                    daily_volatilities=daily_vols,
                    max_single_weight=max_single_weight,
                )
                # ADV spillover may refill a sector already at its cap. Never
                # increase a post-ADV weight to fix this. Hold the excess in cash.
                bounded = [min(value, upper) for value, (_, upper) in zip(liquid, _eff_bounds, strict=True)]
                for group in _sec_groups.values():
                    if sum(bounded[i] for i in group) > self.max_sector_weight:
                        values = [bounded[i] for i in group]
                        reduced = _project_bounded_simplex(
                            values, [(min(0.0, v), v) for v in values],
                            target_sum=self.max_sector_weight, tol=1e-12,
                        )
                        for i, value in zip(group, reduced):
                            bounded[i] = value
                w = bounded
                cash_weight = max(0.0, round(1.0 - sum(w), 12))
                if liq_info.get("any_capped"):
                    self.diagnostics.append(f"流動性容量約束生效: 截斷 {liq_info.get('capped_symbols')}")
            except Exception as e:
                # 2026-10-20 (靜默失效 BUILD): 這裡若失敗，權重就是未套 ADV 容量上限的
                #   原始值。保留權重（求解本身有效）但必須讓報表說清楚「容量上限沒套上」，
                #   否則 2% ADV 這道機構約束只是看起來存在。
                self.diagnostics.append(
                    f"LIQUIDITY_CAP_UNAVAILABLE: 流動性容量約束未套用，權重為未截斷值 "
                    f"({type(e).__name__}: {e})"
                )

        # 4. 組合統計
        port_ret_pct, port_vol_pct, sharpe = self._portfolio_stats(w, mu_bl)

        # 年化波動率用於多元化比率
        asset_vols = [math.sqrt(max(1e-12, self.Sigma[i][i]) * 252.0) for i in range(self.n)]
        weighted_vols = sum(w[i] * asset_vols[i] for i in range(self.n))
        div_ratio = round(weighted_vols * 100 / max(1e-9, port_vol_pct), 3)

        hhi = round(sum(wi ** 2 for wi in w) + cash_weight ** 2, 4)
        max_w = round(max(w), 4)
        min_w = round(min(w), 4)

        # BL 年化回報 %
        bl_ann_ret = [round(mu * 252.0 * 100.0, 2) for mu in mu_bl]

        # 5. 生成權重表
        sector_allocations: Dict[str, float] = {}
        if getattr(self, 'sector_map', None):
            for sym, wi in zip(self.symbols, w):
                sec = self.sector_map.get(sym, '其他')
                sector_allocations[sec] = round(sector_allocations.get(sec, 0.0) + wi * 100.0, 2)

        weight_table = []
        for i, sym in enumerate(self.symbols):
            entry = {
                'symbol': sym,
                'weight_pct': round(w[i] * 100.0, 2),
                'bl_expected_return_pct': bl_ann_ret[i],
                'confidence_score': self.confidence_scores[i] if i < len(self.confidence_scores) else 50.0,
                'asset_vol_pct': round(asset_vols[i] * 100.0, 2),
                'sector': self.sector_map.get(sym, '一般') if getattr(self, 'sector_map', None) else '一般'
            }
            if prices and adv_20 and len(prices) == self.n and len(adv_20) == self.n:
                try:
                    from core.execution_cost_engine import ExecutionCostEngine
                    target_notional = w[i] * capital
                    impact = ExecutionCostEngine.calculate_market_impact(
                        symbol=sym,
                        target_notional=target_notional,
                        price=prices[i],
                        adv_20_shares=adv_20[i],
                        daily_volatility=daily_vols[i],
                    )
                    entry['slippage_impact_bps'] = impact.total_expected_slippage_bps
                    entry['slippage_impact_status'] = impact.status
                    entry['slippage_impact_reason'] = impact.unavailable_reason
                except Exception as exc:
                    # 不再靜默 pass：衝擊算失敗要讓報表說 unavailable，並留下診斷。
                    entry['slippage_impact_bps'] = None
                    entry['slippage_impact_status'] = "DATA_UNAVAILABLE"
                    entry['slippage_impact_reason'] = "IMPACT_ENGINE_ERROR"
                    self.diagnostics.append(f"{sym} 衝擊計算異常: {exc}")
            weight_table.append(entry)
        weight_table.sort(key=lambda x: x['weight_pct'], reverse=True)

        summary = (
            f"【{objective}】{self.n}資產 BL 組合 ｜ "
            f"年化回報 {port_ret_pct:+.1f}% ｜ 波動 {port_vol_pct:.1f}% ｜ "
            f"Sharpe {sharpe:.2f} ｜ HHI {hhi:.3f}"
        )

        # 6. 宏觀避險 Overlay 整合
        # 2026-10-20 (靜默失效 BUILD): 這裡曾有兩個問題。
        #   (a) `except Exception` 把 TypeError("object of type 'NoneType' has no len()") 吞成一行
        #       診斷字串，hedging_overlay 留成 None —— 與「呼叫端根本沒要求避險」完全無法區分。
        #       而觸發條件 `portfolio_capital or benchmark_returns` 明確允許「有資本、無基準」，
        #       所以這條路徑是必然失敗而非偶發。
        #   (b) 引擎內部原本以 beta=1.0 代理缺失輸入，口數 = 資本 × beta × h，等於憑空下單。
        #   現在：引擎拋 HedgeInputUnavailable（含 reason），這裡轉成 DATA_UNAVAILABLE 覆蓋卡，
        #   下游 alpha_to_execution_pipeline 看到 is_hedging_active=False 即不下期貨單。
        hedging_overlay = kwargs.get('hedging_overlay', None)
        if hedging_overlay is None and any(kwargs.get(k) is not None for k in ('portfolio_capital', 'benchmark_returns')):
            try:
                from core.macro_hedging_engine import MacroHedgingEngine, HedgeInputUnavailable
                capital = kwargs.get('portfolio_capital')
                if capital is None:
                    raise HedgeInputUnavailable("MISSING_PORTFOLIO_CAPITAL")
                bm_rets = kwargs.get('benchmark_returns')
                regime_str = kwargs.get('regime_str')
                txf_price = kwargs.get('txf_price')
                card = MacroHedgingEngine.build_hedging_card(
                    market="TW_STOCK",
                    portfolio_capital=capital,
                    weights=w,
                    asset_returns_matrix=self.historical_returns,
                    benchmark_returns=bm_rets,
                    regime_str=regime_str,
                    txf_price=txf_price
                )
                if card:
                    hedging_overlay = card.to_dict()
            except HedgeInputUnavailable as exc:
                hedging_overlay = {
                    "status": "DATA_UNAVAILABLE",
                    "reason": exc.reason,
                    "detail": str(exc),
                    "market": "TW_STOCK",
                    "is_hedging_active": False,
                    "recommended_hedge_ratio": None,
                    "portfolio_gross_beta": None,
                    "target_hedge_notional": None,
                    "post_hedge_net_beta": None,
                    "taifex_overlay": None,
                    "crypto_overlay": None,
                    "macro_alerts": [],
                    "verdict": f"避險覆蓋不可用（{exc.reason}）：不以 beta=1.0 或合成指數價推導期貨口數",
                }
                self.diagnostics.append(f"HEDGE_DATA_UNAVAILABLE({exc.reason}): {exc.detail}")
            except Exception as exc:
                hedging_overlay = {
                    "status": "DATA_UNAVAILABLE",
                    "reason": "HEDGE_ENGINE_ERROR",
                    "detail": f"{type(exc).__name__}: {exc}",
                    "market": "TW_STOCK",
                    "is_hedging_active": False,
                    "taifex_overlay": None,
                    "crypto_overlay": None,
                    "macro_alerts": [],
                    "verdict": "避險覆蓋計算失敗，未產生任何期貨口數",
                }
                self.diagnostics.append(
                    f"HEDGE_DATA_UNAVAILABLE(HEDGE_ENGINE_ERROR): {type(exc).__name__}: {exc}"
                )

        return PortfolioOptimizationResult(
            objective=objective,
            symbols=self.symbols,
            weights=w,
            bl_expected_returns=bl_ann_ret,
            expected_portfolio_return=port_ret_pct,
            expected_portfolio_volatility=port_vol_pct,
            expected_sharpe_ratio=sharpe,
            diversification_ratio=div_ratio,
            max_weight=max_w,
            min_weight=min_w,
            herfindahl_index=hhi,
            summary=summary,
            weight_table=weight_table,
            cash_weight=cash_weight,
            hedging_overlay=hedging_overlay,
            diagnostics=self.diagnostics,
            sector_allocations=sector_allocations,
            solver_name=getattr(self, 'solver_name', 'scipy_slsqp')
        )

# Institutional Portfolio Optimizer alias
InstitutionalPortfolioOptimizer = BlackLittermanOptimizer
