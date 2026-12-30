"""
組合層級回測引擎 (Portfolio Backtest Engine)
==============================================
v5.0 核心：將回測從"單筆訊號加總"升級為"組合層級回測"。

特性：
- 回測與生產共用同一套 generate_signal
- 價格側 PIT：已正確實作
    - signal.py 的 look-ahead tripwire（偵測 max_date > as_of_date 直接拋錯）
    - facade.py 以 searchsorted 截斷價格資料至 as_of_date
    - 進場取 date > signal_date 的第一根 open（T1_open，預設）
- 因子側 PIT：歷史掃描由 facade.scan_market 根據 pit_filter 啟用財報和營收
    的法定公告時點過濾。直接傳入訊號的研究須自行核對當時可用的資料版本。
    歷史回測也受限於輸入股票池是否保留已下市標的。
- 真實成本（手續費、證交稅、滑價）
- T+1 open 進場
- 組合層級權益曲線（cash + positions + market_value）
- 單股倉位控制、產業集中度控制
"""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from dataclasses import dataclass, field as dataclass_field, replace
from decimal import Decimal, ROUND_HALF_UP
from taiwan_strategy.backtest.actions import Claim, CorporateAction
from taiwan_strategy.backtest.breaker import BreakerReviews, PERIODS
from taiwan_strategy.backtest.exit_rules import active_stop, at_band, stop_precedes_target

import numpy as np
import pandas as pd
from datetime import datetime
from typing import Optional, Dict, List, Tuple, Any

# 2026-10-10 修復: T_close 診斷分支使用了未定義的 logger -> NameError。
# 補上與其他 taiwan_strategy 模組一致的 logger 來源。
from core.logger import logger
from taiwan_strategy.contracts import finite_observation

# 2026-10-12 SSOT: 無風險利率/每年交易日數/稅費常數一律取權威來源, 不硬編 0.015 / 252 / 0.001425 / 0.003。
from core.macro_params import RISK_FREE_RATE
from core.trading_constants import (
    TRADING_DAYS_PER_YEAR,
    STATUTORY_COMMISSION_RATE,
    SWING_TAX_RATE,
)

# === 成本參數 (台股 SSOT 對齊) ===
BUY_FEE = STATUTORY_COMMISSION_RATE      # 買入手續費 (0.001425)
SELL_FEE = STATUTORY_COMMISSION_RATE     # 賣出手續費 (0.001425)
SELL_TAX = SWING_TAX_RATE                # 證交稅 (0.003)
SLIPPAGE = 0.001                         # 滑價（預設 0.1%）
ROUND_TRIP_COST = BUY_FEE + SELL_FEE + SELL_TAX + SLIPPAGE * 2  # ~0.7%
# Trailing 啟動門檻：需有利變動超出一倍 ATR 才啟動鎖利，避免 micro-win 過度週轉
TRAIL_ACTIVATE_ATR = 1.0  # peak 需移動 > 1×ATR 才啟動 trailing（B3-2 曾降至0.5，週轉暴增退步，已回滾）


# === 倉位參數 ===
RISK_PER_TRADE = 0.008   # 每筆交易風險
MAX_POSITION_PCT = 0.08   # 單股最大倉位
REPLAY_CAPITAL_TWD = 10_000_000  # Default for the recorded ledger and walk-forward API.
MAX_POSITIONS = 15         # 最大持倉數
INDUSTRY_LIMIT = 0.30      # 單一產業上限

# 市場衝擊滑價參數
SLIPPAGE_ADV_TIER1_TURNOVER = 2_000_000.0   # 200萬以下
SLIPPAGE_ADV_TIER1_PENALTY = 0.012
SLIPPAGE_ADV_TIER2_TURNOVER = 5_000_000.0   # 500萬以下
SLIPPAGE_ADV_TIER2_PENALTY = 0.006
SLIPPAGE_ADV_TIER3_TURNOVER = 10_000_000.0  # 1000萬以下
SLIPPAGE_ADV_TIER3_PENALTY = 0.003
SLIPPAGE_ADV_TIER4_TURNOVER = 20_000_000.0  # 2000萬以下
SLIPPAGE_ADV_TIER4_PENALTY = 0.001
SLIPPAGE_IMPACT_COEF_NORMAL = 0.10
SLIPPAGE_IMPACT_COEF_SHOCK = 0.20
SLIPPAGE_MAX_TOTAL_CAP = 0.05
LIQUIDITY_SHOCK_VOLUME_RATIO = 0.50

def _extract_volume(row_or_df):
    """從 DataFrame 或 Series/dict 中穩健提取成交量 (支援 Trading_Volume / volume / Volume)"""
    import pandas as pd
    import numpy as np
    if isinstance(row_or_df, pd.DataFrame):
        for col in ["volume", "Trading_Volume", "Volume"]:
            if col in row_or_df.columns:
                s = pd.to_numeric(row_or_df[col], errors="coerce")
                if s.notna().sum() > 0:
                    return s
        return pd.Series(0.0, index=row_or_df.index)
    elif isinstance(row_or_df, (pd.Series, dict)):
        for col in ["volume", "Trading_Volume", "Volume"]:
            if col in row_or_df:
                v = row_or_df[col]
                if v is not None and not (isinstance(v, float) and np.isnan(v)):
                    try:
                        return float(v)
                    except (ValueError, TypeError):
                        pass
        return 0.0
    return 0.0

# [DEBUG] 進場拒絕原因計數（診斷用，診斷完畢後移除）
import collections
import math
_DBG_REJECT = collections.Counter()
_DBG_DIR = collections.Counter()
_DBG_SKIP = collections.Counter()  # [DEBUG] 訊號被跳過的原因計數
_T_CLOSE_WARNED = set()  # 確保 T_close 診斷模式的警告只印一次


def _tick_align_tp(tp_price: float, entry_price: float, direction: int, symbol: str = "") -> float:
    """Round against the order on entry and away from the entry on targets."""
    from core.tick_mesh import ceil_to_tick, floor_to_tick, tw_tick_flags

    if tp_price <= 0 or entry_price <= 0:
        return round(tp_price, 2)
    snap = ceil_to_tick if direction > 0 else floor_to_tick
    return snap(tp_price, **tw_tick_flags(symbol))


def _tick_align_stop(stop_price: float, entry_price: float, direction: int, symbol: str = "") -> float:
    """Use a sell floor or buy ceiling, on the instrument's own price ladder."""
    return _tick_align_tp(stop_price, entry_price, -direction, symbol)


@dataclass
class BacktestConfig:
    """回測設定"""
    start_date: str
    end_date: str
    initial_capital: float = 1_000_000
    buy_fee: float = BUY_FEE
    sell_fee: float = SELL_FEE
    sell_tax: float = SELL_TAX
    slippage: float = SLIPPAGE
    short_margin_rate: float = 0.90  # 融券法定保證金成數 (90%)
    # 進場成交時機。
    #   "T1_open"          : 訊號次一交易日的開盤價 (預設, 唯一可實現的成交)
    #   "T1_open_slippage" : 同上但加滑價
    #   "T_close"          : **僅供診斷對照, 結果不可作為策略績效**
    #
    # 2026-09-30 註記: "T_close" 以「訊號當根 K 棒的收盤價」成交, 但訊號本身
    #   就是用那根 K 棒的完整 OHLCV 算出來的 (scoring/signal.py 取 df.iloc[-1])。
    #   也就是說「觀察到收盤競價的同時以該價成交」—— 現實中不可能, 這是
    #   unfillable fill, 會系統性低估交易成本與滑價。
    #   保留此模式僅為量化「若假設零延遲成交, 績效上限在哪」, 不可用於決策。
    entry_mode: str = "T1_open"  # "T_close" / "T1_open" / "T1_open_slippage"
    max_positions: int = MAX_POSITIONS
    max_position_pct: float = MAX_POSITION_PCT
    risk_per_trade: float = RISK_PER_TRADE
    industry_limit: float = INDUSTRY_LIMIT
    universe: str | List[str] = "twse_liquid_200"
    # A T+1 day order expires if its next market session lacks a stock quote.
    # False reproduces studies that explicitly waited for the next stock bar.
    skip_suspended: bool = True
    override_stop_mult: Optional[float] = None
    override_max_hold: Optional[int] = None
    enable_circuit_breaker: bool = True  # [診斷] 可關閉斷路器以測量真實多方 alpha
    # [B3] 停滯出場（stall exit）：子彈會下殺的多方單，在持有期滿前若長期浮虧，
    #       提前以小幅虧損出場，避免拖到 max_hold 才以 -1.5% 級別認輸。
    #       此為「條件式」出場（僅水下觸發），不改動獲利單持有節奏，避免過度週轉。
    stall_exit_enabled: bool = False
    stall_exit_day: int = 3     # 第 N 天仍浮虧則提前認錯
    stall_exit_pnl_pct: float = -2.0  # 浮虧達此門檻（%）即停滯出場
    # [Step D] mid-long 賠率修復：覆寫 mid/long 多方的停利/trailing 參數。
    #   診斷（08-22）：多_mid 勝率 55.1% 卻淨損 -68.5k——TP1=2×ATR/TP2=4×ATR 目標太遠，
    #   勝者被 8% trailing 過早收割（均 +92 小利、49 筆僅 5 筆到 TP1），敗者卻吃滿
    #   3×ATR 停損（均 -3.3k），典型贏小輸大。
    #   A/B（零漂移全量掃描）勝出組合：TP1=1.5×ATR / TP2=3×ATR / trailing 0.12，
    #   止血 -68.5k→-32.9k（53%）：TP1 早收使部分停利 5→23 筆收割 +19.2k、均損砍半
    #   (-3346→-1807)；TP1=1.2 過早鎖利反退步(-44k)，故取 1.5 為較佳。仍屬止血
    #   （PF<1 未能轉正），多方 alpha 結構性偏弱。此開關僅作用於 period in (mid,long)
    #   且 direction==1，完全不影響 short 週期與放空。
    override_midlong_tp1_mult: Optional[float] = 1.5   # mid/long 多方 TP1 的 ATR 倍數覆寫
    override_midlong_tp2_mult: Optional[float] = 3.0   # mid/long 多方 TP2 的 ATR 倍數覆寫
    override_midlong_trailing_pct: Optional[float] = 0.12  # mid/long 多方 trailing % 覆寫（0.12=12%）
    # [Step I] CB 週期感知：斷路器壓抑的模式。
    #   - "global"：所有週期共看一個混和交易流狀態，觸發則全域壓抑多方。mid/long 會被
    #     short 週期（交易流主力）的衰減誤傷；Step H 的「豁免」即在此模式下的二元例外，
    #     已被定案為 -72,828 有害（docs/StepH）。
    #   - "per_period"（生產預設，Step I 定案 2026-08-23）：short/mid/long 各自用自己的
    #     近期已平倉交易算各自的滾動狀態，各自觸發各自壓抑。short 維持嚴格保護，mid/long
    #     不被 short 衰減誤傷，且各自保有自己的衰減防護——取代「單一狀態 + 豁免」的錯誤
    #     架構。零漂移 A/B：生產基線 global_cb -280,352 vs per_period+alpha -205,996
    #     = +74,356（-26%），勝率 51.5%。見 docs/StepI_CB週期感知_定案.md。
    cb_mode: str = "per_period"
    # [微觀結構升級] 限價單撮合模式 (Queue Depletion / Penetration / Naive Touch)
    #   - "queue_depletion": 微觀結構排隊佇列消耗模型 (Biais/Bouchaud/Cont)
    #   - "conservative": 嚴格實質穿價 (穿透至少 1 tick 方可成交，碰價未穿視為未成交)
    #   - "touch": 傳統寬鬆碰價即成交 (Naive Touch Fill，回測績效易虛胖)
    limit_fill_mode: str = "queue_depletion"
    # 同根日 K 同時觸及停損 (SL) 與停利 (TP) 的衝突順序政策:
    #   - "sl_first" (預設，機構最保守 worst-case): 無盤中逐筆資料時預設先觸發停損
    #   - "nearest_open": 離開盤價近者先觸發 (供 A/B 比較)
    intrabar_policy: str = "sl_first"

    # Borrowable TW shares documented before the simulated fill, by trade
    # date and security. A close or a reported short balance is not inventory.
    short_inventory: Optional[Mapping[str, Mapping[str, int]]] = None

    # Compare a favorable opening gap to a target-capped stress valuation.
    # Stop/target collision priority is deliberately unchanged in both runs.
    target_gap_policy: str = "cap"
    # A daily open at the auction ceiling/floor does not prove priority.
    assume_opening_priority: bool = False
    # Auto-lock next-open orders. False is reserved for frozen historical
    # replays. True also requires an explicit ranking for competing signals.
    commit_open: Optional[bool] = None
    impact_scale: Optional[float] = None
    participation_rate: float = .025  # Per side, trailing mean shares. Also bound by 10% of minimum.
    # Optional predeclared (session, horizon or global, review rationale) scenarios.
    breaker_reviews: tuple[tuple[str, str, str], ...] = ()

    @property
    def locks_open(self) -> bool:
        return self.commit_open is not False and self.entry_mode in ("T1_open", "T1_open_slippage")

    def validate(self) -> None:
        """Check a mutable run configuration before any decisions or cash flows."""
        for name in ("start_date", "end_date"):
            value = getattr(self, name)
            if isinstance(value, str) and value == "":
                continue  # Let an unbounded run use its supplied calendar.
            try:
                if datetime.strptime(value, "%Y-%m-%d").date().isoformat() != value:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(f"{name} must be an ISO calendar date") from None
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("end_date precedes start_date")

        for field_name, modes in (
            ("entry_mode", ("T1_open", "T1_open_slippage", "T1_pullback_limit", "T_close")),
            ("intrabar_policy", ("sl_first", "nearest_open")),
            ("cb_mode", ("per_period", "global")),
            ("limit_fill_mode", ("queue_depletion", "conservative", "touch")),
            ("target_gap_policy", ("cap", "opening")),
        ):
            value = getattr(self, field_name)
            if not isinstance(value, str) or value not in modes:
                raise ValueError(f"Unknown {field_name.replace('_', ' ')} ({field_name})")

        if (self.commit_open is not None and type(self.commit_open) is not bool) or (self.commit_open and (
                not self.locks_open or not self.skip_suspended or self.assume_opening_priority)):
            raise ValueError("Committed orders require next-session opening with queue checks")
        if (type(self.participation_rate) not in (float, int)
                or not 0 < self.participation_rate <= 1):
            raise ValueError("Invalid participation_rate")
        if self.impact_scale is not None and (
                not self.locks_open or type(self.impact_scale) not in (float, int)
                or not math.isfinite(self.impact_scale) or self.impact_scale < 0):
            raise ValueError("Invalid committed-order impact scale")
        for name in ("enable_circuit_breaker", "assume_opening_priority", "skip_suspended", "stall_exit_enabled"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a boolean")
        for name in ("max_positions", "override_max_hold", "stall_exit_day"):
            value = getattr(self, name)
            if name == "override_max_hold" and value is None:
                continue
            minimum = 0 if name == "max_positions" else 1
            if type(value) is not int or value < minimum:
                raise ValueError(f"{name} must be an integer >= {minimum}")

        def number(name):
            value = getattr(self, name)
            if (not isinstance(value, (int, float, np.integer, np.floating))
                    or finite_observation(value) is None):
                raise ValueError(f"{name} must be a finite number")
            return float(value)

        if number("initial_capital") <= 0:
            raise ValueError("initial_capital must be positive")
        for name in ("buy_fee", "sell_fee", "sell_tax", "slippage"):
            if not 0 <= number(name) < 1:
                raise ValueError(f"{name} must be a nonnegative rate below one")
        for name in ("risk_per_trade", "max_position_pct", "industry_limit"):
            if not 0 <= number(name) <= 1:
                raise ValueError(f"{name} must be a fraction between zero and one")
        for name in ("override_midlong_tp1_mult", "override_midlong_tp2_mult"):
            if getattr(self, name) is not None and number(name) <= 0:
                raise ValueError(f"{name} must be positive")
        if (self.override_midlong_tp1_mult is not None and self.override_midlong_tp2_mult is not None
                and self.override_midlong_tp2_mult <= self.override_midlong_tp1_mult):
            raise ValueError("override_midlong_tp2_mult must exceed override_midlong_tp1_mult")
        if self.override_midlong_trailing_pct is not None and not 0 < number("override_midlong_trailing_pct") < 1:
            raise ValueError("override_midlong_trailing_pct must be a positive fraction below one")
        number("stall_exit_pnl_pct")


@dataclass
class Position:
    """持倉記錄"""
    stock_id: str
    entry_date: str
    entry_price: float
    shares: int
    entry_value: float          # 進場成本（不變）
    stop_price: float
    trailing_stop: float
    position_sizing_mult: float
    industry: str = ""
    current_value: float = 0.0   # 當前市值（由 update_market_values 更新）
    direction: int = 1            # 1=做多, -1=做空
    max_hold_days: int = 0        # 最大持有天數（0=不限制）
    peak_close: float = 0.0       # 入場後最高收盤（做多）/ 最低收盤（做空）
    tp1_price: float = 0.0        # 第一停利目標
    tp1_executed: bool = False    # TP1 是否已執行
    tp2_price: float = 0.0        # 第二停利目標
    tp2_executed: bool = False    # TP2 是否已執行
    period: str = ""              # 訊號週期 (short/mid/long)
    atr: float = 0.0              # 進場 ATR（用於 trailing 啟動門檻）
    _orig_shares: int = 0         # 原始進場股數（用於部分停利後比例成本計算）
    entry_friction: float = 0.0       # 尚未分攤的進場摩擦成本（手續費+證交稅+進場滑價，NTD）
    entry_slippage_pct: float = 0.0   # 進場動態滑價比例（小數）
    locked_margin: float = 0.0        # 融券放空鎖定之保證金 (NTD)
    _open_fee: float = 0.0            # 建倉已扣之手續費與賣稅 (NTD，供 pnl_net 完整對帳)
    regime_at_entry: str = ""         # 進場時之大盤體制 (bull/sideway/bear)
    signal_date: str = ""
    share_unit: int = 1
    entry_reference: Optional[float] = None  # Before impact and tick rounding
    risk_anchor: Optional[float] = None  # Price-scale anchor independent of accounting basis.
    pending_tp1: int = 0
    liquidation: str = ""  # Outstanding market exit after a capacity-constrained fill.


_CENT = Decimal("0.01")


def _cash_amount(value: float, *rates: float) -> float:
    """Post each charge once, in cents, using the decimal rates supplied.

    Dynamic impact already changes the price. Only explicit costs (including
    any fixed slippage charged in cash) belong in the net P&L deduction.
    """
    amount = Decimal(str(value))
    if rates:
        amount *= sum(Decimal(str(rate)) for rate in rates)
    return float(amount.quantize(_CENT, rounding=ROUND_HALF_UP))


def _pro_rata(amount: float, quantity: int, total: int) -> float:
    return float((Decimal(str(amount)) * quantity / total).quantize(_CENT, rounding=ROUND_HALF_UP))


class Portfolio:
    """
    組合層級回測 — 管理 cash, positions, equity curve
    """
    def __init__(self, config: BacktestConfig):
        self.config = config
        self.capital = config.initial_capital
        self.cash = config.initial_capital
        self.positions: List[Position] = []
        self.industry_exposure: Dict[str, float] = {}  # industry -> market_value
        self.equity_curve: List[Dict] = []
        self.claims: list[Claim] = []
        self.action_log: list[dict] = []
        self.entry_log: list[dict] = []
        self.executed = collections.Counter()
        self.constraints: list[dict] = []

    @property
    def receivables(self):
        return float(sum(c.cash for c in self.claims))

    @property
    def restricted_value(self):
        return sum(c.value for c in self.claims)

    def apply_action(self, pos: Position, event: CorporateAction, day: str):
        """Convert an existing holding before processing the first ex-date print."""
        if pos.direction != 1 or pos.entry_reference is None or event.symbol != pos.stock_id:
            raise ValueError("Unsupported or unverified corporate action on an open position")
        old = pos.shares
        replacement, bonus, cash = event.entitlement(Decimal(old))
        tradable = int(replacement // 1000) * 1000
        restricted = replacement - tradable + bonus
        total = replacement + bonus

        def keep(amount):
            return _pro_rata(amount, tradable, total)

        ref = _cash_amount(pos.entry_reference * old)
        basis, fee, opening = keep(pos.entry_value), keep(pos._open_fee), keep(ref)
        residual_basis = _cash_amount(pos.entry_value - basis)
        residual_fee = _cash_amount(pos._open_fee - fee)
        if restricted or cash:
            self.claims.append(Claim(
                pos.stock_id, pos.signal_date, pos.entry_date, event.effective, pos.industry,
                restricted, cash, residual_basis, residual_fee, _cash_amount(ref - opening),
                pos.share_unit, day, event.reference,
            ))
        self.action_log.append(dict(
            stock_id=pos.stock_id, signal_date=pos.signal_date, entry_date=pos.entry_date,
            effective=event.effective, applied=day, kind=event.kind, prior_shares=old,
            replacement=str(replacement), bonus=str(bonus), tradable=tradable, restricted=str(restricted),
            receivable=float(cash), basis_before=pos.entry_value, basis_after=basis,
            claim_basis=residual_basis, fee_before=pos._open_fee, fee_after=fee, claim_fee=residual_fee,
            stop_before=pos.stop_price, stop_after=None,
        ))
        self.industry_exposure[pos.industry] -= pos.current_value
        if not tradable:
            self.positions.remove(pos)
            return
        pos.risk_anchor = (pos.risk_anchor or pos.entry_price) * event.price_factor
        pos._open_fee, pos.entry_value = fee, basis
        pos.entry_price, pos.entry_reference = basis / tradable, opening / tradable
        pos.entry_friction = keep(pos.entry_friction)
        pos.pending_tp1 = int(pos.pending_tp1 * event.replacement // 1000) * 1000
        pos.shares = tradable
        pos.current_value = _cash_amount(tradable * event.reference)
        self.industry_exposure[pos.industry] += pos.current_value
        for field_name in ("atr", "peak_close", "_prev_close"):
            value = getattr(pos, field_name, None)
            if value is not None:
                setattr(pos, field_name, value * event.price_factor)
        for field_name in ("stop_price", "trailing_stop", "tp1_price", "tp2_price"):
            value = getattr(pos, field_name)
            if value:
                align = _tick_align_tp if field_name.startswith("tp") else _tick_align_stop
                level = float(Decimal(str(value)) * event.reference / event.prior)
                setattr(pos, field_name, align(level, pos.risk_anchor, pos.direction, pos.stock_id))
        self.action_log[-1]["stop_after"] = pos.stop_price

    def process_actions(self, book, day):
        for claim in self.claims:
            if claim.quantity:
                row = book.bars[claim.symbol].rows.get(day)
                if row:
                    claim.rebase(row)
        for pos in list(self.positions):
            quote = book.bars[pos.stock_id].rows.get(day)
            if not quote:
                continue
            if "share_unit" in quote:
                _rebase_position(pos, quote["share_unit"])
            if quote.get("action"):
                self.apply_action(pos, quote["action"], day)

    def mark_claims(self, book, day):
        for claim in self.claims:
            if claim.quantity:
                row = book.bars[claim.symbol].rows.get(day)
                if _traded_bar(row):
                    claim.price, claim.last_mark = Decimal(str(row["close"])), day

    @property
    def market_value(self) -> float:
        return sum(p.current_value for p in self.positions) + self.restricted_value

    def closing_balances(self) -> Dict[str, float]:
        """Separate restricted proceeds and collateral from spendable cash."""
        shorts = [p for p in self.positions if p.direction < 0]
        return {
            "cash": _cash_amount(self.cash),
            "market_value": _cash_amount(self.market_value),
            "gross_market_value": _cash_amount(sum(abs(p.current_value) for p in self.positions) + self.restricted_value),
            "receivables": _cash_amount(self.receivables),
            "restricted_value": _cash_amount(self.restricted_value),
            "short_proceeds": _cash_amount(sum(p.entry_value for p in shorts)),
            "locked_margin": _cash_amount(sum(p.locked_margin for p in shorts)),
            "total_equity": _cash_amount(self.total_equity),
            "open_positions": len(self.positions),
        }

    @property
    def total_equity(self) -> float:
        pos_equity = sum(
            p.current_value if p.direction == 1 else (p.locked_margin + p.entry_value + p.current_value)
            for p in self.positions
        )
        return self.cash + pos_equity + self.restricted_value + self.receivables

    def can_add_position(self, industry: str, position_value: float) -> bool:
        """檢查是否允許新增倉位"""
        if len(self.positions) >= self.config.max_positions:
            return False

        abs_pos_val = abs(position_value)
        eq = self.total_equity
        if eq <= 0:
            return False

        current_ind_exp = sum(abs(p.current_value) for p in self.positions if p.industry == industry)
        current_ind_exp += sum(c.value for c in self.claims if c.industry == industry)
        projected = current_ind_exp + abs_pos_val
        if projected / eq > self.config.industry_limit:
            return False

        if abs_pos_val / eq > self.config.max_position_pct:
            return False

        gross_exp = sum(abs(p.current_value) for p in self.positions) + abs_pos_val
        if gross_exp + self.restricted_value > eq:
            return False

        return True

    def add_position(self, pos: Position):
        """新增倉位（做多扣本金+買費；放空鎖定法定保證金+賣費+賣稅，杜絕現金虛胖）"""
        if (pos.direction not in (-1, 1) or pos.shares <= 0
                or (pos.direction == -1 and (pos.shares % 1000 != 0
                    or type(self.config.short_margin_rate) not in (float, int)
                    or not np.isfinite(self.config.short_margin_rate) or self.config.short_margin_rate < .90))):
            raise ValueError("Invalid position or odd-lot TW credit short")
        if pos.current_value == 0.0:
            pos.current_value = pos.entry_value if pos.direction == 1 else -pos.entry_value
        else:
            pos.current_value = abs(pos.current_value) if pos.direction == 1 else -abs(pos.current_value)
        self.positions.append(pos)
        if pos.direction == 1:
            buy_fee = _cash_amount(pos.entry_value, self.config.buy_fee)
            pos._open_fee = buy_fee
            pos.locked_margin = 0.0
            self.cash -= pos.entry_value + buy_fee
        else:
            from core.trading_constants import sell_tax_rate
            short_rate = getattr(self.config, "short_margin_rate", 0.90)
            short_margin = _cash_amount(pos.entry_value, short_rate)
            _stax = sell_tax_rate(code=pos.stock_id) if self.config.sell_tax == 0.003 else self.config.sell_tax
            sell_cost = _cash_amount(pos.entry_value, self.config.sell_fee, _stax)
            pos.locked_margin = short_margin
            pos._open_fee = sell_cost
            self.cash -= short_margin + sell_cost
        self.cash = _cash_amount(self.cash)
        self.industry_exposure[pos.industry] = (
            self.industry_exposure.get(pos.industry, 0) + pos.current_value
        )

    def carve(self, pos: Position, qty: int) -> Position:
        """Allocate a leg in cents, leaving every rounding remainder in inventory."""
        if not 0 < qty <= pos.shares:
            raise ValueError("Invalid disposal quantity")
        if qty == pos.shares:
            return pos
        leg = replace(pos, shares=qty)
        for key in ("entry_value", "_open_fee", "entry_friction", "locked_margin", "current_value"):
            amount = getattr(pos, key)
            allocation = _pro_rata(amount, qty, pos.shares)
            setattr(leg, key, allocation)
            setattr(pos, key, _cash_amount(amount - allocation))
        if pos.risk_anchor is not None and pos.entry_reference is not None:
            total_ref = _cash_amount(pos.entry_reference * pos.shares)
            leg_ref = _pro_rata(total_ref, qty, pos.shares)
            leg.entry_reference = leg_ref / qty
            pos.entry_reference = _cash_amount(total_ref - leg_ref) / (pos.shares - qty)
        pos.shares -= qty
        if pos.risk_anchor is not None:
            leg.entry_price = leg.entry_value / qty
            pos.entry_price = pos.entry_value / pos.shares
        self.positions.append(leg)
        return leg

    def remove_position(
        self,
        pos: Position,
        exit_price: float,
        date: str,
        reason: str,
        slippage_applied: bool = False,
    ):
        """移除倉位（出場）—— 避免雙重扣滑價，並將建倉手續費/稅納入 pnl_net 以確保 sum(pnl_net) == Δequity"""
        exit_value = _cash_amount(pos.shares * exit_price)
        extra_slip = 0.0 if slippage_applied else self.config.slippage
        open_fee = getattr(pos, "_open_fee", 0.0)
        if pos.direction == 1:
            from core.trading_constants import sell_tax_rate
            _stax = sell_tax_rate(code=pos.stock_id) if self.config.sell_tax == 0.003 else self.config.sell_tax
            # 做多：賣出收回 exit_value，淨損益 = (exit - entry) - 進場費 - 出場費稅
            pnl = exit_value - pos.entry_value
            fee = _cash_amount(exit_value, self.config.sell_fee, _stax, extra_slip)
            pnl_net = pnl - open_fee - fee
            self.cash += exit_value - fee
        else:
            # 做空：歸還鎖定保證金 + 價差 (entry - exit) - 回補費，淨損益扣除進場賣費稅與回補費
            pnl = pos.entry_value - exit_value
            fee = _cash_amount(exit_value, self.config.buy_fee, extra_slip)
            pnl_net = pnl - open_fee - fee
            self.cash += pos.locked_margin + pnl - fee

        pnl_net = _cash_amount(pnl_net)
        self.cash = _cash_amount(self.cash)
        # The two halves of a position can compare equal as dataclasses.
        # Remove the executed object, never its economically identical sibling.
        self.positions.pop(next(i for i, held in enumerate(self.positions) if held is pos))
        self.industry_exposure[pos.industry] = (
            self.industry_exposure.get(pos.industry, 0) - pos.current_value
        )
        return pnl_net, pnl_net / pos.entry_value if pos.entry_value > 0 else 0, _cash_amount(open_fee + fee)

    def update_market_values(self, current_prices: Dict[str, float]):
        """更新持倉市價（只更新 current_value，不動 entry_value）"""
        for pos in self.positions:
            if pos.stock_id in current_prices:
                raw_value = pos.shares * current_prices[pos.stock_id]
                new_value = raw_value if pos.direction == 1 else -raw_value
                old_value = pos.current_value
                self.industry_exposure[pos.industry] = (
                    self.industry_exposure.get(pos.industry, 0) - old_value + new_value
                )
                pos.current_value = new_value


def calculate_position_size(
    equity: float,
    entry_price: float,
    atr: float,
    stop_multiplier: float,
    risk_per_trade: float = RISK_PER_TRADE,
    max_position_pct: float = MAX_POSITION_PCT,
) -> Tuple[int, float]:
    """
    計算倉位大小

    Returns:
        (shares, position_value)
    """
    stop_distance = stop_multiplier * atr
    stop_distance_pct = stop_distance / entry_price
    if stop_distance_pct <= 0:
        return 0, 0

    position_value = equity * risk_per_trade / stop_distance_pct
    position_value = min(position_value, equity * max_position_pct)
    shares = int(position_value / entry_price)
    return max(shares, 0), shares * entry_price


def calc_market_impact_slippage(
    order_value: float,
    avg_turnover_20d: float,
    base_slippage: float = SLIPPAGE,
    is_liquidity_shock: bool = False,
) -> float:
    """
    升級為階梯式滑價與市場衝擊模型。
    Slippage = Base Slippage + ADV Penalty + Coef * sqrt(Order Value / 20D Avg Turnover)

    Args:
        order_value: 下單金額 (TWD)
        avg_turnover_20d: 該股 20 日日均成交金額 (TWD)
        base_slippage: 基礎單邊滑價 (預設 0.001)
        is_liquidity_shock: 當日是否為市場流動性枯竭日 (成交量 < 50% 均量)

    Returns:
        動態單邊滑價比例
    """
    if avg_turnover_20d <= 0 or order_value <= 0:
        return base_slippage * 2.0

    # 1. 階梯式流動性懲罰 (ADV Penalty)
    adv_penalty = 0.0
    if avg_turnover_20d < SLIPPAGE_ADV_TIER1_TURNOVER:
        adv_penalty = SLIPPAGE_ADV_TIER1_PENALTY
    elif avg_turnover_20d < SLIPPAGE_ADV_TIER2_TURNOVER:
        adv_penalty = SLIPPAGE_ADV_TIER2_PENALTY
    elif avg_turnover_20d < SLIPPAGE_ADV_TIER3_TURNOVER:
        adv_penalty = SLIPPAGE_ADV_TIER3_PENALTY
    elif avg_turnover_20d < SLIPPAGE_ADV_TIER4_TURNOVER:
        adv_penalty = SLIPPAGE_ADV_TIER4_PENALTY

    # 2. 市場衝擊模型 (Almgren-Chriss)
    impact_coef = SLIPPAGE_IMPACT_COEF_SHOCK if is_liquidity_shock else SLIPPAGE_IMPACT_COEF_NORMAL
    participation_ratio = order_value / avg_turnover_20d
    impact = impact_coef * np.sqrt(max(0.0, participation_ratio))
    
    # 3. 彙總並限幅
    total_slippage = base_slippage + adv_penalty + impact
    return float(min(SLIPPAGE_MAX_TOTAL_CAP, total_slippage))




def _statistical_gate(returns: pd.Series, sharpe: Optional[float]) -> Dict[str, Any]:
    """機構級統計顯著性閘門 (2026-09-30 復活 core/backtest_score_validator.py)。

    這是 core/backtest_score_validator.evaluate_institutional_backtest_gate
    與 validate_walk_forward_efficiency 的唯一實際消費點 —— 過去它們兩個
    全庫零呼叫, 而 facade 的註解卻宣稱「殘餘偏差由 backtest_score_validator
    在評分報告中揭露」, 屬於文件宣稱已接線但實際未接線的假閉環。

    三項誠實性約束 (防止假綠燈):
    1. 樣本不足 (< 30 筆日報酬) 不宣稱通過, 直接回報 INSUFFICIENT_SAMPLE。
       DSR 在短樣本下會給出虛高的顯著性。
    2. WFE 需要 IS/OOS 分割。本函式只拿到單一 equity curve, 沒有樣本外
       夏普, 因此 WFE **未評估** —— 不能因為「沒測」就當成「通過」。
       報告中以 wfe_evaluated=False 明示。
    3. num_trials=1 代表未施加多重試驗懲罰。DSR 的全部意義就是修正
       資料窺探下的過度樂觀偏誤; 不打折的 DSR 不能宣稱達到機構標準。
       因此 verdict 會附帶明確警告。
    """
    try:
        from core.backtest_score_validator import (
            evaluate_institutional_backtest_gate,
        )
    except Exception as exc:
        return {"gate_passed": False, "wfe_evaluated": False,
                "verdict": f"[GATE_UNAVAILABLE] 無法載入統計閘門: {exc}"}

    n = int(len(returns))
    MIN_SAMPLES = 30
    if n < MIN_SAMPLES:
        return {
            "gate_passed": False,
            "wfe_evaluated": False,
            "dsr_evaluated": False,
            "institutional_grade": False,
            "sample_size": n,
            "verdict": (f"[GATE_INSUFFICIENT_SAMPLE] 僅 {n} 筆日報酬 "
                        f"(< {MIN_SAMPLES}), 樣本不足無法做統計顯著性推論。"
                        f"請延長回測區間; 不要把此結果當成通過。"),
        }

    if sharpe is None or not np.isfinite(sharpe):
        return {
            "gate_passed": False,
            "dsr_evaluated": False,
            "wfe_evaluated": False,
            "institutional_grade": False,
            "sample_size": n,
            "verdict": "[GATE_UNDEFINED_METRIC] 報酬標準差為零或無效，無法評估 Sharpe/DSR。",
        }

    num_trials = 1
    res = evaluate_institutional_backtest_gate(
        returns=[float(x) for x in returns],
        num_trials=num_trials,
        in_sample_sharpe=None,       # 無 OOS 分割 -> 不評估 WFE
        out_of_sample_sharpe=None,
    )
    dsr = res.get("dsr_result") or {}
    warnings = [
        "WFE 未評估 (本路徑無 IS/OOS 分割); 閘門僅覆蓋 DSR 單一面向",
        "num_trials=1, 未施加多重試驗懲罰; 若參數曾經反覆調優, 請以實際"
        "試驗次數重新評估, 否則 DSR 會系統性高估顯著性",
    ]
    return {
        "gate_passed": bool(res.get("gate_passed")),
        "dsr_evaluated": True,
        "wfe_evaluated": False,
        "sample_size": n,
        "num_trials": num_trials,
        "psr": dsr.get("psr"),
        "dsr": dsr.get("dsr"),
        "dsr_passed": dsr.get("pass_dsr"),
        "false_discovery_risk": dsr.get("false_discovery_risk"),
        "validator_observed_sharpe": dsr.get("observed_sharpe"),
        "engine_observed_sharpe": round(float(sharpe), 4),
        "institutional_grade": False,
        "verdict": res.get("verdict"),
        "caveats": warnings,
    }


def compute_backtest_metrics(equity_curve: pd.DataFrame) -> Dict:
    """從 equity curve 計算回測指標 (含 Pain Index, Omega Ratio, CVaR_95)"""
    if equity_curve.empty or "daily_return" not in equity_curve.columns:
        return {"total_trades": 0}

    # The first pct_change can be missing if the input starts at a known
    # opening balance. Never bridge a missing interior return or drop a loss.
    if "total_equity" not in equity_curve:
        raise ValueError("Daily balances are required")
    returns = pd.to_numeric(equity_curve["daily_return"], errors="raise").astype(float)
    cum = pd.to_numeric(equity_curve["total_equity"], errors="raise").astype(float)
    if not np.isfinite(cum).all() or (cum <= 0).any():
        raise ValueError("Invalid daily equity")
    prior = cum.iloc[0]
    if pd.isna(returns.iloc[0]):
        returns = returns.iloc[1:]
    elif returns.iloc[0] > -1:
        prior /= 1 + returns.iloc[0]
    if not np.isfinite(returns).all() or (returns <= -1).any() or not np.isfinite(prior) or prior <= 0:
        raise ValueError("Invalid daily return")
    expected = cum.pct_change(fill_method=None).iloc[1:].to_numpy()
    if len(expected) and not np.allclose(returns.to_numpy()[-len(expected):], expected, atol=1e-9, rtol=1e-7):
        raise ValueError("Daily returns differ from the equity curve")
    if len(returns) < 2:
        return {"total_trades": 0}
    trading_days = TRADING_DAYS_PER_YEAR
    cum_ret = float(cum.iloc[-1] / prior)
    annualized_return = cum_ret ** (trading_days / len(returns)) - 1
    return_std = float(returns.std())
    sharpe = (
        float(returns.mean()) / return_std * np.sqrt(trading_days)
        if returns.nunique(dropna=True) > 1 and np.isfinite(return_std) and return_std > 0
        else None
    )
    # Sortino 採用標準全樣本下行半標準差 (Downside Semi-Deviation around MAR=0):
    # sqrt(mean(min(r_t, 0)^2))，避免僅對負報酬子樣本取 std 造成極少虧損日指標扭曲
    downside_diff = np.minimum(returns.to_numpy(dtype=float), 0.0)
    downside_dev = float(np.sqrt(np.mean(downside_diff ** 2))) if np.any(downside_diff < 0.0) else float("nan")
    sortino = (
        float(returns.mean()) / downside_dev * np.sqrt(trading_days)
        if np.isfinite(downside_dev) and downside_dev > 0
        else None
    )

    running_max = cum.cummax().clip(lower=prior)
    drawdown = (cum - running_max) / running_max
    max_dd = drawdown.min()
    calmar = annualized_return / abs(max_dd) if max_dd != 0 else None

    # 痛苦指數 (Pain Index) = 平均回撤幅度
    pain_index = float(abs(drawdown.mean()))

    # Omega 比率 (門檻為無風險日利率 —— SSOT 來源, 不再硬編 1.5%/252)
    rf_daily = RISK_FREE_RATE / TRADING_DAYS_PER_YEAR
    gains = (returns[returns > rf_daily] - rf_daily).sum()
    losses = (rf_daily - returns[returns < rf_daily]).sum()
    omega = float(gains / losses) if losses > 0 else None
    # Historical expected shortfall has an exact tail size, even with ties.
    # A positive tail is not a loss. Fewer than 20 days do not cover 5%.
    from core.replay_attribution import tail_risk
    cvar_95 = tail_risk((returns * 100).tolist())["cvar_95_pct"]

    trades_metrics = {
        "annualized_return": round(annualized_return * 100, 2),
        "sharpe": round(sharpe, 2) if sharpe is not None else None,
        "sortino": round(sortino, 2) if sortino is not None else None,
        "calmar": round(calmar, 2) if calmar is not None else None,
        "max_drawdown": round(max_dd * 100, 2),
        "pain_index": round(pain_index * 100, 2),
        "omega_ratio": round(omega, 2) if omega is not None else None,
        "cvar_95_pct": round(cvar_95, 2) if cvar_95 is not None else None,
        "cum_return": round((cum_ret - 1) * 100, 2),
        "daily_return_mean": round(returns.mean() * 100, 4),
        "daily_return_std": round(returns.std() * 100, 2),
        "statistical_gate": _statistical_gate(returns, sharpe),
    }
    return trades_metrics



# ==================================================================
# 回測主迴圈
# ==================================================================

@dataclass
class Trade:
    """完成的交易紀錄"""
    stock_id: str
    entry_date: str
    entry_price: float
    exit_date: str
    exit_price: float
    shares: int
    direction: int
    period: str
    industry: str
    pnl_pct: float
    pnl_net: float
    exit_reason: str
    hold_days: int
    regime_at_entry: str = ""
    costs: float = 0.0          # 進出場實扣費稅及未含於價格的固定滑價 (NTD)
    slippage_pct: float = 0.0   # 本筆交易進出場動態滑價比例合計（小數）
    signal_date: str = ""
    # Record the actual triggers. Rounded slippage rates cannot reconstruct
    # what each partial leg paid after adverse tick alignment.
    entry_reference: Optional[float] = None
    exit_reference: Optional[float] = None
    entry_costs: Optional[float] = None  # Allocated opening charge for this leg.
    # entry_price/exit_price remain the historical all-in valuation bases.
    # Fills precede the gap haircut and price drag. Never clamp to future OHLC.
    entry_fill: Optional[float] = None
    exit_fill: Optional[float] = None
    cash_slippage: bool = True
    cash_slippage_twd: float = 0.0
    fixed_slippage_twd: float = 0.0
    impact_ticks_twd: float = 0.0
    commission_twd: float = 0.0
    tax_twd: float = 0.0
    gap_haircut_twd: float = 0.0

    def settle_execution(self, opening: float, cfg: BacktestConfig) -> None:
        """Separate market fills from stress costs on the exact settled path.

        All per-share values use exit-date units. Fees were posted jointly on
        effective notionals. Allocate cents to tax and fixed slippage first,
        then leave residual rounding with commission. No second cash debit.
        """
        from core.trading_constants import sell_tax_rate

        if self.entry_reference is None or self.exit_reference is None or self.entry_costs is None:
            raise ValueError("Missing execution reference")
        side, qty = self.direction, self.shares
        self.entry_fill = self.entry_reference
        self.exit_fill = self.exit_reference
        if (self.exit_date > self.entry_date and self.exit_reason.startswith(("TP1 ", "TP2 "))
                and side * (opening - self.exit_reference) > 0):
            self.exit_fill = opening
        self.gap_haircut_twd = _cash_amount(side * (self.exit_fill - self.exit_reference) * qty)
        entry_drag = _cash_amount(side * (self.entry_price - self.entry_fill) * qty)
        exit_drag = _cash_amount(side * (self.exit_reference - self.exit_price) * qty)
        exit_charge = _cash_amount(self.costs - self.entry_costs)
        self.cash_slippage_twd = (min(exit_charge, _cash_amount(self.exit_price * qty, cfg.slippage))
                                  if self.cash_slippage else 0.0)
        tax_rate = sell_tax_rate(code=self.stock_id) if cfg.sell_tax == .003 else cfg.sell_tax
        sell_price = self.exit_price if side == 1 else self.entry_price
        sell_charge = exit_charge - self.cash_slippage_twd if side == 1 else self.entry_costs
        self.tax_twd = _cash_amount(min(sell_charge, _cash_amount(sell_price * qty, tax_rate)))
        self.commission_twd = _cash_amount(self.costs - self.cash_slippage_twd - self.tax_twd)
        # A limit can absorb some or all of the base slip. Attribute no more
        # than the actual adverse price change, including after tick rounding.
        fixed_entry = min(entry_drag, _cash_amount(self.entry_fill * qty, cfg.slippage))
        fixed_exit = min(exit_drag, _cash_amount(self.exit_reference * qty, cfg.slippage))
        self.fixed_slippage_twd = _cash_amount(fixed_entry + fixed_exit + self.cash_slippage_twd)
        self.impact_ticks_twd = _cash_amount(entry_drag + exit_drag - fixed_entry - fixed_exit)
        # Both rates are measured against their own effective reference.
        # The target-gap haircut is separately attributed, never a second debit.
        self.slippage_pct = (entry_drag / (self.entry_reference * qty)
                             + (exit_drag + self.cash_slippage_twd) / (self.exit_reference * qty))



@dataclass
class BacktestResult:
    """回測結果"""
    config: BacktestConfig
    equity_curve: pd.DataFrame
    trades: List[Trade]
    metrics: Dict
    open_positions: int
    decisions: List[Dict] = dataclass_field(default_factory=list)
    unsettled: List[Dict] = dataclass_field(default_factory=list)
    constraints: List[Dict] = dataclass_field(default_factory=list)
    entries: List[Dict] = dataclass_field(default_factory=list)
    actions: List[Dict] = dataclass_field(default_factory=list)
    claims: List[Dict] = dataclass_field(default_factory=list)


def _ordered_signals(signals: pd.DataFrame, *, require_priority=False) -> pd.DataFrame:
    """Explicit priority when multiple orders compete for the same cash/slots.

    Prefer higher effective confidence, falling back to raw confidence. Break
    ties with the submitted economic priority. The earlier protocols without
    an auction rank retain their original order for reproduction.
    """
    rows = signals.reset_index(drop=True).copy()
    rows["signal_date"] = rows["signal_date"].astype(str).str[:10]
    rank = pd.DataFrame({"date": rows["signal_date"]})
    raw = pd.to_numeric(rows.get("confidence", pd.Series(index=rows.index, dtype=float)), errors="coerce")
    effective = pd.to_numeric(rows.get("confidence_effective", raw), errors="coerce")
    rank["priority"] = -effective.fillna(raw)
    if "auction_rank" in rows:
        rank["auction"] = pd.to_numeric(rows["auction_rank"], errors="raise")
        if not np.isfinite(rank["auction"]).all():
            raise ValueError("Invalid auction rank")
    if require_priority:
        keys = ["date", "priority"]
        if "auction" in rank:
            keys.append("auction")
        if rank.duplicated(keys).any():
            raise ValueError("Missing or ambiguous auction priority")
    for col in ("stock_id", "period", "direction", "industry", "confidence", "entry_price",
                "stop_price", "atr", "stop_mult"):
        if col in rows:
            rank[col] = rows[col].astype("string")
    order = rank.sort_values(list(rank.columns), kind="stable", na_position="last").index
    return rows.loc[order].reset_index(drop=True)


def _rebase_position(pos: Position, unit: int) -> None:
    """Convert remaining shares and per-share levels once, without a cash flow."""
    if unit == pos.share_unit:
        return
    if unit < pos.share_unit or unit % pos.share_unit:
        raise ValueError("Unsupported split ratio")
    factor = unit // pos.share_unit
    pos.shares *= factor
    pos.pending_tp1 *= factor
    pos._orig_shares *= factor
    for field in ("entry_price", "entry_reference", "risk_anchor", "peak_close", "atr", "_prev_close"):
        value = getattr(pos, field, None)
        if value is not None:
            setattr(pos, field, value / factor)
    for field in ("stop_price", "trailing_stop", "tp1_price", "tp2_price"):
        value = getattr(pos, field)
        if value:
            align = _tick_align_tp if field.startswith("tp") else _tick_align_stop
            setattr(pos, field, align(value / factor, pos.entry_price, pos.direction, pos.stock_id))
    pos.share_unit = unit


def _prior_liquidity(history: pd.DataFrame) -> tuple[float, bool]:
    """ADV and shock from completed bars only. The most recent bar is known."""
    bars = history.tail(20)
    if bars.empty:
        return 0.0, False
    volumes = _extract_volume(bars)
    if "volume_unit" in bars or "share_unit" in bars:
        comparable = volumes / bars.get("volume_unit", bars.get("share_unit"))
    else:
        comparable = volumes
    avg_volume = comparable.mean()
    shock = avg_volume > 0 and comparable.iloc[-1] < LIQUIDITY_SHOCK_VOLUME_RATIO * avg_volume
    return float((bars["close"] * volumes).mean()), bool(shock)


def _traded_bar(row):
    """Only a coherent traded bar can create a new exposure or settle a position."""
    if not row:
        return False
    values = (row.get("open"), row.get("high", row.get("max")), row.get("low", row.get("min")),
              row.get("close"), row.get("volume", row.get("Trading_Volume", row.get("Volume"))))
    if not all(isinstance(x, (float, int)) and (finite_observation(x) or 0) > 0 for x in values):
        return False
    opening, high, low, close, volume = values
    return low <= opening <= high and low <= close <= high and int(volume) == volume


def _at_band(series, row, side, symbol, price):
    """Use a dated reference if available, otherwise estimate the ordinary cash-stock band.

    The previous close is not an official ex-rights or resumption reference. Do
    not infer a domestic price limit for funds with a foreign underlying.
    """
    previous = bisect_left(series.dates, row["date"]) - 1
    reference = row.get("reference_price")
    if reference is None and previous >= 0:
        prior_day = series.dates[previous]
        reference = series.rows[prior_day].get("close")
        if reference is not None and "share_unit" in row:
            reference /= series.factor(prior_day, row["date"])
    return at_band(reference, row["date"], side, symbol, price)


def _locked_exit(series, row, pos):
    return (row.get("high", row.get("max")) == row.get("low", row.get("min"))
            and _at_band(series, row, -pos.direction, pos.stock_id, row["close"]))


def _comparable_close(row):
    return row["close"] * row.get("comparison_unit", row.get("share_unit", 1))


def auction_risk(bars):
    """Trailing twenty traded bars. Convert split prices, never double-scale notional."""
    if len(bars) != 20:
        return None
    closes = np.asarray([_comparable_close(r) for r in bars], dtype=float)
    amounts = np.asarray([r["close"] * _extract_volume(r) for r in bars], dtype=float)
    if not (np.isfinite(closes).all() and np.isfinite(amounts).all()
            and closes.min() > 0 and amounts.min() > 0):
        return None
    return float(amounts.mean()), float(np.std(np.diff(np.log(closes)), ddof=1))


def auction_slip(risk, value, scale, fixed):
    if risk is None or not math.isfinite(value) or value <= 0:
        raise ValueError("Missing trailing auction liquidity")
    adv, sigma = risk
    if adv <= 0 or not all(math.isfinite(v) and v >= 0 for v in (adv, sigma, scale, fixed)):
        raise ValueError("Invalid trailing auction risk")
    return min(SLIPPAGE_MAX_TOTAL_CAP, fixed + scale * sigma * math.sqrt(value / adv))


def _auction_sale(series, day, reference, qty, cfg, symbol, side=1):
    risk = series.auction_risk(day, include_close=False)
    slip = auction_slip(risk, qty * reference, cfg.impact_scale, cfg.slippage)
    price = _tick_align_stop(reference * (1 - side * slip), reference, side, symbol)
    if price <= 0:
        raise ValueError("No legal exit tick")
    return price


class _DailyBars:
    """Index quotes once. Liquidity is computed only through the requested cutoff."""

    def __init__(self, frame: pd.DataFrame):
        dates = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
        if dates.isna().any() or dates.duplicated().any():
            raise ValueError("Missing or duplicate daily quote date")
        self.frame = frame.assign(date=dates).sort_values("date", kind="stable")
        self.dates = self.frame["date"].tolist()
        cols = [c for c in ("date", "open", "high", "low", "max", "min", "close", "volume", "Volume", "Trading_Volume", "reference_price")
                if c in self.frame]
        if "share_unit" in self.frame:
            units = self.frame["share_unit"]
            if (not pd.api.types.is_integer_dtype(units) or units.isna().any()
                    or (units < 1).any() or (units.iloc[1:] % units.shift(1).iloc[1:] != 0).any()):
                raise ValueError("Invalid whole-share split units")
            cols.append("share_unit")
        for name in ("comparison_unit", "volume_unit"):
            if name in self.frame:
                scale = self.frame[name].to_numpy(float)
                if not np.isfinite(scale).all() or (scale <= 0).any():
                    raise ValueError(f"Invalid {name}")
                cols.append(name)
        if "action" in self.frame:
            cols.append("action")
        self.rows = dict(zip(self.dates, self.frame[cols].to_dict("records")))
        if "reference_price" in self.frame or "action" in self.frame:
            for day, row in self.rows.items():
                if pd.isna(row.get("reference_price")):
                    row.pop("reference_price", None)
                event = row.get("action")
                if event is not None and (not isinstance(event, CorporateAction) or event.effective > day):
                    raise ValueError("Invalid or premature action terms")
        self._liquidity: dict[int, tuple[float, bool]] = {}
        self._risks = {}
        self._capacity = {}

    def capacity(self, day, cfg, *, include_close):
        """Available lots using only completed observations, in today's share units.

        Before the auction only a dated change of units may come from today.
        The strict study requires 20 bars. General short histories use the
        available sample, recording its length in the reservation.
        """
        end = bisect_right(self.dates, day) if include_close else bisect_left(self.dates, day)
        quote = self.rows[day]
        unit = quote.get("volume_unit", quote.get("share_unit", 1))
        key = end, unit, cfg.participation_rate, cfg.commit_open
        if key not in self._capacity:
            window = [self.rows[d] for d in self.dates[max(0, end - 20):end]]
            volumes = [_extract_volume(r) * unit / r.get("volume_unit", r.get("share_unit", 1))
                       for r in window if _traded_bar(r)]
            if not volumes or (cfg.commit_open is True and len(volumes) != 20):
                cap = 0
            else:
                shares = min(cfg.participation_rate * math.fsum(volumes) / len(volumes), .10 * min(volumes))
                cap = int(shares // 1000) * 1000
            self._capacity[key] = cap, len(volumes)
        return self._capacity[key]

    def auction_risk(self, day, *, include_close):
        end = bisect_right(self.dates, day) if include_close else bisect_left(self.dates, day)
        if end not in self._risks:
            bars = [self.rows[d] for d in self.dates[max(0, end - 20):end]]
            self._risks[end] = auction_risk(bars)
        return self._risks[end]

    def factor(self, start: str, end: str) -> int:
        return self.rows[end].get("share_unit", 1) // self.rows[start].get("share_unit", 1)

    def liquidity(self, day: str, *, include_close: bool) -> tuple[float, bool]:
        end = bisect_right(self.dates, day) if include_close else bisect_left(self.dates, day)
        if end not in self._liquidity:
            history = self.frame.iloc[max(0, end - 20):end]
            self._liquidity[end] = _prior_liquidity(history)
        return self._liquidity[end]

    def holding_sessions(self, entry: str, exit_day: str) -> int:
        return bisect_right(self.dates, exit_day) - bisect_right(self.dates, entry)


class BacktestPrices(Mapping[str, pd.DataFrame]):
    """A run-local snapshot shared by grid candidates. No portfolio state is shared."""

    def __init__(self, frames: Mapping[str, pd.DataFrame]):
        self.bars = {sid: _DailyBars(frame) for sid, frame in frames.items() if "date" in frame}
        self.calendar = sorted({d for series in self.bars.values() for d in series.dates})

    def __getitem__(self, sid):
        return self.bars[sid].frame

    def __iter__(self):
        return iter(self.bars)

    def __len__(self):
        return len(self.bars)


MARKET_REGIMES = frozenset(("bull", "bear", "sideway", "caution"))


def _decision_regime(day, rows, regimes, timeline):
    """A supplied session state must be available and consistent across symbols."""
    observations = [row["regime"] for row in rows if "regime" in row]
    if regimes is not None:
        observations.append(regimes.get(day))
    if timeline is not None:
        observations.append(timeline[day]["regime"])
    if not observations:
        # Preserve the unconditional research baseline for standalone rule tests.
        return "bull"
    if not all(isinstance(x, str) and x in MARKET_REGIMES for x in observations):
        return None
    return observations[0] if len(set(observations)) == 1 else None


def _invalid_entry(info: dict) -> Optional[str]:
    """Reject an unpriced or unmeasured proposal before it can reserve an order."""
    for field, reason in (("entry_price", "bad_signal_price"), ("atr", "bad_atr"),
                          ("stop_mult", "bad_stop_multiplier"), ("confidence", "bad_confidence")):
        value = finite_observation(info.get(field))
        if value is None or value <= 0:
            return reason
    confidence = finite_observation(info.get("confidence_effective", info["confidence"]))
    if confidence is None or not 0 < confidence <= 100 or info["confidence"] > 100:
        return "bad_confidence"
    if not isinstance(info.get("industry"), str) or not info["industry"].strip():
        return "unknown_industry"
    if not isinstance(info.get("period"), str) or info["period"] not in ("short", "mid", "long"):
        return "bad_period"
    if "stop_price" in info:
        stop = finite_observation(info["stop_price"])
        if stop is None or stop <= 0 or info["direction"] * (float(info["entry_price"]) - stop) <= 0:
            return "bad_stop"
    return None


def _session_metrics(equity, timeline):
    """Report gaps in the scanner calendar without bridging missing daily returns."""
    if timeline is None:
        return compute_backtest_metrics(equity)
    days = list(timeline)
    observed = set(equity.get("date", ()))
    missing = [d for d in days if d not in observed]
    unknown = [d for d in days if timeline[d]["regime"] is None]
    if observed:
        equity["market_regime"] = equity.date.map(lambda d: timeline[d]["regime"])
        equity["market_symbol"] = equity.date.map(lambda d: timeline[d]["symbol"])
        equity["market_close"] = equity.date.map(lambda d: timeline[d]["close"])
        after_gap = {d for i, d in enumerate(days) if i and days[i-1] not in observed}
        if after_gap:
            equity.loc[equity.date.isin(after_gap), "daily_return"] = np.nan
    status = "COMPLETE" if observed and not (missing or unknown) else (
        "INCOMPLETE" if observed else "DATA_UNAVAILABLE"
    )
    metrics = compute_backtest_metrics(equity) if status == "COMPLETE" else {
        "statistical_gate": {"gate_passed": False, "institutional_grade": False,
                             "wfe_evaluated": False, "dsr_evaluated": False,
                             "verdict": "GATE_INCOMPLETE_SESSIONS"},
    }
    metrics["session_coverage"] = {
        "status": status, "expected": len(days), "observed": len(observed),
        "missing_dates": missing, "unknown_regime_dates": unknown,
    }
    return metrics


def _economic_priority(orders, book):
    """Resolve equal confidence without consulting an instrument identifier.

    Evaluate valid candidates only. A submitted rank wins, otherwise compare
    trailing momentum and turnover as of this decision. Reject exact ties.
    """
    if len(orders) < 2:
        return orders
    ranked = []
    for order in orders:
        confidence = order["priority"] if order["priority"] is not None else order["confidence"]
        rank = order["auction_rank"]
        momentum = turnover = 0.
        if rank is None:
            series = book.bars[order["stock_id"]]
            end = bisect_right(series.dates, order["signal_date"])
            bars = [series.rows[d] for d in series.dates[max(0, end-21):end]]
            if len(bars) == 21 and all(_traded_bar(b) for b in bars):
                momentum = _comparable_close(bars[-1]) / _comparable_close(bars[0]) - 1.
                turnover = sum(b["close"] * _extract_volume(b) for b in bars[1:]) / 20
        ranked.append(((-confidence, rank or 0., -momentum, -turnover), order))
    counts = collections.Counter(key for key, _ in ranked)
    for key, order in ranked:
        if counts[key] > 1:
            order["auction_tie"] = True
    return [order for _, order in sorted(ranked, key=lambda item: item[0])]


def _opening_debit(cfg, code, direction, value):
    if direction == 1:
        return _cash_amount(value + _cash_amount(value, cfg.buy_fee))
    from core.trading_constants import sell_tax_rate
    tax = sell_tax_rate(code=code) if cfg.sell_tax == SELL_TAX else cfg.sell_tax
    return _cash_amount(_cash_amount(value, cfg.short_margin_rate) + _cash_amount(value, cfg.sell_fee, tax))


def _commit_orders(portfolio, orders, book, waiting=()):
    """Reserve the full batch at the decision close. No opening data or reallocations."""
    from taiwan_strategy.risk.position_sizing import calc_portfolio_risk_budget_sizing

    cfg, equity, cash = portfolio.config, portfolio.total_equity, portfolio.cash
    held = {p.stock_id for p in portfolio.positions}
    exposure = collections.Counter()
    for pos in portfolio.positions:
        exposure[pos.industry] += abs(pos.current_value)
    for claim in portfolio.claims:
        exposure[claim.industry] += claim.value
    for old in waiting:
        held.add(old["stock_id"])
        cash -= old["_decision"]["reserved_cash"]
        exposure[old["industry"]] += old["reserve_price"] * old["locked_shares"]
    gross = sum(exposure.values())
    submitted = []
    if cfg.commit_open is None:
        orders = _economic_priority(orders, book)
    for order in orders:
        sid, industry = order["stock_id"], order["industry"]
        decision = order["_decision"]
        decision.update(order_shares=0, filled_shares=0)
        direction = order["direction"]
        if direction == -1:
            rate = cfg.short_margin_rate
            if type(rate) not in (float, int) or not math.isfinite(rate) or rate < .90:
                _record_rejection(order, "invalid_short_margin")
                continue
        if order.get("auction_tie"):
            _record_rejection(order, "unresolved_tie")
            continue
        if sid in held or len(held) >= cfg.max_positions:
            _record_rejection(order, "dup_stock" if sid in held else "position_cap")
            continue
        close = order["decision_close"]
        series = book.bars[sid]
        risk = (series.auction_risk(order["signal_date"], include_close=True)
                if cfg.impact_scale is not None else None)
        if cfg.impact_scale is not None and risk is None:
            _record_rejection(order, "missing_trailing_liquidity")
            continue
        # Reserve for the maximum modeled debit, including the adverse tick.
        stressed = Decimal(str(close)) * Decimal("1.10") * (1 + Decimal(str(SLIPPAGE_MAX_TOTAL_CAP)))
        reserve = _tick_align_tp(float(stressed), close, 1, sid)
        shares, _ = calc_portfolio_risk_budget_sizing(
            total_equity=equity, current_cash=cash, entry_price=reserve, atr=order["atr"],
            confidence_score=order["confidence"], stop_multiplier=order["stop_mult"],
            risk_per_trade=config_risk_per_trade(portfolio), max_position_pct=cfg.max_position_pct,
            min_cash_pct=0.20)
        caution = order["regime"] == "caution"
        budget = min(equity * cfg.industry_limit - exposure[industry],
                     equity * (0.5 if caution else 1) - gross)
        debit_per_lot = _opening_debit(cfg, sid, direction, reserve * 1000)
        shares = min(int(shares * (0.5 if caution else 1)) // 1000, int(budget / (reserve * 1000)),
                     int((cash - .20 * equity) / debit_per_lot)) * 1000
        if shares <= 0:
            reason = "short_below_board_lot" if direction == -1 else "below_lot_or_budget"
            if caution and gross + 1000 * reserve > .5 * equity:
                reason = "regime_exposure_cap"
            _record_rejection(order, reason)
            continue
        capacity, n = series.capacity(order["signal_date"], cfg, include_close=True)
        decision.update(requested_shares=shares, capacity_shares=capacity, capacity_observations=n)
        if shares > capacity:
            portfolio.constraints.append(dict(
                stock_id=sid, signal_date=order["signal_date"], date=order["signal_date"],
                stage="submit", requested=shares, capacity=capacity, used=0, allowed=capacity,
                reason="entry",
            ))
            shares = capacity
            if not shares:
                _record_rejection(order, "insufficient_volume_history" if not n else "volume_cap")
                continue
        value = reserve * shares
        debit = _opening_debit(cfg, sid, direction, value)
        if debit > cash - .20 * equity:
            _record_rejection(order, "below_lot_or_budget")
            continue
        cash = _cash_amount(cash - debit)
        gross += value
        exposure[industry] += value
        held.add(sid)
        decision.update(order_shares=shares, reserve_price=reserve, reserved_cash=debit)
        order.update(locked_shares=shares, risk=risk, reserve_price=reserve)
        submitted.append(order)
    return submitted


def run_backtest(
    config: BacktestConfig,
    signals_df: pd.DataFrame,
    price_data: Mapping[str, pd.DataFrame],
    regime_at_date: Optional[Dict[str, str]] = None,
) -> BacktestResult:
    """
    組合層級回測主迴圈。

    Args:
        config: 回測設定
        signals_df: 訊號表，必須包含欄位:
            stock_id, signal_date, period, direction,
            entry_price, atr, confidence, industry
            stop_price 為選用且須符合方向。缺少 stop_mult 欄位時採 2 倍 ATR。
        price_data: {stock_id: DataFrame(date, open, high, low, close, volume)}
            每檔股票的完整日線資料
        regime_at_date: {date_str: regime_str} 每日市場環境（選用）

    Returns:
        BacktestResult
    """
    config.validate()
    recorded = "recorded_entry_date" in signals_df
    if recorded and config.entry_mode not in ("T1_open", "T1_open_slippage", "T1_pullback_limit"):
        raise ValueError("Recorded T+1 orders cannot execute on the signal close")
    portfolio = Portfolio(config)
    trades: List[Trade] = []
    pending_entries: List[Dict] = []
    decisions: List[Dict] = []
    # [DEBUG] 進場拒絕原因計數（診斷用，診斷完畢後移除）
    import collections
    _DBG_REJECT.clear()
    _DBG_DIR.clear()
    _DBG_SKIP.clear()

    book = price_data if isinstance(price_data, BacktestPrices) else BacktestPrices(price_data)
    by_day = collections.defaultdict(list)
    # A supplied session calendar still represents cash days when a strategy
    # generates no orders. Only a missing calendar should yield no observations.
    if not signals_df.empty:
        ordered = _ordered_signals(signals_df, require_priority=config.commit_open is True)
        for signal in ordered.to_dict("records"):
            by_day[signal["signal_date"]].append(signal)

    def in_window(day):
        return (not config.start_date or day >= config.start_date) and (not config.end_date or day <= config.end_date)

    timeline = signals_df.attrs.get("market_sessions")
    if timeline is not None:
        timeline = {day: info for day, info in sorted(timeline.items()) if in_window(day)}
        for day, info in timeline.items():
            if not isinstance(info, Mapping) or not {"regime", "symbol", "close"}.issubset(info):
                raise ValueError(f"Invalid scanner session for {day}")
            if not isinstance(info["regime"], str) or info["regime"] not in MARKET_REGIMES:
                timeline[day] = {**info, "regime": None}
    all_dates = [day for day in book.calendar if in_window(day) and (timeline is None or day in timeline)]
    # A missing day is still a boundary for day orders and final settlement.
    sessions = list(timeline) if timeline is not None else all_dates
    successors = dict(zip(sessions, sessions[1:]))
    reviews = BreakerReviews(config, all_dates)
    for current_date in all_dates:
        daily_signals = by_day.get(current_date, ())
        portfolio.process_actions(book, current_date)
        # 1. 處理前一日掛單的 T+1 進場（僅使用截至 current_date 的報價，避免前視偏差）
        if config.entry_mode in ("T1_open", "T1_open_slippage", "T1_pullback_limit"):
            remaining_pending = []
            for pending in pending_entries:
                stock_id = pending["stock_id"]
                _DBG_DIR[pending["direction"]] += 1
                if stock_id not in book:
                    _DBG_REJECT["no_price_data"] += 1
                    remaining_pending.append(pending)
                    continue
                series = book.bars[stock_id]
                next_row = series.rows.get(current_date)
                if config.skip_suspended and (
                    next_row is None or current_date != successors.get(pending["signal_date"])
                ):
                    _record_rejection(pending, "missing_next_session_quote")
                    continue
                if next_row is None:
                    remaining_pending.append(pending)
                    continue

                if recorded and (not isinstance(pending.get("recorded_entry_date"), str)
                                 or pending["recorded_entry_date"] != current_date):
                    _record_rejection(pending, "missing_recorded_open")
                    continue

                # ── T1 限價拉回撮合 (微觀結構排隊佇列與穿價撮合引擎) ──────────
                if next_row.get("action"):
                    _record_rejection(pending, "corporate_action_transition")
                    continue
                if config.locks_open:
                    # Execution eligibility uses only the opening print. Check the
                    # bar for settlement separately, never to improve a fill.
                    opening = finite_observation(next_row.get("open"))
                    if opening is None or opening <= 0:
                        _record_rejection(pending, "bad_entry_price")
                        continue
                    if not _traded_bar(next_row):
                        _record_rejection(pending, "invalid_or_untraded_bar")
                        continue
                    if series.factor(pending["signal_date"], current_date) != 1:
                        _record_rejection(pending, "split_transition")
                        continue
                elif not _traded_bar(next_row):
                    opening = next_row.get("open")
                    bad = (not isinstance(opening, (int, float)) or isinstance(opening, bool)
                           or not np.isfinite(opening) or opening <= 0)
                    _record_rejection(pending, "bad_entry_price" if bad else "invalid_or_untraded_bar")
                    continue
                factor = series.factor(pending["signal_date"], current_date)
                if factor != 1:
                    pending["_decision"].update(split_factor=factor, adjustment_date=current_date,
                                                atr_before=pending["atr"], atr_after=pending["atr"] / factor)
                    for field in ("entry_price", "stop_price", "decision_close", "atr"):
                        if field in pending:
                            pending[field] /= factor
                if config.entry_mode == "T1_pullback_limit":
                    direction = pending["direction"]
                    # Price and size the order before consulting its execution bar.
                    # A scanner's suggested entry can differ from the observed close.
                    prior = series.rows.get(pending["signal_date"], {}).get("close")
                    if (isinstance(prior, bool) or not isinstance(prior, (int, float))
                            or not np.isfinite(prior) or prior <= 0):
                        _record_rejection(pending, "bad_pullback_reference")
                        continue
                    prior /= factor
                    pending["decision_close"] = prior
                    raw_limit = prior * (1 - direction * .015)
                    entry_price = _tick_align_stop(raw_limit, prior, direction, stock_id)
                    end = bisect_right(series.dates, pending["signal_date"])
                    history = series.frame.iloc[max(0, end - 20):end]
                    pending["_limit_bar"] = next_row
                    volumes = _extract_volume(history)
                    if "share_unit" in history:
                        volumes = volumes * next_row["share_unit"] / history.share_unit
                    pending["_adv_shares"] = float(volumes.mean())
                else:
                    entry_price = float(next_row["open"])
                    pending["_at_band"] = not config.assume_opening_priority and _at_band(
                        series, next_row, pending["direction"], stock_id, entry_price
                    )
                # ─────────────────────────────────────────────────────────────

                # At the open only the signal day's completed bars are known.
                # A pullback may inspect intraday range/volume for its fill model,
                # but never use the final daily volume to reprice the opening fill.
                pending["avg_turnover_20d"], pending["is_liquidity_shock"] = series.liquidity(
                    pending["signal_date"], include_close=True
                )

                pending["share_unit"] = next_row.get("share_unit", 1)
                pending["entry_reference"] = entry_price
                # The dynamic impact function already includes the base spread.
                if config.entry_mode == "T1_open_slippage" and pending["avg_turnover_20d"] <= 0:
                    _dir_slip = 1 if int(pending.get("direction", 1)) >= 0 else -1
                    entry_price *= (1 + _dir_slip * config.slippage)
                _before_n = len(portfolio.positions)
                _execute_entry(portfolio, pending, entry_price, next_row["date"], trades)
                # 嚴禁豁免進場當根止損：若限價回測判定 STOPPED_OUT_INTRADAY，立刻以停損價結算虧損
                if (pending.get("_stop_fill") is not None and len(portfolio.positions) > _before_n
                        and not _locked_exit(series, next_row, portfolio.positions[-1])):
                    _new_pos = portfolio.positions[-1]
                    _stop_px = pending["_stop_fill"]
                    _pnl_net, _pnl_pct, _exit_fee = portfolio.remove_position(
                        _new_pos, _stop_px, next_row["date"], "進場當根停損 (STOPPED_OUT_INTRADAY)"
                    )
                    trades.append(Trade(
                        stock_id=_new_pos.stock_id,
                        entry_date=_new_pos.entry_date,
                        entry_price=_new_pos.entry_price,
                        exit_date=next_row["date"],
                        exit_price=_stop_px,
                        shares=_new_pos.shares,
                        direction=_new_pos.direction,
                        period=_new_pos.period,
                        industry=_new_pos.industry,
                        pnl_pct=round(_pnl_pct * 100, 2),
                        pnl_net=round(_pnl_net, 2),
                        exit_reason="進場當根停損 (STOPPED_OUT_INTRADAY)",
                        hold_days=0,
                        signal_date=_new_pos.signal_date,
                        regime_at_entry=_new_pos.regime_at_entry,
                        costs=_exit_fee,
                        slippage_pct=round(_new_pos.entry_slippage_pct, 4),
                        entry_reference=_new_pos.entry_reference,
                        exit_reference=_stop_px,
                        entry_costs=_new_pos._open_fee,
                    ))
            pending_entries = remaining_pending


        if config.enable_circuit_breaker and (daily_signals or current_date in reviews.schedule):
            states = reviews.evaluate(current_date, trades)
        else:
            states = dict.fromkeys(PERIODS, {"is_triggered": False})

        # 2. 處理當日訊號 → 進場或掛單
        curr_regime = _decision_regime(current_date, daily_signals, regime_at_date, timeline)
        # Record the first binding gate and the actual state of both gates.
        # A pending order carries its own decision until a fill or rejection.
        for sig in daily_signals:
            sig_dir = sig.get("direction")
            if isinstance(sig_dir, (bool, np.bool_)) or pd.isna(sig_dir) or sig_dir not in (-1, 1):
                raise ValueError("Signal direction must be 1 or -1")
            sig_dir = int(sig_dir)
            sig_period = sig.get("period")
            stock_id = sig["stock_id"]
            state = states.get(sig_period, states["short"]) if isinstance(sig_period, str) else states["short"]
            if not isinstance(state["is_triggered"], (bool, np.bool_)):
                raise ValueError("Invalid circuit breaker state")
            decision = {
                "signal_date": current_date, "stock_id": stock_id, "direction": sig_dir,
                "period": sig_period, "regime": curr_regime,
                "breaker_active": bool(state["is_triggered"]),
                "sample_size": state.get("sample_size"),
                "win_rate": state.get("win_rate"), "trade_sharpe": state.get("sharpe"),
                "reason": "no_next_bar", "entry_date": None,
            }
            decisions.append(decision)
            if curr_regime is None:
                decision["reason"] = "missing_or_conflicting_regime"
            elif sig_dir > 0 and decision["breaker_active"]:
                decision["reason"] = "circuit_breaker_long"
            elif curr_regime == "bear" and sig_dir > 0:
                decision["reason"] = "bear_long"
            elif not isinstance(stock_id, str) or stock_id not in book:
                decision["reason"] = "no_price_data"
            elif not _traded_bar(book.bars[stock_id].rows.get(current_date)):
                decision["reason"] = "invalid_decision_bar"
            if decision["reason"] != "no_next_bar":
                _DBG_SKIP[decision["reason"]] += 1
                continue

            # The multiplier is a policy parameter. An absent column can use
            # the documented 2 ATR rule. Invalid measurements cannot do so.
            order = dict(sig, stop_mult=sig.get("stop_mult", 2.0))
            if config.override_stop_mult is not None:
                order["stop_mult"] = config.override_stop_mult
            problem = _invalid_entry(order)
            if not problem and config.locks_open and sig_dir == 1 and (
                    order["atr"] * order["stop_mult"] >= book.bars[stock_id].rows[current_date]["close"]):
                problem = "bad_stop"
            if problem:
                _record_rejection({"_decision": decision}, problem)
                continue

            max_hold = config.override_max_hold if config.override_max_hold is not None else _lookup_max_hold_days(
                sig_period, curr_regime, direction=sig_dir,
            )
            entry_info = {
                "_decision": decision,
                "stock_id": stock_id,
                "signal_date": current_date,
                "period": sig_period,
                "direction": sig_dir,
                "entry_price": float(sig["entry_price"]),
                # The suggested price can differ from the last traded close.
                "decision_close": book.bars[stock_id].rows[current_date]["close"],
                "atr": float(sig["atr"]),
                "stop_mult": float(order["stop_mult"]),
                "confidence": float(sig["confidence"]),
                "industry": sig["industry"].strip(),
                "regime": curr_regime,
                "max_hold_days": max_hold,
            }
            if config.locks_open:
                entry_info["auction_tie"] = sig.get("auction_tie", False)
                entry_info["priority"] = (finite_observation(sig.get("confidence_effective"))
                                          if "confidence_effective" in sig else None)
                entry_info["auction_rank"] = sig.get("auction_rank")
            if "stop_price" in sig:
                entry_info["stop_price"] = float(sig["stop_price"])
            if "recorded_entry_date" in sig:
                entry_info["recorded_entry_date"] = sig["recorded_entry_date"]

            if config.entry_mode == "T_close":
                # 2026-09-30: 明確警告 unfillable fill。
                #   訊號由 current_date 當根 K 棒的完整 OHLCV 算出 (含收盤價),
                #   此處又以同一根的收盤價成交 —— 等於假設能在看見收盤競價的同時
                #   以該價成交。實盤不可能, 結果會系統性低估成本與滑價。
                #   保留僅供量化「零延遲成交的理論上限」, 不得作為策略績效。
                _T_CLOSE_WARNED.add(True)
                logger.warning(
                    "entry_mode='T_close' 為診斷模式: 以訊號當根 K 棒收盤價成交, "
                    "屬 unfillable fill (訊號本身即用該根收盤價算出)。"
                    "此結果僅供對照, 不可作為策略績效。")
                series = book.bars[stock_id]
                row = series.rows.get(current_date)
                if not _traded_bar(row):
                    _record_rejection(entry_info, "no_price_data")
                    continue
                entry_info["avg_turnover_20d"], entry_info["is_liquidity_shock"] = series.liquidity(
                    current_date, include_close=True
                )
                entry_info["share_unit"] = row.get("share_unit", 1)
                entry_price = row["close"]
                _execute_entry(portfolio, entry_info, entry_price, current_date, trades)
            else:
                pending_entries.append(entry_info)

        # 3. 檢查現有持倉的出場
        positions_copy = list(portfolio.positions)
        for pos in positions_copy:
            stock_id = pos.stock_id
            if stock_id not in book:
                continue
            series = book.bars[stock_id]
            row = series.rows.get(current_date)
            # An opening fill is exposed to the entry bar. A diagnostic
            # closing fill is exposed from the next traded session. Absence
            # of a quote cannot trigger an invented or future-informed exit.
            if not _traded_bar(row) or (config.entry_mode == "T_close" and current_date == pos.entry_date):
                continue
            if _locked_exit(series, row, pos):
                # Keep the closing mark without assuming a stop could execute.
                pos._prev_close = row["close"]
                pos._day_count = getattr(pos, "_day_count", 0) + int(current_date > pos.entry_date)
                continue
            if pos.liquidation:
                exit_price, exit_date, exit_reason = float(row["open"]), current_date, pos.liquidation
            else:
                exit_price, exit_date, exit_reason = _check_exit(
                    pos, row, config, portfolio, trades, current_date=current_date, series=series
                )
            if exit_price is not None:
                _record_sale(portfolio, pos, pos.shares, exit_price, exit_date, exit_reason, series, trades)

        current_prices = {}
        for pos in portfolio.positions:
            if pos.stock_id in book:
                row = book.bars[pos.stock_id].rows.get(current_date)
                if _traded_bar(row):
                    pos._last_mark = current_date
                    current_prices[pos.stock_id] = float(row["close"])

        portfolio.update_market_values(current_prices)
        portfolio.mark_claims(book, current_date)
        prev_equity = portfolio.equity_curve[-1]["total_equity"] if portfolio.equity_curve else config.initial_capital
        curr_equity = _cash_amount(portfolio.total_equity)
        daily_return = (curr_equity - prev_equity) / prev_equity if prev_equity > 0 else 0

        portfolio.equity_curve.append({
            "date": current_date, **portfolio.closing_balances(), "daily_return": daily_return,
            "stale_marks": len(portfolio.positions) - len(current_prices),
        })

        if config.locks_open and pending_entries:
            # A wait-for-next-stock-bar replay must not size an outstanding order twice.
            waiting = [o for o in pending_entries if "locked_shares" in o]
            fresh = [o for o in pending_entries if "locked_shares" not in o]
            pending_entries = waiting + _commit_orders(portfolio, fresh, book, waiting)

    # The daily loop has already processed every eligible bar. Expire
    # unfilled orders here instead of opening them again at a different price.
    last_date = sessions[-1] if sessions else config.end_date
    for pending in pending_entries:
        if config.skip_suspended and pending["signal_date"] in successors:
            _record_rejection(pending, "missing_next_session_quote")
    pending_entries.clear()

    # 6. Only a tradable quote on the actual final session can settle a position.
    unsettled = []
    for pos in list(portfolio.positions):
        stock_id = pos.stock_id
        series = book.bars[stock_id]
        last_row = series.rows.get(last_date)
        stale = not _traded_bar(last_row)
        locked = not stale and _locked_exit(series, last_row, pos)
        if not stale and not locked:
            _record_sale(portfolio, pos, pos.shares, float(last_row["close"]), last_date,
                         "回測結束強制出場", series, trades, kind="terminal")
            if pos not in portfolio.positions:
                continue
        unsettled.append({
            "stock_id": stock_id, "entry_date": pos.entry_date, "direction": pos.direction,
            "shares": pos.shares, "last_mark_date": getattr(pos, "_last_mark", None),
            "reason": ("NO_CURRENT_SETTLEMENT_BAR" if stale else
                       "LOCKED_EXIT_QUEUE" if locked else "VOLUME_LIMIT"),
            "signal_date": pos.signal_date, "basis": pos.entry_value,
            "entry_fee": pos._open_fee, "mark_value": pos.current_value,
            "opening_value": _cash_amount(pos.entry_reference * pos.shares),
        })

    if portfolio.equity_curve:
        final_eq = _cash_amount(portfolio.total_equity)
        prev_eq = (
            portfolio.equity_curve[-2]["total_equity"]
            if len(portfolio.equity_curve) >= 2
            else config.initial_capital
        )
        portfolio.equity_curve[-1].update(portfolio.closing_balances())
        portfolio.equity_curve[-1]["daily_return"] = (
            (final_eq - prev_eq) / prev_eq if prev_eq > 0 else 0.0
        )

    for trade in trades:
        trade.settle_execution(book.bars[trade.stock_id].rows[trade.exit_date]["open"], config)

    # 6. 計算指標
    equity_df = pd.DataFrame(portfolio.equity_curve)
    base_metrics = _session_metrics(equity_df, timeline)
    trade_metrics = _compute_trade_metrics(trades, portfolio.positions)
    base_metrics.update(trade_metrics)
    base_metrics["settled"] = not unsettled and not portfolio.claims
    if portfolio.claims:
        base_metrics.update(receivables=portfolio.receivables, restricted_value=portfolio.restricted_value)
        base_metrics["statistical_gate"] = {
            "gate_passed": False, "verdict": "GATE_PENDING_ENTITLEMENTS", "wfe_evaluated": False,
        }
    if unsettled:
        base_metrics["statistical_gate"] = {
            "gate_passed": False, "verdict": "GATE_UNSETTLED_POSITIONS", "wfe_evaluated": False,
        }

    if reviews.audit:
        base_metrics["breaker_reviews"] = reviews.audit
        base_metrics["statistical_gate"] = {
            "gate_passed": False, "verdict": "GATE_MANUAL_REVIEW", "wfe_evaluated": False,
        }
    if config.entry_mode == "T_close":
        base_metrics["statistical_gate"] = {
            "gate_passed": False, "institutional_grade": False, "wfe_evaluated": False,
            "dsr_evaluated": False, "verdict": "GATE_DIAGNOSTIC_CLOSE",
        }
    if recorded:
        # The ledger cannot supply candidates that were rejected or never filled.
        base_metrics["replay_basis"] = "recorded_entries_only"
        base_metrics["statistical_gate"] = {
            "gate_passed": False, "institutional_grade": False, "wfe_evaluated": False,
            "dsr_evaluated": False, "verdict": "GATE_SELECTED_ENTRY_COHORT",
        }

    logger.debug("掛單方向: %s | 進場拒絕: %s | 訊號跳過: %s", dict(_DBG_DIR), dict(_DBG_REJECT), dict(_DBG_SKIP))

    return BacktestResult(
        config=config,
        equity_curve=equity_df,
        trades=trades,
        metrics=base_metrics,
        open_positions=len(portfolio.positions),
        decisions=decisions,
        unsettled=unsettled, actions=portfolio.action_log, entries=portfolio.entry_log,
        claims=[c.record() for c in portfolio.claims], constraints=portfolio.constraints,
    )


def _lookup_max_hold_days(period: str, regime: str = "", direction: int = 1) -> int:
    """從 regime_params 查詢最大持有天數。

    方向感知：放空（direction=-1）採用空頭方向專用持有期
    SHORT_DIR_MAX_HOLD_DAYS（3~5日），與紙上單 paper_trading.py 一致，
    使回測與生產邏輯同步（空頭 alpha 集中於短持有期）。
    """
    try:
        import sys
        from pathlib import Path
        project_root = Path(__file__).resolve().parents[2]
        if str(project_root) not in sys.path:
            sys.path.insert(0, str(project_root))
        from taiwan_strategy.config.regime_params import REGIME_BASE
        r = REGIME_BASE.get(regime, REGIME_BASE.get("sideway", {}))
        if int(direction) == -1:
            return int(r.get("SHORT_DIR_MAX_HOLD_DAYS", 5))
        return r.get("MAX_HOLD_DAYS", {}).get(period, 45)
    except Exception:
        return 45


def _record_rejection(info: Dict, reason: str) -> None:
    _DBG_REJECT[reason] += 1
    if "_decision" in info:
        info["_decision"]["reason"] = reason


def _limit_execution(config, info, limit, stop, shares):
    """Apply the chosen daily fill rule to a pre-sized order once."""
    from core.limit_fill_engine import LimitFillEngine

    bar = info["_limit_bar"]
    short = info["direction"] == -1
    args = dict(
        limit_price=limit, open_price=bar.get("open"), high_price=bar.get("high", bar.get("max")),
        low_price=bar.get("low", bar.get("min")), close_price=bar.get("close"),
        volume=bar.get("volume", bar.get("Trading_Volume", bar.get("Volume"))),
        symbol=info["stock_id"], order_shares=shares, lot_size=1000 if short else 1,
        stop_loss=stop, is_short=short,
    )
    if config.limit_fill_mode == "queue_depletion":
        return LimitFillEngine.evaluate_queue_depletion_fill(**args, adv_20_shares=info["_adv_shares"])
    return LimitFillEngine.evaluate_single_bar_fill(
        **args, min_penetration_ticks=0 if config.limit_fill_mode == "touch" else 1,
    )


def _execute_entry(
    portfolio: Portfolio,
    entry_info: Dict,
    entry_price: float,
    entry_date: str,
    trades: List[Trade],
):
    import math as _math
    entry_price = finite_observation(entry_price)
    if entry_price is None or entry_price <= 0:
        _record_rejection(entry_info, "bad_entry_price")
        return
    # 避免重複開倉同檔股票，降低風險集中度
    for pos in portfolio.positions:
        if pos.stock_id == entry_info["stock_id"]:
            _record_rejection(entry_info, "dup_stock")
            return

    symbol = entry_info["stock_id"]
    direction = finite_observation(entry_info.get("direction"))
    if direction not in (-1, 1):
        _record_rejection(entry_info, "bad_direction")
        return
    direction = int(direction)
    problem = _invalid_entry(entry_info)
    if problem:
        _record_rejection(entry_info, problem)
        return
    decision_close = finite_observation(entry_info.get("decision_close"))
    if decision_close is None or decision_close <= 0:
        _record_rejection(entry_info, "invalid_decision_bar")
        return
    atr = float(entry_info["atr"])
    stop_mult = float(entry_info["stop_mult"])
    if direction == -1:
        schedule = portfolio.config.short_inventory
        session = schedule.get(entry_date) if isinstance(schedule, Mapping) else None
        borrow = session.get(entry_info["stock_id"]) if isinstance(session, Mapping) else None
        if type(borrow) is not int or borrow < 0:
            _record_rejection(entry_info, "short_inventory_unavailable")
            return
        if borrow < 1000:
            _record_rejection(entry_info, "short_inventory_insufficient")
            return
        rate = portfolio.config.short_margin_rate
        if type(rate) not in (float, int) or not _math.isfinite(rate) or rate < .90:
            _record_rejection(entry_info, "invalid_short_margin")
            return
    if entry_info.get("_at_band"):
        _record_rejection(entry_info, "opening_queue_unknown")
        return
    # Derive the protective stop from the opening. A pullback limit
    # can carry its own precommitted stop. Reject a gap through zero or
    # an invalid tick-aligned level instead of inventing a 5% distance.
    limit = None
    raw_stop = entry_price - direction * stop_mult * atr
    if portfolio.config.entry_mode == "T1_pullback_limit":
        limit = entry_price
        if "_limit_bar" not in entry_info:
            _record_rejection(entry_info, "invalid_limit_order")
            return
        raw_stop = entry_info.get("stop_price", raw_stop)
    if not _math.isfinite(raw_stop) or raw_stop <= 0:
        _record_rejection(entry_info, "bad_stop")
        return
    stop_price = _tick_align_stop(raw_stop, entry_price, direction, symbol)
    stop_distance = direction * (entry_price - stop_price)
    if not _math.isfinite(stop_price) or stop_price <= 0 or stop_distance <= 0:
        _record_rejection(entry_info, "bad_stop")
        return

    # 動態部位規模計算 (Dynamic Position Sizing)
    if portfolio.config.locks_open:
        shares = entry_info.get("locked_shares", 0)
        if direction == -1:
            # Borrow availability can reduce a precommitted short, never increase it.
            shares = min(shares, borrow // 1000 * 1000)
    else:
        try:
            from taiwan_strategy.risk.position_sizing import calc_portfolio_risk_budget_sizing
            sizing_atr = atr
            if limit is not None:
                sizing_atr = max(sizing_atr, stop_distance / stop_mult)
            shares, _ = calc_portfolio_risk_budget_sizing(
                total_equity=portfolio.total_equity,
                current_cash=portfolio.cash,
                entry_price=entry_price,
                atr=sizing_atr,
                confidence_score=entry_info["confidence"],
                stop_multiplier=stop_mult,
                risk_per_trade=config_risk_per_trade(portfolio),
                max_position_pct=portfolio.config.max_position_pct,
                min_cash_pct=0.20
            )
        except (ArithmeticError, ValueError, TypeError):
            # A sizing failure must not switch to an uncapped fallback allocation.
            _record_rejection(entry_info, "sizing_unavailable")
            return

        if entry_info.get("regime") == "caution":
            shares = int(shares * 0.5)

        # 微觀結構排隊佇列部分成交縮放 (Queue Depletion Partial Fill)
        # 2026-09-30 修復 (機構不變量 I-2: 嚴禁無條件補足手數):
        #   舊碼 shares = max(1, int(shares * fill_ratio)) 有兩個缺陷:
        #     1. int() 截斷為 0 時仍強行買 1 股。排隊消耗模型判定「今日
        #        幾乎吃不到單」時, 系統卻照樣建立部位 —— 這是在模擬一個
        #        模型已明確否決的成交。
        #     2. 1 股雖在台股 2020 起盤中零股合法, 但它與部位計算給出的
        #        目標量能差數百倍, 等於用一個雜訊單掩蓋「此訊號今日不可執行」。
        #   改為: 部分成交縮放到 0 就直接拒單, 記錄原因。
        if direction == -1:
            shares = min(shares, borrow) // 1000 * 1000
        fill_ratio = float(entry_info.get("fill_ratio", 1.0))
        if not 0 < fill_ratio <= 1:
            _record_rejection(entry_info, "bad_fill_ratio")
            return
        if fill_ratio < 1.0:
            _scaled = int(shares * fill_ratio)
            if _scaled <= 0:
                _record_rejection(entry_info, "partial_fill_below_1_share")
                return
            shares = _scaled
        if direction == -1:
            shares = shares // 1000 * 1000
            if not shares:
                _record_rejection(entry_info, "short_below_board_lot")
                return

    if shares <= 0:
        _record_rejection(entry_info, "shares_zero")
        return

    # 動態市場衝擊滑價 (Market Impact Slippage)
    entry_reference = entry_info.get("entry_reference", entry_price)
    if limit is not None:
        fill = _limit_execution(portfolio.config, entry_info, limit, stop_price, shares)
        decision = entry_info.get("_decision", {})
        decision.update(limit_price=limit, order_shares=shares, filled_shares=0,
                        fill_status=fill.fill_status, penetration_ticks=fill.penetration_ticks)
        if not fill.is_filled:
            _record_rejection(entry_info, {
                "UNFILLED_MISSED": "pullback_not_hit",
                "UNFILLED_TOUCH_ONLY": "pullback_not_penetrated",
                "UNFILLED_QUEUE_EXHAUSTED": "queue_not_depleted",
            }.get(fill.fill_status, fill.fill_status.lower()))
            return
        shares = fill.filled_shares
        entry_reference = entry_price = fill.fill_price
        if fill.exit_price is not None:
            entry_info["_stop_fill"] = fill.exit_price
    avg_turnover = entry_info.get("avg_turnover_20d", 0.0)
    entry_slippage = 0.0
    if portfolio.config.impact_scale is not None:
        entry_slippage = auction_slip(entry_info["risk"], shares * entry_price,
                                      portfolio.config.impact_scale, portfolio.config.slippage)
        entry_price *= 1 + direction * entry_slippage
    elif avg_turnover > 0:
        is_shock = entry_info.get("is_liquidity_shock", False)
        entry_slippage = calc_market_impact_slippage(
            order_value=shares * entry_price, 
            avg_turnover_20d=avg_turnover, 
            base_slippage=portfolio.config.slippage,
            is_liquidity_shock=is_shock
        )
        # 買入價格往上滑，放空價格往下滑
        entry_price = entry_price * (1 + entry_slippage) if direction == 1 else entry_price * (1 - entry_slippage)


    industry = entry_info["industry"]
    # 2026-10-01 修復 (硬風控上限可被檔位吸附繞過):
    #   檔位吸附若留到建 Position 時才做, 這裡的 20% 上限檢查用的是未吸附價,
    #   而實際建倉用的是 ceil 之後的價 -> shares * 入場價 會超出上限。
    #   實測最差案例: base=1005, 滑價 0.5% -> raw=1010.025, ceil=1015,
    #   shares=1980 -> 部位 2,009,700 元, 超出 2,000,000 上限達 9,700 元 (0.485%)。
    #   1000 元以上跳 5 元, 吸附誤差最大 5 元/股 -> 高價股部位超限最明顯。
    #   正確做法: 先吸附再檢查上限, 確保上限檢查與實際建倉用同一個價格。
    entry_price = _tick_align_tp(entry_price, entry_price, direction, symbol)
    if limit is not None:
        # Impact may consume price improvement. It cannot violate a limit.
        entry_price = min(entry_price, limit) if direction == 1 else max(entry_price, limit)
        entry_slippage = direction * (entry_price - entry_reference) / entry_reference
    if entry_price <= 0:
        _record_rejection(entry_info, "bad_entry_price")
        return

    max_pos_val = portfolio.total_equity * portfolio.config.max_position_pct
    if portfolio.config.locks_open and (entry_price > entry_info["reserve_price"]
            or shares * entry_price > max_pos_val
            or _opening_debit(portfolio.config, symbol, direction, shares * entry_price) > portfolio.cash):
        _record_rejection(entry_info, "outside_reserved_budget")
        return
    if not portfolio.config.locks_open and shares * entry_price > max_pos_val:
        shares = int(max_pos_val / entry_price)
        if direction == -1:
            shares = shares // 1000 * 1000
    if shares <= 0 or not portfolio.can_add_position(industry, shares * entry_price):
        _record_rejection(entry_info, "position_cap")
        return

    if direction == 1:
        buy_cost = shares * entry_price * (1 + portfolio.config.buy_fee)
        if not portfolio.config.locks_open and buy_cost > portfolio.cash:
            shares = int(portfolio.cash / (entry_price * (1 + portfolio.config.buy_fee)))
            if shares <= 0:
                _record_rejection(entry_info, "insufficient_cash")
                return
    else:
        from core.trading_constants import sell_tax_rate
        tax = (sell_tax_rate(code=entry_info["stock_id"]) if portfolio.config.sell_tax == .003
               else portfolio.config.sell_tax)
        sale_rate = portfolio.config.sell_fee + tax
        # Margin and costs post as separate cent-rounded transactions.
        if not portfolio.config.locks_open:
            affordable = int((portfolio.cash + .01) / (entry_price * (rate + sale_rate)))
            shares = min(shares, affordable // 1000 * 1000)
        if shares > 0:
            amount = _cash_amount(shares * entry_price)
            debit = _cash_amount(amount, rate) + _cash_amount(amount, portfolio.config.sell_fee, tax)
            if _cash_amount(debit) > portfolio.cash:
                shares = 0 if portfolio.config.locks_open else shares - 1000
        if shares <= 0:
            _record_rejection(entry_info, "insufficient_cash")
            return

    if entry_info["regime"] == "caution":
        # Halving each proposed quantity does not enforce the 50% gross
        # exposure rule across multiple names. Count shorts at absolute value
        # and use the exact fill and opening charges that the ledger will post.
        value = _cash_amount(shares * entry_price)
        costs = (_cash_amount(value, portfolio.config.buy_fee) if direction == 1
                 else _cash_amount(value, portfolio.config.sell_fee, tax))
        exposure = _cash_amount(sum(abs(p.current_value) for p in portfolio.positions) + value)
        if 2 * exposure > _cash_amount(portfolio.total_equity - costs):
            _record_rejection(entry_info, "regime_exposure_cap")
            return

    # 停利目標解耦 (Decouple TP from stop_mult to keep profit targets realistic)
    # 由 regime_params 讀取 TP_MULT（TP1=2.0×ATR / TP2=4.0×ATR），
    # 與紙上單 paper_trading._simulate_atr_exit_v5 一致，避免兩端硬編碼漂移。
    try:
        from taiwan_strategy.config.regime_params import REGIME_BASE
        _regime_key = entry_info.get("regime", "sideway")
        if _regime_key not in REGIME_BASE:
            _regime_key = "sideway"
        _tp_mults = REGIME_BASE.get(_regime_key, {}).get("TP_MULT", {"tp1": 2.0, "tp2": 4.0})
        tp1_mult = float(_tp_mults.get("tp1", 2.0))
        tp2_mult = float(_tp_mults.get("tp2", 4.0))
    except Exception:
        tp1_mult = 2.0
        tp2_mult = 4.0
    # [Step D] mid-long 賠率修復：對 mid/long 多方覆寫 TP 倍數（A/B）。
    #   None = 沿用 regime TP_MULT（不影響 short 週期與放空）。
    _is_mlong_long = entry_info.get("period", "mid") in ("mid", "long") and direction == 1
    if _is_mlong_long:
        if portfolio.config.override_midlong_tp1_mult is not None:
            tp1_mult = float(portfolio.config.override_midlong_tp1_mult)
        if portfolio.config.override_midlong_tp2_mult is not None:
            tp2_mult = float(portfolio.config.override_midlong_tp2_mult)
    # 停利目標（TP1/TP2）以 ATR 倍數計算；trailing 不在進場即預架於成本下方，
    # 交由 _check_exit 於「已創獲利」時再啟動（避免 08-19 診斷：未獲利提前砍倉，
    # 造成 Trailing 停損 82 筆、勝率僅 25%、淨損 -164k）。
    if atr > 0:
        # 2026-09-30: TP 亦須吸附法定檔位。停損已修而停利未修會造成
        #   同一持倉兩端口徑不一致, 且 TP1 會直接作為現金出入庫價。
        tp1 = _tick_align_tp(entry_price + direction * tp1_mult * atr,
                             entry_price, direction, symbol)
        tp2 = _tick_align_tp(entry_price + direction * tp2_mult * atr,
                             entry_price, direction, symbol)
    else:
        tp1 = tp2 = 0.0
    # 初始 trailing 停用（0 = 未啟動），硬停損 stop_price 仍正常運作
    trailing = 0.0

    period = entry_info.get("period", "mid")
    max_hold = entry_info.get("max_hold_days", 0)

    # 進場成交價已於上方 (施加滑價後、部位上限檢查前) 完成檔位吸附。
    #   為何必須在上限檢查之前 (這是實質缺陷, 不是潔癖):
    #     1. T1_open_slippage 與 calc_market_impact_slippage 都對 entry_price
    #        做乘法調整 (entry_price *= (1 ± slippage)), 結果幾乎必然落在檔位外。
    #     2. 這個價格會被寫進 trade_records.entry_price, 並在 paper_trading
    #        用它模擬出場成本 —— 等於把交易所不接受的價格當成真實成本基礎。
    #     3. 若吸附留到這裡才做, 20% 硬風控上限會用未吸附價檢查而漏判。
    pos = Position(
        stock_id=entry_info["stock_id"],
        entry_date=entry_date,
        entry_price=entry_price,
        shares=shares,
        entry_value=round(shares * entry_price, 2),
        stop_price=_tick_align_stop(stop_price, entry_price, direction, symbol),
        trailing_stop=trailing,
        position_sizing_mult=1.0,
        industry=industry,
        current_value=round(shares * entry_price, 2) if direction == 1 else -round(shares * entry_price, 2),
        direction=direction,
        max_hold_days=max_hold,
        peak_close=entry_price,
        tp1_price=tp1,
        tp1_executed=False,
        tp2_price=tp2,
        tp2_executed=False,
        period=period,
        atr=atr,
        _orig_shares=shares,
        entry_friction=round(shares * entry_price * (
            (portfolio.config.buy_fee + entry_slippage) if direction == 1
            else (portfolio.config.sell_fee + portfolio.config.sell_tax + entry_slippage)
        ), 2),
        entry_slippage_pct=entry_slippage,
        share_unit=entry_info.get("share_unit", 1),
        entry_reference=entry_reference,
        signal_date=str(entry_info.get("signal_date", "")),
        regime_at_entry=str(entry_info.get("regime", "") or ""),
    )
    # 記錄進場前一日收盤價（T 日收盤）供進場當日漲跌停判別（避免以 T+1 開盤價錯位判別跌停）
    pos._prev_close = decision_close
    pos._entry_mode = str(getattr(portfolio.config, "entry_mode", "T1_open"))
    portfolio.add_position(pos)
    if "_decision" in entry_info:
        entry_info["_decision"].update(reason="entered", entry_date=entry_date)
        if limit is not None or portfolio.config.locks_open:
            entry_info["_decision"]["filled_shares"] = shares
    portfolio.executed[symbol, entry_date, direction] += shares
    portfolio.entry_log.append(dict(stock_id=pos.stock_id, signal_date=pos.signal_date,
                                    entry_date=entry_date, shares=shares, basis=pos.entry_value,
                                    opening_value=_cash_amount(entry_reference * shares), entry_fee=pos._open_fee))


def _record_sale(portfolio, pos, qty, reference, day, reason, series, trades, *, kind="trigger", age=None):
    """Post TP1, ordinary and terminal legs through the same settlement path."""
    cfg, stock, side = portfolio.config, pos.stock_id, pos.direction
    key = stock, day, -side
    if cfg.locks_open and series is not None:
        capacity, _ = series.capacity(day, cfg, include_close=False)
        used = portfolio.executed[key]
        allowed = min(qty, max(0, capacity - used))
        if allowed < qty:
            portfolio.constraints.append(dict(
                stock_id=stock, signal_date=pos.signal_date, date=day, stage=kind,
                requested=qty, capacity=capacity, used=used, allowed=allowed, reason=reason,
            ))
            if kind == "trigger":
                # The trigger liquidates the position. Do not reset it on a
                # favorable move before the next tradable opening.
                pos.liquidation = "續掛出場 · " + reason if not pos.liquidation else pos.liquidation
            qty = allowed
    if qty <= 0:
        return 0
    price, in_price = reference, False
    if cfg.impact_scale is not None:
        price = _auction_sale(series, day, reference, qty, cfg, stock, side)
        in_price = True
    elif kind == "trigger":
        turnover, shock = series.liquidity(day, include_close=False)
        if turnover > 0:
            drag = calc_market_impact_slippage(qty * reference, turnover, cfg.slippage,
                                               is_liquidity_shock=shock)
            price = _tick_align_stop(reference * (1 - side * drag), pos.entry_price, side, stock)
            in_price = drag > 0
    elif kind == "terminal":
        price = _tick_align_stop(reference, pos.entry_price, side, stock)
    leg = portfolio.carve(pos, qty)
    net, ret, charges = portfolio.remove_position(leg, price, day, reason, slippage_applied=in_price)
    trades.append(Trade(
        stock_id=stock, entry_date=leg.entry_date, entry_price=leg.entry_price, exit_date=day,
        exit_price=price, shares=qty, direction=side, period=leg.period, industry=leg.industry,
        pnl_pct=round(ret * 100, 2), pnl_net=net, exit_reason=reason,
        hold_days=series.holding_sessions(leg.entry_date, day) if age is None else age,
        signal_date=leg.signal_date, regime_at_entry=leg.regime_at_entry, costs=charges,
        entry_reference=leg.entry_reference, exit_reference=reference, entry_costs=leg._open_fee,
        cash_slippage=not in_price,
    ))
    portfolio.executed[key] += qty
    return qty


def _target_basis(pos, target, day, opening, config):
    """A favorable opening gap is observable only for a previously open position."""
    if config.target_gap_policy == "cap" or day <= pos.entry_date:
        return target
    return max(opening, target) if pos.direction == 1 else min(opening, target)


def _close_trailing(pos, day_close, anchor, config):
    """Ratchet the protective level for tomorrow using today's observed close."""
    trailing_pct = 0.05 if pos.tp1_executed else 0.08
    if (pos.period in ("mid", "long") and pos.direction == 1
            and config.override_midlong_trailing_pct is not None):
        trailing_pct = float(config.override_midlong_trailing_pct)
    if pos.direction == 1:
        if day_close > pos.peak_close:
            pos.peak_close = day_close
        if pos.peak_close > anchor + (pos.atr * TRAIL_ACTIVATE_ATR):
            floor_trailing = _tick_align_stop(
                anchor * (1 + ROUND_TRIP_COST),
                anchor, pos.direction, pos.stock_id)
            new_trailing = _tick_align_stop(
                pos.peak_close * (1 - trailing_pct),
                anchor, pos.direction, pos.stock_id)
            new_trailing = max(new_trailing, floor_trailing)
            # 多頭移動停損只允許向上收緊（鎖利），絕不往下放寬
            if pos.trailing_stop == 0 or new_trailing > pos.trailing_stop:
                pos.trailing_stop = new_trailing
    else:
        if pos.peak_close == 0 or day_close < pos.peak_close:
            pos.peak_close = day_close
        if pos.peak_close != 0 and pos.peak_close < anchor - (pos.atr * TRAIL_ACTIVATE_ATR):
            ceil_trailing = _tick_align_stop(
                anchor * (1 - ROUND_TRIP_COST),
                anchor, pos.direction, pos.stock_id)
            new_trailing = _tick_align_stop(
                pos.peak_close * (1 + trailing_pct),
                anchor, pos.direction, pos.stock_id)
            new_trailing = min(new_trailing, ceil_trailing)
            # 空頭移動停損只允許向下收緊（鎖利），絕不往上放寬
            if pos.trailing_stop == 0 or new_trailing < pos.trailing_stop:
                pos.trailing_stop = new_trailing



def _check_exit(
    pos: Position,
    future_prices: pd.DataFrame | dict,
    config: BacktestConfig,
    portfolio: Optional["Portfolio"] = None,
    trades: Optional[List[Trade]] = None,
    current_date: Optional[str] = None,
    series: Optional[_DailyBars] = None,
) -> Tuple[Optional[float], Optional[str], Optional[str]]:
    """
    檢查單一持倉是否觸發出場條件。

    實現 5 項修復：
    1. max_hold_days 強制出場
    2. 動態 trailing stop（追蹤最高/最低收盤價）
    3. 漲跌停檢查（漲停無法賣出做多、跌停無法回補做空）
    4. TP1 部分停利（賣出 50% 部位，移動停損至成本價）
    5. TP2 全部停利出場

    前視偏差防護：傳入 current_date 時，僅保留 <= current_date 的價格資料，
    確保 peak_close / trailing_stop 只依賴「已發生」的價格，逐日累積而不讀取未來。
    未傳入 current_date（回測收尾的強制出場）時則使用全部未來資料。
    """
    # The event loop supplies exactly one observed row. Retain the
    # DataFrame interface for callers evaluating a multi-session path.
    anchor = pos.risk_anchor or pos.entry_price
    if isinstance(future_prices, dict):
        if current_date is None or future_prices["date"] != current_date:
            raise ValueError("Expected the current session's quote")
        rows = (future_prices,)
    else:
        if future_prices.empty:
            return None, None, None
        if current_date is not None:
            future_prices = future_prices[future_prices["date"] <= current_date]
        rows = future_prices.sort_values("date", kind="stable").to_dict("records")
    if current_date is not None:
        last_checked = getattr(pos, "_last_checked_date", None)
        if last_checked is not None and rows and rows[0]["date"] <= last_checked:
            rows = [row for row in rows if row["date"] > last_checked]
        if not rows:
            return None, None, None
        prev_close = float(getattr(pos, "_prev_close", anchor))
        day_count = int(getattr(pos, "_day_count", 0))
    else:
        prev_close = anchor
        day_count = 0

    for row in rows:
        _tp1_done_this_bar = False
        day_high = float(row.get("high", row.get("max", 0)))
        day_low = float(row.get("low", row.get("min", 0)))
        day_close = float(row["close"])
        day_open = float(row.get("open", day_close))
        if row["date"] > pos.entry_date:
            day_count += 1

        # The main loop screens locked queues using the dated market reference.
        # Direct path callers may only have the previous observed close.
        if day_high == day_low and at_band(
            row.get("reference_price", prev_close), row["date"], -pos.direction, pos.stock_id, day_open
        ):
            prev_close = day_close
            pos._prev_close, pos._day_count = prev_close, day_count
            pos._last_checked_date = row["date"]
            if row is rows[-1]:
                return None, None, None
            continue

        previous_trail = pos.trailing_stop
        stop, stop_label = active_stop(pos.direction, pos.stop_price, previous_trail)
        if (day_open - stop) * pos.direction <= 0:
            return round(day_open, 2), row["date"], stop_label + " (開盤跳空)"
        stop_hit = day_low <= stop if pos.direction == 1 else day_high >= stop

        if config.commit_open is False:
            _close_trailing(pos, day_close, anchor, config)

        _skip_same_bar_tp = (
            row["date"] == pos.entry_date
            and getattr(pos, "_entry_mode", "") == "T1_pullback_limit"
        )
        # Only resting orders strictly crossed at the open have an observable
        # sequence relative to the daily range. A touch can still be queued.
        resting = config.commit_open is not False and row["date"] > pos.entry_date
        first_open = resting and (day_open - pos.tp1_price) * pos.direction > 0
        final_open = resting and (day_open - pos.tp2_price) * pos.direction > 0
        lot = 1000 if (pos.direction == -1 or config.locks_open) else 1
        partial = pos.pending_tp1 or pos.shares // (2 * lot) * lot
        extreme = day_high if pos.direction == 1 else day_low
        if (not _skip_same_bar_tp and partial and (not pos.tp1_executed or pos.pending_tp1) and pos.tp1_price > 0
                and (extreme - pos.tp1_price) * pos.direction >= 0):
            if stop_hit and not first_open and stop_precedes_target(
                    config.intrabar_policy, day_open, stop, pos.tp1_price):
                return round(stop, 2), row["date"], stop_label + " (盤中碰撞優先)"
            first = _target_basis(pos, pos.tp1_price, row["date"], day_open, config)
            executed = 0
            if portfolio is not None and trades is not None:
                executed = _record_sale(portfolio, pos, partial, first, row["date"], "TP1 部分停利",
                                        series, trades, kind="partial", age=day_count)
            if executed:
                pos.pending_tp1 = partial - executed
                pos.tp1_executed = True
                pos.stop_price = _tick_align_stop(anchor, anchor, pos.direction, pos.stock_id)
                _tp1_done_this_bar = True
                if first_open:
                    # Opening TP1 can tighten the remaining stop immediately.
                    # Today's closing high-water mark is only usable tomorrow.
                    stop, stop_label = active_stop(pos.direction, pos.stop_price, previous_trail)
                    stop_hit = day_low <= stop if pos.direction == 1 else day_high >= stop
        if (not _skip_same_bar_tp and not pos.tp2_executed and pos.tp2_price > 0
                and (extreme - pos.tp2_price) * pos.direction >= 0):
            if stop_hit and not final_open and stop_precedes_target(
                    config.intrabar_policy, day_open, stop, pos.tp2_price):
                return round(stop, 2), row["date"], stop_label + " (盤中碰撞優先)"
            final_price = _target_basis(pos, pos.tp2_price, row["date"], day_open, config)
            return round(final_price, 2), row["date"], "TP2 停利出場"
        if stop_hit and (not _tp1_done_this_bar or first_open):
            return round(stop, 2), row["date"], stop_label

        if (
            config.stall_exit_enabled
            and pos.direction == 1
            and pos.period == "short"
            and day_count >= config.stall_exit_day
            and not pos.tp1_executed
        ):
            unreal_pct = (day_close - anchor) / anchor * 100
            if unreal_pct <= config.stall_exit_pnl_pct:
                return round(day_close, 2), row["date"], "停滯出場"

        if pos.max_hold_days > 0 and day_count >= pos.max_hold_days:
            return round(day_close, 2), row["date"], f"持有期滿 ({pos.max_hold_days}天)"

        # Close-derived levels only affect the following session. Use the
        # post-fill state when TP1 actually traded earlier today.
        if config.commit_open is not False:
            _close_trailing(pos, day_close, anchor, config)
        prev_close = day_close
        if current_date is not None:
            pos._last_checked_date = row["date"]
            pos._prev_close = prev_close
            pos._day_count = day_count

    if current_date is not None:
        return None, None, None

    last = rows[-1]
    return round(float(last["close"]), 2), last["date"], "到期出場"


def _compute_trade_metrics(trades: List[Trade], open_positions=()) -> Dict:
    """One result per completed position. Partial fills still move cash immediately."""
    from core.replay_attribution import distribution

    opened = {(p.stock_id, p.entry_date, p.signal_date) for p in open_positions}
    settled, days = collections.Counter(), {}
    realized = 0
    for trade in trades:
        key = trade.stock_id, trade.entry_date, trade.signal_date
        amount = round(trade.pnl_net * 100)
        realized += amount
        if key in opened:
            continue
        settled[key] += amount
        days[key] = max(days.get(key, 0), trade.hold_days)

    values = list(settled.values())
    summary = distribution(values)
    wins, losses = [x for x in values if x > 0], [-x for x in values if x < 0]

    def display(value, places):
        return None if value is None else round(float(value), places)

    return {
        "total_trades": len(values), "exit_count": len(trades),
        "win_count": summary["win_count"], "loss_count": summary["loss_count"], "flat_count": summary["flat_count"],
        "win_rate_pct": display(summary["win_rate_pct"], 1),
        "profit_factor": display(summary["profit_factor"], 2),
        "profit_loss_ratio": display(summary["profit_loss_ratio"], 2),
        "avg_win": round(sum(wins) / len(wins) / 100, 2) if wins else None,
        "avg_loss": round(sum(losses) / len(losses) / 100, 2) if losses else None,
        "avg_hold_days": round(sum(days.values()) / len(days), 1) if days else None,
        "total_pnl": realized / 100, "settled_pnl": sum(values) / 100,
    }


def config_risk_per_trade(portfolio: Portfolio) -> float:
    """取得 portfolio 的 risk_per_trade"""
    return portfolio.config.risk_per_trade
