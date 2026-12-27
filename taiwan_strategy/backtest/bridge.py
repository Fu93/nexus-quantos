import pandas as pd
import numpy as np
from typing import Dict, List, Optional, Tuple
from datetime import date
from pathlib import Path
import sys

from core.logger import logger
from taiwan_strategy.contracts import entry_intent, finite_observation

from .engine import (
    BacktestConfig,
    BacktestPrices,
    MARKET_REGIMES,
    BacktestResult,
    _traded_bar,
    run_backtest,
    BUY_FEE,
    SELL_FEE,
    SELL_TAX,
    SLIPPAGE,
)

def _as_positive_float(value) -> Optional[float]:
    """回傳有限正數，否則 None。ATR 必須可量測；缺值不得以現價百分比代打。"""
    observed = finite_observation(value)
    return observed if observed is not None and observed > 0 else None


def _backtest_stop_multiplier(period: str, regime: str, atr_percentile) -> float:
    """回測停損倍數查詢：與 paper_trading._resolve_stop_params 一致。

    依 period + regime 取得 ATR_STOP_MULTIPLIER，並依 ATR 百分位套用
    volatility cluster offset（高波動 -0.5、低波動 +0.5），讓回測與紙上單
    使用相同的動態停損倍數，避免回測停損與實盤不一致。
    """
    from taiwan_strategy.config.regime_params import REGIME_BASE
    regime_key = regime if regime in REGIME_BASE else "sideway"
    base = REGIME_BASE.get(regime_key, {})
    period_key = period if period in ("short", "mid", "long") else "short"
    stop = float(base.get("ATR_STOP_MULTIPLIER", {}).get(period_key, 2.0))
    vol_offset = 0.0
    try:
        pct = float(atr_percentile)
        if pct > 80:
            vol_offset = -0.5
        elif pct < 20:
            vol_offset = 0.5
    except (TypeError, ValueError):
        pass
    return round(stop + vol_offset, 2)


_RECORD_FIELDS = (
    "stock_id", "signal_date", "period", "direction", "entry_price", "stop_price",
    "atr", "stop_mult", "confidence", "confidence_effective", "industry",
    "recorded_entry_date", "regime",
)


def _session(value) -> Optional[date]:
    if isinstance(value, pd.Timestamp) and pd.notna(value) and value == value.normalize():
        return value.date()
    if type(value) is date:
        return value
    if isinstance(value, str):
        try:
            day = date.fromisoformat(value)
        except ValueError:
            return None
        if day.isoformat() == value:
            return day
    return None


def _price_records(signals: pd.DataFrame, book: BacktestPrices) -> pd.DataFrame:
    """Join only the decision close. T+1 fills and exit prices are not features."""
    records = []
    for row in signals.to_dict("records"):
        series = book.bars.get(row["stock_id"])
        bar = series.rows.get(row["signal_date"]) if series is not None else None
        if _traded_bar(bar):
            close = float(bar["close"])
            row["entry_price"] = close
            row["stop_price"] = close - row["direction"] * row["stop_mult"] * row["atr"]
        records.append(row)
    return pd.DataFrame.from_records(records, columns=_RECORD_FIELDS)


def trade_records_to_signals(trades_df: pd.DataFrame, *, price_data=None) -> pd.DataFrame:
    """Group exits into the original T+1 proposals under the paper ledger contract.

    `date` is the scheduled entry day. For older records without a signal date
    use the preceding exchange session. Without the decision bars, the reference
    and stop remain unknown. A recorded fill only establishes cohort membership.
    """
    from core.trading_calendar import is_trading_day, previous_trading_day

    proposals = {}
    ambiguous = set()
    # A NULL direction in SQLite becomes NaN in a numeric pandas column.
    votes = trades_df.reindex(columns=["long", "mid", "short"]).astype(object)
    votes = votes.where(votes.notna(), None)
    for record, vote in zip(trades_df.to_dict("records"), votes.to_dict("records"), strict=True):
        sid, industry = record.get("stock_id"), record.get("industry")
        day = _session(record.get("date"))
        if (not isinstance(sid, str) or not sid.isascii() or not sid.isalnum()
                or not isinstance(industry, str) or not industry.strip()
                or day is None or day.year < 1900 or not is_trading_day(day)
                or _as_positive_float(record.get("entry_price")) is None):
            continue
        signal_day = previous_trading_day(day)
        if "signal_date" in record and _session(record["signal_date"]) != signal_day:
            continue

        intent = entry_intent(vote)
        atr = _as_positive_float(record.get("atr_at_entry"))
        mult = _as_positive_float(record.get("stop_multiplier", 2.0))
        raw = _as_positive_float(record.get("confidence", record.get("confidence_effective")))
        effective = _as_positive_float(record.get("confidence_effective", raw))
        if (not intent or atr is None or mult is None or not np.isfinite(mult * atr)
                or raw is None or raw > 100 or effective is None or effective > 100):
            continue
        period, direction = intent
        regime = record.get("regime_at_entry")
        row = {
            "stock_id": sid, "signal_date": signal_day.isoformat(), "recorded_entry_date": day.isoformat(),
            "period": period, "direction": direction, "entry_price": None, "stop_price": None,
            "atr": atr, "stop_mult": mult, "confidence": raw, "confidence_effective": effective,
            "industry": industry.strip(), "regime": regime if isinstance(regime, str) and regime in MARKET_REGIMES else None,
        }
        key = (sid, signal_day)
        if key in proposals and proposals[key] != row:
            ambiguous.add(key)
        proposals[key] = row

    rows = [row for key, row in proposals.items() if key not in ambiguous]
    signals = pd.DataFrame.from_records(rows, columns=_RECORD_FIELDS)
    if price_data is None or signals.empty:
        return signals
    book = price_data if isinstance(price_data, BacktestPrices) else BacktestPrices(price_data)
    return _price_records(signals, book)


def fetch_price_data(stock_ids: List[str], offline: bool = True) -> Dict[str, pd.DataFrame]:
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from core.data_loader import get_price_cached

    price_data: Dict[str, pd.DataFrame] = {}
    for sid in stock_ids:
        try:
            df = get_price_cached(sid, offline=offline)
            if df is not None and len(df) > 0:
                col_map = {"max": "high", "min": "low"}
                df = df.rename(columns=col_map)
                for col in ["date", "open", "high", "low", "close", "volume"]:
                    if col not in df.columns:
                        df[col] = np.nan
                price_data[sid] = df[["date", "open", "high", "low", "close", "volume"]].copy()
        except Exception as e:
            logger.error(f"[bridge] error fetching {sid}: {e}")

    return price_data


def run_v5_backtest_from_records(
    trades_df: pd.DataFrame,
    config: Optional[BacktestConfig] = None,
    fetch_prices: bool = True,
    price_data: Optional[Dict[str, pd.DataFrame]] = None,
) -> BacktestResult:
    """Reprice only previously filled proposals, not the original selection process."""
    signals = trade_records_to_signals(trades_df)
    if config is None:
        # Keep the last recorded holding period in scope. Exit details are
        # never passed through to the engine as decision or pricing inputs.
        end = signals["recorded_entry_date"].max() if len(signals) else ""
        if end and "exit_date" in trades_df:
            keys = set(zip(signals.stock_id, signals.recorded_entry_date))
            for sid, opened, closed in trades_df[["stock_id", "date", "exit_date"]].itertuples(index=False, name=None):
                last, first = _session(closed), _session(opened)
                if last and first and isinstance(sid, str) and (sid, first.isoformat()) in keys:
                    end = max(end, last.isoformat())
        config = BacktestConfig(start_date=signals["signal_date"].min() if len(signals) else "", end_date=end)
    if price_data is None and fetch_prices and not signals.empty:
        price_data = fetch_price_data(sorted(set(signals["stock_id"])))
    book = price_data if isinstance(price_data, BacktestPrices) else BacktestPrices(price_data or {})
    priced = _price_records(signals, book)

    result = run_backtest(config, priced, book)
    result.metrics.update(ledger_rows=len(trades_df), recorded_proposals=len(signals))
    if not signals.empty and not book:
        result.metrics["error"] = "No price data"
    return result


def prepare_factor_timelines(stock_ids: List[str], start_date: Optional[str] = None) -> Dict[str, Dict]:
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from taiwan_strategy.data.historical_factors import build_factor_timeline

    timelines: Dict[str, Dict] = {}
    total = len(stock_ids)
    for i, sid in enumerate(stock_ids):
        try:
            tl = build_factor_timeline(sid, start_date=start_date)
            timelines[sid] = tl
            n_fin = len(tl.get("financial", []))
            n_rev = len(tl.get("revenue", []))
            if (i + 1) % 50 == 0 or i == 0:
                logger.info(f"[timelines] {i+1}/{total} - {sid}: {n_fin} fin, {n_rev} rev")
        except Exception as e:
            logger.error(f"[timelines] {sid} error: {e}")
    logger.info(f"[timelines] done: {len(timelines)}/{total}")
    return timelines


def generate_backtest_signals(
    start_date: str,
    end_date: str,
    universe: Optional[List[str]] = None,
    offline: bool = True,
    pit_filter: Optional[bool] = None,
    **kwargs
) -> Tuple[pd.DataFrame, Dict[str, pd.DataFrame]]:
    """
    100% 呼叫路徑一致性重構
    為了確保「回測即實盤」，此函數強制回測引擎「每一天」都去呼叫與戰情室 100% 相同的實盤掃描代碼 (`taiwan_strategy.facade.generate_signals`)。
    這會大幅增加回測時間，但保證了所有資料過濾、原子性檢查、籌碼備援機制皆在歷史的每個時間點如實重現。

    pit_filter 參數 (2026-09-30 修正):
        舊碼宣告了這個參數但**函式體從未讀取它** —— 傳 True 或 False 完全沒有差別。
        而 backtest/engine.py 的 docstring 卻宣稱「PIT 過濾由本函式處理」,
        讓維護者誤以為籌碼/財報/月營收有做 PIT 過濾。實際上完全沒有。

        調查結果: 唯一具備 PIT 能力的 prepare_factor_timelines (本檔第 160 行)
        從未被任何呼叫端引用; core/pit_engine.py 只服務 live API;
        build_institutional_factors 只被 __init__.py re-export。

        修正為 fail-loud: 未明確傳入 pit_filter=True 時直接拋錯, 而不是
        靜默接受一個不做任何事的開關。呼叫端 (facade.run_portfolio_backtest)
        必須明確表達意圖。
    """
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    if pit_filter is None:
        raise ValueError(
            "generate_backtest_signals 必須明確指定 pit_filter (True/False)。\n"
            "  True  = 強制啟用 core.pit_engine 法定財報/月營收申報截止日 Point-in-Time 過濾\n"
            "  False = 關閉基本面 PIT 法定時效過濾 (僅供對照實驗)"
        )

    from taiwan_strategy.facade import _ordered_stock_ids, generate_signals, get_market_regime_info
    from core.trading_calendar import get_trading_days

    # universe 若為字串（如 config.universe="twse_liquid_200"），
    # 需解析為實際股票代碼清單。否則 scan_market 會對字串逐字元迭代，
    # 導致 0 訊號。
    if isinstance(universe, str):
        # 2026-09-30 修復(存續者偏差): 不再在日期迴圈「之前」用今日資料算一次股票池。
        #   舊碼在此處算一次, 結果整段回測共用同一份清單 —— 用 2026-10 的流動性
        #   與股價去篩選 2024 年的標的。改為逐日重建: 留 _universe_spec,
        #   在迴圈內依當日日期重算。
        from core.paths import PRICE_CACHE_DIR
        _universe_spec = {
            "mode": "liquid",
            # 2026-10-10 修復: 原碼引用未定義的模組層常數 PRICE_CACHE_DIR ->
            #   這個字串 universe 分支一執行就 NameError。改由本函式已算出的
            #   project_root 推導（與 fetch_price_data 同一慣例）。
            "price_cache_dir": str(PRICE_CACHE_DIR),
            "min_avg_volume": 500_000,
        }
        logger.info(
            "[backtest] universe 為字串 → 改為逐日重建股票池 "
            "(消除『今日流動性凍結給全部歷史』的存續者偏差)")
    else:
        _universe_spec = None
        if universe is not None:
            universe = _ordered_stock_ids(universe)

    # 取得回測區間內的所有交易日
    trade_days = get_trading_days(start_date, end_date)
    if not trade_days:
        logger.warning(f"[backtest] 區間 {start_date} ~ {end_date} 內無交易日")
        return pd.DataFrame(), {}

    logger.info(f"[backtest] 開始歷史模擬回測訊號產生 (共 {len(trade_days)} 個交易日)...")
    logger.info(f"[backtest] 警告：為確保 100% 路徑一致性，這將執行完整的實盤掃描，可能需要較長時間。")

    all_signals = []
    
    # 用於儲存歷史曾經出現過買賣訊號的股票代號，以便最後抓取 price_data 供引擎使用
    traded_stocks = set()

    for i, d in enumerate(trade_days):
        d_str = d.strftime("%Y-%m-%d")
        
        # 1. 取得當天的大盤多空狀態
        regime_info = get_market_regime_info(as_of_date=d_str, offline=offline)
        if isinstance(regime_info, tuple):
            regime = regime_info[0]
        elif isinstance(regime_info, dict):
            regime = regime_info.get("regime", "bull")
        else:
            regime = "bull"

        if i % 20 == 0:
            logger.info(f"[backtest] 進度: {i+1}/{len(trade_days)} 掃描決策日 {d_str} (Regime: {regime})")

        # 若系統判定空頭強制避險且未關閉風控，當日不產生多頭新訊號
        if regime == "bear":
            # 實盤中若為 bear 預設全現金避險，這裡遵守同樣路徑
            continue

        # 2. 決定當日股票池
        #    2026-09-30 修復(存續者偏差): 若 universe 是字串規格, 逐日重建。
        #    每日重建的成本是讀取 CSV, 但這是正確性必要支出 ——
        #    共用一份「今日流動性」清單等於用未來資訊篩選過去樣本。
        if _universe_spec is not None:
            from core.data_loader import get_twse_stock_list
            from taiwan_strategy.universe.filters import get_liquid_universe
            _name_map, _ = get_twse_stock_list(offline=offline)
            day_universe = get_liquid_universe(
                all_stock_ids=list(_name_map.keys()),
                price_cache_dir=_universe_spec["price_cache_dir"],
                min_avg_volume=_universe_spec["min_avg_volume"],
                as_of_date=d_str,
            )
            if not day_universe:
                logger.info(f"[backtest] {d_str} 股票池為空 (該日尚無流動標的), 跳過")
                continue
        else:
            day_universe = universe

        # 3. 真實呼叫實盤使用的訊號產生函數
        #    透過 stock_ids 限縮股票池，讓歷史回填可在合理時間內完成（路徑一致性）
        daily_signals = generate_signals(
            as_of_date=d_str,
            stock_ids=day_universe,
            ignore_regime=False,
            offline=offline,
            pit_filter=bool(pit_filter),
        )
        
        allowed = set(day_universe) if day_universe is not None else None
        for sig in daily_signals:
            if not isinstance(sig, dict):
                continue
            sid = sig.get("stock_id")
            if not isinstance(sid, str) or not sid.isascii() or not sid.isalnum():
                continue
            if any(not isinstance(sig[field], str) or sig[field] != d_str
                   for field in ("as_of_date", "signal_date") if field in sig):
                continue
            if allowed is not None and sid not in allowed:
                continue
            detail = sig.get("signal_details", {})
            intent = entry_intent(sig)
            if intent is None or not isinstance(detail, dict):
                continue
            if any(k in detail for k in ("long", "mid", "short")) and entry_intent(detail) != intent:
                continue
            period, direction = intent

            raw_px = sig.get("entry_price") or detail.get("close") or sig.get("close")
            try:
                last_price = float(raw_px) if raw_px is not None else 0.0
            except (ValueError, TypeError):
                last_price = 0.0

            if last_price <= 0.0:
                logger.warning(f"[bridge] {sid} 無有效真實收盤價，跳過該訊號 (fail-closed)")
                continue
            
            # 停損計算：與紙上單 _resolve_stop_params 一致，
            # 依 period + regime 取 ATR_STOP_MULTIPLIER，並套用 volatility cluster offset。
            # stop_price 方向感知：多頭在進場價下方、空頭在進場價上方。
            # 2026-10-22: 舊碼在缺 ATR 時以 last_price*2% 代打，等於替回測捏造停損
            #   距離（stop_price / atr 欄位都直接進回測績效）。改為 fail-closed：
            #   缺實測 ATR 就不產生這筆訊號，與缺收盤價的處理一致。
            atr = _as_positive_float(
                sig.get("atr_at_entry") or detail.get("atr_at_entry")
            )
            if atr is None:
                logger.warning(
                    f"[bridge] {sid} {d_str} 缺實測 ATR，跳過該訊號 "
                    "(不以 2% 現價冒充波動度，避免回測停損距離失真)"
                )
                continue
            atr_pct = sig.get("atr_percentile") or detail.get("atr_percentile")
            stop_mult = _backtest_stop_multiplier(period, regime, atr_pct)
            stop_price = round(last_price - direction * stop_mult * atr, 2)
            
            # ── Lorentzian 方向衝突過濾 ──────────────────────────────────
            # 若 Lorentzian KNN 強力看反向（|pred| > 3），直接跳過此訊號
            # 避免進場後因方向錯誤被停損掃出。
            lz_pred = float(sig.get("lorentzian_pred", 0.0) or 0.0)
            if direction == 1 and lz_pred <= -3:
                logger.debug(f"[bridge] {sid} 多頭訊號被 Lorentzian 過濾 (pred={lz_pred:.1f})")
                continue
            if direction == -1 and lz_pred >= 3:
                logger.debug(f"[bridge] {sid} 空頭訊號被 Lorentzian 過濾 (pred={lz_pred:.1f})")
                continue
            # ────────────────────────────────────────────────────────────

            traded_stocks.add(sid)
            all_signals.append({
                "stock_id": sid,
                "signal_date": d_str,
                "period": period,
                "direction": direction,
                "entry_price": last_price,
                "stop_price": stop_price,
                "atr": round(atr, 2),
                "stop_mult": stop_mult,
                "confidence": sig.get("confidence_effective", 70.0),
                "industry": sig.get("industry", "電子"),
                "lorentzian_pred": lz_pred,
            })

    signals_df = pd.DataFrame(all_signals)
    if not signals_df.empty:
        signals_df = signals_df[signals_df["direction"] != 0].reset_index(drop=True)

    # 3. 準備回測引擎需要的價格資料
    price_data = {}
    if not signals_df.empty:
        logger.info(f"[backtest] 訊號生成完畢，開始抓取 {len(traded_stocks)} 檔標集的價格資料...")
        price_data = fetch_price_data(sorted(traded_stocks), offline=offline)
        
        for sid, df in price_data.items():
            if not df.empty:
                dt_col = pd.to_datetime(df["date"])
                mask = (dt_col >= pd.to_datetime(start_date)) & (dt_col <= pd.to_datetime(end_date))
                filtered = df.loc[mask].copy()
                filtered["date"] = filtered["date"].astype(str).str[:10]
                price_data[sid] = filtered

    # 3b. 回填真實收盤價
    # 決策日的 signal_details 不含 close，導致 entry_price/stop_price/atr 淪為佔位符。
    # 此處以「決策日當日實際收盤價」回填 entry_price，並以方向感知方式重算 stop_price
    # （多頭在進場價下方、空頭在進場價上方，依 period+regime 的 ATR_STOP_MULTIPLIER），
    # PIT 安全（訊號本就以當日資料生成）。不使用固定 0.95/0.02 佔位，避免做空停損方向錯誤。
    if not signals_df.empty:
        def _backfill_price(row):
            sid = row["stock_id"]
            d = pd.Timestamp(row["signal_date"])
            pdf = price_data.get(sid)
            if pdf is None or pdf.empty:
                return row
            # 2026-10-22: price_data 的 date 欄在這之前已轉成字串 ('YYYY-MM-DD')，
            #   與 Timestamp 比等值永遠 False，大小比較直接 TypeError — 整個回測橋
            #   在回填階段就中止（沒有回測結果，也看不到 ATR 代打的影響）。
            #   統一轉成 datetime 再比較，保留原本「決策日 → 前一交易日」的 PIT 語意。
            _dates = pd.to_datetime(pdf["date"], errors="coerce")
            day = pdf[_dates == d]
            if day.empty:
                # 決策日缺價（資料缺漏），退回前一交易日收盤
                prior = pdf[_dates < d]
                if prior.empty:
                    return row
                day = prior.iloc[[-1]]
            close = float(day.iloc[0]["close"])
            if close > 0:
                # 以決策日收盤價重新計算方向感知的停損價（ATR 倍數 + volatility offset）
                stop_mult = float(row.get("stop_mult", _backtest_stop_multiplier(row.get("period", "short"), "sideway", None)))
                atr = _as_positive_float(row.get("atr", 0))
                if atr is None:
                    # 不可達：上游第 354 行在 ATR 缺失時已跳過該訊號。保留原值，不改寫停損。
                    logger.warning(
                        f"[bridge] {sid} {row.get('signal_date')} 回填時無實測 ATR，保留原停損 (fail-closed)"
                    )
                    return row
                row["entry_price"] = close
                direction = int(row.get("direction", 1))
                row["stop_price"] = round(close - direction * stop_mult * atr, 2)
                row["atr"] = round(atr, 2)
            return row

        signals_df = signals_df.apply(_backfill_price, axis=1)

    return signals_df, price_data
