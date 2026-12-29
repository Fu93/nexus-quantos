"""Independent post-execution audit of original orders, corporate actions and volume."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
import math

from scripts.run_holdout import money


def _key(record):
    return record.get("stock_id", record.get("symbol")), record["signal_date"]


def _basis(row):
    return [money(row[k]) for k in ("basis", "entry_fee", "opening_value")]


def _rounded(value):
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _verify_claim(series, action, claim, end):
    """Independently re-mark the restricted balance through later distributions."""
    applied = action["applied"]
    quantity = Decimal(action["restricted"])
    cash = money(action["receivable"])
    if claim is None:
        if quantity or cash:
            raise ValueError("Missing distribution claim")
        return
    if not quantity and not cash:
        raise ValueError("Empty distribution claim")
    if (money(action["claim_basis"]) != money(claim["basis"])
            or money(action["claim_fee"]) != money(claim["entry_fee"])):
        raise ValueError("Incorrect retained basis")
    value = 0
    if quantity:
        previous = applied
        for stamp in series.dates[bisect_right(series.dates, applied):bisect_right(series.dates, end)]:
            quantity *= series.factor(previous, stamp)
            later = series.rows[stamp].get("action")
            if later:
                cash += _rounded(100 * quantity * (later.refund + later.dividend))
                quantity *= (later.replacement_per_1000 + later.bonus_per_1000) / 1000
            previous = stamp
        price = series.rows[previous]["close"]
        if claim["last_mark_date"] != previous or claim["mark_price"] != price:
            raise ValueError("Invalid restricted-share mark")
        value = _rounded(100 * quantity * Decimal(str(price)))
    if (quantity != Decimal(claim["shares"]) or cash != money(claim["receivable"])
            or value != money(claim["mark_value"])):
        raise ValueError("Invalid end-of-window entitlement")


def verify_orders(result, fills, book, dates):
    """Reconstruct each original position in chronological order, including retained assets."""
    next_day = dict(zip(dates, dates[1:]))
    entries = {_key(e): e for e in result.entries}
    if len(entries) != len(result.entries):
        raise ValueError("Duplicate entry")
    committed = set()
    for d in result.decisions:
        requested, qty = d.get("order_shares", 0), d.get("filled_shares", 0)
        if requested % 1000 or requested < 0 or bool(qty) != (d["reason"] == "entered"):
            raise ValueError("Invalid auction lot")
        if not qty:
            continue
        key = _key(d)
        entry = entries.get(key)
        if (key in committed or not entry or qty != requested or qty != entry["shares"]
                or d["entry_date"] != next_day[d["signal_date"]] or d["entry_date"] != entry["entry_date"]
                or qty > d["capacity_shares"] or d["capacity_observations"] != 20
                or d["reserved_cash"] < entry["basis"] + entry["entry_fee"] - 1e-6):
            raise ValueError(f"Late, resized or unreserved opening fill for {key}")
        if money(book.bars[key[0]].rows[d["entry_date"]]["open"] * qty) != money(entry["opening_value"]):
            raise ValueError(f"Opening reference mismatch for {key}")
        committed.add(key)
    if committed != entries.keys():
        raise ValueError("Entry without an order")

    events, residuals = defaultdict(list), defaultdict(list)
    for action in result.actions:
        events[_key(action)].append((action["applied"], 0, action))
    for leg in fills:
        events[_key(leg)].append((leg["exit_date"], 1, leg))
    for pos in result.unsettled:
        events[_key(pos)].append((pos["last_mark_date"], 2, pos))
    for claim in result.claims:
        residuals[_key(claim)].append(claim)
    if events.keys() != committed or not residuals.keys() <= committed:
        raise ValueError("Missing or unrecognized order disposition")

    for key, entry in entries.items():
        series = book.bars[key[0]]
        day, balance = entry["entry_date"], entry["shares"]
        basis = _basis(entry)
        seen = set()
        claims = {c["effective"]: c for c in residuals[key]}
        if len(claims) != len(residuals[key]):
            raise ValueError("Duplicate distribution claim")
        for stamp, kind, row in sorted(events[key], key=lambda item: item[:2]):
            if stamp < day or row["entry_date"] != entry["entry_date"]:
                raise ValueError(f"Invalid ownership interval for {key}")
            balance *= series.factor(day, stamp)
            day = stamp
            if kind == 0:
                event = series.rows[day].get("action")
                if (not event or event.effective != row["effective"] or event.effective in seen
                        or row["prior_shares"] != balance or balance <= 0):
                    raise ValueError(f"Unmatched corporate action for {key}")
                seen.add(event.effective)
                converted = Decimal(balance) * event.replacement_per_1000 / 1000
                issued = Decimal(balance) * event.bonus_per_1000 / 1000
                receivable = _rounded(100 * Decimal(balance) * (event.dividend + event.refund))
                balance = int(converted // 1000) * 1000
                ratio = Decimal(balance) / (converted + issued)
                if (receivable != money(row["receivable"])
                        or _rounded(Decimal(money(row["basis_before"])) * ratio) != money(row["basis_after"])
                        or _rounded(Decimal(money(row["fee_before"])) * ratio) != money(row["fee_after"])
                        or balance != row["tradable"] or converted != Decimal(row["replacement"])
                        or issued != Decimal(row["bonus"])
                        or converted - balance + issued != Decimal(row["restricted"])
                        or money(row["basis_before"]) != money(row["basis_after"]) + money(row["claim_basis"])
                        or money(row["fee_before"]) != money(row["fee_after"]) + money(row["claim_fee"])):
                    raise ValueError(f"Action ledger mismatch for {key}")
                _verify_claim(series, row, claims.get(event.effective), dates[-1])
                continue
            if not 0 < row["shares"] <= balance or row["shares"] % 1000:
                raise ValueError(f"Excess or fractional sale for {key}")
            balance -= row["shares"]
            if kind == 1:
                row["split_factor"] = series.factor(entry["entry_date"], day)
                amounts = [row[k] for k in ("basis_cents", "entry_fee_cents", "opening_value_cents")]
                rate = (row["entry_drag_cents"] / row["opening_value_cents"]
                        + (row["exit_drag_cents"] + row["cash_slip_cents"]) / row["exit_reference_cents"])
                if not math.isclose(rate * 10000, row["slippage_bp"], rel_tol=0, abs_tol=1e-7):
                    raise ValueError(f"Two-sided slippage mismatch for {key}")
            else:
                amounts = _basis(row)
            basis = [x - y for x, y in zip(basis, amounts, strict=True)]
        expected = {series.rows[d]["action"].effective
                    for d in series.dates[bisect_right(series.dates, entry["entry_date"]):bisect_right(series.dates, day)]
                    if series.rows[d].get("action")}
        if seen != expected:
            raise ValueError(f"Missing dated corporate action for {key}")
        for claim in residuals[key]:
            if claim["effective"] not in seen:
                raise ValueError("Claim without a dated event")
            basis = [x - y for x, y in zip(basis, _basis(claim), strict=True)]
        if balance or any(basis):
            raise ValueError(f"Share, fee or opening basis mismatch for {key}: {balance} {basis}")


def _trailing_budget(series, day, rate):
    """Rebuild the cap from raw volumes and exchange terms without the execution cache."""
    end = bisect_left(series.dates, day)
    if end < 20:
        raise ValueError("Incomplete pre-trade volume window")
    # Walk backward from the execution day. The dated conversion is knowable
    # at the open, but that day's volume must never enter the sample.
    scale, later, volumes = Decimal(1), day, []
    for stamp in reversed(series.dates[end-20:end]):
        scale *= int(series.factor(stamp, later))
        action = series.rows[later].get("action")
        if action:
            scale *= action.replacement_per_1000 / 1000
        volumes.append(Decimal(str(series.rows[stamp]["volume"])) * scale)
        later = stamp
    shares = min(Decimal(str(rate)) * sum(volumes) / 20, min(volumes) / 10)
    return int(shares // 1000) * 1000


def participation(result, book):
    """Aggregate all legs by day and side before looking at realized daily volume."""
    aggregate = Counter()
    for entry in result.entries:
        aggregate[entry["stock_id"], entry["entry_date"], "buy"] += entry["shares"]
    for leg in result.trades:
        aggregate[leg.stock_id, leg.exit_date, "sell"] += leg.shares
    flagged, peak = [], 0.
    for (symbol, day, side), quantity in sorted(aggregate.items()):
        series = book.bars[symbol]
        budget, n = series.capacity(day, result.config, include_close=False)
        if budget != _trailing_budget(series, day, result.config.participation_rate):
            raise ValueError(f"Pre-trade capacity mismatch for {symbol} on {day}")
        volume = series.rows[day]["volume"]
        if n != 20 or not 0 < quantity <= budget or not 0 < quantity <= volume:
            raise ValueError(f"Participation breach for {symbol} {day} {side}: {quantity}/{volume}, cap {budget}")
        peak = max(peak, quantity / volume)
        if quantity * 10 > volume:
            flagged.append(dict(symbol=symbol, date=day, side=side, shares=quantity, capacity=budget,
                                observed_shares=volume, participation_pct=round(100 * quantity / volume, 8)))
    return dict(sides=len(aggregate), over_10pct=len(flagged),
                over_50pct=sum(r["shares"] * 2 > r["observed_shares"] for r in flagged),
                over_100pct=sum(r["shares"] > r["observed_shares"] for r in flagged),
                max_participation_pct=round(100 * peak, 8)), flagged
