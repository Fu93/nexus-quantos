import math
import logging
import sqlite3
import pandas as pd
import numpy as np
from datetime import datetime
from typing import List, Dict, Any, Optional

logger = logging.getLogger(__name__)

from taiwan_strategy.db.store import append_trade, get_connection, update_trade_exit
from taiwan_strategy.config import get_settings
from taiwan_strategy.config.regime_params import REGIME_BASE
from taiwan_strategy.config.feature_flags import FEATURE_FLAGS
from core.data_loader import get_price_cached
from core.trading_calendar import next_trading_day
from core.trading_constants import (
    STATUTORY_COMMISSION_RATE,
    SWING_TAX_RATE,
    DEFAULT_BROKER_DISCOUNT,
    MAX_SINGLE_POSITION_PCT,
    sell_tax_rate,
    commission_rate,
)

# 法定交易摩擦成本 (保留 alias 以相容外部呼叫，內部動態調用 SSOT)
PAPER_BUY_FEE = STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT
PAPER_SELL_FEE = STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT
PAPER_SELL_TAX = SWING_TAX_RATE


def _days_since_entry(entry_date: Any, as_of_dt: datetime) -> Optional[int]:
    """Holding period in days, or None when the ledger's date cannot be parsed.

    None means "age unknown": the position is still evaluated (the historical
    behaviour) but the corrupt row is logged. The old bare `except: pass` made
    a malformed date indistinguishable from ``days_passed == 0``.
    """
    try:
        return (as_of_dt - datetime.strptime(str(entry_date), "%Y-%m-%d")).days
    except (TypeError, ValueError) as exc:
        logger.warning(
            "update_paper_trade_exits: unparseable entry_date %r (%s) — "
            "holding period unknown, position still evaluated", entry_date, exc
        )
        return None


def _finite_positive(value: Any) -> Optional[float]:
    """Return a finite positive sizing input, or None when it is unavailable/invalid."""
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0.0 else None


def _finite_non_negative(value: Any) -> Optional[float]:
    """Return a finite non-negative ledger value, or None when it is corrupt."""
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0.0 else None


# 2026-09-30 (孤狼復活): 台股法定跳動檔位吸附。
#   停損/停利價若不吸附到合法檔位, 送到交易所會被拒單; 而模擬引擎照
#   非法價比對 K 棒高低點, 等於模擬了一個現實中不存在的成交。
#   方向感知: 停損向下吸附 (多頭 floor / 空頭 ceil), 停利向上吸附
#   (多頭 ceil / 空頭 floor) —— 都採「不早於理論值」的保守取向。
def _snap_stop(entry_price, direction, mult, atr, stock_id=""):
    from core.tick_mesh import ceil_to_tick, floor_to_tick, tw_tick_flags
    raw = entry_price - direction * mult * atr
    adjust = floor_to_tick if direction > 0 else ceil_to_tick
    return adjust(raw, **tw_tick_flags(stock_id)) if raw > 0 else raw


def _snap_tp(entry_price, direction, mult, atr, stock_id=""):
    from core.tick_mesh import ceil_to_tick, floor_to_tick, tw_tick_flags
    raw = entry_price + direction * mult * atr
    adjust = ceil_to_tick if direction > 0 else floor_to_tick
    return adjust(raw, **tw_tick_flags(stock_id)) if raw > 0 else raw


def _snap_price(price, direction, stock_id=""):
    from core.tick_mesh import ceil_to_tick, floor_to_tick, tw_tick_flags
    adjust = ceil_to_tick if direction > 0 else floor_to_tick
    return adjust(price, **tw_tick_flags(stock_id)) if price > 0 else price


def _resolve_stop_params(period: str, regime_at_entry: str, max_hold: int, direction: int = 1):
    regime_key = regime_at_entry if regime_at_entry in REGIME_BASE else "sideway"
    base = REGIME_BASE[regime_key]
    period_key = period if period in ("short", "mid", "long") else "short"
    stop = base["ATR_STOP_MULTIPLIER"].get(period_key, 2.0)
    # 放空方向（direction=-1）：採用空頭專用持有期（3~5 日），
    # 依 A/B 回測空頭 alpha 集中於短持有期，獨立於週期 MAX_HOLD_DAYS。
    if int(direction) == -1:
        hold = int(base.get("SHORT_DIR_MAX_HOLD_DAYS", 5))
    else:
        hold = base["MAX_HOLD_DAYS"].get(period_key, 30)
    if pd.notna(max_hold):
        hold = int(max_hold)
    return stop, hold

def _net_pnl_pct_with_fees(
    stock_id: str, entry_p: float, exit_p: float, qty: int, direction: int
) -> float:
    """含「每筆低消」的淨報酬率（%，以進場名目為分母）。

    2026-10-21 (P4): 低消 20 元是每筆而非每股；必須用實際股數計費，
    不能以 `費率 × 價格` 的百分比模型近似（小額單會嚴重高估淨報酬）。
    """
    from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost

    entry_cost = _calculate_trade_cost(stock_id, entry_p, qty, is_sell=(direction != 1))
    exit_cost = _calculate_trade_cost(stock_id, exit_p, qty, is_sell=(direction == 1))
    gross = (exit_p - entry_p) * qty if direction == 1 else (entry_p - exit_p) * qty
    return (gross - entry_cost - exit_cost) / (entry_p * qty) * 100.0


def _size_paper_position(
    *,
    account_equity: float,
    current_invested_capital: float,
    entry_price: float,
    stop_price: float,
    stock_id: str,
    risk_pct: float = 0.005,
    is_short: bool = False,
    max_position_pct: float = MAX_SINGLE_POSITION_PCT,
    cash_limit: Optional[float] = None,
    quantity_limit: Optional[int] = None,
    slippage_per_share: float = 0.,
) -> tuple[int, float, str]:
    """0.5% 風險預算的部位規模，來回成本用帳本同一套模型內生化。

    2026-10-26 量測（資金 1,000,000 / 預算 5,000）：修復前只按價格距離定倉，停損
    出場的實際損失含手續費與證交稅後是預算的 1.054x–1.158x（2891 5,316.2、
    2881 5,517.2、2002 5,787.8、00632R 5,465.1）—— 宣稱硬風險 0.5%，每筆都超。
    現在兩段：
      1. RiskBudgetEngine 以 include_friction 計入進出場費率，稅率取標的實際值
         （ETF 0.1% / 個股 0.3%，與 `_calculate_trade_cost` 同一來源）；
      2. 每筆低消 20 元是固定金額，不在引擎的百分比模型內，所以用
         `_calculate_trade_cost`（帳本同一函式）回推可容納股數。
    回傳 (shares, risk_at_stop, reason)；shares == 0 時 reason 說明原因。
    """
    from core.risk_budget import RiskBudgetEngine, PortfolioRiskBudgetGuard
    from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost

    if (not all(type(v) in (float, int) and math.isfinite(v) for v in (
            account_equity, current_invested_capital, entry_price, stop_price, risk_pct, max_position_pct,
            slippage_per_share))
            or min(account_equity, entry_price, stop_price, risk_pct, max_position_pct) <= 0
            or risk_pct > .01 or max_position_pct > MAX_SINGLE_POSITION_PCT
            or current_invested_capital < 0 or slippage_per_share < 0
            or (stop_price <= entry_price if is_short else stop_price >= entry_price)
            or (quantity_limit is not None and (type(quantity_limit) is not int or quantity_limit < 1))
            or (cash_limit is not None and _finite_positive(cash_limit) is None)):
        return 0, 0., "INVALID_PAPER_BUDGET"

    pos = RiskBudgetEngine.calculate_position(
        capital=account_equity,
        entry_price=entry_price,
        stop_price=stop_price,
        risk_pct=risk_pct,
        max_position_pct=max_position_pct,
        allow_odd_lot=(not is_short),
        include_friction=True,
        tax_rate=sell_tax_rate(code=stock_id),
        is_short=is_short,
    )
    if pos.is_blocked or pos.shares <= 0:
        return 0, 0.0, pos.block_reason or "SIZING_BLOCKED"

    # 50% 帳戶總部位曝險防禦守衛
    exp = PortfolioRiskBudgetGuard.evaluate_new_entry(
        account_equity=account_equity,
        current_invested_capital=current_invested_capital,
        target_shares=pos.shares,
        entry_price=entry_price,
    )
    if not exp.allowed or exp.adjusted_shares <= 0:
        return 0, 0.0, exp.reason or "EXPOSURE_BLOCKED"

    def _risk_at_stop(shares: int) -> float:
        stop_diff = abs(entry_price - stop_price) + slippage_per_share
        if is_short:
            return (
                shares * stop_diff
                + _calculate_trade_cost(stock_id, entry_price, shares, is_sell=True)
                + _calculate_trade_cost(stock_id, stop_price, shares, is_sell=False)
            )
        return (
            shares * stop_diff
            + _calculate_trade_cost(stock_id, entry_price, shares, is_sell=False)
            + _calculate_trade_cost(stock_id, stop_price, shares, is_sell=True)
        )

    # Search in legal trading units. Both the cash and stop cost functions
    # are monotone, including when the minimum commission starts to bind.
    unit = 1000 if is_short else 1
    cap = exp.adjusted_shares if quantity_limit is None else min(exp.adjusted_shares, quantity_limit)
    low, high = 0, int(cap) // unit
    budget = account_equity * risk_pct
    while low < high:
        mid = (low + high + 1) // 2
        shares = mid * unit
        cost = shares * entry_price + _calculate_trade_cost(stock_id, entry_price, shares, is_sell=is_short)
        if _risk_at_stop(shares) <= budget and (cash_limit is None or cost <= float(cash_limit)):
            low = mid
        else:
            high = mid - 1
    shares = low * unit
    if not shares:
        return 0, 0., "RISK_OR_CASH_BUDGET_EXHAUSTED_BY_COSTS"
    return shares, _risk_at_stop(shares), ""


def _get_period_of(sig: Dict[str, Any]) -> str:
    # 與出場端 update_paper_trade_exits 的判定順序一致：long → mid → short，
    # 避免同時觸發多個週期時進場/出場使用不同參數（停損倍數、持有天數錯位）。
    # 2026-10-10 (bugfix): NULL 值 `!= 0` 恆為 True，會把無訊號列誤判為 long。
    for p in ["long", "mid", "short"]:
        if (sig.get(p, 0) or 0) != 0:
            return p
    return "short"


def _resolve_signal_direction(sig) -> int:
    """Use one direction rule for entry and exit; any short leg takes precedence.

    2026-10-10 (bugfix): 出場端傳入的是 sqlite3.Row（無 .get 方法），
    舊碼直接 AttributeError 中斷整輪 nightly 更新；且 NULL 方向欄必須視為 0。
    本函數同時接受 dict 與 sqlite3.Row。
    """
    def _v(key):
        try:
            raw = sig[key]
        except (KeyError, IndexError, TypeError):
            return 0.0
        try:
            return float(raw or 0)
        except (TypeError, ValueError):
            return 0.0
    return -1 if any(_v(period) < 0 for period in ("short", "mid", "long")) else 1

def _paper_capacity(conn, session, *, exclude_id=None):
    """Read one session's balance and all outstanding reservations together."""
    from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost

    try:
        balance = conn.execute("SELECT total_equity, cash FROM portfolio_equity WHERE date=?", (session,)).fetchone()
        if not balance or _finite_positive(balance[0]) is None or _finite_non_negative(balance[1]) is None:
            logger.warning("Paper sizing blocked: no valid balance for %s", session)
            return None
        equity, cash = map(float, balance)
        positions = conn.execute(
            """SELECT id, stock_id, position_value, entry_price, quantity, short, mid, long, date
               FROM trade_records WHERE exit_price IS NULL""",
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if not any(text in str(exc).lower() for text in ("no such table", "no such column")):
            raise
        logger.error("Paper sizing blocked: incomplete account schema (%s)", exc)
        return None
    invested = 0.
    for order, code, value, fill, quantity, short, mid, long, trade_day in positions:
        if order == exclude_id:
            continue
        if type(value) not in (int, float) or _finite_positive(value) is None or not code:
            logger.warning("Paper sizing blocked: invalid exposure at trade %s", order)
            return None
        invested += value
        if fill is None or not trade_day or trade_day > session:
            if not isinstance(quantity, int) or quantity < 1:
                return None
            selling = _resolve_signal_direction(dict(short=short, mid=mid, long=long)) < 0
            cash -= value + _calculate_trade_cost(code, value / quantity, quantity, is_sell=selling)
    return equity, invested, max(0., min(cash, equity - invested))


def sync_signals_to_paper_trades(signals: List[Dict[str, Any]], as_of_date: str, regime: str = "sideway"):
    """
    將今日掃描產生的訊號轉換為虛擬訂單寫入 strategy.db
    """
    if not signals:
        return 0

    from core.trading_calendar import is_trading_day
    from taiwan_strategy.risk.portfolio_accounting import _calculate_trade_cost

    signal_date = datetime.strptime(as_of_date, "%Y-%m-%d").date()
    if signal_date.isoformat() != as_of_date or not is_trading_day(signal_date):
        raise ValueError("INVALID_SIGNAL_SESSION")
    next_day = next_trading_day(signal_date)
    if next_day <= signal_date or not is_trading_day(next_day):
        raise ValueError("INVALID_ENTRY_SESSION")
    entry_date = next_day.isoformat()

    inserted_count = 0
    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        capacity = _paper_capacity(conn, as_of_date)
        if capacity is None:
            return 0
        account_equity, current_invested_capital, available_cash = capacity
        sorted_signals = sorted(
            signals, key=lambda sw: (
                _finite_non_negative(sw.get("confidence_effective", sw.get("confidence"))) or 0.,
                _finite_non_negative(sw.get("fund_score")) or 0.,
            ), reverse=True,
        )

        for sig_wrapper in sorted_signals:
            sig = sig_wrapper.get("signal_details", {})
            # Only consider actionable signals
            # 2026-10-10 (bugfix): NULL 方向欄 `== 0` 為 False，會把無訊號列
            # 誤寫成交易。統一視 NULL 為 0。
            if not isinstance(sig, dict):
                continue
            flags = [sig.get(key) for key in ("short", "mid", "long") if sig.get(key) is not None]
            if any(type(v) not in (float, int) or not math.isfinite(v) for v in flags) or not any(flags):
                continue

            stock_id = sig_wrapper.get("stock_id")
            if not isinstance(stock_id, str) or not stock_id.strip() or stock_id != stock_id.strip():
                continue

            # 規則一：若該股已有「未平倉」部位（含已進場持有中、或 T+1 待進場），
            # 不再重複進場，避免同一檔股票逐日累積多筆部位（2332 曾累積 7 筆）。
            existing_open = conn.execute(
                "SELECT id FROM trade_records WHERE stock_id = ? AND exit_price IS NULL LIMIT 1",
                (stock_id,)
            ).fetchone()
            if existing_open:
                continue

            # 規則二：避免同一天重複寫入（以 T+1 進場日為準）
            existing = conn.execute(
                "SELECT id FROM trade_records WHERE stock_id = ? AND date = ?", 
                (stock_id, entry_date)
            ).fetchone()
            
            if existing:
                continue

            period = _get_period_of(sig)
            # 判定方向：放空（任一週期為負值）→ -1，否則多頭 → 1
            dirn = _resolve_signal_direction(sig)
            # 傳入 None 以套用 regime_params 的規則值（MAX_HOLD_DAYS / ATR_STOP_MULTIPLIER），
            # 避免異常覆寫成固定 30 天，確保紙上單與回測規則一致。
            base_stop_mult, max_hold = _resolve_stop_params(period, regime, None, direction=dirn)

            # Volatility cluster offset is not easily available here, we'll use base for now,
            # or try to extract from sig if available
            atr_percentile = sig.get("atr_percentile")
            vol_offset = 0.0
            if atr_percentile is not None:
                if _finite_non_negative(atr_percentile) is None or float(atr_percentile) > 100:
                    continue
                atr_percentile = float(atr_percentile)
                if atr_percentile > 80: vol_offset = -0.5
                elif atr_percentile < 20: vol_offset = 0.5
            final_stop_mult = round(base_stop_mult + vol_offset, 2)

            # 缺價格、ATR、停損距離或帳戶權益時不得估造數值進行部位計算。
            # 使用 signal close（T 日決策價）作 sizing 基準，保留 T+1 真實成交價稍後填入。
            ref_p = _finite_positive(sig.get("close"))
            if ref_p is None:
                ref_p = _finite_positive(sig_wrapper.get("close"))
            atr_v = _finite_positive(sig.get("atr_at_entry"))
            if ref_p is None or atr_v is None:
                logger.warning(
                    "Paper sizing skipped %s: missing/invalid %s",
                    stock_id,
                    "price" if ref_p is None else "ATR",
                )
                continue

            if not math.isfinite(float(final_stop_mult)) or final_stop_mult <= 0.0:
                logger.warning("Paper sizing skipped %s: invalid stop multiplier %r", stock_id, final_stop_mult)
                continue
            stop_dist = final_stop_mult * atr_v
            if not math.isfinite(stop_dist) or stop_dist <= 0.0:
                logger.warning("Paper sizing skipped %s: invalid stop distance %r", stock_id, stop_dist)
                continue
            st_p = _snap_stop(ref_p, dirn, final_stop_mult, atr_v, stock_id)
            if not math.isfinite(st_p) or st_p <= 0.0 or math.isclose(st_p, ref_p):
                logger.warning("Paper sizing skipped %s: invalid stop price %r", stock_id, st_p)
                continue

            # 含成本 0.5% 風險預算部位（費率 + 每筆低消，ETF 稅率自動判定）。
            # 只攔截已知的無效輸入；計算器或帳務程式的其他例外不吞掉，避免假成功。
            calc_shares, calc_risk_b, _size_reason = _size_paper_position(
                account_equity=account_equity,
                current_invested_capital=current_invested_capital,
                entry_price=ref_p,
                stop_price=st_p,
                stock_id=stock_id,
                risk_pct=0.005,
                cash_limit=available_cash,
                is_short=(dirn < 0),
            )
            if calc_shares <= 0:
                logger.info("Paper sizing blocked %s: %s", stock_id, _size_reason)
                continue

            calc_pos_val = round(calc_shares * ref_p, 2)
            calc_risk_b = round(calc_risk_b, 2)

            # T+1 進場價在 T+1 當日才可知，此處先留空，由 update_paper_trade_exits 補上
            record_data = {
                "date": entry_date,
                "stock_id": stock_id,
                "name": sig_wrapper.get("stock_name", ""),
                "industry": sig_wrapper.get("industry", ""),
                "fund_score": sig_wrapper.get("fund_score"),
                "confidence": sig_wrapper.get("confidence"),
                "confidence_effective": sig_wrapper.get("confidence_effective"),
                "short": sig.get("short", 0),
                "mid": sig.get("mid", 0),
                "long": sig.get("long", 0),
                "entry_price": None,
                "quantity": calc_shares,
                "position_value": calc_pos_val,
                "risk_budget": calc_risk_b,
                "atr_at_entry": atr_v,
                "stop_multiplier": final_stop_mult,
                "max_hold_days": max_hold,
                "valuation_position": sig.get("valuation_position"),
                "weekly_trend_at_entry": sig.get("weekly_trend"),
                "concentration_warning": 1 if sig_wrapper.get("concentration_warning") else 0,
                "regime_at_entry": regime,
                "exit_date": None,
                "exit_price": None,
                "pnl_pct": None,
                "exit_reason": None,
                "lgbm_conf": sig_wrapper.get("lgbm_confidence"),
                "xgb_conf": sig_wrapper.get("xgb_confidence"),
                "lz_pred": sig_wrapper.get("lz_prediction"),
            }
            append_trade(conn, record_data)
            available_cash -= calc_pos_val + _calculate_trade_cost(stock_id, ref_p, calc_shares, is_sell=dirn < 0)
            current_invested_capital += calc_pos_val
            inserted_count += 1

    return inserted_count


def _simulate_atr_exit_v5(stock_id, entry_date, entry_price, direction, atr_at_entry, stop_mult, max_hold,
                          period=None, regime_at_entry=None, as_of_date=None):
    if pd.isna(stop_mult) or stop_mult is None:
        stop_mult, max_hold = _resolve_stop_params(period, regime_at_entry, max_hold, direction=direction)
    
    if pd.isna(atr_at_entry) or atr_at_entry <= 0:
        return None, None, "無ATR值,無法出場"
        
    price_df = get_price_cached(str(stock_id), offline=True)
    if price_df is None or len(price_df) < 1:
        return None, None, None

    # 正規化欄位：離線 parquet 資料源儲存 high/low，統一對映為 max/min
    # 避免 row["max"]/row["min"] 拋出 KeyError 'max'（parquet 未做重命名的差異）
    if "max" not in price_df.columns and "high" in price_df.columns:
        price_df = price_df.rename(columns={"high": "max", "low": "min"})
    if "max" not in price_df.columns or "min" not in price_df.columns:
        return None, None, None

    # 確保 date 是字串來比對
    price_df["date_str"] = price_df["date"].astype(str)
    if as_of_date:
        # 僅保留 entry_date 到 as_of_date 之間的價格，避免未來數據洩漏 (look-ahead leak)
        price_df = price_df[(price_df["date_str"] >= entry_date) & (price_df["date_str"] <= as_of_date)]
    else:
        price_df = price_df[price_df["date_str"] >= entry_date]
    price_df = price_df.sort_values("date").reset_index(drop=True)
    if len(price_df) < 1:
        return None, None, None
        
    max_hold = int(max_hold) if pd.notna(max_hold) else 30

    # 由 regime_params 讀取停利目標倍數（TP1=2.0×ATR / TP2=4.0×ATR），
    # 與回測引擎 engine.py 一致，避免兩端硬編碼漂移。
    _regime_key = regime_at_entry if regime_at_entry in REGIME_BASE else "sideway"
    _tp_mults = REGIME_BASE.get(_regime_key, {}).get("TP_MULT", {"tp1": 2.0, "tp2": 4.0})
    tp1_mult = float(_tp_mults.get("tp1", 2.0))
    tp2_mult = float(_tp_mults.get("tp2", 4.0))
    # [Step D] mid-long 賠率修復：與引擎 engine.py BacktestConfig 覆寫同步。
    #   對 mid/long 多方套用 TP1=1.5×ATR / TP2=3×ATR（A/B 勝出，止血 -68.5k→-32.9k）。
    #   僅作用於 period in (mid, long) 且 direction==1，不影響 short 週期與放空。
    #   由 BacktestConfig 預設值讀取，與引擎一致，避免兩端硬編碼漂移。
    if period in ("mid", "long") and direction == 1:
        from taiwan_strategy.backtest.engine import BacktestConfig as _BTC
        _bt_defaults = _BTC.__dataclass_fields__
        _tp1_cfg = _bt_defaults["override_midlong_tp1_mult"].default
        _tp2_cfg = _bt_defaults["override_midlong_tp2_mult"].default
        tp1_mult = _tp1_cfg if _tp1_cfg is not None else tp1_mult
        tp2_mult = _tp2_cfg if _tp2_cfg is not None else tp2_mult

    if not FEATURE_FLAGS.get("partial_take_profit", False):
        # 2026-09-30 (孤狼復活): 停損/停利價必須吸附到台股法定跳動檔位。
        #   原本直接用 `entry_price ± mult * atr` 的原始浮點值, 例如
        #   2330 進場 2575、atr=62.5、mult=3 → 2387.5, 而 1000 元以上
        #   個股的最小跳動是 5 元, 2387.5 落在 2385 與 2390 之間 ——
        #   交易所會拒單。回測模擬時卻照著這個非法價比對 K 棒高低點,
        #   等於模擬了一個現實中不存在的成交。
        #   停損向下吸附 (多頭 floor / 空頭 ceil): 寧可讓停損位比理論值
        #   略遠, 也不讓它因取位而更早觸發。
        _raw_stop = entry_price - direction * stop_mult * atr_at_entry
        _raw_tp = entry_price + direction * tp2_mult * atr_at_entry
        try:
            from core.tick_mesh import floor_to_tick, ceil_to_tick
            stop_price = (floor_to_tick(_raw_stop) if direction >= 1
                          else ceil_to_tick(_raw_stop)) if _raw_stop > 0 \
                else round(_raw_stop, 2)
            tp_price = (ceil_to_tick(_raw_tp) if direction >= 1
                        else floor_to_tick(_raw_tp)) if _raw_tp > 0 \
                else round(_raw_tp, 2)
        except Exception:
            stop_price = round(_raw_stop, 2)
            tp_price = round(_raw_tp, 2)
        for i, row in price_df.iterrows():
            day_high, day_low, day_close = float(row["max"]), float(row["min"]), float(row["close"])
            day_open = float(row.get("open", day_close))
            if i == 0:
                # 進場當根 K 棒：嚴禁日內穿倉止損豁免 (No Intrabar Stop Loss Immunity)
                if direction == 1:
                    sl_hit = day_low <= stop_price
                    tp_hit = day_high >= tp_price
                    if sl_hit:
                        actual_sl = min(day_open, stop_price) if day_open <= stop_price else stop_price
                        return round(actual_sl, 2), row["date_str"][:10], "停損觸發"
                else:
                    sl_hit = day_high >= stop_price
                    tp_hit = day_low <= tp_price
                    if sl_hit:
                        actual_sl = max(day_open, stop_price) if day_open >= stop_price else stop_price
                        return round(actual_sl, 2), row["date_str"][:10], "停損觸發"
                continue
            if direction == 1:
                actual_sl = min(day_open, stop_price) if day_open <= stop_price else stop_price
                is_sl = day_low <= stop_price
                is_tp = day_high >= tp_price
                if is_sl and is_tp:
                    if day_close < day_open or abs(day_open - stop_price) <= abs(day_open - tp_price):
                        return round(actual_sl, 2), row["date_str"][:10], "停損觸發"
                    else:
                        return round(tp_price, 2), row["date_str"][:10], "停利觸發"
                elif is_sl:
                    return round(actual_sl, 2), row["date_str"][:10], "停損觸發"
                elif is_tp:
                    return round(tp_price, 2), row["date_str"][:10], "停利觸發"
            else:
                actual_sl = max(day_open, stop_price) if day_open >= stop_price else stop_price
                is_sl = day_high >= stop_price
                is_tp = day_low <= tp_price
                if is_sl and is_tp:
                    if day_close > day_open or abs(day_open - stop_price) <= abs(day_open - tp_price):
                        return round(actual_sl, 2), row["date_str"][:10], "停損觸發"
                    else:
                        return round(tp_price, 2), row["date_str"][:10], "停利觸發"
                elif is_sl:
                    return round(actual_sl, 2), row["date_str"][:10], "停損觸發"
                elif is_tp:
                    return round(tp_price, 2), row["date_str"][:10], "停利觸發"
            if i >= max_hold: return round(float(day_close), 2), row["date_str"][:10], "時間出場"
        if len(price_df) >= max_hold:
            last = price_df.iloc[-1]
            return round(float(last["close"]), 2), last["date_str"][:10], "時間出場"
        return None, None, None

    # TP1 分批出場邏輯 (解耦 TP 與 stop_mult)
    # 2026-09-30: 同上, 三個價位都必須吸附到法定跳動檔位。
    #   進場價本身也吸附: 它來自 DB 的 trade_records.entry_price,
    #   舊資料可能是 slippage 未吸附的價格, 保本停損會跟著非法。
    entry_price = _snap_price(entry_price, direction)
    stop_price = _snap_stop(entry_price, direction, stop_mult, atr_at_entry)
    tp1_price = _snap_tp(entry_price, direction, tp1_mult, atr_at_entry)
    tp2_price = _snap_tp(entry_price, direction, tp2_mult, atr_at_entry)
    tp1_hit = False
    leg1_price, leg1_date = None, None
    for i, row in price_df.iterrows():
        day_high, day_low, day_close = float(row["max"]), float(row["min"]), float(row["close"])
        day_open = float(row.get("open", day_close))
        if i == 0:
            # 進場當根 K 棒：嚴禁日內穿倉止損豁免 (No Intrabar Stop Loss Immunity)
            if direction == 1:
                sl_hit = day_low <= stop_price
                tp_hit = day_high >= tp1_price
                if sl_hit:
                    actual_sl = min(day_open, stop_price) if day_open <= stop_price else stop_price
                    return round(actual_sl, 2), row["date_str"][:10], "全額停損觸發(未達TP1)"
                elif tp_hit:
                    tp1_hit, leg1_price, leg1_date, stop_price = True, tp1_price, row["date_str"][:10], entry_price
            else:
                sl_hit = day_high >= stop_price
                tp_hit = day_low <= tp1_price
                if sl_hit:
                    actual_sl = max(day_open, stop_price) if day_open >= stop_price else stop_price
                    return round(actual_sl, 2), row["date_str"][:10], "全額停損觸發(未達TP1)"
                elif tp_hit:
                    tp1_hit, leg1_price, leg1_date, stop_price = True, tp1_price, row["date_str"][:10], entry_price
            continue
        if not tp1_hit:
            if direction == 1:
                actual_sl = min(day_open, stop_price) if day_open <= stop_price else stop_price
                is_sl = day_low <= stop_price
                is_tp = day_high >= tp1_price
                if is_sl and is_tp:
                    # 碰撞保守裁決：陰線或開盤離停損較近者優先停損
                    if day_close < day_open or abs(day_open - stop_price) <= abs(day_open - tp1_price):
                        return round(actual_sl, 2), row["date_str"][:10], "全額停損觸發(未達TP1)"
                    else:
                        tp1_hit, leg1_price, leg1_date, stop_price = True, tp1_price, row["date_str"][:10], entry_price
                elif is_sl:
                    return round(actual_sl, 2), row["date_str"][:10], "全額停損觸發(未達TP1)"
                elif is_tp:
                    tp1_hit, leg1_price, leg1_date, stop_price = True, tp1_price, row["date_str"][:10], entry_price
            else:
                actual_sl = max(day_open, stop_price) if day_open >= stop_price else stop_price
                is_sl = day_high >= stop_price
                is_tp = day_low <= tp1_price
                if is_sl and is_tp:
                    if day_close > day_open or abs(day_open - stop_price) <= abs(day_open - tp1_price):
                        return round(actual_sl, 2), row["date_str"][:10], "全額停損觸發(未達TP1)"
                    else:
                        tp1_hit, leg1_price, leg1_date, stop_price = True, tp1_price, row["date_str"][:10], entry_price
                elif is_sl:
                    return round(actual_sl, 2), row["date_str"][:10], "全額停損觸發(未達TP1)"
                elif is_tp:
                    tp1_hit, leg1_price, leg1_date, stop_price = True, tp1_price, row["date_str"][:10], entry_price
            if i >= max_hold:
                return round(float(day_close), 2), row["date_str"][:10], "時間出場(未達TP1)"
        else:
            if direction == 1:
                actual_sl = min(day_open, stop_price) if day_open <= stop_price else stop_price
                is_sl = day_low <= stop_price
                is_tp = day_high >= tp2_price
                if is_sl and is_tp:
                    # 碰撞保護：若同一根 K 棒同時觸及保本停損與 TP2，落實保守裁決
                    if day_close < day_open or abs(day_open - stop_price) <= abs(day_open - tp2_price):
                        return round((leg1_price + actual_sl) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘保本出場"
                    else:
                        return round((leg1_price + tp2_price) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘TP2利"
                elif is_sl:
                    return round((leg1_price + actual_sl) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘保本出場"
                elif is_tp:
                    return round((leg1_price + tp2_price) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘TP2利"
            else:
                actual_sl = max(day_open, stop_price) if day_open >= stop_price else stop_price
                is_sl = day_high >= stop_price
                is_tp = day_low <= tp2_price
                if is_sl and is_tp:
                    if day_close > day_open or abs(day_open - stop_price) <= abs(day_open - tp2_price):
                        return round((leg1_price + actual_sl) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘保本出場"
                    else:
                        return round((leg1_price + tp2_price) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘TP2利"
                elif is_sl:
                    return round((leg1_price + actual_sl) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘保本出場"
                elif is_tp:
                    return round((leg1_price + tp2_price) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘TP2利"
            if i >= max_hold:
                return round((leg1_price + float(day_close)) / 2, 2), row["date_str"][:10], f"TP1利({leg1_date}) + 剩餘時間出場"
    
    last = price_df.iloc[-1]
    # 未達 max_hold 且未觸發停利/停損：維持持有中，不強制平倉。
    # 避免資料窗結束（最後一根K棒）時誤把所有倉位判斷為「時間出場」，造成假出場。
    if len(price_df) - 1 < max_hold:
        return None, None, None
    if tp1_hit: return round((leg1_price + float(last["close"])) / 2, 2), last["date_str"][:10], f"TP1利({leg1_date}) + 剩餘時間出場"
    return round(float(last["close"]), 2), last["date_str"][:10], "時間出場(未達TP1)"


def _observed_open(stock_id, date, prices):
    """Exactly one observed opening print for the requested stock and session."""
    from core.tick_mesh import is_valid_tick_price, tw_tick_flags

    if prices is None or prices.empty or not {"date", "open"} <= set(prices.columns):
        return None
    days = pd.to_datetime(prices["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    found = prices.loc[days == date]
    if len(found) != 1:
        return None
    row = found.iloc[0]
    if "stock_id" in found.columns and str(row["stock_id"]) != str(stock_id):
        return None
    value = _finite_positive(row["open"])
    if value is None or not is_valid_tick_price(value, **tw_tick_flags(stock_id)):
        return None
    for col in ("volume", "Trading_Volume"):
        if col in row and pd.notna(row[col]):
            if _finite_positive(row[col]) is None:
                return None
            break
    return value


def _fill_t1_entry_prices(conn, as_of_date: str):
    """Retry missing history on later runs but never move the intended entry date."""
    from core.trading_calendar import is_trading_day, previous_trading_day

    pending = conn.execute(
        """SELECT * FROM trade_records WHERE date <= ? AND entry_price IS NULL
           AND exit_price IS NULL ORDER BY date, id""", (as_of_date,),
    ).fetchall()
    filled = 0
    for row in pending:
        stock_id = row["stock_id"]
        try:
            entry_day = datetime.strptime(row["date"], "%Y-%m-%d").date()
        except (ValueError, TypeError):
            continue
        if not is_trading_day(entry_day):
            continue
        opening = _observed_open(stock_id, row["date"], get_price_cached(stock_id, offline=True))
        if opening is None:
            logger.warning("T+1 open unavailable for %s on %s", stock_id, row["date"])
            continue
        required = {"quantity", "atr_at_entry", "stop_multiplier", "position_value", "risk_budget"}
        if not required <= set(row.keys()) or not all(_finite_positive(row[k]) for k in required):
            continue
        capacity = _paper_capacity(conn, previous_trading_day(entry_day).isoformat(), exclude_id=row["id"])
        if not capacity:
            continue
        equity, invested, cash = capacity
        direction = _resolve_signal_direction(row)
        stop = _snap_stop(opening, direction, row["stop_multiplier"], row["atr_at_entry"], stock_id)
        shares, amount, _ = _size_paper_position(
            account_equity=equity, current_invested_capital=invested, cash_limit=cash,
            stock_id=stock_id, entry_price=opening, stop_price=stop, is_short=direction < 0,
            quantity_limit=row["quantity"],
        )
        if not shares:
            continue
        cursor = conn.execute(
            """UPDATE trade_records SET entry_price=?, quantity=?, position_value=?, risk_budget=?
               WHERE id=? AND entry_price IS NULL AND exit_price IS NULL""",
            (opening, shares, round(opening * shares, 2), round(amount, 2), row["id"]),
        )
        filled += cursor.rowcount
    return filled


def update_paper_trade_exits(as_of_date: str = None):
    """
    掃描所有未出場的虛擬訂單，檢查是否觸發停利/停損。

    流程：
    1. 從指定交易日的實際開盤價補上 T+1 成交，缺開盤價保留待查
    2. 再掃描所有 exit_price 為空的訂單，模擬停利/停損出場
    """
    import sqlite3
    if as_of_date is None:
        # 2026-10-26: 舊碼用 datetime.now()（機器本地日）當「今天」。在倫敦
        #   機器上台北 00:00–08:00 會拿到前一天；休市日則會用一個交易所
        #   沒有開盤的日期補 T+1 進場價、記出場日 —— 等於在幻影日成交。
        from core.trading_calendar import current_session_day
        as_of_date = current_session_day().strftime("%Y-%m-%d")
    else:
        # 顯式指定日期同樣不得是休市日：寧可整輪失敗，也不寫出不存在的成交。
        from core.trading_calendar import is_trading_day
        _d = datetime.strptime(str(as_of_date)[:10], "%Y-%m-%d").date()
        if not is_trading_day(_d):
            raise ValueError(f"NOT_A_TRADING_DAY:{as_of_date}")

    with get_connection() as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN IMMEDIATE")
        # Step 1: 補上今日(T+1)該進場訂單的進場價
        _fill_t1_entry_prices(conn, as_of_date)

        # Step 2: 取得所有未出場訂單（含今日剛進場、尚未出場的）
        pending_rows = conn.execute(
            "SELECT * FROM trade_records WHERE exit_price IS NULL AND entry_price IS NOT NULL"
        ).fetchall()
        
    if not pending_rows:
        return 0

    as_of_dt = datetime.strptime(as_of_date, "%Y-%m-%d")
    updated_count = 0
    for row in pending_rows:
        trade_id = row["id"]
        entry_date = row["date"]
        
        # 剛進場 3 天內通常不會立刻更新（依循原版邏輯，可選）
        days_passed = _days_since_entry(entry_date, as_of_dt)
        if days_passed is not None and days_passed < 1:
            continue

        direction = _resolve_signal_direction(row)
        
        # determine period
        # 2026-10-10 (bugfix): DB NULL `!= 0` 恆為 True，會把方向缺失列
        # 全部誤判為 long（錯用 long 的停損倍數與持有天數）。
        period = "short"
        if (row["long"] or 0) != 0: period = "long"
        elif (row["mid"] or 0) != 0: period = "mid"

        exit_price, exit_date, reason = _simulate_atr_exit_v5(
            stock_id=row["stock_id"],
            entry_date=entry_date,
            entry_price=float(row["entry_price"]),
            direction=direction,
            atr_at_entry=row["atr_at_entry"],
            stop_mult=row["stop_multiplier"],
            max_hold=row["max_hold_days"],
            period=period,
            regime_at_entry=row["regime_at_entry"],
            as_of_date=as_of_date
        )
        
        if exit_price is not None:
            entry_p = float(row["entry_price"])
            exit_p = float(exit_price)
            if entry_p > 0:
                # 2026-10-21 (P4): 低消 20 元是「每筆」而非「每股」。舊碼用
                #   comm_r * price 的百分比模型，10 股 × 100 元的來回手續費
                #   實收 40 元卻只扣 1.71 元，淨報酬被高估（實測 9.49% vs 5.67%）。
                try:
                    qty = int(row["quantity"] or 0)
                except (IndexError, KeyError, TypeError, ValueError):
                    qty = 0
                if qty > 0:
                    net_pnl_pct = _net_pnl_pct_with_fees(
                        row["stock_id"], entry_p, exit_p, qty, direction
                    )
                else:
                    # 舊資料列沒有 quantity：只能退回百分比模型（無低消），並留下警訊。
                    logger.warning(
                        "[paper_trading] trade_id=%s quantity 缺失，pnl_pct 以無低消近似值計算",
                        trade_id,
                    )
                    comm_r = commission_rate()
                    tax_r = sell_tax_rate(code=row["stock_id"])
                    if direction == 1:
                        costs = comm_r * entry_p + (comm_r + tax_r) * exit_p
                        net_pnl_pct = ((exit_p - entry_p) - costs) / entry_p * 100.0
                    else:
                        costs = (comm_r + tax_r) * entry_p + comm_r * exit_p
                        net_pnl_pct = ((entry_p - exit_p) - costs) / entry_p * 100.0
            else:
                net_pnl_pct = 0.0

            update_trade_exit(
                trade_id=trade_id,
                exit_price=float(exit_price),
                exit_date=exit_date,
                pnl_pct=round(net_pnl_pct, 2),
                reason=reason
            )
            updated_count += 1

    return updated_count
