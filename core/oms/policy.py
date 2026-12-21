# -*- coding: utf-8 -*-
"""
core/oms/policy.py — 風控與資金配置政策上限的單一來源
================================================================================
這裡放的是**政策參數 (policy limits)**，不是市場事實：
  - 單筆張數上限、單筆名目上限、單一標的曝險比例、組合總曝險比例，
    以及再平衡優化器的單一權重預設上限。
  - 交易所規則、契約乘數、稅費等「市場常數」一律留在 core/trading_constants.py，
    不可混進本模組，也不可用環境變數覆寫。

為什麼集中在這裡：
  這些數字原本各自寫死在 PreTradeRiskGate、ConcurrentCapitalAllocator、
  OmniMasterOrchestrator 與 AlphaToExecutionPipeline 的簽名預設值裡；
  同一條 20% 上限出現在四個地方，改一處就會出現「風控放行、配置卻超額」的漂移。
  現在只有這一個預設位，呼叫端仍可明確覆寫 (例如 crypto_broker 的 1000 張 / 1 億)。

可覆寫的環境變數（格式錯誤一律 raise，不靜默回預設）：
  QUANT_RISK_MAX_SINGLE_LOTS          單筆委託張數上限 (整數 > 0)
  QUANT_RISK_MAX_ORDER_NOTIONAL_TWD   單筆委託名目上限 (元, > 0)
  QUANT_RISK_MAX_SINGLE_POSITION_PCT  單一標的曝險佔帳戶淨值比例 (0, 1]
  QUANT_RISK_MAX_TOTAL_EXPOSURE_PCT   組合總曝險佔帳戶淨值比例 (0, 1]
  QUANT_MAX_SINGLE_WEIGHT             再平衡優化器單一權重預設上限 (0, 1]
"""

from __future__ import annotations

import math
import os

# 沿用專案既有的 .env 載入入口 (core/config.py 於 import 時執行 load_dotenv)，
# 不在這裡另造一套設定框架；嚴格驗證仍由下面的 helper 負責。
import core.config  # noqa: F401


def _positive_float(key: str, default: float) -> float:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 必須是有限正數，收到 {raw!r}") from exc
    if not (math.isfinite(val) and val > 0.0):
        raise ValueError(f"{key} 必須是有限正數，收到 {raw!r}")
    return val


def _positive_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        val = int(raw.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{key} 必須是正整數，收到 {raw!r}") from exc
    if val <= 0:
        raise ValueError(f"{key} 必須是正整數，收到 {raw!r}")
    return val


def _pct(key: str, default: float) -> float:
    val = _positive_float(key, default)
    if not (0.0 < val <= 1.0):
        raise ValueError(f"{key} 必須在 (0, 1] 之間，收到 {val!r}")
    return val


# 單筆委託上限（張數與名目金額）：PreTradeRiskGate 的預設值。
MAX_SINGLE_LOTS: int = _positive_int("QUANT_RISK_MAX_SINGLE_LOTS", 50)
MAX_ORDER_NOTIONAL_TWD: float = _positive_float(
    "QUANT_RISK_MAX_ORDER_NOTIONAL_TWD", 20_000_000.0
)

# 單一標的曝險上限：風控閘門、資金配置器與 router 共用同一條比例。
MAX_SINGLE_POSITION_PCT: float = _pct("QUANT_RISK_MAX_SINGLE_POSITION_PCT", 0.20)

# 組合總曝險上限：ConcurrentCapitalAllocator 的預設值。
MAX_TOTAL_EXPOSURE_PCT: float = _pct("QUANT_RISK_MAX_TOTAL_EXPOSURE_PCT", 0.50)

# 再平衡優化器的單一權重預設上限（orchestrator 可再收緊，例如 20%）。
MAX_SINGLE_WEIGHT: float = _pct("QUANT_MAX_SINGLE_WEIGHT", 0.35)

# 全模組閉環決策卡使用的單一權重上限：目前刻意比優化器預設更嚴。
OMNI_MAX_SINGLE_WEIGHT: float = min(MAX_SINGLE_WEIGHT, 0.20)
