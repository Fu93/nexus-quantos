"""
策略健康度監控 (Strategy Health Monitor)
========================================
v5.0 長期天花板：持續追蹤策略績效，自動降級避免虧損擴大。

監控指標：
    - 滾動勝率 (rolling win rate, 20/60 筆)
    - 滾動盈虧比 (rolling profit factor)
    - 滾動平均報酬 (rolling avg pnl)
    - 訊號品質（高信心訊號命中率）
    - 最大連續虧損筆數
    - 回撤狀態（整合 DrawdownGuard）

健康等級：
    - HEALTHY  (score >= 70) → 正常運行
    - WATCH    (50 <= score < 70) → 倉位縮減 75%
    - DEGRADED (30 <= score < 50) → 倉位縮減 50%、信心值 -10
    - CRITICAL (score < 30) → 停止新進場、僅平倉
"""

from dataclasses import dataclass, field
from typing import List, Optional, Dict, Tuple
from collections import deque
import numpy as np
import pandas as pd
from datetime import datetime, timedelta

from .drawdown_control import DrawdownGuard


HEALTHY_THRESHOLD = 70
WATCH_THRESHOLD = 50
DEGRADED_THRESHOLD = 30

ROLLING_WINDOW_SHORT = 20
ROLLING_WINDOW_LONG = 60
MAX_CONSECUTIVE_LOSSES = 5
HIGH_CONFIDENCE_THRESHOLD = 75.0

TARGET_WIN_RATE = 55.0
WIN_RATE_PENALTY_MULT = 1.5
TARGET_PROFIT_FACTOR = 1.3
PF_PENALTY_CRITICAL_MULT = 40.0
PF_PENALTY_MILD_MULT = 15.0
AVG_PNL_PENALTY_MULT = 2.0
AVG_PNL_MAX_PENALTY = 20.0
CONSECUTIVE_LOSS_PENALTY_STEP = 8.0
CONSECUTIVE_LOSS_TRIGGER_COUNT = 3
HIGH_CONF_HIT_RATE_TARGET = 50.0
HIGH_CONF_HIT_RATE_PENALTY_MULT = 0.5

DRAWDOWN_PENALTY_MAP = {
    "NORMAL": 0.0,
    "WARNING": 10.0,
    "REDUCED": 25.0,
    "HALTED": 50.0,
}

CONF_PENALTY_WATCH = 5
CONF_PENALTY_DEGRADED = 10
CONF_PENALTY_CRITICAL = 20

POS_SIZE_FACTOR_HEALTHY = 1.0
POS_SIZE_FACTOR_WATCH = 0.75
POS_SIZE_FACTOR_DEGRADED = 0.50
POS_SIZE_FACTOR_CRITICAL = 0.0


@dataclass
class TradeRecord:
    """單筆交易摘要（用於健康監控）"""
    entry_date: str
    exit_date: str
    pnl_pct: float
    confidence: float = 50.0
    regime: str = "sideway"
    direction: int = 1


@dataclass
class HealthStatus:
    """策略健康狀態快照"""
    score: Optional[float] = 100.0
    level: str = "HEALTHY"
    win_rate_short: Optional[float] = None
    win_rate_long: Optional[float] = None
    profit_factor_short: Optional[float] = None
    avg_pnl_short: Optional[float] = None
    consecutive_losses: int = 0
    high_conf_hit_rate: Optional[float] = None
    drawdown_state: str = "NORMAL"
    confidence_penalty: int = 0
    position_size_factor: float = 1.0
    can_open_new: bool = True
    reasons: List[str] = field(default_factory=list)
    timestamp: str = ""

    def to_dict(self) -> Dict:
        return {
            "score": None if self.score is None else round(self.score, 1),
            "level": self.level,
            "win_rate_short": None if self.win_rate_short is None else round(self.win_rate_short, 1),
            "win_rate_long": None if self.win_rate_long is None else round(self.win_rate_long, 1),
            "profit_factor_short": None if self.profit_factor_short is None else round(self.profit_factor_short, 2),
            "avg_pnl_short": None if self.avg_pnl_short is None else round(self.avg_pnl_short, 2),
            "consecutive_losses": self.consecutive_losses,
            "high_conf_hit_rate": None if self.high_conf_hit_rate is None else round(self.high_conf_hit_rate, 1),
            "drawdown_state": self.drawdown_state,
            "confidence_penalty": self.confidence_penalty,
            "position_size_factor": self.position_size_factor,
            "can_open_new": self.can_open_new,
            "reasons": self.reasons,
            "timestamp": self.timestamp,
        }


class HealthMonitor:
    """
    策略健康度監控器。

    使用方式：
        monitor = HealthMonitor()
        monitor.record_trade(TradeRecord(...))
        status = monitor.evaluate(equity=1_000_000)
        if not status.can_open_new:
            # 停止新進場
        confidence = base_confidence - status.confidence_penalty
        shares = int(base_shares * status.position_size_factor)
    """

    def __init__(self, drawdown_guard: Optional[DrawdownGuard] = None):
        self._trades: deque = deque(maxlen=200)
        self._drawdown_guard = drawdown_guard or DrawdownGuard()
        self._consecutive_losses = 0

    def record_trade(self, trade: TradeRecord):
        """記錄一筆已完成的交易"""
        if not np.isfinite(trade.pnl_pct):
            raise ValueError("Trade returns must be finite")
        self._trades.append(trade)
        if trade.pnl_pct < 0:
            self._consecutive_losses += 1
        else:
            self._consecutive_losses = 0

    def record_trades_from_df(self, trades_df: pd.DataFrame):
        """從 DataFrame 批量記錄交易"""
        required = ["pnl_pct"]
        if not all(c in trades_df.columns for c in required):
            return
        for _, row in trades_df.iterrows():
            pnl = float(row["pnl_pct"])
            trade = TradeRecord(
                entry_date=str(row.get("entry_date", "")),
                exit_date=str(row.get("exit_date", "")),
                pnl_pct=pnl,
                confidence=float(row.get("confidence_effective", row.get("confidence", 50)) or 50),
                regime=str(row.get("regime", "sideway")),
                direction=int(row.get("direction", 1)),
            )
            self.record_trade(trade)

    def evaluate(self, equity: float = 0.0) -> HealthStatus:
        """
        評估當前策略健康度。

        Args:
            equity: 當前總權益（用於回撤計算）

        Returns:
            HealthStatus 物件
        """
        status = HealthStatus(timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        reasons: List[str] = []

        trades_list = list(self._trades)

        # --- 回撤狀態 ---
        if equity > 0:
            dd_state = self._drawdown_guard.update(equity)
            status.drawdown_state = dd_state
            if dd_state == "HALTED":
                reasons.append("回撤 ≥ 20%，強制停止")
            elif dd_state == "REDUCED":
                reasons.append("回撤 ≥ 15%，大幅減倉")
            elif dd_state == "WARNING":
                reasons.append("回撤 ≥ 10%，警戒")

        # --- 滾動勝率 ---
        if len(trades_list) >= 5:
            short_window = trades_list[-ROLLING_WINDOW_SHORT:]
            long_window = trades_list[-ROLLING_WINDOW_LONG:]

            wins_short = [t for t in short_window if t.pnl_pct > 0]
            wins_long = [t for t in long_window if t.pnl_pct > 0]
            status.win_rate_short = len(wins_short) / len(short_window) * 100
            status.win_rate_long = len(wins_long) / len(long_window) * 100

            # --- 滾動盈虧比 ---
            gains_short = [t.pnl_pct for t in short_window if t.pnl_pct > 0]
            losses_short = [abs(t.pnl_pct) for t in short_window if t.pnl_pct < 0]
            total_gain = sum(gains_short)
            total_loss = sum(losses_short)
            status.profit_factor_short = total_gain / total_loss if total_loss > 0 else None

            # --- 滾動平均報酬 ---
            status.avg_pnl_short = np.mean([t.pnl_pct for t in short_window])

            # --- 高信心命中率 ---
            high_conf_trades = [t for t in short_window if t.confidence >= HIGH_CONFIDENCE_THRESHOLD]
            if high_conf_trades:
                high_conf_wins = [t for t in high_conf_trades if t.pnl_pct > 0]
                status.high_conf_hit_rate = len(high_conf_wins) / len(high_conf_trades) * 100

        # --- 連續虧損 ---
        status.consecutive_losses = self._consecutive_losses
        if self._consecutive_losses >= MAX_CONSECUTIVE_LOSSES:
            reasons.append(f"連續虧損 {self._consecutive_losses} 筆")

        # --- 計算健康分數 ---
        score = 100.0
        score_deductions = []

        # 勝率評分 (目標 55%)
        if status.win_rate_short is not None:
            win_rate_penalty = max(0, (TARGET_WIN_RATE - status.win_rate_short) * WIN_RATE_PENALTY_MULT)
            score -= win_rate_penalty
            if win_rate_penalty > 5:
                score_deductions.append(f"短期勝率 {status.win_rate_short:.0f}% (-{win_rate_penalty:.0f})")

        # 盈虧比評分 (目標 1.3)
        if status.profit_factor_short is not None:
            if status.profit_factor_short < 1.0:
                pf_penalty = ((1.0 - status.profit_factor_short) * PF_PENALTY_CRITICAL_MULT
                              + (TARGET_PROFIT_FACTOR - 1.0) * PF_PENALTY_MILD_MULT)
                score -= pf_penalty
                score_deductions.append(f"盈虧比 {status.profit_factor_short:.2f} (-{pf_penalty:.0f})")
            elif status.profit_factor_short < 1.3:
                pf_penalty = (TARGET_PROFIT_FACTOR - status.profit_factor_short) * PF_PENALTY_MILD_MULT
                score -= pf_penalty

        # 平均報酬評分 (目標 > 0)
        if status.avg_pnl_short is not None and status.avg_pnl_short < 0:
            avg_penalty = min(AVG_PNL_MAX_PENALTY, abs(status.avg_pnl_short) * AVG_PNL_PENALTY_MULT)
            score -= avg_penalty
            score_deductions.append(f"平均虧損 {status.avg_pnl_short:.1f}% (-{avg_penalty:.0f})")

        # 連續虧損評分
        if self._consecutive_losses >= CONSECUTIVE_LOSS_TRIGGER_COUNT:
            cl_penalty = (self._consecutive_losses - (CONSECUTIVE_LOSS_TRIGGER_COUNT - 1)) * CONSECUTIVE_LOSS_PENALTY_STEP
            score -= cl_penalty
            score_deductions.append(f"連續虧損 {self._consecutive_losses} 筆 (-{cl_penalty:.0f})")

        # 高信心命中率評分 (目標 > 60%)
        if status.high_conf_hit_rate is not None and status.high_conf_hit_rate < HIGH_CONF_HIT_RATE_TARGET:
            hc_penalty = (HIGH_CONF_HIT_RATE_TARGET - status.high_conf_hit_rate) * HIGH_CONF_HIT_RATE_PENALTY_MULT
            score -= hc_penalty
            score_deductions.append(f"高信心命中率 {status.high_conf_hit_rate:.0f}% (-{hc_penalty:.0f})")

        # 回撤評分
        dd_penalties = DRAWDOWN_PENALTY_MAP
        dd_penalty = dd_penalties.get(status.drawdown_state, 0)
        score -= dd_penalty
        if dd_penalty > 0:
            score_deductions.append(f"回撤狀態 {status.drawdown_state} (-{dd_penalty})")

        status.score = max(0, min(100, score))
        reasons.extend(score_deductions)
        status.reasons = reasons

        # --- 決定健康等級 ---
        if status.win_rate_short is None:
            status.level = "INSUFFICIENT_DATA"
            status.score = None
            status.can_open_new = False
            status.position_size_factor = 0.0
            reasons.append(f"已出場 {len(trades_list)}/5 筆，等待評估")
        elif status.score >= HEALTHY_THRESHOLD:
            status.level = "HEALTHY"
            status.confidence_penalty = 0
            status.position_size_factor = POS_SIZE_FACTOR_HEALTHY
            status.can_open_new = status.drawdown_state != "HALTED"
        elif status.score >= WATCH_THRESHOLD:
            status.level = "WATCH"
            status.confidence_penalty = CONF_PENALTY_WATCH
            status.position_size_factor = POS_SIZE_FACTOR_WATCH
            status.can_open_new = status.drawdown_state != "HALTED"
            reasons.append("健康度偏低，倉位縮減至 75%")
        elif status.score >= DEGRADED_THRESHOLD:
            status.level = "DEGRADED"
            status.confidence_penalty = CONF_PENALTY_DEGRADED
            status.position_size_factor = POS_SIZE_FACTOR_DEGRADED
            status.can_open_new = status.drawdown_state != "HALTED"
            reasons.append("策略績效退化，倉位縮減至 50%、信心值 -10")
        else:
            status.level = "CRITICAL"
            status.confidence_penalty = CONF_PENALTY_CRITICAL
            status.position_size_factor = POS_SIZE_FACTOR_CRITICAL
            status.can_open_new = False
            reasons.append("策略嚴重退化，停止新進場")

        return status

    @property
    def trade_count(self) -> int:
        return len(self._trades)

    def get_recent_trades(self, n: int = 20) -> List[TradeRecord]:
        """取得最近 n 筆交易"""
        return list(self._trades)[-n:]

    def get_health_summary(self, equity: float = 0.0) -> Dict:
        """取得健康度摘要（供 UI / 報告使用）"""
        status = self.evaluate(equity)
        return {
            **status.to_dict(),
            "total_trades": self.trade_count,
            "recent_trades": [
                {
                    "exit_date": t.exit_date,
                    "pnl_pct": round(t.pnl_pct, 2),
                    "confidence": round(t.confidence, 1),
                }
                for t in self.get_recent_trades(10)
            ],
        }
