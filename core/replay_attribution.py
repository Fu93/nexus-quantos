"""Reconcile one closed replay from exit fills to trades and daily marked equity."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from math import ceil, isfinite, sqrt
from pathlib import Path
import re
from statistics import NormalDist, fmean, stdev

from core.db_helper import db_session
from core.trading_calendar import has_calendar_coverage, is_trading_day, next_trading_day
from core.trading_constants import TRADING_DAYS_PER_YEAR


def _require(test, reason):
    if not test:
        raise ValueError(reason)


def _cents(value):
    _require(type(value) in (float, int) and isfinite(value) and abs(value) < 1e13, "INVALID_AMOUNT")
    scaled = value * 100
    _require(abs(scaled - round(scaled)) < .00001, "INVALID_PRECISION")
    return round(scaled)


def _day(value):
    try:
        day = date.fromisoformat(value)
    except (ValueError, TypeError) as exc:
        raise ValueError("INVALID_SESSION") from exc
    _require(day.isoformat() == value and has_calendar_coverage(day) and is_trading_day(day), "INVALID_SESSION")
    return day


def distribution(values):
    """One outcome per completed position. Flats are separate. Zero divisors stay null."""
    gains = [v for v in values if v > 0]
    losses = [-v for v in values if v < 0]
    n = len(values)
    return {
        "win_count": len(gains), "loss_count": len(losses), "flat_count": n - len(gains) - len(losses),
        "win_rate_pct": 100 * len(gains) / n if n else None,
        "profit_factor": sum(gains) / sum(losses) if losses else None,
        "profit_loss_ratio": fmean(gains) / fmean(losses) if gains and losses else None,
    }


def tail_risk(returns):
    """Input is percentage points. Historical losses use the worst ceil(n * 5%) observations."""
    n = len(returns)
    _require(all(type(x) in (float, int) and isfinite(x) for x in returns), "INVALID_RETURNS")
    avg = fmean(returns) if n else None
    sd = stdev(returns) if n > 1 else None
    # Fewer than twenty measurements cannot support even one full 5% observation.
    count = ceil(n / 20) if n >= 20 else 0
    tail = sorted(returns)[:count]
    hist = max(0., -tail[-1]) if tail else None
    shortfall = max(0., -fmean(tail)) if tail else None

    def gaussian(p):
        return max(0., sd * NormalDist().inv_cdf(p) - avg) if count and sd else None

    return {
        "observations": n, "tail_count": count, "mean_pct": avg, "return_std_dev": sd,
        "parametric_var_95_pct": gaussian(.95), "parametric_var_99_pct": gaussian(.99),
        "historical_var_95_pct": hist, "conditional_var_95_cvar": shortfall,
        "var_95_pct": hist, "cvar_95_pct": shortfall,
    }


def measured_risk(sessions):
    """Use all consecutive daily observations, including flat days out of the market."""
    _require(len(sessions) >= 2, "INSUFFICIENT_DAILY_EQUITY")
    peak = prior = None
    maximum = 0.
    high_day = peak_day = trough = None
    timeline, returns = [], []
    previous_day = None
    for row in sessions:
        day = _day(row["date"])
        _require(previous_day is None or next_trading_day(previous_day) == day, "NONCONSECUTIVE_EQUITY")
        previous_day = day
        equity = _cents(row["total_equity"])
        _require(equity > 0, "INVALID_EQUITY")
        if peak is None or equity >= peak:
            peak, high_day = equity, row["date"]
        underwater = 100 * (peak - equity) / peak
        if underwater > maximum:
            maximum, peak_day, trough = underwater, high_day, row["date"]
        move = None
        if prior is not None:
            move = 100 * (equity - prior) / prior
            returns.append(move)
        timeline.append({"date": row["date"], "equity_twd": equity / 100,
                         "return_pct": move, "drawdown_pct": -underwater})
        prior = equity
    recovered = None
    if trough:
        recovered = next((x["date"] for x in timeline if x["date"] > trough and not x["drawdown_pct"]), None)
    tail = tail_risk(returns)
    return {
        "status": "success", "basis": "DAILY_EQUITY", "horizon": "ONE_SESSION", **tail,
        "annualized_volatility_pct": tail["return_std_dev"] * sqrt(TRADING_DAYS_PER_YEAR)
        if tail["return_std_dev"] is not None else None,
        "max_drawdown_pct": maximum, "peak_date": peak_day, "trough_date": trough,
        "recovery_date": recovered, "timeline": timeline,
    }


_REFERENCE_FIELDS = (
    "entry_reference", "entry_low", "entry_high", "exit_reference", "exit_open", "exit_low", "exit_high",
)
_EVIDENCE = frozenset((*_REFERENCE_FIELDS, "entry_costs"))
_BALANCES = frozenset(("short_proceeds", "locked_margin", "gross_market_value"))
_DRAGS = ("reference_gross_twd", "foregone_gap_twd", "entry_drag_twd", "exit_drag_twd",
          "entry_costs_twd", "exit_costs_twd")


_FILL_FIELDS = ("entry_fill", "exit_fill", "fixed_slippage_twd", "cash_slippage_twd",
                "impact_ticks_twd", "commission_twd", "tax_twd")


def _execution(row, direction):
    """Separate observed bars, capped targets, rounded impact and cash charges.

    Opening gaps are a fixed-quantity decomposition, not a second portfolio
    simulation. Never use a later high or low to improve a modeled execution.
    """
    if not _EVIDENCE.intersection(row):
        return {}
    _require(_EVIDENCE.issubset(row), "INCOMPLETE_EXECUTION_EVIDENCE")
    opening, lo, hi, basis, out, low, high = (_cents(row[k]) for k in _REFERENCE_FIELDS)
    _require(0 < lo <= opening <= hi and 0 < low <= out <= high and basis > 0, "BAD_REFERENCE_RANGE")
    if row["entry_date"] == row["exit_date"]:
        _require((opening, lo, hi) == (out, low, high), "INCONSISTENT_BAR")
    reference = basis
    if row["exit_reason"].startswith(("TP1 ", "TP2 ")) and row["entry_date"] < row["exit_date"]:
        if direction * (out - basis) > 0:
            reference = out
    _require(low <= reference <= high, "UNSUPPORTED_EXIT_REFERENCE")
    buy, sell, qty = _cents(row["entry_price"]), _cents(row["exit_price"]), row["quantity"]
    entry_cost, costs = _cents(row["entry_costs"]), _cents(row["costs"])
    gap = direction * (reference - basis) * qty
    entry_drag = direction * (buy - opening) * qty
    exit_drag = direction * (basis - sell) * qty
    _require(min(entry_drag, exit_drag, entry_cost, costs - entry_cost) >= 0, "INVALID_EXECUTION_COSTS")
    details = {}
    if any(k in row for k in _FILL_FIELDS):
        _require(all(k in row for k in _FILL_FIELDS), "MISSING_FILL_BREAKDOWN")
        start, end, fixed, cash, impact, fee, tax = (_cents(row[k]) for k in _FILL_FIELDS)
        _require((start, end) == (opening, reference), "INVALID_MARKET_FILL")
        _require(min(fixed - cash, cash, impact, fee, tax) >= 0 and cash <= costs - entry_cost
                 and fixed - cash + impact == entry_drag + exit_drag and fee + tax + cash == costs,
                 "INVALID_COST_BREAKDOWN")
        details = {k: row[k] for k in _FILL_FIELDS}
    return {
        **details,
        **{k: row[k] for k in _REFERENCE_FIELDS}, "comparison_exit": reference / 100,
        "reference_gross_twd": direction * (reference - opening) * qty / 100,
        "foregone_gap_twd": gap / 100, "entry_drag_twd": entry_drag / 100, "exit_drag_twd": exit_drag / 100,
        "entry_costs_twd": entry_cost / 100, "exit_costs_twd": (costs - entry_cost) / 100,
        "entry_outside": not lo <= buy <= hi, "exit_outside": not low <= sell <= high,
    }


def _execution_summary(positions, gross, costs):
    fills = [f for p in positions for f in p["fills"]]
    observed = ["entry_reference" in f for f in fills]
    if not any(observed):
        return None
    _require(all(observed), "INCOMPLETE_EXECUTION_EVIDENCE")
    fields = _DRAGS
    if any("entry_fill" in f for f in fills):
        _require(all("entry_fill" in f for f in fills), "MIXED_FILL_VERSIONS")
        fields += _FILL_FIELDS[2:]
    sums = {k: sum(_cents(f[k]) for f in fills) for k in fields}
    _require(sums["reference_gross_twd"] - sums["foregone_gap_twd"] - sums["entry_drag_twd"]
             - sums["exit_drag_twd"] == gross and sums["entry_costs_twd"] + sums["exit_costs_twd"] == costs,
             "UNRECONCILED_EXECUTION")
    return {
        **{k: v / 100 for k, v in sums.items()},
        "outside_entries": sum(p["fills"][0]["entry_outside"] for p in positions),
        "outside_exits": sum(f["exit_outside"] for f in fills),
        "favorable_gaps": sum(f["foregone_gap_twd"] > 0 for f in fills),
        "outside_targets": sum(not f["exit_low"] <= f["exit_reference"] <= f["exit_high"] for f in fills),
    }


def _exit(row, entry, sequence):
    period = entry["period"]
    direction = entry["direction"]
    _require(type(direction) is int and direction in (-1, 1) and period in ("short", "mid", "long"),
             "BAD_DIRECTION_OR_PERIOD")
    _require(all(row[key] == (direction if key == period else 0) for key in ("short", "mid", "long")),
             "DIRECTION_OR_PERIOD_MISMATCH")
    _require(row["entry_date"] == entry["entry_date"] and row["exit_date"] in sequence
             and row["exit_date"] >= row["entry_date"], "BAD_FILL_DATE")
    qty = row["quantity"]
    buy, sell = _cents(row["entry_price"]), _cents(row["exit_price"])
    costs, net = _cents(row["costs"]), _cents(row["pnl_net"])
    _require(type(qty) is int and qty > 0 and buy > 0 and sell > 0 and costs >= 0, "BAD_FILL")
    _require(direction == 1 or qty % 1000 == 0, "ODD_LOT_SHORT")
    gross = (sell - buy) * qty * direction
    _require(gross - costs == net, "FILL_NOT_RECONCILED")
    _require(isinstance(row["exit_reason"], str) and bool(row["exit_reason"].strip()), "MISSING_EXIT_REASON")
    return {
        **_execution(row, direction),
        "id": row["trade_id"], "exit_date": row["exit_date"], "quantity": qty,
        "exit_price": sell / 100, "exit_reason": row["exit_reason"],
        "gross_twd": gross / 100, "costs_twd": costs / 100, "net_twd": net / 100,
    }


def _position(decision, exits, sequence):
    _require(exits, "MISSING_EXIT")
    fills = [_exit(row, decision, sequence) for row in sorted(exits, key=lambda v: (v["exit_date"], v["trade_id"]))]
    _require(len({_cents(t["entry_price"]) for t in exits}) == 1, "ENTRY_PRICE_MISMATCH")
    _require(len({(f.get("entry_reference"), f.get("entry_low"), f.get("entry_high")) for f in fills}) == 1,
             "ENTRY_REFERENCE_MISMATCH")
    quantity = sum(f["quantity"] for f in fills)
    unit = _cents(exits[0]["entry_price"])
    net = sum(_cents(f["net_twd"]) for f in fills)
    costs = sum(_cents(f["costs_twd"]) for f in fills)
    return {
        "symbol": decision["stock_id"], "name": decision["name"], "signal_date": decision["signal_date"],
        "entry_date": decision["entry_date"], "exit_date": fills[-1]["exit_date"],
        "entry_price": unit / 100, "quantity": quantity,
        "period": decision["period"], "direction": decision["direction"],
        "net_twd": net / 100, "costs_twd": costs / 100, "gross_twd": (net + costs) / 100,
        "net_return_pct": 100 * net / (quantity * unit), "fills": fills,
    }


def _group(rows, field, start):
    grouped = defaultdict(list)
    for row in rows:
        grouped[row[field]].append(row)
    result = []
    for key, group in grouped.items():
        amounts = [_cents(r["net_twd"]) for r in group]
        charge = sum(_cents(r["costs_twd"]) for r in group)
        net = sum(amounts)
        result.append({
            "key": key, "name": group[0]["name"] if field == "symbol" else key,
            "trades": len(group), "exits": sum(len(r["fills"]) for r in group),
            "net_twd": net / 100, "costs_twd": charge / 100, "gross_twd": (net + charge) / 100,
            "contribution_pp": 100 * net / start, **distribution(amounts),
        })
    return sorted(result, key=lambda r: (-r["net_twd"], r["key"]))


def replay_summary(daily, decisions, exits, *, fill_count=None):
    """An entry may produce multiple partial exits. All must match the same closed run."""
    _require(daily and decisions and exits, "INCOMPLETE_DEMO_RUN")
    run_id = daily[0]["run_id"]
    _require(isinstance(run_id, str) and bool(run_id)
             and all(row["run_id"] == run_id for rows in (daily, decisions, exits) for row in rows),
             "MIXED_RUN_IDS")
    risk = measured_risk(daily)
    sequence = {row["date"]: i for i, row in enumerate(daily)}
    start, end = _cents(daily[0]["total_equity"]), _cents(daily[-1]["total_equity"])
    _require(not daily[0]["open_positions"] and not daily[-1]["open_positions"], "RUN_STILL_OPEN")

    entered, symbols, signals, shortlisted = {}, {}, set(), Counter()
    for d in decisions:
        day, symbol = d["signal_date"], d["stock_id"]
        key = symbol, day
        _require(day in sequence and key not in signals and isinstance(symbol, str)
                 and re.fullmatch(r"[0-9]{4,6}[A-Z]?", symbol), "UNKNOWN_OR_DUPLICATE_SIGNAL")
        _require(isinstance(d["name"], str) and bool(d["name"].strip())
                 and symbols.setdefault(symbol, d["name"]) == d["name"], "INCONSISTENT_NAME")
        signals.add(key)
        shortlisted[day] += 1
        if d["reason"] == "entered":
            _require(sequence.get(d["entry_date"]) == sequence[day] + 1, "NOT_NEXT_SESSION")
            entered[key] = d
        else:
            _require(d["entry_date"] is None, "REJECTED_ENTRY")

    signatures = set()
    grouped = defaultdict(list)
    for row in exits:
        key = row["stock_id"], row["signal_date"]
        identity = row["trade_id"]
        _require(type(identity) is int and identity > 0 and identity not in signatures and key in entered,
                 "ORPHAN_OR_DUPLICATE_EXIT")
        signatures.add(identity)
        grouped[key].append(row)
    _require(fill_count is None or len(signatures) == fill_count, "UNMATCHED_FILL_COUNT")
    positions = [_position(d, grouped[key], sequence) for key, d in entered.items()]
    positions.sort(key=lambda p: (p["entry_date"], p["symbol"]))
    delta, realized, collateral, cashflows = Counter(), Counter(), Counter(), Counter()
    details = any("entry_reference" in f for p in positions for f in p["fills"])
    balances = details or any(_BALANCES.intersection(row) for row in daily) or any(
        p["direction"] == -1 for p in positions
    )
    for p in positions:
        delta[p["entry_date"]] += 1
        delta[p["exit_date"]] -= 1
        for f in p["fills"]:
            begin, end_day = p["entry_date"], f["exit_date"]
            realized[end_day] += _cents(f["net_twd"])
            principal = _cents(p["entry_price"]) * f["quantity"]
            settlement = _cents(f["exit_price"]) * f["quantity"]
            if p["direction"] == -1:
                collateral[begin] += principal
                collateral[end_day] -= principal
                # The historical replay fixes the initial margin at 90%.
                # Board lots make this exact to the cent, even on partial exits.
                principal, settlement = principal * 9 // 10, principal * 19 // 10 - settlement
            if details:
                _require("entry_costs_twd" in f, "INCOMPLETE_EXECUTION_EVIDENCE")
                cashflows[begin] -= principal + _cents(f["entry_costs_twd"])
                cashflows[end_day] += settlement - _cents(f["exit_costs_twd"])
    outstanding = booked = held = 0
    expected_cash = start
    for row, point in zip(daily, risk["timeline"], strict=True):
        day = row["date"]
        outstanding += delta[day]
        booked += realized[day]
        scanned = row["scanned_symbols"]
        _require((scanned is None and not shortlisted[day]) or
                 (type(scanned) is int and shortlisted[day] <= scanned <= row["universe_size"]),
                 "MISSING_SCAN_COVERAGE")
        nav, cash, marks = (_cents(row[k]) for k in ("total_equity", "cash", "market_value"))
        held += collateral[day]
        expected_cash += cashflows[day]
        if balances:
            _require(_BALANCES.issubset(row), "INCOMPLETE_BALANCES")
        gross_value = _cents(row["gross_market_value"]) if balances else marks
        margin = held * 9 // 10
        _require(held == _cents(row.get("short_proceeds", 0)) and margin == _cents(row.get("locked_margin", 0))
                 and gross_value >= abs(marks) and (held > 0 or gross_value == marks), "BAD_RESTRICTED_BALANCES")
        _require(type(row["open_positions"]) is int and row["open_positions"] == outstanding
                 and cash + marks + held + margin == nav, "DAILY_LEDGER_MISMATCH")
        _require(not details or cash == expected_cash, "CASHFLOW_MISMATCH")
        point.update(cash_twd=cash / 100, market_value_twd=marks / 100,
                     short_proceeds_twd=held / 100, locked_margin_twd=margin / 100,
                     gross_market_value_twd=gross_value / 100, open_positions=outstanding)
        # Every flat checkpoint must reconcile, even if two bad exits cancel by the final date.
        if not outstanding:
            _require(not marks and start + booked == nav, "UNRECONCILED_FLAT_DAY")

    amounts = [_cents(r["net_twd"]) for r in positions]
    net = sum(amounts)
    costs = sum(_cents(r["costs_twd"]) for r in positions)
    _require(net == end - start == booked, "UNRECONCILED_NET_PNL")
    gross = net + costs
    by_name = _group(positions, "symbol", start)
    largest = _cents(by_name[0]["net_twd"])
    risk.update(run_id=run_id, start_date=daily[0]["date"], end_date=daily[-1]["date"])
    return {
        "status": "success", "basis": "CLOSED_REPLAY", "run_id": run_id,
        "start_date": risk["start_date"], "end_date": risk["end_date"],
        "initial_capital_twd": start / 100, "closing_equity_twd": end / 100,
        "candidates": len(decisions), "total_settled_trades": len(positions), "exit_count": len(exits),
        "gross_twd": gross / 100, "costs_twd": costs / 100, "net_twd": net / 100,
        "execution": _execution_summary(positions, gross, costs),
        "total_cumulative_return_pct": 100 * net / start,
        "cost_share_gross_pct": 100 * costs / gross if gross > 0 else None,
        "net_excluding_top_symbol_twd": (net - largest) / 100 if largest > 0 else None,
        **distribution(amounts), "symbol_breakdown": by_name,
        "period_breakdown": _group(positions, "period", start),
        "trades": positions, "risk": risk, "brinson_attribution": None,
        "brinson_reason": "SECTOR_WEIGHTS_AND_RETURNS_REQUIRED",
    }


def verified_replay(path):
    """Read all tables under one SQLite snapshot. Never repair or create the source."""
    if not Path(path).is_file():
        raise ValueError("NO_REPLAY_DB")
    with db_session(str(path), readonly=True, row_factory=True, commit_on_exit=False) as conn:
        conn.execute("BEGIN")
        daily = [dict(r) for r in conn.execute(
            "SELECT e.*, p.universe_size FROM demo_equity e JOIN pipeline_runs p ON e.run_id=p.run_id ORDER BY e.date"
        )]
        decisions = [dict(r) for r in conn.execute("SELECT * FROM demo_decisions")]
        exits = [dict(r) for r in conn.execute(
            """SELECT d.*, t.stock_id, t.date AS entry_date, t.exit_date, t.entry_price, t.exit_price,
                      t.short, t.mid, t.long, t.quantity, t.exit_reason
               FROM demo_fills d JOIN trade_records t ON d.trade_id=t.id"""
        )]
        count = conn.execute("SELECT COUNT(*) FROM demo_fills").fetchone()[0]
        _require(conn.execute("SELECT COUNT(*) FROM trade_records").fetchone()[0] == count, "UNMATCHED_FILL_COUNT")
        _require(conn.execute("SELECT COUNT(*) FROM demo_equity").fetchone()[0] == len(daily), "MIXED_RUN_IDS")
    _require(all(_EVIDENCE.issubset(row) for row in exits), "INCOMPLETE_EXECUTION_EVIDENCE")
    report = replay_summary(daily, decisions, exits, fill_count=count)
    return daily, decisions, exits, report


def read_replay(path):
    return verified_replay(path)[-1]
