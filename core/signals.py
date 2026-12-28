
"""
core/signa
標準化訊號與決策卡片資料結構
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Any, List, Optional
import time

class MarketType(str, Enum):
    TW_STOCK = "TW_STOCK"
    CRYPTO_FUTURES = "CRYPTO_FUTURES"

class SignalDirection(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    NEUTRAL = "NEUTRAL"

class MarketRegime(str, Enum):
    UNKNOWN = "UNKNOWN"
    BULL = "BULL"          # 多頭趨勢盤
    BEAR = "BEAR"          # 空頭趨勢盤
    RANGE = "RANGE"        # 區間震盪盤
    HIGH_VOL = "HIGH_VOL"  # 高波動/極端盤

@dataclass
class SignalResult:
    symbol: str
    market: MarketType
    direction: SignalDirection
    confidence: float             # 0.0 ~ 100.0
    dimension: str                # TECHNICAL, SMC, FUNDAMENTAL, INSTITUTIONAL, ML, HEDGE
    name: str                     # 訊號名稱 (e.g. "Gartley Bullish", "SMC OB Reclaim", "Piotroski Quality")
    entry_hint: Optional[float] = None
    sl_hint: Optional[float] = None
    tp_hint: Optional[float] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

@dataclass
class DecisionCard:
    symbol: str
    market: MarketType
    regime: MarketRegime
    action: str                   # 建議動作 (e.g., "強力買進", "回踩進場", "避險做空", "觀望")
    confidence: float             # 綜合信心分 0~100
    price: float                  # 現價
    entry_range: Optional[tuple] = None  # (low, high)
    staged_entry: Optional[dict] = None # 雙階梯動態進場規劃 {"tier1": ..., "tier2": ...}
    staged_ladder: Optional[dict] = None # 3階梯限價掛單(2026-09-29 補序列化: 舊碼 write-only, JSON 全丟)
    staged_exit: Optional[dict] = None  # 雙軌階梯出場規劃 {"tier1_1r": ..., "trailing": ..., "time_stop": ...}
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    rr_ratio: Optional[float] = None     # 主盈虧比
    rr_market: Optional[float] = None    # 現價市價追高盈虧比
    rr_limit: Optional[float] = None     # 回踩限價盈虧比
    session_tag: str = ""                # 盤中/盤後時態標籤
    position_advice: str = ""            # 實戰部位規模建議 (張數/資金佔比)
    liquidity_cap: str = ""              # 流動性安全容量上限
    verdict: str = ""             # 一句話總結
    dimensions: List[Dict[str, Any]] = field(default_factory=list) # 各維度得分與說明
    raw_data: Dict[str, Any] = field(default_factory=dict)
    # 第七階段新增：TTM 擠壓爆發指標、處女 POC 磁吸目標、純特異殘差動能
    ttm_squeeze: Optional[Dict[str, Any]] = None
    virgin_poc: Optional[Dict[str, Any]] = None
    residual_momentum: Optional[Dict[str, Any]] = None
    # 第八階段新增：威科夫 Phase A~E 狀態機結構與極端尾部 CVaR 風控
    wyckoff: Optional[Dict[str, Any]] = None
    cvar_risk: Optional[Dict[str, Any]] = None
    # 第九階段新增：動態持倉波幅棘輪防守與執行層流動性衝擊容量約束
    dynamic_trailing_stop: Optional[Dict[str, Any]] = None
    liquidity_constraint: Optional[Dict[str, Any]] = None
    # 第十階段新增：動態 OFI 訂單流不平衡與 VPIN 知情交易毒性檢測
    order_flow_toxicity: Optional[Dict[str, Any]] = None
    # 第十一階段新增：CVaR 尾部風險縮減乘數 (<1.0 表示該檔曝險已被 Phase 8
    # 組合尾部審計強制縮減；None 表示無真實報酬資料、審計誠實跳過)
    cvar_scale: Optional[float] = None
    direction: SignalDirection = SignalDirection.NEUTRAL

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "market": self.market.value,
            "regime": self.regime.value,
            "action": self.action,
            "confidence": round(self.confidence, 1),
            "price": self.price,
            "direction": getattr(self.direction, "value", self.direction),
            "entry_range": self.entry_range,
            "staged_entry": self.staged_entry,
            "staged_ladder": self.staged_ladder,
            "staged_exit": self.staged_exit,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "rr_ratio": self.rr_ratio,
            "rr_market": self.rr_market,
            "rr_limit": self.rr_limit,
            "session_tag": self.session_tag,
            "liquidity_cap": self.liquidity_cap,
            "verdict": self.verdict,
            "dimensions": self.dimensions,
            "raw_data": self.raw_data,
            "ttm_squeeze": self.ttm_squeeze,
            "virgin_poc": self.virgin_poc,
            "residual_momentum": self.residual_momentum,
            "wyckoff": self.wyckoff,
            "cvar_risk": self.cvar_risk,
            "dynamic_trailing_stop": self.dynamic_trailing_stop,
            "liquidity_constraint": self.liquidity_constraint,
            "order_flow_toxicity": self.order_flow_toxicity,
            "position_advice": self.position_advice,   # 校準版部位建議 (P(win) → 風險%)
            "cvar_scale": self.cvar_scale              # CVaR 縮減乘數 (None=無資料跳過)
        }

__all__ = ["MarketType", "SignalDirection", "MarketRegime", "SignalResult", "DecisionCard"]
