"""
因子模組 (Factors)
==================
技術面、基本面、估值、法人面、產業鏈因子計算與快照。
"""

from .technical import (
    calc_momentum,
    calc_volatility,
    calc_rsi_factor,
    calc_bollinger_position,
    calc_relative_strength,
)
from .fundamental import (
    calc_eps_growth,
    calc_revenue_growth,
    calc_roe,
    calc_roa,
    calc_roe_dupont,
    calc_cash_conversion_cycle,
    calc_earnings_quality,
    calc_debt_ratio,
)
from .valuation import (
    calc_per,
    calc_pbr,
    calc_ev_ebitda,
    calc_valuation_percentile,
    calc_valuation_score,
    build_valuation_factors,
)
from .institutional import (
    calc_foreign_flow,
    calc_margin_balance,
    calc_institutional_net,
    calc_consecutive_days,
    calc_institutional_trend,
    calc_institutional_divergence,
    build_institutional_factors,
)
from .snapshot import (
    build_factor_snapshot,
    FactorSnapshot,
)
from .sector_chain import (
    calc_chain_factors,
    get_stock_chains,
    get_chain_stocks,
    get_top_chains,
    ChainFactor,
    SECTOR_CHAINS,
)
