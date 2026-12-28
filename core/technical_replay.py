"""Auditable crossover and MACD studies for dated Taiwan cash bars."""
from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import math
from pathlib import Path
import re

from core.forming_bar_fix import settled_session
from core.frozen_prices import DEMO_SPLIT, split_history
from core.indicators import ema_series, sma_series
from core.replay_attribution import measured_risk
from core.tick_mesh import ceil_to_tick, floor_to_tick, get_tick_size, is_valid_tick_price, tw_tick_flags
from core.trading_calendar import has_calendar_coverage, is_trading_day, next_trading_day
from core.trading_constants import (
    DEFAULT_BROKER_DISCOUNT, MIN_COMMISSION_TWD, TW_EQUITY_DAILY_LIMIT, commission_rate, sell_tax_rate,
)
from core.trading_friction import TradingFrictionEngine

LOT = TradingFrictionEngine.DEFAULT_SAMPLE_SHARES
DEFAULT_CAPITAL = 10_000_000
CASH_TICKER = re.compile(r"((?:[1-9]\d{3}|00\d{2,4}[A-Z]?))(?:\.(TW|TWO))?")


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _positive(x):
    return type(x) in (float, int) and math.isfinite(x) and x > 0


def _cents(value):
    return int(Decimal(str(value)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP) * 100)


def _charges(price, code, sell):
    from core.oms.settlements import twse_charge

    # The risk-reward helper estimates an unrounded cost per share. A settled
    # fill instead rounds the commission and tax independently, once per leg.
    notional = _cents(price) * LOT / 100
    return {
        "commission_twd": twse_charge(notional, commission_rate(), MIN_COMMISSION_TWD),
        "tax_twd": twse_charge(notional, sell_tax_rate(code=code)) if sell else 0.,
        "slippage_twd": _cents(LOT * .5 * get_tick_size(price, **tw_tick_flags(code))) / 100,
    }


def _code(symbol):
    match = CASH_TICKER.fullmatch(symbol.upper()) if isinstance(symbol, str) else None
    _check(match, "TW_CASH_BARS_REQUIRED")
    return match[1]


def demo_bars(symbol):
    """Read the named exchange only. Rebase the one known raw split archive once."""
    code = _code(symbol)
    root = Path(__file__).resolve().parents[1] / "examples" / "demo_snapshot"
    board = CASH_TICKER.fullmatch(symbol.upper())[2]
    matching = [b for b in ("TW", "TWO") if (root / "tw_cache" / f"{code}_{b}.json").is_file()]
    _check(len(matching) == 1 and (not board or board == matching[0]), "MISSING_DEMO_SYMBOL")
    path = root / "price_cache" / f"{code}.csv"
    with path.open(encoding="utf-8-sig", newline="") as src:
        rows = list(csv.DictReader(src, strict=True))
    if code == DEMO_SPLIT["symbol"]:
        rows = split_history(path, rows)
    rows = [row for row in rows if float(row["volume"]) != 0]
    return ([r["date"] for r in rows], *([float(r[key]) for r in rows]
             for key in ("open", "high", "low", "close", "volume")))


def _validate(code, dates, opens, closes, volumes, start):
    flags = tw_tick_flags(code)
    previous = None
    cutoff = settled_session()
    for i in range(start, len(dates)):
        _check(isinstance(dates[i], str), "INVALID_SESSION")
        day = date.fromisoformat(dates[i])
        _check(day.isoformat() == dates[i] and has_calendar_coverage(day) and is_trading_day(day)
               and day <= cutoff, "INVALID_OR_UNSETTLED_SESSION")
        _check(previous is None or next_trading_day(previous) == day, "MISSING_OR_DUPLICATE_SESSION")
        previous = day
        _check(_positive(volumes[i]) and float(volumes[i]).is_integer(), "INVALID_VOLUME")
        _check(all(_positive(x) and is_valid_tick_price(x, **flags) for x in (opens[i], closes[i])),
               "INVALID_EXECUTION_PRICE")


def crossover(symbol, dates, opens, closes, volumes, *, lookback=60, hold=5,
              signal="sma_cross", capital=DEFAULT_CAPITAL):
    """Buy one round lot after a settled cross. Hold day one starts at the next open."""
    code = _code(symbol)
    _check(type(lookback) is int and 1 <= lookback <= 1250 and type(hold) is int and 2 <= hold <= 252,
           "INVALID_TEST_HORIZON")
    _check(isinstance(signal, str) and signal in ("sma_cross", "ema_cross"), "INVALID_CROSSOVER")
    _check(_positive(capital) and capital <= 1e12 and _cents(capital) / 100 == capital, "INVALID_CAPITAL")
    _check(isinstance(closes, (list, tuple)), "DATED_BARS_REQUIRED")
    _check(all(isinstance(col, (list, tuple)) and len(col) == len(closes)
               for col in (closes, opens, dates, volumes)), "DATED_BARS_REQUIRED")
    n = len(closes)
    start = n - lookback
    _check(start >= 20, "INSUFFICIENT_CROSSOVER_HISTORY")
    # A finite SMA needs exactly 20 preceding observations. EMA carries the entire prior path.
    first = 0 if signal == "ema_cross" else start - 20
    _validate(code, dates, opens, closes, volumes, first)
    average = sma_series if signal == "sma_cross" else ema_series
    fast, slow = (average(closes[first:], p) for p in (5, 20))
    cash = _cents(capital)
    daily = [{"date": dates[start - 1], "total_equity": cash / 100}]
    completed, skipped, deferred = [], [], []
    position = pending = None
    flags = tw_tick_flags(code)
    for i in range(start, n):
        day, price = dates[i], closes[i]
        # This is a conservative research screen based on the prior close. We do
        # not know the official ex-rights reference or order queue from daily bars.
        if pending is not None:
            fill = opens[i]
            charges = _charges(fill, code, False)
            entry_cost = sum(_cents(amount) for amount in charges.values())
            spend = _cents(fill) * LOT + entry_cost
            upper = floor_to_tick(round(closes[i - 1] * (1 + TW_EQUITY_DAILY_LIMIT), 6), **flags)
            if fill >= upper or cash < spend:
                skipped.append({"signal_date": pending, "entry_date": day,
                                "reason": "AT_UPPER_BOUND" if fill >= upper else "INSUFFICIENT_CASH"})
            else:
                cash -= spend
                position = {"signal_date": pending, "entry_date": day, "entry_price": fill,
                            "quantity": LOT, "entry_cost_twd": entry_cost / 100, "sessions": 0,
                            "entry_charges": charges}
            pending = None

        if position is not None:
            position["sessions"] += 1
            if position["sessions"] >= hold:
                lower = ceil_to_tick(round(closes[i - 1] * (1 - TW_EQUITY_DAILY_LIMIT), 6), **flags)
                if price <= lower:
                    deferred.append(day)
                else:
                    charges = _charges(price, code, True)
                    sell_cost = sum(_cents(amount) for amount in charges.values())
                    cash += _cents(price) * LOT - sell_cost
                    gross = (_cents(price) - _cents(position["entry_price"])) * LOT
                    costs = _cents(position["entry_cost_twd"]) + sell_cost
                    base = _cents(position["entry_price"]) * LOT + _cents(position["entry_cost_twd"])
                    completed.append({
                        **position, "exit_date": day, "exit_price": price, "exit_cost_twd": sell_cost / 100,
                        "exit_charges": charges, "gross_twd": gross / 100, "costs_twd": costs / 100,
                        "net_twd": (gross - costs) / 100, "net_return_pct": 100 * (gross - costs) / base,
                    })
                    position = None
        # Decisions use today's close only after all today's fills. A final-day
        # signal stays pending and a final-day sale is counted exactly once.
        j = i - first
        if position is None and fast[j - 1] <= slow[j - 1] and fast[j] > slow[j]:
            pending = day
        nav = cash + (_cents(price) * LOT if position else 0)
        daily.append({"date": day, "total_equity": nav / 100})

    risk = measured_risk(daily)
    wins = sum(t["net_twd"] > 0 for t in completed)
    realized = sum(_cents(t["net_twd"]) for t in completed)
    costs = sum(_cents(t["costs_twd"]) for t in completed)
    floating = 0
    if position:
        costs += _cents(position["entry_cost_twd"])
        floating = (_cents(closes[-1]) - _cents(position["entry_price"])) * LOT - _cents(position["entry_cost_twd"])
        position.update(mark_price=closes[-1], unrealized_net_twd=floating / 100)
    change = _cents(daily[-1]["total_equity"]) - _cents(capital)
    _check(change == realized + floating, "CROSSOVER_NAV_MISMATCH")
    active = bool(completed or position)
    return {
        "status": "success", "basis": "TW_CROSSOVER", "symbol": code, "signal": signal,
        "start_date": dates[start], "end_date": dates[-1], "sessions": lookback,
        "hold_sessions": hold, "shares_per_trade": LOT,
        "initial_capital_twd": capital, "cash_twd": cash / 100, "equity_twd": daily[-1]["total_equity"],
        "net_twd": change / 100, "realized_net_twd": realized / 100, "costs_twd": costs / 100,
        "sell_tax_rate": sell_tax_rate(code=code), "commission_discount": DEFAULT_BROKER_DISCOUNT,
        "slippage_ticks_per_leg": .5, "trades": len(completed), "wins": wins,
        "winrate": 100 * wins / len(completed) if completed else None,
        "total_ret": 100 * change / _cents(capital) if active else None,
        "avg_ret": math.fsum(t["net_return_pct"] for t in completed) / len(completed) if completed else None,
        "max_drawdown": risk["max_drawdown_pct"] if active else None,
        "timeline": risk["timeline"], "closed": completed, "pending_signal": pending,
        "position": position, "skipped": skipped, "deferred_exit_dates": deferred,
    }


def _bars(symbol, source):
    from core.trading_constants import is_foreign_currency_etf

    _check(not is_foreign_currency_etf(_code(symbol)), "UNSUPPORTED_QUOTE_CURRENCY")
    _check(source in ("demo", "local"), "INVALID_PRICE_SOURCE")
    if source == "demo":
        data = demo_bars(symbol)
    else:
        from core.data_router import DataRouter
        data = DataRouter().get_ohlcv(symbol, force_source="TERTIARY")
    _check(data and len(data) == 6 and data[0], "NO_LOCAL_HISTORY")
    return data


def study(symbol, *, source, lookback=60, hold=5, signal="sma_cross", capital=DEFAULT_CAPITAL):
    dates, opens, _high, _low, closes, volumes = _bars(symbol, source)
    return {"source": source, **crossover(symbol, dates, opens, closes, volumes,
            lookback=lookback, hold=hold, signal=signal, capital=capital)}


def describe(result):
    r = result
    family = "SMA" if r["signal"] == "sma_cross" else "EMA"
    lines = [
        f"{r['symbol']}  {family} 5/20 金叉研究  {r['start_date']} – {r['end_date']}  {r['sessions']} 個交易日",
        f"本金 {r['initial_capital_twd']:,.2f} 元。訊號次日開盤買一張，進場當日算第 1 天，第 {r['hold_sessions']} 天收盤賣出。",
        f"手續費按牌告費率的 {r['commission_discount']:.0%} 計，賣出稅率 {r['sell_tax_rate']:.2%}，"
        f"每側估半檔滑價。未計股利、配股與排隊成交。",
    ]
    for t in r["closed"]:
        lines.append(
            f"訊號 {t['signal_date']}  買 {t['entry_date']} @ {t['entry_price']:g}  "
            f"賣 {t['exit_date']} @ {t['exit_price']:g}  成本 {t['costs_twd']:,.2f}  淨損益 {t['net_twd']:+,.2f} 元"
        )
    if r["trades"]:
        lines.append(f"已平倉 {r['trades']} 筆，樣本內勝率 {r['winrate']:.2f}%，平均每筆淨報酬 {r['avg_ret']:+.3f}%。")
    else:
        lines.append("無已平倉交易，無法估計勝率。")
    if r["position"]:
        lines.append(f"未平倉 {r['position']['quantity']} 股，按期末收盤價評價，尚未扣除賣出費稅。")
    if r["pending_signal"]:
        lines.append(f"最後訊號 {r['pending_signal']} 尚無次日開盤價。")
    if r["skipped"] or r["deferred_exit_dates"]:
        lines.append(f"因價格限制或現金不足放棄進場 {len(r['skipped'])} 次，延後出場 {len(r['deferred_exit_dates'])} 天。")
    if r["total_ret"] is not None:
        lines.append(
            f"累計成本 {r['costs_twd']:,.2f} 元，帳戶淨損益 {r['net_twd']:+,.2f} 元，"
            f"報酬 {r['total_ret']:+.4f}%，按每日淨值計算最大回撤 {r['max_drawdown']:.4f}%。"
        )
    lines.append("研究結果受樣本期間與未投入現金影響，無法推算未來勝率或建議倉位。")
    return "\n".join(lines)


MACD_RULES = {
    "a": "順勢回檔", "b": "零軸突破", "c": "底背離反轉", "d": "KD 反彈", "e": "布林通道",
}


def macd_study(symbol, *, source, rule="a", capital=1_000_000, as_of=None):
    """Trace one rule over an explicit history. No scan, ranking or account writes."""
    from core.macd_strategy_engine import MACDEventDrivenBacktester
    from core.trading_constants import MAX_SINGLE_POSITION_PCT, STATUTORY_COMMISSION_RATE

    _check(isinstance(rule, str) and rule in MACD_RULES, "INVALID_MACD_RULE")
    _check(_positive(capital) and capital <= 1e12 and _cents(capital) / 100 == capital, "INVALID_CAPITAL")
    code = _code(symbol)
    data = _bars(symbol, source)
    _check(all(isinstance(col, (list, tuple)) and len(col) == len(data[0]) for col in data),
           "DATED_BARS_REQUIRED")
    if as_of is not None:
        _check(isinstance(as_of, str) and data[0].count(as_of) == 1, "MISSING_MACD_SESSION")
        end = data[0].index(as_of) + 1
        data = tuple(col[:end] for col in data)
    dates, opens, highs, lows, closes, volumes = data
    _check(len(dates) >= 60, "INSUFFICIENT_MACD_HISTORY")
    # Only the verified 0052 demo has rebased pre-split indicator observations.
    # Its first execution window is entirely after trading resumed.
    split = source == "demo" and code == DEMO_SPLIT["symbol"]
    start = dates.index(DEMO_SPLIT["resumed"]) if split else 0
    _check(start <= 49, "SPLIT_IN_EXECUTION_WINDOW")
    _validate(code, dates, opens, closes, volumes, start)
    flags = tw_tick_flags(code)
    _check(all(_positive(x) and is_valid_tick_price(x, **flags)
               for col in (highs, lows) for x in col[start:]), "INVALID_EXECUTION_PRICE")
    risk, slippage = 0.005, 0.0005
    report = MACDEventDrivenBacktester.run_backtest(
        *data, symbol=code, strategy_name="strategy_" + rule, initial_capital=capital,
        commission_rate=STATUTORY_COMMISSION_RATE, slippage_rate=slippage, risk_per_trade=risk,
    )
    return {
        "status": "OK", "source": source, "rule": rule, "history_start": dates[0],
        "start_date": dates[50], "end_date": dates[-1], "sessions": len(dates) - 50,
        "initial_capital_twd": capital, "warmup_bars": 50, "split_adjustment": DEMO_SPLIT if split else None,
        "assumptions": {
            "risk_per_trade": risk, "max_single_exposure": MAX_SINGLE_POSITION_PCT,
            "commission_rate": STATUTORY_COMMISSION_RATE, "minimum_commission_twd": 0,
            "sell_tax_rate": sell_tax_rate(code=code), "slippage_per_side": slippage,
        },
        "closed_net_twd": round(sum(t["pnl"] for t in report.trades), 2),
        **report.to_dict(),
    }


def describe_macd(r):
    last = r["equity_curve"][-1]
    model = r["assumptions"]
    source = "內附歷史快照" if r["source"] == "demo" else "本機歷史快取"
    lines = [
        f"{r['symbol']}  MACD {r['rule'].upper()} · {MACD_RULES[r['rule']]}  {source}  "
        f"{r['start_date']} – {r['end_date']}  {r['sessions']} 個交易日",
        f"起始 {r['initial_capital_twd']:,.2f} 元，計畫停損風險 {model['risk_per_trade']:.2%}，"
        f"單檔上限 {model['max_single_exposure']:.0%}。跳空可能超過風險預算。",
        f"每側滑價 {model['slippage_per_side']:.2%}、手續費 {model['commission_rate']:.4%}（無低消），"
        f"賣出稅 {model['sell_tax_rate']:.2%}。未計股利或排隊成交。",
    ]
    for t in r["trades"]:
        lines.append(f"確認 {t['confirmation_time']}　買 {t['entry_time']} @ {t['entry_price']:g}，"
                     f"{t['position_size']} 股　結清 {t['exit_time']}（{len(t['exit_fills'])} 次賣出）"
                     f"　淨損益 {t['pnl']:+,.2f} 元")
    lines += [
        f"已平倉 {r['trade_count']} 筆，合計 {r['closed_net_twd']:+,.2f} 元。"
        f"次日未進場 {len(r['rejections'])} 次。",
        f"期末現金 {last['cash']:,.2f} 元，持有 {last['shares']:,} 股，市值 {last['market_value']:,.2f} 元。"
        f"累計已扣費稅 {last['paid_costs']:,.2f} 元。",
        f"期末淨值 {last['total_equity']:,.2f} 元，含未平倉報酬 {r['total_return_pct']:+.2f}%，"
        f"最大回撤 {r['max_drawdown_pct']:.2f}%。",
    ]
    if r["pending_order"]:
        action = {"BUY": "進場", "REDUCE": "減碼", "EXIT": "出場"}[r["pending_order"]]
        lines.append(f"尚待下一交易日開盤模擬{action}。")
    elif r["setup_events"] and r["setup_events"][-1]["event"] == "pending":
        lines.append(f"{r['setup_events'][-1]['key_date']} 關鍵 K 線仍待收盤突破與量能確認。")
    return "\n".join(lines)
