# -*- coding: utf-8 -*-
"""
core/trading_constants.py
================================================================================
台灣/加密市場交易摩擦與風控「單一事實來源」(Single Source of Truth, SSOT) 常數。

深度審計 P3 (2026-10-11): 全專案散落 50+ 處摩擦/風控魔術數字
(0.001425 / 0.0030 / 0.0015 / 0.0010 / 0.6 折讓 / 2% / 20% ...)，任一稅率或費率
法規調整都必須全網手動同步，極易產生「部分修正、部分漏改」的不一致
(見 P1-7 ETF 稅率 0.3% vs 0.1% 矛盾)。本模組集中收斂這些常數，並提供工具函式，
讓 OMS / 風控 / 回測 等熱路徑一律從此處取數，杜絕再次漂移。

依賴方向（2026-10-20 重構）：本模組是**最底層**，不得 import 任何引擎。
core.institutional_friction_engine 反向 import 本模組的法定費率，因此
「稅率表」與「費率常數」不可能再各自漂移。需要 InstrumentType 的函式
（sell_tax_rate / classify_instrument）改為函式內延遲 import，避免循環依賴。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # pragma: no cover - 僅型別檢查期
    from core.institutional_friction_engine import InstrumentType

# ── 法定費率（單一事實來源；引擎一律 import 這些值，不得再寫字面值） ──
STATUTORY_COMMISSION_RATE = 0.001425   # 法定券商手續費 0.1425%
SWING_TAX_RATE = 0.0030                # 一般個股賣出證交稅 (0.3%)
DAY_TRADE_TAX_RATE = 0.0015            # 個股當沖賣出證交稅 (0.15%)
ETF_TAX_RATE = 0.0010                  # ETF 賣出證交稅 (0.1%)
CONVERTIBLE_BOND_FEE_RATE = 0.001      # 轉債試算每邊手續費假設，另列證交稅
CONVERTIBLE_BOND_TAX_RATE = 0.0        # 可轉債停徵至 2036-12-31
INDEX_FUTURES_TAX_RATE = 0.00002       # 期貨交易稅 (0.002%)

# 券商折讓（預設活躍戶 6 折，與 PaperBrokerClient 預設 broker_discount 對齊）
DEFAULT_BROKER_DISCOUNT = 0.60
# Regular TWSE / TPEx cash shares. Adjusted or exempt sessions must supply
# their official reference or use an instrument-specific matching policy.
TW_EQUITY_DAILY_LIMIT = 0.10
# 單筆手續費低消 20 元（權威定義處；TaiwanFrictionEngine 反向引用本常數）
MIN_COMMISSION_TWD = 20.0
BROKER_MIN_COMMISSION_TWD = MIN_COMMISSION_TWD

# ── 硬風控上限（與 risk_control.py:340 / regime_sizing_engine MAX_SINGLE_POSITION_PCT 對齊） ──
RISK_PER_TRADE_CAP_PCT = 0.02       # 單筆風險 ≤ 2% 資本
MAX_SINGLE_POSITION_PCT = 0.20      # 單一標的部位 ≤ 20% 資本

# ── 風險預算 / 部位上限（分層命名，同一概念只在本模組定義一次，各模組一律 import）──
# 2026-10-12 (深度審計 SSOT 收斂): 同一概念先前在 5+ 個模組各自硬編不同數字
#   (風險預算 0.5% / 0.8% / 1.0% / 2%、單一名目上限 8% / 15% / 20% / 25%)，
#   導致儀表板與引擎對同一張卡片算出不同部位。以下為各情境的唯一命名來源。
RISK_PER_TRADE_BASE_PCT = 0.01        # 決策引擎基準單筆風險 (regime_sizing_engine base_risk_pct)
RISK_PER_TRADE_BACKTEST_PCT = 0.008   # 回測假設單筆風險 (taiwan_strategy/backtest 與 position_sizing)
BACKTEST_MAX_POSITION_PCT = 0.08      # 回測假設單一名目上限
DASHBOARD_RISK_BUDGET_PCT = 0.005     # 零售儀表板顯示風控預算 (0.5% NAV)
DASHBOARD_SINGLE_NAME_CAP_PCT = 0.15  # 零售儀表板顯示單一名目上限 (刻意較 20% 硬上限保守)

# 註: 無風險利率 (Rf) 的權威在 core/macro_params.RISK_FREE_RATE (可經 MACRO_RF 覆寫)，
#   本模組不重複定義；各模組一律 from core.macro_params import RISK_FREE_RATE。
MAX_LEVERAGE_GENERAL = 10.0         # 一般槓桿硬上限（衍生品另依商品別）

# ── Almgren-Chriss 市場衝擊係數（單一事實來源） ──
# 執行成本模型 Cost_slippage = HalfSpread + eta*sigma*sqrt(Q/ADV) + 0.5*gamma*sigma*(Q/ADV)
# 2026-10-20: 先前 institutional_friction_engine 的 class 預設與 trading_friction 的
#   gamma=0.314 / 2.5% 預設波動各自為政，同一筆單被兩套係數定價。係數只在此定義。
IMPACT_ETA = 0.60        # 臨時衝擊係數 η (平方根項)
IMPACT_GAMMA = 0.30      # 永久衝擊係數 γ (線性項；公式內再乘 0.5)

# ── 夏普/績效頻率對齊 ──
TRADING_DAYS_PER_YEAR = 252

# ETF 代號前綴（與 router.py:303 / shioaji 判定口徑一致）
ETF_CODE_PREFIX = "00"

# ── 台指期保證金 (TAIFEX) ──
# 2026-10-17 新增(獨立探針 probe_oms): 原本 300_000 / 75_000 這组魔術數字散落在
#   risk_gate（建倉檢核）與 router（成交、預留資源）多處，任一處漏改就會讓風控與結算
#   不同步；且帳戶層級的維持率／追繳／強制平倉也需要同一組基準，故在此收斂為 SSOT。
FUTURES_INITIAL_MARGIN_TXF = 300_000.0     # 台指期 (TXF) 原始保證金 / 口
FUTURES_INITIAL_MARGIN_MTX = 75_000.0      # 小台 (MTX/MXF) 原始保證金 / 口
FUTURES_MAINTENANCE_MARGIN_RATIO = 0.75    # 維持保證金 = 原始保證金 × 75% (TAIFEX 慣例)
FUTURES_MARGIN_CALL_RATIO = 1.00           # 帳戶維持率 < 100% → 追繳（禁止新增期貨曝險）
FUTURES_FORCED_LIQUIDATION_RATIO = 0.25    # 維持率 < 25%   → 強制平倉（斷頭代沖銷）


def is_foreign_currency_etf(symbol: str) -> bool:
    """TWSE and TPEx ETFs with sixth character K or C trade in foreign currency.

    The TPEx tradingStock unit note specifies 100 units per lot for these
    lines. Both the settlement currency and lot size differ from our TWD desk.
    """
    return isinstance(symbol, str) and re.fullmatch(
        r"00[0-9]{3}[KC](?:\.TWO?)?", symbol.strip().upper()
    ) is not None


def futures_initial_margin(symbol: str) -> float:
    """單口原始保證金（依代號判定台指期/小台）；非期貨代號回 0.0。"""
    s = str(symbol or "").strip().upper()
    if "TXF" in s:
        return FUTURES_INITIAL_MARGIN_TXF
    if "MTX" in s or "MXF" in s:
        return FUTURES_INITIAL_MARGIN_MTX
    return 0.0


def futures_maintenance_margin(symbol: str, contracts: int = 1) -> float:
    """所需維持保證金 = 原始保證金 × 75% × 口數（口數為負值時視為 0）。"""
    return (
        futures_initial_margin(symbol)
        * FUTURES_MAINTENANCE_MARGIN_RATIO
        * max(0, int(contracts))
    )


def sell_tax_rate(
    code: Optional[str] = None,
    instrument: Optional[InstrumentType] = None,
    is_day_trade: bool = False,
) -> float:
    """
    賣出證券交易稅率（單一事實來源）。

    優先以顯式 InstrumentType 查台灣摩擦引擎權威表；若僅有代號，則依 ETF 前綴
    '00' 判定 ETF，否則視為一般個股。嚴禁各模組自行硬編稅率。
    """
    if instrument is not None:
        # 延遲 import：institutional_friction_engine 反向依賴本模組的費率常數。
        from core.institutional_friction_engine import TaiwanFrictionEngine
        return TaiwanFrictionEngine.calculate_transaction_tax(
            instrument=instrument, is_sell=True, is_day_trade=is_day_trade
        )
    if code is not None:
        c = str(code).strip().upper().replace(".TWO", "").replace(".TW", "")
        if c.startswith(ETF_CODE_PREFIX):
            return ETF_TAX_RATE
        return DAY_TRADE_TAX_RATE if is_day_trade else SWING_TAX_RATE
    return DAY_TRADE_TAX_RATE if is_day_trade else SWING_TAX_RATE


def commission_rate(discount: float = DEFAULT_BROKER_DISCOUNT) -> float:
    """法定券商手續費率（已含折讓）。"""
    return STATUTORY_COMMISSION_RATE * discount


def classify_instrument(code: str) -> "InstrumentType":
    """依台股代號判定商品類別（與 broker_shioaji._classify_instrument 口徑一致）。"""
    from core.institutional_friction_engine import InstrumentType
    c = str(code or "").strip().upper().replace(".TWO", "").replace(".TW", "")
    if not c:
        return InstrumentType.STOCK
    if c.startswith(ETF_CODE_PREFIX):
        return InstrumentType.ETF
    # 台股可轉債代號嚴格為 5 碼數字（例: 23301）；6 碼數字（03xxxx–08xxxx）為認購/認售權證，不可免徵證交稅
    if len(c) == 5 and c.isdigit():
        return InstrumentType.CONVERTIBLE_BOND
    return InstrumentType.STOCK
