"""
taiwan_strategy/risk/portfolio_accounting.py
============================================
負責重構與計算虛擬交易帳本的資金流動、持倉市值及每日總權益。

採用 Event Sourcing 概念，從 trade_records 的歷史成交及平倉紀錄，
結合 price_cache 的每日價格與 TAIEX 交易日曆，重建每日資金帳目。
"""

import logging
import sqlite3
import pandas as pd
import numpy as np
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime

from taiwan_strategy.db.store import get_connection

logger = logging.getLogger("twquant.risk.portfolio_accounting")
from taiwan_strategy.risk.position_sizing import calc_portfolio_risk_budget_sizing
from core.trading_constants import (
    STATUTORY_COMMISSION_RATE,
    SWING_TAX_RATE,
    BROKER_MIN_COMMISSION_TWD,
    DEFAULT_BROKER_DISCOUNT,
    sell_tax_rate,
    commission_rate,
)

# 交易成本設定 (維持相容性 alias，內部全面調用 SSOT 函式)
BUY_FEE = STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT
SELL_FEE = STATUTORY_COMMISSION_RATE * DEFAULT_BROKER_DISCOUNT
SELL_TAX = SWING_TAX_RATE

DEFAULT_RISK_PER_TRADE = 0.008
DEFAULT_ATR_FALLBACK_PCT = 0.02
DEFAULT_STOP_MULTIPLIER = 2.0
DEFAULT_STOCK_FALLBACK_PRICE = 100.0


def _calculate_trade_cost(sid: str, price: float, qty: int, is_sell: bool, is_day_trade: bool = False) -> float:
    """計算真實摩擦成本（含券商折讓、單筆低消 20 元與 ETF 0.1% 優惠證交稅，單一事實來源）"""
    notional = price * qty
    if notional <= 0:
        return 0.0
    tax = notional * sell_tax_rate(code=sid, is_day_trade=is_day_trade) if is_sell else 0.0
    comm = max(BROKER_MIN_COMMISSION_TWD, notional * commission_rate())
    return comm + tax


def _get_trading_dates(price_cache_dir: Path) -> List[str]:
    """從 TAIEX.csv 讀取所有交易日，排序後回傳"""
    taiex_file = price_cache_dir / "TAIEX.csv"
    if not taiex_file.exists():
        # 若找不到 TAIEX，改找其他 csv 取日期的聯集
        all_dates = set()
        # 2026-10-20: Path.glob 回傳的是迭帶器，舊碼對它切[:5] 直接 TypeError，
        #   於是「找不到 TAIEX.csv」的備援路徑根本不是備援而是硬崩。
        for f in sorted(price_cache_dir.glob("*.csv"))[:5]:
            try:
                df = pd.read_csv(f)
                if "date" in df.columns:
                    all_dates.update(df["date"].astype(str).tolist())
                else:
                    logger.warning("[ledger] %s 缺少 date 欄，跳過", f.name)
            except Exception as exc:
                # 2026-10-20 (靜默失效 BUILD): 舊碼裸 pass，壞檔直接從交易日曆消失，
                # 而帳本重達的迴圈會因此少跑幾天（部位/市值靜默落後）。
                logger.warning("[ledger] 讀取 %s 失敗，該檔日期不納入交易日曆: %s: %s",
                               f.name, type(exc).__name__, exc)
        return sorted(list(all_dates))
    
    try:
        df = pd.read_csv(taiex_file)
        if "date" in df.columns:
            return sorted(df["date"].astype(str).str[:10].unique().tolist())
        logger.warning("[ledger] %s 缺少 date 欄，交易日曆無法建立", taiex_file.name)
    except Exception as exc:
        # 回傳空清單會讓 reconstruct_portfolio_ledger 明確回報「無可用交易日曆」，
        # 但原因必須留在日誌裡，否則只看到一句沒有上下文的錯誤。
        logger.warning("[ledger] 讀取 %s 失敗: %s: %s", taiex_file.name, type(exc).__name__, exc)
    return []


def _fmt_fallback(default_price: Optional[float]) -> str:
    """替代價的文字形式。None 代表呼叫端明說「沒有價就不要假裝有」。"""
    return "None" if default_price is None else f"{float(default_price):.2f}"


def _get_stock_price(stock_id: str, date_str: str, price_cache_dir: Path, default_price: Optional[float] = None) -> Optional[float]:
    """查詢個股在指定日期的收盤價，無資料則回傳預設值（預設值由呼叫端提供）。"""
    f = price_cache_dir / f"{stock_id}.csv"
    if not f.exists():
        logger.warning("[ledger] %s 無價格檔，以 default_price=%s 估值 (date=%s)",
                       stock_id, _fmt_fallback(default_price), date_str)
        return default_price
    try:
        df = pd.read_csv(f)
        df["date_str"] = df["date"].astype(str).str[:10]
        row = df[df["date_str"] == date_str]
        if not row.empty:
            return float(row.iloc[-1]["close"])
        logger.warning("[ledger] %s 在 %s 無收盤價，以 default_price=%s 估值",
                       stock_id, date_str, _fmt_fallback(default_price))
    except Exception as exc:
        # 2026-10-20 (靜默失效 BUILD): 舊碼裸 pass，解析失敗與「該日休市」對呼叫端
        # 完全一樣，而且仍以 default_price 估值 —— 一個未經標記的估算值會進入
        # 每日市值與回檔曲線。現至少把檔名、日期、原因與替代價留在日誌。
        logger.warning("[ledger] 讀取 %s 價格失敗 (%s)，以 default_price=%s 估值: %s",
                       f.name, date_str, _fmt_fallback(default_price), exc)
    return default_price


def reconstruct_portfolio_ledger(initial_capital: float = 1_000_000.0, db_file: str = None) -> Dict[str, Any]:
    """
    從資料庫中載入所有交易紀錄，依時間軸重建每日 Cash, Market Value 與 Total Equity。
    
    1. 載入 trade_records。
    2. 依 entry_date 與 exit_date 排定每日資金事件。
    3. 對於未計算部位大小的進場交易，依當前 Equity / Cash 重建部位規模 (Quantity)。
    4. 計算每日收盤市值與 Drawdown，更新 portfolio_equity。
    """
    price_cache_dir = Path("price_cache")
    trading_dates = _get_trading_dates(price_cache_dir)
    if not trading_dates:
        return {"status": "error", "message": "無可用交易日曆資料"}

    # 2026-09-30 修復(閉環缺口): 交易日曆原本只取自 price_cache/TAIEX.csv,
    #   而該檔最後一根是 2026-10-07, 導致 2026-10-08 之後的進場紀錄永遠被忽略。
    #   實測: 2360 於 10/08 進場, 但 quantity/position_value 一直是 NULL,
    #   因為 10/08 不在交易日清單內, 迴圈從未走到那一天。
    #   修正: 把 trade_records 中出現的日期也納入交易日曆 (交易事件必然是交易日)。
    #   這讓帳務重建能涵蓋「行情檔尚未更新」的期間。
    with get_connection(db_file) as _cal_conn:
        _trade_dates = [str(r[0])[:10] for r in _cal_conn.execute(
            "SELECT date FROM trade_records WHERE date IS NOT NULL AND date != ''"
        ).fetchall()]
        _exit_dates = [str(r[0])[:10] for r in _cal_conn.execute(
            "SELECT exit_date FROM trade_records "
            "WHERE exit_date IS NOT NULL AND exit_date != ''").fetchall()]
    _extra = sorted({d for d in (_trade_dates + _exit_dates)
                     if d and d not in set(trading_dates)})
    if _extra:
        trading_dates = sorted(set(trading_dates) | set(_extra))

    # 1. 取得所有交易紀錄
    with get_connection(db_file) as conn:
        conn.row_factory = sqlite3.Row
        trades = conn.execute("SELECT * FROM trade_records ORDER BY date, id").fetchall()
        trades = [dict(t) for t in trades]

    if not trades:
        return {"status": "success", "message": "無任何交易紀錄需要重構", "total_records": 0}

    first_trade_date = min(t["date"] for t in trades)
    # 限縮交易日曆，從第一個交易日開始計算
    trading_dates = [d for d in trading_dates if d >= first_trade_date]

    # 初始化部位狀態
    cash = initial_capital
    open_positions: Dict[str, Dict[str, Any]] = {}  # {stock_id: {quantity, entry_price, direction}}
    rolling_peak = initial_capital
    portfolio_history: List[Dict[str, Any]] = []

    # 用來更新 trade_records 新部位欄位 (quantity, position_value, risk_budget)
    records_to_update: List[Tuple[int, float, float, int]] = []

    for d in trading_dates:
        # Step A: 處理今日出場 (平倉) 的交易
        exits_today = [t for t in trades if t["exit_date"] == d]
        for t in exits_today:
            sid = t["stock_id"]
            if sid in open_positions:
                pos = open_positions[sid]
                qty = pos["quantity"]
                ent_pr = pos["entry_price"]
                ex_pr = float(t["exit_price"] or ent_pr)
                dirn = pos["direction"]
                
                # 計算損益與退回資金
                pnl = qty * (ex_pr - ent_pr) * dirn
                refund = qty * ent_pr + pnl
                # [P0-002修復 & 摩擦 SSOT] 扣除出場費與交易稅（方向感知）：
                #   做多（賣出）：手續費 + 證券交易稅 (股票 0.3% / ETF 0.1% + 低消 20 元)
                #   做空（買回）：僅手續費 (低消 20 元)；證交稅僅於現貨賣出時課徵。
                if dirn == 1:
                    sell_cost = _calculate_trade_cost(sid, ex_pr, qty, is_sell=True)
                else:
                    sell_cost = _calculate_trade_cost(sid, ex_pr, qty, is_sell=False)
                cash += refund - sell_cost
                
                # 移出持倉
                del open_positions[sid]

        # 計算今日進場前總權益
        open_mv_before = 0.0
        for sid, pos in open_positions.items():
            close_pr = _get_stock_price(sid, d, price_cache_dir, default_price=pos["entry_price"])
            if pos.get("direction", 1) == -1:
                unrealized_pnl = pos["quantity"] * (pos["entry_price"] - close_pr)
                open_mv_before += (pos["quantity"] * pos["entry_price"] + unrealized_pnl)
            else:
                open_mv_before += pos["quantity"] * close_pr
        equity_before = cash + open_mv_before

        # Step B: 處理今日進場 (開倉) 的交易
        entries_today = [t for t in trades if t["date"] == d]
        for t in entries_today:
            sid = t["stock_id"]
            if sid in open_positions:
                # 避免重複開倉（防重入）
                continue

            # 進場價處理（若為空，取當日 Close）
            # 2026-10-10 (bugfix): 舊碼缺價時以 100.0 幻想價格建倉並把數量寫回 DB
            # （實證：無快取的 3491 被寫入 799 股 @100 元幻想部位，污染帳本權益）。
            # 無真實進場價就不建倉，數量保持 NULL。
            ent_pr = t["entry_price"]
            if ent_pr is None or pd.isna(ent_pr) or ent_pr <= 0:
                ent_pr = _get_stock_price(sid, d, price_cache_dir, default_price=None)
            if ent_pr is None or pd.isna(ent_pr) or ent_pr <= 0:
                continue

            # 信心值與風控參數
            conf = float(t["confidence_effective"] or t["confidence"] or 50.0)
            atr = float(t["atr_at_entry"] or ent_pr * DEFAULT_ATR_FALLBACK_PCT)
            stop_mult = float(t["stop_multiplier"] or DEFAULT_STOP_MULTIPLIER)
            # 2026-10-10 (bugfix): DB NULL 方向欄 `< 0` 直接 TypeError，中斷整輪
            # 帳本重建（實證）。NULL 視為 0（無方向）。
            dirn = -1 if ((t["short"] or 0) < 0 or (t["mid"] or 0) < 0 or (t["long"] or 0) < 0) else 1

            # 若原紀錄已存在數量，則保留（回退支援）；否則重新計算部位大小
            qty = t["quantity"]
            if qty is None or pd.isna(qty) or qty <= 0:
                # 動態計算部位大小
                qty, _ = calc_portfolio_risk_budget_sizing(
                    total_equity=equity_before,
                    current_cash=cash,
                    entry_price=ent_pr,
                    atr=atr,
                    confidence_score=conf,
                    stop_multiplier=stop_mult,
                )

            if qty > 0:
                pos_val = qty * ent_pr
                # 2026-10-10 修復: 工作區的未提交改動刪除了本行定義, 導致下方
                #   records_to_update 引用未定義的 risk_budget -> NameError 被
                #   cron_runner 外層 except 吞掉, reconstruct_portfolio_ledger
                #   全段失效、portfolio_equity 永遠 0 筆。還原原本語意。
                # 優先使用開倉時記錄的精確風險預算，缺省時採用標準 0.5%
                orig_rb = t.get("risk_budget") if hasattr(t, "get") else None
                risk_budget = float(orig_rb) if (orig_rb is not None and not pd.isna(orig_rb) and float(orig_rb) > 0) else (equity_before * 0.005)
                                # 扣除進場本金與手續費/證交稅 (方向感知與摩擦 SSOT)：
                # 做多進場為買入，扣手續費 (低消 20 元)；做空進場為融券賣出，依稅法扣證交稅 (股票 0.3% / ETF 0.1%) + 手續費
                if dirn == 1:
                    entry_cost = _calculate_trade_cost(sid, ent_pr, qty, is_sell=False)
                else:
                    entry_cost = _calculate_trade_cost(sid, ent_pr, qty, is_sell=True)
                cash -= (pos_val + entry_cost)
                
                # 寫入目前持倉
                open_positions[sid] = {
                    "quantity": qty,
                    "entry_price": ent_pr,
                    "direction": dirn
                }
                # 儲存更新資料 (quantity, position_value, risk_budget, trade_id)
                records_to_update.append((qty, pos_val, risk_budget, t["id"]))

        # Step C: 計算今日收盤總權益
        market_value = 0.0
        for sid, pos in open_positions.items():
            close_pr = _get_stock_price(sid, d, price_cache_dir, default_price=pos["entry_price"])
            if pos.get("direction", 1) == -1:
                # 做空部位盯市價值 = 進場保證金/本金 + 未實現損益 (entry_price - close_price)
                unrealized_pnl = pos["quantity"] * (pos["entry_price"] - close_pr)
                market_value += (pos["quantity"] * pos["entry_price"] + unrealized_pnl)
            else:
                market_value += pos["quantity"] * close_pr

        total_equity = cash + market_value
        rolling_peak = max(rolling_peak, total_equity)
        drawdown = (rolling_peak - total_equity) / rolling_peak * 100.0

        portfolio_history.append({
            "date": d,
            "cash": round(cash, 2),
            "market_value": round(market_value, 2),
            "total_equity": round(total_equity, 2),
            "drawdown_pct": round(drawdown, 2)
        })

    # Step D: 資料落盤
    with get_connection(db_file) as conn:
        # 1. 更新 trade_records 中的部位大小欄位
        if records_to_update:
            conn.executemany(
                """UPDATE trade_records 
                   SET quantity = ?, position_value = ?, risk_budget = ? 
                   WHERE id = ?""",
                records_to_update
            )
        
        # 2. 更新 portfolio_equity
        conn.execute("DELETE FROM portfolio_equity")
        if portfolio_history:
            conn.executemany(
                """INSERT OR REPLACE INTO portfolio_equity (date, cash, market_value, total_equity, drawdown_pct) 
                   VALUES (:date, :cash, :market_value, :total_equity, :drawdown_pct)""",
                portfolio_history
            )
        conn.commit()

    return {
        "status": "success",
        "total_records": len(trades),
        "days_processed": len(trading_dates),
        "final_cash": cash,
        "final_equity": total_equity,
        "max_drawdown": max(h["drawdown_pct"] for h in portfolio_history) if portfolio_history else 0.0
    }
