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
    REPLAY_CAPITAL_TWD,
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
    if atr_percentile is not None:
        pct = finite_observation(atr_percentile)
        if pct is None or not 0 <= pct <= 100:
            raise ValueError("Invalid ATR percentile")
        if pct > 80:
            vol_offset = -0.5
        elif pct < 20:
            vol_offset = 0.5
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
                if not df.columns.is_unique:
                    raise ValueError("Ambiguous daily bar columns")
                aliases = {"max": "high", "min": "low", "Trading_Volume": "volume", "Volume": "volume"}
                for old, new in aliases.items():
                    if old in df and new not in df:
                        df = df.rename(columns={old: new})
                fields = ["date", "open", "high", "low", "close", "volume"]
                if "reference_price" in df:
                    fields.append("reference_price")
                price_data[sid] = df.reindex(columns=fields).copy()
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
        config = BacktestConfig(start_date=signals["signal_date"].min() if len(signals) else "",
                                end_date=end, initial_capital=REPLAY_CAPITAL_TWD)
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


_SCAN_FIELDS = (
    "stock_id", "signal_date", "period", "direction", "entry_price", "stop_price", "atr",
    "stop_mult", "confidence", "confidence_effective", "industry", "lorentzian_pred", "regime",
)


def _measured_once(*values):
    """An explicit zero or conflicting field must not be hidden by a fallback."""
    if not values:
        return None
    observed = _as_positive_float(values[0])
    if observed is None or any(_as_positive_float(value) != observed for value in values[1:]):
        return None
    return observed


def _proposal(sig, session, regime, allowed):
    if not isinstance(sig, dict):
        return None
    sid = sig.get("stock_id")
    if not isinstance(sid, str) or not sid.isascii() or not sid.isalnum() or sid == "TAIEX":
        return None
    if allowed is not None and sid not in allowed:
        return None
    detail, intent = sig.get("signal_details", {}), entry_intent(sig)
    if not isinstance(detail, dict) or intent is None:
        return None
    if any(not isinstance(row[field], str) or row[field] != session
           for row in (sig, detail) for field in ("as_of_date", "signal_date") if field in row):
        return None
    if any(k in detail for k in ("long", "mid", "short")) and entry_intent(detail) != intent:
        return None

    period, direction = intent
    close = _measured_once(*(row[key] for row, key in (
        (sig, "entry_price"), (detail, "close"), (sig, "close")) if key in row))
    atr = _measured_once(*(row["atr_at_entry"] for row in (sig, detail) if "atr_at_entry" in row))
    if close is None or atr is None:
        logger.warning("[bridge] %s %s 缺少一致的決策價格或實測 ATR", sid, session)
        return None
    pct = sig.get("atr_percentile", detail.get("atr_percentile"))
    try:
        mult = _backtest_stop_multiplier(period, regime, pct)
    except ValueError:
        return None
    stop = round(close - direction * mult * atr, 2)
    if not np.isfinite(stop) or stop <= 0 or direction * (close - stop) <= 0:
        return None

    # Unknown predictions and optional classifications remain unknown.
    pred = sig.get("lorentzian_pred", detail.get("lorentzian_pred"))
    if pred is not None:
        pred = finite_observation(pred)
        if pred is None or direction * pred <= -3:
            return None
    raw = finite_observation(sig.get("confidence", sig.get("confidence_effective")))
    effective = finite_observation(sig.get("confidence_effective", raw))
    return {
        "stock_id": sid, "signal_date": session, "period": period, "direction": direction,
        "entry_price": close, "stop_price": stop, "atr": atr, "stop_mult": mult,
        "confidence": raw, "confidence_effective": effective, "industry": sig.get("industry"),
        "lorentzian_pred": pred, "regime": regime,
    }


def _price_window(prices, start_date, end_date):
    """Keep completed bars for the first ADV estimate, never future quotes."""
    result = {}
    for sid, frame in prices.items():
        dates = pd.to_datetime(frame["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        if dates.isna().any() or dates.duplicated().any():
            raise ValueError(f"Missing or duplicate daily session for {sid}")
        ordered = frame.assign(date=dates).sort_values("date")
        left = max(0, ordered.date.searchsorted(start_date) - 20)
        right = ordered.date.searchsorted(end_date, side="right")
        result[sid] = ordered.iloc[left:right].copy()
    return result


def _consistent_proposals(rows, prices):
    """The quote cannot revise the decision. Never borrow yesterday's price."""
    by_symbol = {sid: dict(zip(frame.date, frame.close)) for sid, frame in prices.items()}
    result = []
    for row in rows:
        sid, session = row["stock_id"], row["signal_date"]
        if sid in by_symbol:
            actual = _as_positive_float(by_symbol[sid].get(session))
            if actual is None or abs(actual - row["entry_price"]) > 1e-6:
                logger.warning("[bridge] %s %s 無一致的當日收盤價，略過訊號", sid, session)
                continue
        # Preserve the reason for symbols missing from the book entirely.
        # The execution engine will record no_price_data and cannot enter.
        result.append(row)
    return pd.DataFrame.from_records(result, columns=_SCAN_FIELDS)


def _market_session(info, day):
    """Retain the observed index or ETF close even during indicator warm-up."""
    unknown = {"regime": None, "symbol": None, "close": None}
    if isinstance(info, tuple) and len(info) == 2:
        regime, source = info
    elif isinstance(info, dict):
        regime, source = info.get("regime"), info
    else:
        return unknown
    if not isinstance(source, dict) or not isinstance(regime, str) or regime not in MARKET_REGIMES:
        return unknown
    # Some programmatic callers pass an explicit state without market prices.
    # Such a state can never supply a cash day on its own.
    if not source or set(source) == {"regime"}:
        return {**unknown, "regime": regime}
    symbol = source.get("source_symbol")
    date_key = source.get("source_date")
    close = _as_positive_float(source.get("current_close"))
    if (not isinstance(symbol, str) or symbol not in ("TAIEX", "0050")
            or not isinstance(date_key, str) or date_key != day or close is None):
        return unknown
    rows = source.get("source_rows")
    if type(rows) is not int or rows < 60:
        regime = None
    return {"regime": regime, "symbol": symbol, "close": close}


def _add_market_clocks(prices, sessions):
    """A close alone supplies a session, never an executable OHLCV quote."""
    for symbol in ("TAIEX", "0050"):
        clock = {day: s["close"] for day, s in sessions.items() if s["symbol"] == symbol}
        if not clock:
            continue
        if symbol in prices:
            actual = dict(zip(prices[symbol].date, prices[symbol].close))
            if any(_as_positive_float(actual.get(day)) != close for day, close in clock.items()):
                raise ValueError(f"Market reference changed during replay for {symbol}")
        else:
            frame = pd.DataFrame({"date": list(clock), "close": list(clock.values())})
            prices[symbol] = frame.reindex(columns=["date", "open", "high", "low", "close", "volume"])


def generate_backtest_signals(
    start_date: str,
    end_date: str,
    universe: Optional[List[str] | str] = None,
    offline: bool = True,
    pit_filter: Optional[bool] = None,
    **kwargs
) -> Tuple[pd.DataFrame, Dict[str, pd.DataFrame]]:
    """Run the scanner separately for each historical decision date.

    The PIT switch selects the scanner's dated financial filter. It cannot
    reconstruct companies missing from the input universe or prove that an
    underlying data vendor retained every vintage. Prices include up to 20
    earlier observations for liquidity calculations.
    """
    project_root = Path(__file__).resolve().parents[2]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    if type(pit_filter) is not bool:
        raise ValueError(
            "generate_backtest_signals 必須明確指定 pit_filter (True/False)。\n"
            "  True  = 強制啟用 core.pit_engine 法定財報/月營收申報截止日 Point-in-Time 過濾\n"
            "  False = 關閉基本面 PIT 法定時效過濾 (僅供對照實驗)"
        )

    from taiwan_strategy.facade import _ordered_stock_ids, generate_signals, get_market_regime_info
    from core.trading_calendar import get_trading_days

    # A single code stays a one-symbol universe, including leading zeros.
    # Only the named preset rebuilds the liquid universe for each historical day.
    import re
    liquid = isinstance(universe, str) and universe == "twse_liquid_200"
    if not liquid and universe is not None:
        if isinstance(universe, str) and not re.fullmatch(r"[0-9][0-9A-Z]{3,7}", universe.strip()):
            raise ValueError("Unknown universe preset or security code")
        universe = _ordered_stock_ids(universe)
    # 取得回測區間內的所有交易日
    trade_days = get_trading_days(start_date, end_date)
    if not trade_days:
        logger.warning(f"[backtest] 區間 {start_date} ~ {end_date} 內無交易日")
        return pd.DataFrame(columns=_SCAN_FIELDS), {}

    logger.info("[backtest] 開始逐日回放，共 %d 個交易日", len(trade_days))
    all_signals = []
    sessions = {}
    traded_stocks = set()

    for i, d in enumerate(trade_days):
        d_str = d.isoformat()
        raw = get_market_regime_info(as_of_date=d_str, offline=offline)
        sessions[d_str] = _market_session(raw, d_str)
        regime = sessions[d_str]["regime"]
        if i % 20 == 0:
            logger.info(f"[backtest] 進度: {i+1}/{len(trade_days)} 掃描決策日 {d_str} (Regime: {regime})")

        if regime is None or regime == "bear":
            continue

        if liquid:
            from core.data_loader import get_twse_stock_list
            from taiwan_strategy.universe.filters import get_liquid_universe
            names, _ = get_twse_stock_list(offline=offline)
            day_universe = get_liquid_universe(
                all_stock_ids=list(names), min_avg_volume=500_000, as_of_date=d_str,
            )
            if not day_universe:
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
            portfolio_replay=True,
            pit_filter=pit_filter,
        )
        
        allowed = set(day_universe) if day_universe is not None else None
        for sig in daily_signals:
            proposal = _proposal(sig, d_str, regime, allowed)
            if proposal is not None:
                all_signals.append(proposal)
                traded_stocks.add(proposal["stock_id"])

    prices = fetch_price_data(sorted(traded_stocks), offline=offline) if traded_stocks else {}
    prices = _price_window(prices, start_date, end_date)
    proposals = _consistent_proposals(all_signals, prices)
    _add_market_clocks(prices, sessions)
    # Presence of this timeline distinguishes scanner coverage from arbitrary
    # rule studies whose complete calendar is supplied by the caller.
    proposals.attrs["market_sessions"] = sessions
    return proposals, prices
