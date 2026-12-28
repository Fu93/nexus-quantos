"""Supplement legacy Taiwan research cards with costed, paper-only scenarios.

The unified engine signs its own plan. It must not receive a second exposure
budget from this post-processor. Older research cards may carry a pullback
range and explicit exits. A breakout additionally requires contemporaneous
technical, volatility and quote evidence already attached to the same card.
"""
from __future__ import annotations

import math
import re
from typing import Any

from core.signals import MarketType, SignalDirection
from core.tick_mesh import ceil_to_tick, floor_to_tick, round_to_tick, tick_step, tw_tick_flags
from core.trading_friction import TradingFrictionEngine as Costs


def _number(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _positive(value: Any) -> bool:
    return _number(value) and value > 0


def _card_atr(card: Any) -> float | None:
    raw = getattr(card, "raw_data", None) or {}
    for key in ("atr", "atr_at_entry", "atr14"):
        if key in raw:
            value = raw[key]
            return float(value) if _positive(value) else None
    return None


def _break_even(code, short, entries, flags):
    """First profitable legal tick under the stated per-tier exit scenario."""
    direction = -1 if short else 1
    total = sum(q for _, q in entries)
    basis = math.fsum(q * (p + direction * Costs.leg_cost_per_share(
        p, q, is_sell=short, code=code
    )) for p, q in entries) / total

    def required(price):
        exit_cost = math.fsum(q * Costs.leg_cost_per_share(
            price, q, is_sell=not short, code=code
        ) for _, q in entries) / total
        return basis + direction * exit_cost

    snap = floor_to_tick if short else ceil_to_tick
    price = snap(basis, **flags)
    seen = set()
    # The fee depends on the exit itself. Account for each tick-band and
    # commission-floor transition. Verify both this tick and its neighbour.
    for _ in range(32):
        if price <= 0 or price in seen:
            return None
        seen.add(price)
        threshold = required(price)
        if direction * (price - threshold) >= -1e-10:
            prior = tick_step(price, -direction, **flags)
            if prior <= 0 or direction * (prior - required(prior)) < -1e-10:
                return price
            price = prior
        else:
            price = snap(threshold, **flags)
    return None


def _build(code, short, levels, flags, atr, *, breakout=False):
    """Each sample tier is costed as a separate entry and a separate exit."""
    sign = -1 if short else 1
    shares = Costs.DEFAULT_SAMPLE_SHARES
    order = []
    net_rewards, net_risks = [], []
    scenario = {
        "scenario_only": True, "is_breakout_scout": breakout, "is_3tier_ladder": not breakout,
        "atr": atr, "atr_source": "card.raw_data" if atr is not None else "UNAVAILABLE",
        "sample_shares": shares, "broker_discount": Costs.DEFAULT_DISCOUNT, "slippage_ticks_per_side": 0.5,
        "exit_assumption": "SEPARATE_PER_TIER", "direction": "SHORT" if short else "LONG",
    }
    for i, (weight, entry, stop, target) in enumerate(levels, start=1):
        if min(entry, stop, target) <= 0 or min(sign * (entry - stop), sign * (target - entry)) <= 0:
            return None
        quantity = shares * weight // 100
        order.append((entry, quantity))
        entry_cost = Costs.leg_cost_per_share(entry, quantity, is_sell=short, code=code)
        risk = sign * (entry - stop) + entry_cost + Costs.leg_cost_per_share(
            stop, quantity, is_sell=not short, code=code
        )
        reward = sign * (target - entry) - entry_cost - Costs.leg_cost_per_share(
            target, quantity, is_sell=not short, code=code
        )
        net_rewards.append(quantity * reward)
        net_risks.append(quantity * risk)
        scenario[f"tier{i}"] = {
            "label": f"第 {i} 段（{weight}%）", "weight_pct": weight, "sample_shares": quantity,
            "target_price": entry, "stop_loss": stop, "take_profit": target,
            "rr": round(reward / risk, 2), "mode": "突破試算" if breakout and i == 1 else "限價試算",
        }
    if sum(q for _, q in order) != shares:
        return None
    avg = math.fsum(p * q for p, q in order) / shares
    combined = math.fsum(net_rewards) / math.fsum(net_risks)
    pivot = _break_even(code, short, order, flags)
    # The unified engine uses the same 1.8 floor for a higher breakout price.
    floor = 1.8 if breakout else Costs.MIN_VIABLE_NET_RR
    minimum = min(reward / risk for reward, risk in zip(net_rewards, net_risks, strict=True))
    scenario["enabled"] = pivot is not None and minimum >= floor
    if not scenario["enabled"]:
        scenario["reason"] = ("無法核對損益兩平價" if pivot is None else
                              f"分段稅費及滑價計入後，最低報酬風險比 {minimum:.2f} 低於 {floor:g}")
    scenario["pyramiding"] = {
        "combined_avg_cost": round(avg, 6), "break_even_pivot": pivot, "combined_rr": round(combined, 2),
        "net_reward_twd": round(math.fsum(net_rewards), 2), "net_risk_twd": round(math.fsum(net_risks), 2),
        "ev_r": None, "risk_of_ruin_pct": None,
        "rule": f"假設共 {shares:,} 股、每段分別進出，單邊滑價半檔。未估計勝率、借券成本與成交機率。",
    }
    return scenario


def _session(raw) -> str | None:
    from core.forming_bar_fix import settled_session
    from core.market_time import parse_as_of_date
    from core.trading_calendar import has_calendar_coverage, is_trading_day

    try:
        day = parse_as_of_date(raw.get("data_date"))
        if day <= settled_session() and has_calendar_coverage(day) and is_trading_day(day):
            return day.isoformat()
    except ValueError:
        pass
    return None


def _breakout_evidence(card, code, raw):
    """Read only the card's current symbol and date. No subsequent market fetch."""
    day = _session(raw)
    if day is None:
        return False

    def matching(source):
        return isinstance(source, dict) and source.get("symbol") == code and source.get("as_of") == day

    wyckoff = getattr(card, "wyckoff", None)
    squeeze = getattr(card, "ttm_squeeze", None)
    return ((matching(wyckoff) and wyckoff.get("current_phase") in ("PHASE_D_SOS", "PHASE_E_MARKUP"))
            or (matching(squeeze) and squeeze.get("squeeze_status") == "FIRED_BULL"))


def _flow_veto(code, raw):
    from core.order_flow_toxicity_engine import OrderFlowToxicityEngine

    inputs = raw.get("order_flow_inputs")
    if not isinstance(inputs, dict) or inputs.get("symbol") != code:
        return None
    day = _session(raw)
    if not day or inputs.get("as_of") != day:
        return None
    fields = ("bids_curr", "asks_curr", "bids_prev", "asks_prev", "historical_ofi_series")
    assessment = OrderFlowToxicityEngine.evaluate_microstructure_toxicity(
        code, **{key: inputs.get(key) for key in fields}
    )
    return assessment.is_flow_veto_triggered


def apply_staged_entry(card: Any, engine: Any = None) -> Any:
    """Attach a paper scenario to an eligible legacy card at most once."""
    from core.decision_policy import entry_blocked, mask_execution

    if card is None:
        return None
    raw = getattr(card, "raw_data", {})
    if not isinstance(raw, dict):
        return card
    if entry_blocked(card):
        return mask_execution(card)
    # Native cards already have an audited risk budget and their own tiers.
    if getattr(card, "market", None) != MarketType.TW_STOCK:
        return card
    # A recycled card can now be on hold or have new exits. Never carry
    # this helper's previous scenario forward into a fresh evaluation.
    for field in ("staged_entry", "staged_ladder"):
        saved = getattr(card, field, None)
        if isinstance(saved, dict) and saved.get("scenario_only") is True:
            setattr(card, field, None)
    if raw.get("plan") is not None:
        return card
    prior = getattr(card, "staged_entry", None)
    action = str(getattr(card, "action", "")).upper().strip()
    direction = getattr(card, "direction", SignalDirection.NEUTRAL)
    flow = getattr(card, "order_flow_toxicity", None) or raw.get("order_flow_toxicity")
    if (not action or any(word in action for word in (
        "觀望", "暫緩", "不進場", "避開", "退出", "減碼", "不追", "賣出", "平倉",
        "HOLD", "AVOID", "BLOCKED", "EXIT", "WATCH", "NEUTRAL", "NO_TRADE",
        "作廢", "EXPIRED", "BROKEN", "破位", "失效", "VOID", "不買", "勿買", "禁止",
    )) or (isinstance(flow, dict) and flow.get("is_flow_veto_triggered") is True)):
        return mask_execution(card)
    if prior is not None and (not isinstance(prior, dict) or prior.get("enabled") is not True):
        return card
    if getattr(card, "staged_ladder", None) is not None:
        return card
    short = any(marker in action for marker in ("SHORT", "做空", "空頭"))
    long = any(marker in action for marker in ("LONG", "BUY", "做多", "買進", "買入", "回踩進場", "多頭"))
    if (long == short or direction not in (SignalDirection.NEUTRAL,
            SignalDirection.SHORT if short else SignalDirection.LONG)):
        return card

    name = str(getattr(card, "symbol", "") or "").strip().partition(" ")[0]
    code = str(getattr(card, "code", None) or name)
    if (not re.fullmatch(r"[0-9]{4,6}[A-Z]?", code) or (name and code != name)
            or ("data_date" in raw and _session(raw) is None)):
        return card
    veto = _flow_veto(code, raw)
    if veto is True:
        return mask_execution(card)
    zone = getattr(card, "entry_range", None)
    if not isinstance(zone, (tuple, list)) or len(zone) != 2:
        return card
    price = getattr(card, "price", None)
    stop, target = getattr(card, "stop_loss", None), getattr(card, "take_profit", None)
    score = getattr(card, "confidence", None)
    if not all(_positive(x) for x in (*zone, price, stop, target, score)) or score > 100:
        return mask_execution(card)
    low, high = zone
    if not (low < high and (target < min(low, price) <= max(high, price) < stop if short
                            else stop < min(low, price) <= max(high, price) < target)):
        return mask_execution(card)
    flags = tw_tick_flags(code)
    low = ceil_to_tick(low, **flags)
    high = floor_to_tick(high, **flags)
    if high <= low:
        return card
    stop = (ceil_to_tick if short else floor_to_tick)(stop, **flags)
    target = (ceil_to_tick if short else floor_to_tick)(target, **flags)
    atr = _card_atr(card)
    middle = round_to_tick((low + high) / 2, **flags)
    if (prior is None and not short and veto is False and direction == SignalDirection.LONG and score >= 75
            and price > high and atr is not None and _breakout_evidence(card, code, raw)):
        first = ceil_to_tick(price, **flags)
        scout_stop = floor_to_tick(max(stop, first - 1.2 * atr), **flags)
        scout_target = floor_to_tick(min(target, first + 2.5 * atr), **flags)
        split = _build(code, False, [(25, first, scout_stop, scout_target), (75, middle, stop, target)],
                       flags, atr, breakout=True)
        if split and split["enabled"]:
            split["tier2"]["range"] = (low, high)
            card.staged_entry = split
            return card

    # A long ladder buys successively lower. A short ladder enters higher.
    offset = 0.05 * atr if atr else 0
    edge = low + offset if short else high - offset
    outer = high - 0.15 * (high - low) if short else low + 0.15 * (high - low)
    first, last = (round_to_tick(value, **flags) for value in (edge, outer))
    if not (low <= first < middle < last <= high if short else low <= last < middle < first <= high):
        return card
    ladder = _build(code, short, [(20, first, stop, target), (50, middle, stop, target), (30, last, stop, target)],
                    flags, atr)
    if ladder:
        if direction == SignalDirection.NEUTRAL:
            ladder.update(enabled=False, reason="卡片沒有方向，僅保留成本試算")
        if prior is None:
            card.staged_entry = ladder
        else:
            card.staged_ladder = ladder
    return card
