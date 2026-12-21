"""
風控模組 (Risk Management)
==========================
部位大小控制、回撤控制、組合風控、策略健康度監控。
"""

from .position_sizing import (
    calc_kelly_size,
    calc_kelly_confidence_multiplier,
    calc_atr_position_size,
    calc_risk_parity_weights,
)
from .drawdown_control import (
    DrawdownGuard,
    check_drawdown_limit,
    reduce_position_by_drawdown,
)
from .portfolio_risk import (
    calc_portfolio_var,
    check_sector_concentration,
    calc_correlation_matrix,
)
from .health_monitor import (
    HealthMonitor,
    HealthStatus,
    TradeRecord,
)
