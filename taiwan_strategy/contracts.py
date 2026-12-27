"""
強型別介面契約模組 (contracts.py)
==================================
以 Python Dataclass 嚴格定義模組間的資料交換契約 (Contracts)，
開啟型別檢驗與資料邊界斷言，防範 NaN 或缺失欄位靜默傳播。
"""

import math
from dataclasses import dataclass, field
from decimal import Decimal
from numbers import Real
from typing import Dict, List, Optional, Any
import pandas as pd


def finite_observation(value) -> Optional[float]:
    """Accept measured scalars only. Flags, nulls and overflow are not observations."""
    if isinstance(value, bool) or not isinstance(value, (Real, Decimal)):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def entry_intent(row) -> Optional[tuple[str, int]]:
    """Use the longest active horizon only when all active horizons agree.

    Nulls can mean an inactive leg. Numeric strengths may be fractional in
    historical ledgers. A missing, conflicting or malformed vote cannot
    authorize an entry.
    """
    selected = None
    for period in ("long", "mid", "short"):
        value = row.get(period)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, Real):
            return None
        try:
            if not math.isfinite(value):
                return None
        except OverflowError:
            return None
        if value == 0:
            continue
        direction = 1 if value > 0 else -1
        if selected is not None and selected[1] != direction:
            return None
        if selected is None:
            selected = (period, direction)
    return selected


@dataclass
class SignalOutput:
    """選股訊號輸出契約"""
    stock_id: str
    score: float
    conf_effective: float
    short: int  # 1: 買進, -1: 賣出/放空, 0: 無訊號
    mid: int    # 1: 買進, -1: 賣出/放空, 0: 無訊號
    tech_reason: str = ""
    fund_reasons: List[str] = field(default_factory=list)
    supertrend_dir: Optional[int] = None
    ha_trend: Optional[int] = None
    as_of_date: Optional[str] = None
    xgb_confidence: Optional[float] = None

    def validate(self) -> bool:
        """斷言檢驗：確保數值範圍與型別正確"""
        assert isinstance(self.stock_id, str) and len(self.stock_id) > 0, "stock_id 必須為非空字串"
        assert 0.0 <= self.score <= 100.0, f"score ({self.score}) 必須介於 0~100"
        assert 0.0 <= self.conf_effective <= 100.0, f"conf_effective ({self.conf_effective}) 必須介於 0~100"
        assert self.short in (-1, 0, 1), f"short 訊號 ({self.short}) 必須為 -1, 0, 1"
        assert self.mid in (-1, 0, 1), f"mid 訊號 ({self.mid}) 必須為 -1, 0, 1"
        return True


@dataclass
class FactorSnapshotData:
    """因子快照契約"""
    stock_id: str
    as_of_date: str
    pe_ratio: Optional[float] = None
    pb_ratio: Optional[float] = None
    rev_yoy: Optional[float] = None
    eps_q: Optional[float] = None
    rsi_14: Optional[float] = None
    atr_14: Optional[float] = None
    supertrend_dir: Optional[int] = None

    def validate(self) -> bool:
        assert isinstance(self.stock_id, str), "stock_id 必須為字串"
        assert isinstance(self.as_of_date, str), "as_of_date 必須為 YYYY-MM-DD 字串"
        return True
