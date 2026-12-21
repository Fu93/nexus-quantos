"""
強型別介面契約模組 (contracts.py)
==================================
以 Python Dataclass 嚴格定義模組間的資料交換契約 (Contracts)，
開啟型別檢驗與資料邊界斷言，防範 NaN 或缺失欄位靜默傳播。
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any
import pandas as pd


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
