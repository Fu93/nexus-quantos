"""
回撤控制 (Drawdown Control)
============================
最大回撤限制、權益曲線監控、自動降級。
"""

import math
import numpy as np
import pandas as pd
from typing import Optional, Tuple
from dataclasses import dataclass, field


MAX_DRAWDOWN_WARNING = 0.10   # 10% 回撤 → 警告
MAX_DRAWDOWN_REDUCE = 0.15    # 15% 回撤 → 減倉
MAX_DRAWDOWN_HALT = 0.20      # 20% 回撤 → 停止新進場

POSITION_REDUCE_FACTOR = 0.5  # 減倉時保留比例

POSITION_WARNING_FACTOR = 0.75  # 警戒狀態縮放比例
POSITION_HALTED_FACTOR = 0.0   # 停止開倉縮放比例
DEFAULT_DRAWDOWN_LIMIT_PCT = 20.0


@dataclass
class DrawdownGuard:
    """
    回撤監控器：追蹤權益高點，計算當前回撤，觸發降級。

    狀態機：
    - NORMAL → 回撤 < 10%
    - WARNING → 10% ≤ 回撤 < 15%（縮小部位）
    - REDUCED → 15% ≤ 回撤 < 20%（減半部位）
    - HALTED → 回撤 ≥ 20%（停止新進場）
    """
    peak_equity: float = 0.0
    current_equity: float = 0.0
    state: str = "NORMAL"

    def update(self, equity: float) -> str:
        """
        更新權益值，回傳當前狀態。

        Args:
            equity: 當前總權益

        Returns:
            狀態字串 ("NORMAL" / "WARNING" / "REDUCED" / "HALTED")
        """
        if not isinstance(equity, (int, float)) or not math.isfinite(equity) or equity < 0:
            self.state = "HALTED"
            return self.state

        self.current_equity = equity
        if equity > self.peak_equity:
            self.peak_equity = equity

        if self.peak_equity <= 0:
            self.state = "NORMAL"
            return self.state

        drawdown = (self.peak_equity - equity) / self.peak_equity
        if not math.isfinite(drawdown):
            self.state = "HALTED"
            return self.state

        if drawdown >= MAX_DRAWDOWN_HALT:
            self.state = "HALTED"
        elif drawdown >= MAX_DRAWDOWN_REDUCE:
            self.state = "REDUCED"
        elif drawdown >= MAX_DRAWDOWN_WARNING:
            self.state = "WARNING"
        else:
            self.state = "NORMAL"

        return self.state

    @property
    def drawdown_pct(self) -> float:
        """當前回撤百分比"""
        if self.peak_equity <= 0:
            return POSITION_HALTED_FACTOR
        return (self.peak_equity - self.current_equity) / self.peak_equity * 100

    @property
    def can_open_new(self) -> bool:
        """是否允許開新倉"""
        return self.state != "HALTED"

    @property
    def position_size_factor(self) -> float:
        """倉位縮放因子"""
        if self.state == "REDUCED":
            return POSITION_REDUCE_FACTOR
        elif self.state == "WARNING":
            return POSITION_WARNING_FACTOR
        elif self.state == "HALTED":
            return POSITION_HALTED_FACTOR
        return 1.0


def check_drawdown_limit(
    equity_curve: pd.DataFrame,
    limit_pct: float = 20.0,
) -> bool:
    """
    檢查權益曲線是否超過最大回撤限制。

    Args:
        equity_curve: 需有 total_equity 欄位
        limit_pct: 最大回撤限制（%）

    Returns:
        True if within limit
    """
    if equity_curve.empty or "total_equity" not in equity_curve.columns:
        return True

    equity = equity_curve["total_equity"]
    running_max = equity.cummax()
    drawdown = (equity - running_max) / running_max * 100

    return drawdown.min() > -limit_pct


def reduce_position_by_drawdown(
    current_shares: int,
    drawdown_state: str,
) -> int:
    """
    依回撤狀態減少持倉。

    Args:
        current_shares: 當前股數
        drawdown_state: DrawdownGuard 狀態

    Returns:
        減倉後的目標股數
    """
    if drawdown_state == "REDUCED":
        return int(current_shares * POSITION_REDUCE_FACTOR)
    elif drawdown_state == "WARNING":
        return int(current_shares * POSITION_WARNING_FACTOR)
    elif drawdown_state == "HALTED":
        return int(current_shares * POSITION_HALTED_FACTOR)
    return current_shares
