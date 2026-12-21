# -*- coding: utf-8 -*-
"""
core/tail_risk_allocator.py
機構級極端尾部風險預算 (CVaR / Expected Shortfall) 與體制自適應半凱利引擎
================================================================================
純 Python 標準庫實作，零外部 C/C++ 重型依賴。

理論背景：
1. CVaR (Conditional Value-at-Risk / Expected Shortfall):
   標準差與傳統 VaR (Value-at-Risk) 均建立在常態分佈假設下，無法捕捉金融市場厚尾 (Fat-Tails)
   與黑天鵝踩踏風險。CVaR 具備凸性 (Convexity) 與次可加性 (Sub-additivity)，是巴塞爾協議 III
   與頂級量化對沖基金法定的極端下行情境風險計量標準。
   CVaR_alpha = E[R | R <= VaR_alpha]

2. 動態體制半凱利公式 (Dynamic Regime Half-Kelly):
   f_regime = 0.5 * [(p * b - (1 - p)) / b] * kappa_regime * psi(Drawdown)
   以勝率 p、盈虧比 b、市場體制折扣 kappa 與當前帳戶回撤制動 psi 動態伸縮定倉槓桿。
"""

import math
from typing import List, Dict, Any, Optional, Tuple

# 2026-10-12 (數學 SSOT): 標準常態分位數一律重用 core.deflated_sharpe 的 Acklam 實作,
#   不在本模組另寫一份。「未知分位數就寫死 z」是 Cornish-Fisher VaR 的典型錯誤來源。
from core.deflated_sharpe import norm_ppf as _norm_ppf


class TailRiskAllocator:
    """極端尾部風險預算與資金分配引擎"""

    @staticmethod
    def calculate_cvar(
        returns: List[float],
        alpha: float = 0.05
    ) -> Dict[str, float]:
        """
        計算非參數化歷史模擬 VaR 與 CVaR (Expected Shortfall)，
        同時附帶高階動差（偏態 Skewness、峰態 Kurtosis）與 Cornish-Fisher 修正。

        參數:
            returns: 歷史收益率序列 (例如日回報 [-0.015, 0.02, -0.035, ...])
            alpha: 尾部顯著水準 (預設 0.05，即 95% 信賴水準)

        回傳:
            {
                'var_95_pct': 5%分位 VaR 損失百分比 (正數, e.g. 2.50 代表損失 2.5%),
                'cvar_95_pct': 5%極端預期損失百分比 (正數, e.g. 3.80 代表損失 3.8%),
                'mean_return_pct': 平均收益率百分比,
                'std_dev_pct': 波動率百分比,
                'skewness': 偏態,
                'kurtosis': 超額峰態,
                'cornish_fisher_var_pct': Cornish-Fisher 修正 VaR,
                'observations': 樣本數
            }
        """
        clean_rets = [r for r in returns if not (math.isnan(r) or math.isinf(r))]
        n = len(clean_rets)
        if n < 10:
            # 2026-10-12 修復(數學 U3): 舊碼在此回傳「編造」的 var=3.0 / cvar=5.0 /
            #   std=2.0 / cf=3.5，與同檔 audit_portfolio_tail_risk 對同樣樣本不足
            #   誠實拒答 ([DATA_UNAVAILABLE]) 的做法自相矛盾 —— 呼叫端無法區分
            #   捏造值與實證值，會把假尾端風險當真使用。
            #   改為誠實降級：鍵名全部保留（避免呼叫端 KeyError），但風險數值一律
            #   None —— 不用 0.0，因為 0 代表「零風險」而非「未知」；並加上
            #   data_ok=False 與 error，讓呼叫端可明確判斷並自行決定降級策略。
            return {
                'var_95_pct': None,
                'cvar_95_pct': None,
                'mean_return_pct': None,
                'std_dev_pct': None,
                'skewness': None,
                'kurtosis': None,
                'cornish_fisher_var_pct': None,
                'observations': n,
                'alpha': alpha,
                'confidence_pct': round((1.0 - alpha) * 100.0, 1),
                'data_ok': False,
                'error': '[DATA_UNAVAILABLE] 有效樣本不足 10 筆，拒絕以捏造值估計 VaR/CVaR'
            }

        mean_r = sum(clean_rets) / n
        var_r = sum((r - mean_r) ** 2 for r in clean_rets) / (n - 1 if n > 1 else 1)
        std_r = math.sqrt(max(1e-9, var_r))

        # 偏態與峰態
        m3 = sum((r - mean_r) ** 3 for r in clean_rets) / n
        m4 = sum((r - mean_r) ** 4 for r in clean_rets) / n
        skew = m3 / (std_r ** 3 + 1e-9)
        kurt = (m4 / (std_r ** 4 + 1e-9)) - 3.0  # 超額峰態 (常態為 0)

        # 1. 歷史模擬法 (非參數)
        sorted_rets = sorted(clean_rets)
        # alpha 分位索引
        k = max(1, int(math.ceil(n * alpha)))
        var_cutoff = sorted_rets[k - 1]

        tail_losses = sorted_rets[:k]
        cvar_cutoff = sum(tail_losses) / len(tail_losses)

        # 2. Cornish-Fisher 展開 (Parametric Modified VaR)
        # 2026-10-12 修復(數學): z 原本寫死 -1.644853 (= 5% 分位), 但 alpha 是參數 ——
        #   傳 alpha=0.01 時歷史 VaR/CVaR 用 1% 尾, CF-VaR 卻仍用 5% 分位, 使 CF 值在
        #   兩個 alpha 下完全相同, 且於 1% 情境系統性低估尾部風險。改由 alpha 反解分位數。
        z = _norm_ppf(alpha)
        z_cf = z + (z**2 - 1.0) * skew / 6.0 + (z**3 - 3.0 * z) * kurt / 24.0 - (2.0 * z**3 - 5.0 * z) * (skew**2) / 36.0
        cf_var = mean_r + z_cf * std_r

        # 轉換為損失百分比正數 (例如 -0.025 -> 2.50%)
        var_loss_pct = max(0.0, -var_cutoff * 100.0)
        cvar_loss_pct = max(var_loss_pct, -cvar_cutoff * 100.0)
        cf_var_loss_pct = max(0.0, -cf_var * 100.0)

        return {
            'var_95_pct': round(var_loss_pct, 2),
            'cvar_95_pct': round(cvar_loss_pct, 2),
            'mean_return_pct': round(mean_r * 100.0, 3),
            'std_dev_pct': round(std_r * 100.0, 2),
            'skewness': round(skew, 3),
            'kurtosis': round(kurt, 3),
            'cornish_fisher_var_pct': round(cf_var_loss_pct, 2),
            'observations': n,
            'alpha': alpha,
            'confidence_pct': round((1.0 - alpha) * 100.0, 1),
            'data_ok': True
        }

    @staticmethod
    def calc_dynamic_half_kelly(
        win_rate: float,
        payoff_ratio: float,
        regime: str = 'BULL',
        current_drawdown: float = 0.0,
        max_allowed_drawdown: float = 0.20
    ) -> Dict[str, Any]:
        """
        計算動態體制半凱利定倉比率與防破產剎車。
        
        公式:
            f* = (p * b - (1 - p)) / b
            f_half = 0.5 * f*
            f_regime = f_half * kappa_regime * psi(Drawdown)
        """
        p = max(0.01, min(0.99, win_rate))
        b = max(0.1, payoff_ratio)

        # 數學邊界檢驗 (Edge)
        edge = p * b - (1.0 - p)
        if edge <= 0:
            return {
                'raw_kelly': 0.0,
                'half_kelly': 0.0,
                'regime_discount': 0.0,
                'drawdown_brake': 0.0,
                'recommended_fraction': 0.0,
                'recommended_position_pct': 0.0,
                'note': '期望值非正 (Negative/Zero Edge)，建議完全空倉'
            }

        full_kelly = edge / b
        half_kelly = 0.5 * full_kelly

        # 1. 體制折扣因子 kappa
        r_upper = str(regime).upper()
        if 'BULL' in r_upper or '多頭' in r_upper:
            kappa = 1.00
            regime_label = '牛市動能'
        elif 'RANGE' in r_upper or '盤整' in r_upper:
            kappa = 0.70
            regime_label = '盤整收斂'
        else:
            kappa = 0.40
            regime_label = '熊市/高波防守'

        # 2. 回撤防破產剎車 psi
        dd = max(0.0, current_drawdown)
        max_dd = max(0.05, max_allowed_drawdown)
        # 若當前回撤接近上限，線性縮減槓桿，底限保留 20%
        psi = max(0.20, min(1.0, 1.0 - (dd / max_dd)))

        f_final = half_kelly * kappa * psi
        # 實戰單筆倉位硬上限：絕不超過總資金 25%
        # 2026-09-29 修復(debug-deep7): 舊碼 max(0.02, ...) 是隱形「下限」— 凱利值越小
        #   (體制折扣/回撤剎車越深)越被強制放大回 2%: 熊市0.4折+深回撤時 f_final≈0.002
        #   會被輸出成 2%(約10倍超倉), 保護因子全被架空。倉位只設上限不設下限;
        #   負 edge 已在前置守衛歸零, 這裡的 max(0.0,·) 僅防禦浮點負值。
        f_capped = min(0.25, max(0.0, f_final))

        return {
            'raw_kelly': round(full_kelly, 4),
            'half_kelly': round(half_kelly, 4),
            'regime_discount': kappa,
            'drawdown_brake': round(psi, 3),
            'recommended_fraction': round(f_capped, 4),
            'recommended_position_pct': round(f_capped * 100.0, 1),
            'note': f'{regime_label} (折減 {kappa*100:.0f}%) ｜ 回撤剎車 {psi*100:.0f}%  建議單筆配置 {f_capped*100.0:.1f}%'
        }

    @staticmethod
    def audit_portfolio_tail_risk(
        asset_returns: Dict[str, List[float]],
        weights: Optional[Dict[str, float]] = None,
        max_portfolio_cvar_daily: float = 0.025
    ) -> Dict[str, Any]:
        """
        對投資組合進行極端尾部風險 (CVaR) 硬約束審計。
        若組合單日 95% CVaR 超出目標上限 (預設 2.50%)，自動產生縮減乘數與合規權重。

        參數:
            asset_returns: {'2330': [-0.01, 0.02, ...], '2454': [...]}
            weights: 各資產權重 (預設等權)
            max_portfolio_cvar_daily: 組合單日最大容許 CVaR (預設 0.025，即 2.5%)
        """
        if not asset_returns:
            return {
                'portfolio_cvar_95_pct': 0.0,
                'portfolio_var_95_pct': 0.0,
                'risk_limit_pct': max_portfolio_cvar_daily * 100.0,
                'is_compliant': True,
                'scale_factor': 1.0,
                'adjusted_weights': {},
                'verdict': '無資產回報數據'
            }

        symbols = list(asset_returns.keys())
        m = len(symbols)
        # 對齊長度
        min_len = min(len(r) for r in asset_returns.values())
        if min_len < 10:
            return {
                'portfolio_cvar_95_pct': None,
                'portfolio_var_95_pct': None,
                'risk_limit_pct': max_portfolio_cvar_daily * 100.0,
                'is_compliant': False,
                'scale_factor': 0.0,
                'adjusted_weights': {s: 1.0 / m for s in symbols},
                'verdict': '[DATA_UNAVAILABLE] 歷史回報樣本不足 10 筆，無法可靠估計尾部極端風險，拒絕通過硬風控閘門'
            }

        # 預設等權
        if not weights:
            w_dict = {s: 1.0 / m for s in symbols}
        else:
            # 2026-09-29 修復(debug-deep7): 舊碼 tot_w 把 weights 中「不屬於 asset_returns」
            #   的鍵也計入分母 → 這些權重在 w_dict 蒸發, sum(w_dict)<1 → 組合日報酬/CVaR
            #   系統性低估 → 稽核偏寬(fail open)。只對回報集合內的權重正規化;
            #   集合內全 0 時退回等權(不靜默吃掉權重)。
            w_src = {s: max(0.0, float(weights.get(s, 0.0))) for s in symbols}
            tot_w = sum(w_src.values())
            if tot_w <= 1e-12:
                w_dict = {s: 1.0 / m for s in symbols}
            else:
                w_dict = {s: w_src[s] / tot_w for s in symbols}

        # 計算組合日回報序列
        port_rets = []
        for t in range(min_len):
            idx = -min_len + t
            day_ret = sum(w_dict[s] * asset_returns[s][idx] for s in symbols)
            port_rets.append(day_ret)

        cvar_res = TailRiskAllocator.calculate_cvar(port_rets, alpha=0.05)
        if not cvar_res.get('data_ok', True):
            # 2026-10-12 (U3 配套): min_len>=10 的閘門只看「序列長度」，而
            #   calculate_cvar 內部會濾掉 NaN/inf —— 若有效樣本因此掉到 10 筆以下，
            #   舊碼不會走到這裡（因為舊碼從不拒答）；改為誠實降級後，若在此直接
            #   對 None 做除法會 TypeError。故顯式承接 calculate_cvar 的拒答，
            #   不讓「未知」變成崩潰，也不讓它變成「合規」。
            return {
                'portfolio_cvar_95_pct': None,
                'portfolio_var_95_pct': None,
                'risk_limit_pct': max_portfolio_cvar_daily * 100.0,
                'is_compliant': False,
                'scale_factor': 0.0,
                'original_weights': {s: round(1.0 / m, 4) for s in symbols},
                'adjusted_weights': {s: 1.0 / m for s in symbols},
                'cvar_details': cvar_res,
                'verdict': '[DATA_UNAVAILABLE] 有效日報酬樣本不足 10 筆（NaN/inf 已濾除），無法可靠估計尾部極端風險，拒絕通過硬風控閘門'
            }
        port_cvar = cvar_res['cvar_95_pct'] / 100.0
        port_var = cvar_res['var_95_pct'] / 100.0

        limit = max_portfolio_cvar_daily
        is_compliant = port_cvar <= limit

        if is_compliant:
            scale_factor = 1.0
            verdict = f"組合尾部 CVaR ({port_cvar*100:.2f}%) 符合硬性風控預算 (≤{limit*100:.2f}%)"
        else:
            scale_factor = round(limit / (port_cvar + 1e-9), 3)
            verdict = f"[警告] 組合尾部 CVaR ({port_cvar*100:.2f}%) 擊穿預算 (>{limit*100:.2f}%)，強制曝險按比例縮減至 {scale_factor*100:.1f}%"

        adj_weights = {s: round(w_dict[s] * scale_factor, 4) for s in symbols}

        return {
            'portfolio_cvar_95_pct': round(port_cvar * 100.0, 2),
            'portfolio_var_95_pct': round(port_var * 100.0, 2),
            'risk_limit_pct': round(limit * 100.0, 2),
            'is_compliant': is_compliant,
            'scale_factor': scale_factor,
            'original_weights': {s: round(w_dict[s], 4) for s in symbols},
            'adjusted_weights': adj_weights,
            'cvar_details': cvar_res,
            'verdict': verdict
        }
