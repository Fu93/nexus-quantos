#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""單一限價計畫的紙上回放與日誌。

V3 只讀已收盤的整小時。訊號價僅供參考，成交按限價或較好的開盤價。
日誌保留舊版已結算列。固定 R 損益是風險估算，不含即時部位數量。
"""

import csv
from datetime import datetime
from io import StringIO
from math import isfinite
import json
import os
from pathlib import Path
import re
import sys
import time

pwd = os.path.dirname(os.path.abspath(__file__))
if not __package__ and os.path.dirname(pwd) not in sys.path:
    sys.path.insert(0, os.path.dirname(pwd))

from core import market_time as mt
from core.atomic_storage import atomic_write, exclusive_lock
from pipelines import hist_data_fetch as hdf

# V1.0 固化參數(唯讀, 不在此調整; 這裡只引用, 不改動核心)
SL_MULT = 2.25
RR = 1.0
TIME_STOP_BARS = 4  # 4根4h = 16h 時間止損
SLIP_PCT = 0.00075  # 假設滑點+手續費 0.075%(量化規範V1.0內建)
BAR_MS_1H = 3600000  # 1h K棒毫秒(時間止損「收盤跨窗」判定用)
LOG_DIR = os.path.join(os.path.dirname(pwd), "data", "paper_logs")

# Signals have minute resolution. A newly published setup cannot rely on an
# earlier print within that minute. The first full subsequent hour is eligible.
ASSUMPTION_VERSION = "v3_settled_hours"
_CLOSED_REASONS = ("SL", "TP", "時間止損")
FINAL_REASONS = (*_CLOSED_REASONS, "未觸及進場區", "無效進場區")
_OPEN_REASONS = ("等待進場", "持有中", "時窗外(資料不足)")


def _price(x):
    return type(x) in (int, float) and 0 < x <= 1e15


def _valid_bar(row):
    if not isinstance(row, dict) or type(row.get("ts_ms")) is not int:
        return False
    if "confirm" in row and str(row["confirm"]) != "1":
        return False
    if not all(_price(row.get(key)) for key in ("o", "h", "l", "c")):
        return False
    return row["l"] <= min(row["o"], row["c"]) <= max(row["o"], row["c"]) <= row["h"]


def _resolve_entry(direction, zone_low, zone_high, bars):
    """The signal quote is context only. Require a later executable limit touch."""
    for index, row in enumerate(bars):
        if not _valid_bar(row):
            return "invalid_bar", None, None
        if direction == "long" and row["l"] <= zone_high:
            return "zone_touch", min(row["o"], zone_high), index
        if direction == "short" and row["h"] >= zone_low:
            return "zone_touch", max(row["o"], zone_low), index
    return "zone_not_touched", None, None


def _atr7(h, l, c):
    n = len(c)
    if n <= 7:
        return None
    tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, n)]
    return sum(tr[-7:]) / 7


def _log_path(datestr=None):
    ds = datestr.replace("-", "") if datestr is not None else mt.now_naive().strftime("%Y%m%d")
    if not re.fullmatch(r"[0-9]{8}", ds):
        raise ValueError("Invalid signal date")
    datetime.strptime(ds, "%Y%m%d")
    return os.path.join(LOG_DIR, f"paper_trade_log_{ds}.csv")


CSV_FIELDS = [
    "ts",
    "symbol",
    "direction",
    "entry_price",
    "sl",
    "tp",
    "exit_reason",
    "exit_price",
    "exit_time",
    "holding_hours",
    "actual_slippage",
    "peak_drawdown_pct",
    "cost_ratio_pct",
    "note",
    # 2026-10-03 新增（評價報告 2-2）。一律附加在既有 14 欄之後 —— 舊列
    # 的前 14 欄因此仍正確對齊，新欄位讀出來是 None，語意正好等於
    # 「這筆用舊的 v1_midpoint 假設」。
    "entry_mode",
    "zone_low",
    "zone_high",
    "fill_bar_time",
    "assumption_version",
    "settled_at_ms",
    "risk_fraction",
]


def _closed_rows(raw, width, end, after=0):
    if not isinstance(raw, (tuple, list)) or not raw:
        return None
    selected = []
    for bar in raw:
        stamp = bar.get("ts_ms") if isinstance(bar, dict) else None
        if type(stamp) is not int or stamp <= 0:
            return None
        if after < stamp and stamp + width <= end:
            selected.append(bar)
    return selected


def _check_interval(rows, step):
    return all(_valid_bar(row) for row in rows) and all(
        b["ts_ms"] - a["ts_ms"] == step for a, b in zip(rows, rows[1:])
    )


def _signal_epoch(ts_signal):
    """An offset-free London minute inside a clock change has no unique instant."""
    origin = mt.epoch_ms(ts_signal)
    if origin is None:
        return None
    zone = mt._zone()
    if zone is None:
        return None
    try:
        wall = datetime.fromisoformat(ts_signal)
    except (ValueError, TypeError):
        return None
    if wall.replace(tzinfo=zone, fold=0).utcoffset() != wall.replace(tzinfo=zone, fold=1).utcoffset():
        return None
    return origin


def simulate_trade(
    symbol,
    direction,
    ts_signal,
    entry_area_low,
    entry_area_high,
    sl_mult=SL_MULT,
    rr=RR,
    time_bars=TIME_STOP_BARS,
    signal_price=None,
):
    """Fetch public history for the existing single-plan paper model."""
    now = int(time.time() * 1000)
    origin = _signal_epoch(ts_signal)
    if not _valid_plan(
        symbol,
        direction,
        origin,
        now,
        entry_area_low,
        entry_area_high,
        sl_mult,
        rr,
        time_bars,
        signal_price,
    ):
        return None
    # Eight closed 4h bars plus the partial day before the signal.
    days = (now - origin) // 86400000 + 3
    k4 = hdf.fetch_klines_hist(symbol, "4h", days)
    k1 = hdf.fetch_klines_hist(symbol, "1h", days)
    return replay_bars(
        symbol,
        direction,
        ts_signal,
        entry_area_low,
        entry_area_high,
        k4,
        k1,
        now,
        sl_mult=sl_mult,
        rr=rr,
        time_bars=time_bars,
        signal_price=signal_price,
    )


def _valid_plan(symbol, direction, origin, now, low, high, sl_mult, rr, time_bars, quote):
    return (
        isinstance(symbol, str)
        and re.fullmatch(r"[A-Z0-9]{1,24}(?:USDT|USDC|BUSD)", symbol)
        and type(origin) is int
        and type(now) is int
        and 0 < origin <= now
        and type(time_bars) is int
        and time_bars > 0
        and _price(sl_mult)
        and _price(rr)
        and direction in ("long", "short")
        and _price(low)
        and _price(high)
        and low < high
        and (quote is None or _price(quote))
    )


def replay_bars(
    symbol,
    direction,
    ts_signal,
    entry_area_low,
    entry_area_high,
    k4,
    k1,
    as_of_ms,
    *,
    sl_mult=SL_MULT,
    rr=RR,
    time_bars=TIME_STOP_BARS,
    signal_price=None,
):
    """Replay a paper plan without I/O, a clock read or access to an account.

    The entry and holding windows each have `time_bars * 4` hourly observations.
    The latter includes the entry hour. Barrier outcomes are known at bar close.
    """
    origin = _signal_epoch(ts_signal)
    if not _valid_plan(
        symbol,
        direction,
        origin,
        as_of_ms,
        entry_area_low,
        entry_area_high,
        sl_mult,
        rr,
        time_bars,
        signal_price,
    ):
        return None
    hour = BAR_MS_1H
    history = _closed_rows(k4, 4 * hour, origin)
    if (
        not history
        or len(history) < 8
        or not _check_interval(history[-8:], 4 * hour)
        or origin - (history[-1]["ts_ms"] + 4 * hour) > 4 * hour
    ):
        return None
    atr = _atr7(*[[r[field] for r in history[-8:]] for field in ("h", "l", "c")])
    if not _price(atr):
        return None

    hours = time_bars * 4
    rows = _closed_rows(k1, hour, as_of_ms, origin)
    first_open = origin + hour - (origin - history[-1]["ts_ms"]) % hour
    if rows is None or (rows and rows[0]["ts_ms"] != first_open):
        return None
    if not rows and as_of_ms >= first_open + hour:
        return None
    mode, reference, index = _resolve_entry(direction, entry_area_low, entry_area_high, rows[:hours])
    first = rows[:hours] if index is None else rows[: index + 1]
    if mode == "invalid_bar" or not _check_interval(first, hour):
        return None
    record = {k: None for k in CSV_FIELDS}
    record.update(
        ts=ts_signal,
        symbol=symbol,
        direction=direction,
        entry_mode=mode,
        zone_low=entry_area_low,
        zone_high=entry_area_high,
        assumption_version=ASSUMPTION_VERSION,
        exit_time="",
        fill_bar_time="",
        note=f"entry_hours={hours}, hold_hours={hours}, sl_mult={sl_mult}, rr={rr}",
    )
    if index is None:
        if len(rows) < hours and rows and rows[-1]["ts_ms"] + 2 * hour <= as_of_ms:
            return None
        record.update(
            exit_reason="未觸及進場區" if len(rows) >= hours else "等待進場",
            holding_hours=0,
            cost_ratio_pct=0.0,
        )
        return record

    side = 1 if direction == "long" else -1
    stop = reference - side * sl_mult * atr
    target = reference + side * rr * sl_mult * atr
    entry = reference * (1 + side * SLIP_PCT)
    if not all(_price(x) for x in (stop, target, entry)):
        return None
    filled = rows[index]["ts_ms"]
    worst = 0.0
    reason = "持有中"
    for i, bar in enumerate(rows[index : index + hours]):
        if not _valid_bar(bar) or bar["ts_ms"] != filled + i * hour:
            return None
        adverse = bar["l"] if side == 1 else bar["h"]
        favorable = bar["h"] if side == 1 else bar["l"]
        end = bar["ts_ms"] + hour
        if side * (adverse - stop) <= 0:
            reason = "SL"
            price = min(bar["o"], stop) if side == 1 else max(bar["o"], stop)
            # The subsequent low/high may already be outside the position.
            worst = max(worst, side * (entry - price * (1 - side * SLIP_PCT)) / entry)
            break
        worst = max(worst, side * (entry - adverse) / entry)
        # A favorable extreme can predate an intrabar limit touch.
        if i > 0 and side * (favorable - target) >= 0:
            reason, price = "TP", target
            break
        if i + 1 == hours:
            reason, price = "時間止損", bar["c"]
            break
    else:
        if end + hour <= as_of_ms:
            return None
        price = bar["c"]

    closed = reason != "持有中"
    effective = price * (1 - side * SLIP_PCT) if closed else price
    record.update(
        entry_price=entry,
        sl=stop,
        tp=target,
        exit_reason=reason,
        exit_price=effective,
        exit_time=mt.epoch_to_str(end) if closed else "",
        settled_at_ms=end if closed else None,
        holding_hours=i + 1,
        actual_slippage=SLIP_PCT * 100,
        peak_drawdown_pct=round(100 * worst, 4),
        cost_ratio_pct=100 * SLIP_PCT * (1 + (price / reference if closed else 0.0)),
        fill_bar_time=mt.epoch_to_str(filled),
    )
    return record


def _key(record):
    return record["ts"], record["symbol"], record["direction"]


def read_records(path):
    """Require the known header and retain all values in legacy 14-field rows."""
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, None)
        if header not in (CSV_FIELDS, CSV_FIELDS[:19], CSV_FIELDS[:14]):
            raise ValueError(f"Unrecognized paper log header in {path.name}")
        rows = []
        for row in reader:
            if len(row) not in (14, 19, len(CSV_FIELDS)) or not all(row[:3]):
                raise ValueError(f"Incomplete paper log in {path.name}")
            rows.append(dict(zip(CSV_FIELDS, row)))
    return rows


def _merge(records, rec):
    key = _key(rec)
    old = records.get(key)
    if old is not None:
        if old["exit_reason"] in FINAL_REASONS:
            return False
        if old["exit_reason"] == "持有中":
            if rec["exit_reason"] not in (*_CLOSED_REASONS, "持有中"):
                return False
            if float(rec["holding_hours"]) < float(old["holding_hours"]):
                return False
            if rec.get("assumption_version") == old.get("assumption_version") == ASSUMPTION_VERSION:
                if rec["fill_bar_time"] != old["fill_bar_time"] or any(
                    float(rec[k]) != float(old[k]) for k in ("entry_price", "sl", "tp")
                ):
                    raise ValueError("Changed fill on an existing paper position")
                if rec["exit_reason"] in _CLOSED_REASONS and int(rec["holding_hours"]) == int(
                    old["holding_hours"]
                ):
                    raise ValueError("Inconsistent outcome for a previously settled hour")
    records[key] = rec
    return True


def publish_records(datestr, records):
    """Re-read under the day lock. Never finalize a loss before its risk entry."""
    path = Path(_log_path(datestr))
    with exclusive_lock(path.with_suffix(".lock")):
        current = {}
        for old in read_records(path):
            _merge(current, old)
        changed = set()
        for rec in records:
            stamp, symbol, direction = _key(rec)
            if (
                not stamp
                or _log_path(stamp[:10]) != str(path)
                or not symbol
                or direction not in ("long", "short")
                or rec.get("exit_reason") not in (*FINAL_REASONS, *_OPEN_REASONS)
            ):
                raise ValueError("Invalid paper record")
            if _merge(current, dict(rec)):
                changed.add(_key(rec))
        if not changed:
            return str(path)
        for key in changed:
            rec = current[key]
            if (
                rec["exit_reason"] in _CLOSED_REASONS
                and rec.get("assumption_version") == ASSUMPTION_VERSION
            ):
                rec["risk_fraction"] = os.environ.get("RISK_PCT", "0.0075")
                if _paper_returns(rec) is None or _settled_ms(rec) is None:
                    raise ValueError("Invalid price, risk or settlement time")
        stream = StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(current[key] for key in sorted(current))
        if breaker_enabled():
            for key in sorted(changed):
                rec = current[key]
                if rec["exit_reason"] in _CLOSED_REASONS and not record_breaker_pnl(rec):
                    raise RuntimeError("Paper P&L unavailable, day left unmodified for retry")
        atomic_write(path, stream.getvalue().encode("utf-8"))
    return str(path)


def log_trade(rec):
    """Persist one update with the same semantics as the scheduled job."""
    return publish_records(rec["ts"][:10], [rec])


_BREAKER = None  # 斷路器單例快照(延遲載入, 測試可注入)


def _breaker():
    """延遲載入 core.circuit_breaker.CircuitBreaker 單例。
    PnL DB 路徑: <專案根>/data/circuit_breaker.db (CircuitBreaker 以 __file__ 反推,
    Windows 路徑用 os.path 解析; data/ 目錄由其建構子 makedirs 確保存在)。"""
    global _BREAKER
    if _BREAKER is None:
        from core.circuit_breaker import CircuitBreaker

        _BREAKER = CircuitBreaker()
    return _BREAKER


def breaker_enabled():
    """斷路器通電開關(預設開=保守)。ENABLE_CIRCUIT_BREAKER=0/false/no/off → 關閉"""
    return str(os.environ.get("ENABLE_CIRCUIT_BREAKER", "1")).strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _paper_returns(rec):
    """Fixed-risk proxy only. Quote prices, effective fills and P&L stay separate."""
    if rec.get("exit_reason") not in _CLOSED_REASONS or rec.get("direction") not in ("long", "short"):
        return None
    if any(isinstance(rec.get(k), bool) for k in ("entry_price", "exit_price", "sl")):
        return None
    try:
        entry, exitp, stop = (float(rec[k]) for k in ("entry_price", "exit_price", "sl"))
        rate = rec.get("risk_fraction")
        risk = float(os.environ.get("RISK_PCT", 0.0075) if rate in (None, "") else rate)
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    side = 1 if rec["direction"] == "long" else -1
    if not all(_price(p) for p in (entry, exitp, stop)) or not 0 < risk <= 1:
        return None
    if side * (entry - stop) <= 0:
        return None
    if rec.get("assumption_version") == ASSUMPTION_VERSION:
        # The raw stop in the log excludes the exit leg, the settled price includes it.
        stop *= 1 - side * SLIP_PCT
    trade_ret = side * (exitp - entry) / entry
    pnl_pct = risk * side * (exitp - entry) / abs(entry - stop)
    if isfinite(trade_ret) and isfinite(pnl_pct):
        return trade_ret, pnl_pct
    return None


def _settled_ms(rec):
    """Preserve the exact observed close, including the repeated London hour."""
    if rec.get("assumption_version") != ASSUMPTION_VERSION:
        return mt.epoch_ms(rec.get("exit_time") or rec.get("ts"))
    stamp = rec.get("settled_at_ms")
    if isinstance(stamp, str) and stamp.isascii() and stamp.isdigit() and len(stamp) <= 15:
        stamp = int(stamp)
    start = _signal_epoch(rec.get("ts"))
    if (
        type(stamp) is not int
        or not start
        or not start < stamp < 10**14
        or mt.epoch_to_str(stamp) != rec.get("exit_time")
    ):
        return None
    return stamp


def record_breaker_pnl(rec):
    """Record a single fixed-risk estimate. Gaps can lose more than one budget."""
    if not breaker_enabled():
        return False
    try:
        returns = _paper_returns(rec)
        equity = float(os.environ.get("ACCOUNT_EQUITY", 10000.0))
        settled = _settled_ms(rec)
        if (
            not returns
            or not settled
            or not _price(equity)
            or not isfinite(equity * returns[1])
            or not rec.get("symbol")
            or not rec.get("ts")
        ):
            return False
        key = f"paper|{rec['symbol']}|{rec['ts']}|{rec['exit_reason']}"
        if rec.get("assumption_version") == ASSUMPTION_VERSION:
            key = f"paper|{rec['symbol']}|{rec['ts']}|{rec['direction']}"
        return bool(
            _breaker().record_trade(
                rec["symbol"],
                equity * returns[1],
                equity,
                trade_type="paper",
                dedup_key=key,
                settled_at_ms=settled,
            )
        )
    except Exception as exc:
        print(f"斷路器 PnL 記錄失敗 {exc}")
        return False


# ── 連敗/回撤狀態檔(跨行程可靠; crypto_futures.drawdown_de_risk 讀此檔) ──
STREAK_STATE_PATH = os.path.join(os.path.dirname(pwd), "data", "crypto_streak_state.json")
_MIN_DD_SAMPLE = 5  # 權益曲線最少已結算樣本; 不足 → dd=0 不動作(誠實標示, 不虛構回撤)


def collect_closed_trades(log_dir=None):
    """掃描 data/paper_logs/paper_trade_log_*.csv 的已結算列(SL/TP/時間止損), 依出場時間排序。
    回傳 list[dict]: symbol/exit_time/trade_ret(定向報酬率)/pnl_pct(帳戶級報酬率, 固定R反推)。
    (若未來 forward_validate 落庫結算結果, 可在此併入第二來源; 目前結算僅存在記憶體。)"""
    out = []
    for fp in sorted(Path(log_dir or LOG_DIR).glob("paper_trade_log_*.csv")):
        unique = {}
        for row in read_records(fp):
            _merge(unique, row)
        for row in unique.values():
            if row["exit_reason"] not in _CLOSED_REASONS:
                continue
            returns = _paper_returns(row)
            stamp = _settled_ms(row)
            if not returns or not stamp:
                raise ValueError(f"Unreadable paper settlement in {fp.name}")
            out.append(
                {
                    "symbol": row["symbol"],
                    "exit_time": row.get("exit_time") or row["ts"],
                    "settled_at_ms": stamp,
                    "trade_ret": returns[0],
                    "pnl_pct": returns[1],
                    "exit_reason": row["exit_reason"],
                }
            )
    out.sort(key=lambda x: x["settled_at_ms"])
    return out


def refresh_streak_state(state_path=None, log_dir=None):
    """掃描 paper_logs 計算「連續虧損筆數」與「近期回撤」, 寫入 data/crypto_streak_state.json。
    回撤定義: 固定R帳戶級PnL累乘出的權益曲線, 從近期高點回落百分比;
    樣本< _MIN_DD_SAMPLE → dd=0 不動作且 note 誠實標示。回傳 state dict。"""
    state_path = state_path or STREAK_STATE_PATH
    trades = collect_closed_trades(log_dir)
    streak = 0
    for t in reversed(trades):  # 從最近一筆往前數連虧
        if t["trade_ret"] < 0:
            streak += 1
        else:
            break
    dd = 0.0
    note = ""
    if len(trades) < _MIN_DD_SAMPLE:
        note = f"已結算樣本{len(trades)}筆(<{_MIN_DD_SAMPLE}), 回撤以0計不動作(樣本不足, 誠實標示)"
    else:
        eq = 1.0
        peak = 1.0
        for t in trades:  # 固定R: pnl_pct 為「當下權益」的比例 → 累乘複利
            eq *= max(0.0, 1.0 + t["pnl_pct"])
            peak = max(peak, eq)
        dd = max(0.0, (peak - eq) / peak) if peak > 0 else 0.0
        note = f"已結算{len(trades)}筆 | 連敗{streak}筆 | 權益自高點回落{dd * 100:.2f}%"
    state = {
        "loss_streak": streak,
        "dd_pct": round(dd, 4),
        "closed_trades": len(trades),
        "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sources": ["paper_logs"],
        "note": note,
    }
    atomic_write(Path(state_path), json.dumps(state, ensure_ascii=False, indent=1).encode("utf-8"))
    return state


def load_streak_state(state_path=None):
    """讀連敗/回撤狀態檔; 不存在/損壞 → None(呼叫端自行退回0, 不虛構)"""
    state_path = state_path or STREAK_STATE_PATH
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


if __name__ == "__main__":
    # 自測: 模擬一筆 BTC 做多(用真實近期數據), 驗證 logger 記錄正確
    # 2026-09-29 修復(debug-deep8): 自測改寫到「暫存目錄 + 關閉斷路器」— 舊碼每執行一次
    #   就把兩筆寫死的假訊號寫進真實帳本並記入 breaker PnL, 污染連敗/回撤與日損熔斷。
    import tempfile

    LOG_DIR = tempfile.mkdtemp(prefix="paper_logger_selftest_")
    os.environ["ENABLE_CIRCUIT_BREAKER"] = "0"
    print("V1.0 paper_logger 自測(用BTC真實K線, 只驗證記錄不統計; 寫入暫存目錄, 不碰真實帳本):")
    test_cases = [
        {
            "symbol": "BTCUSDT",
            "direction": "long",
            "ts_signal": "2026-08-18 12:00",
            "el": 61500,
            "eh": 62200,
        },
        {
            "symbol": "ETHUSDT",
            "direction": "short",
            "ts_signal": "2026-08-18 12:00",
            "el": 3300,
            "eh": 3350,
        },
    ]
    for tc in test_cases:
        rec = simulate_trade(tc["symbol"], tc["direction"], tc["ts_signal"], tc["el"], tc["eh"])
        if rec is None:
            print(f"  {tc['symbol']} {tc['direction']}: 資料不足(訊號太新/抓取範圍)")
            continue
        path = log_trade(rec)
        print(
            f"  {rec['symbol']}({rec['direction']}) 進場{rec['entry_price']} → {rec['exit_reason']} "
            f"浮虧{rec['peak_drawdown_pct']}% 滑點{rec['actual_slippage']}% 成本{rec['cost_ratio_pct']}% 持{rec['holding_hours']}h"
        )
    print(f"\n[OK] logger 已寫入: {_log_path()}  (純記錄, 未做任何統計)")
