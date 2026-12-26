# -*- coding: utf-8 -*-
"""Daily high/low, price and turnover proxies and separate order-book utilities.

A daily OHLCV bar is insufficient to infer the trade initiator, a cancellation
or the identity of a participant. Input volume is in shares. Price is TWD per
share and a board lot is 1,000 shares. All units are explicit at conversion.
"""
import math
from dataclasses import dataclass
from numbers import Real
from typing import Dict, List, Any, Optional, Tuple

import numpy as np

from core.tick_mesh import get_tick_size, tw_tick_flags


def _number(value, *, zero=False):
    return (isinstance(value, Real) and not isinstance(value, (bool, np.bool_))
            and math.isfinite(value) and (value >= 0 if zero else value > 0))


def _aligned(window, *series):
    return (isinstance(window, int) and not isinstance(window, bool) and window > 0
            and all(s is not None for s in series)
            and len(series[0]) > 0 and all(len(s) == len(series[0]) for s in series))


def _bars(highs, lows, closes, volumes, window):
    """Preserve gaps so two nonadjacent days never form a one-day return."""
    if not _aligned(window, highs, lows, closes, volumes):
        return []
    result = []
    for h, l, c, v in zip(*(s[-window:] for s in (highs, lows, closes, volumes))):
        if all(_number(x) for x in (h, l, c, v)) and l <= c <= h:
            result.append((float(h), float(l), float(c), float(v)))
        else:
            result.append(None)
    return result


def calc_corwin_schultz_spread(highs: List[float], lows: List[float], window: int = 20,
                               *, reference_price: Optional[float] = None) -> Dict[str, Any]:
    """Corwin–Schultz high/low proxy, negative alpha truncated per pair.

    Average at most `window` adjacent two-day estimates. No opening price is
    provided for overnight adjustment. The TWD basis defaults to the last
    high/low midpoint for callers supplying only high/low data.
    """
    pairs = []
    base = None
    if _aligned(window, highs, lows):
        prior = None
        for h, l in zip(highs[-window - 1:], lows[-window - 1:]):
            if not (_number(h) and _number(l) and h > l):
                prior = None
                continue
            h, l = float(h), float(l)
            if prior is not None:
                ph, pl = prior
                beta = math.log(ph / pl) ** 2 + math.log(h / l) ** 2
                gamma = math.log(max(ph, h) / min(pl, l)) ** 2
                k = 3.0 - 2.0 * math.sqrt(2.0)
                alpha = (math.sqrt(2 * beta) - math.sqrt(beta)) / k - math.sqrt(gamma / k)
                pairs.append(200.0 * math.tanh(max(0.0, alpha) / 2))
            prior = h, l
        if reference_price is not None:
            base = float(reference_price) if _number(reference_price) else None
        elif prior is not None:
            base = sum(prior) / 2
    estimate = math.fsum(pairs) / len(pairs) if pairs else None
    return {
        "samples": len(pairs), "window": window, "spread_pct": estimate,
        "spread_dollars": base * estimate / 100 if estimate is not None and base else None,
        "reference_price": base,
        "efficiency_desc": "相鄰日高低價估算，未校正隔夜跳空" if pairs else "缺少有效高低價對",
    }


def calc_roll_effective_spread(closes: List[float], window: int = 20) -> Dict[str, Any]:
    """Roll's spread uses lag-one sample covariance of close-to-close changes.

    Nonnegative covariance does not identify a spread. Use separate sample
    means for the lagged and current vectors and require two intact pairs.
    """
    pairs = []
    base = None
    if _aligned(window, closes):
        sub = closes[-window - 2:]
        base = float(sub[-1]) if _number(sub[-1]) else None
        for a, b, c in zip(sub, sub[1:], sub[2:]):
            if all(_number(x) for x in (a, b, c)):
                pairs.append((float(b) - float(a), float(c) - float(b)))
    n = len(pairs)
    covariance = spread = None
    if n >= 2:
        x = math.fsum(a for a, _ in pairs) / n
        y = math.fsum(b for _, b in pairs) / n
        covariance = math.fsum((a - x) * (b - y) for a, b in pairs) / (n - 1)
        if covariance < 0:
            spread = 2 * math.sqrt(-covariance)
    return {
        "samples": n, "window": window, "roll_spread_dollars": spread,
        "roll_spread_pct": 100 * spread / base if spread is not None and base else None,
        "serial_covariance": covariance,
        "is_bid_ask_bounce": covariance < 0 if covariance is not None else None,
    }


def calc_amihud_illiquidity(highs: List[float], lows: List[float], closes: List[float],
                            volumes: List[float], window: int = 20) -> Dict[str, Any]:
    """Mean absolute return (%) per NT$100m of estimated HLC3 turnover."""
    bars = _bars(highs, lows, closes, volumes, window + 1) if _aligned(window, highs) else []
    daily = []
    for prev, row in zip(bars, bars[1:]):
        if prev is None or row is None:
            continue
        h, l, c, v = row
        turnover = ((h + l + c) / 3) * v / 100_000_000
        if _number(turnover):
            ratio = abs(c / prev[2] - 1) * 100 / turnover
            if math.isfinite(ratio):
                daily.append(ratio)
    value = math.fsum(daily) / len(daily) if daily else None
    tier = None
    label = "資料不足"
    if value is not None:
        for upper, key, text in (
            (.02, "ULTRA_DEEP", "極低"), (.15, "HIGH_LIQUIDITY", "低"),
            (.60, "MODERATE_LIQUIDITY", "中"), (1.50, "THIN_LIQUIDITY", "高"),
            (math.inf, "ILLIQUID_DESERT", "極高")
        ):
            if value < upper:
                tier, label = key, text
                break
    return {
        "samples": len(daily), "window": window, "illiq_ratio": value,
        "price_impact_100m_pct": value, "liquidity_tier": tier, "tier_label": label,
        "desc": "每日絕對報酬率除以估計成交金額（億元），分級為模型設定。未估計下單的因果效果。",
    }


def calc_order_flow_cvd(highs: List[float], lows: List[float], closes: List[float],
                        volumes: List[float], window: int = 20) -> Dict[str, Any]:
    """Volume-weighted close location, a daily proxy, never a tape-derived CVD."""
    bars = _bars(highs, lows, closes, volumes, window)
    changes, amounts = [], []
    for row in bars:
        if row is None or row[0] == row[1]:
            changes.append(None)
            continue
        h, l, c, v = row
        changes.append(v * (2 * (c - l) / (h - l) - 1))
        amounts.append(v)
    n = len(amounts)
    net = math.fsum(x for x in changes if x is not None) if n else None
    location = 50 * (1 + net / math.fsum(amounts)) if n else None
    recent = changes[-5:]
    net5 = math.fsum(recent) / 1000 if len(recent) == 5 and None not in recent else None
    return {
        "samples": n, "window": window, "method": "VOLUME_WEIGHTED_CLV",
        "net_delta_5d": net5, "clv_location_pct": location, "aggressor_buy_ratio_pct": None,
        "divergence_tag": None, "divergence_desc": "收盤在當日高低區間的位置無法辨識主動買賣。",
        "current_cvd": net / 1000 if net is not None else None,
    }


def calc_microstructure_execution(price: float, avg_volume_5d: float, spread_pct: float,
                                  illiq_ratio: float, *, is_etf: bool = False) -> Dict[str, Any]:
    """A sensitivity scenario using shares in, whole lots out.

    Limit participation to 2.5% of five-session ADV and compare that figure
    to a linear half-tick scenario using Amihud's historical ratio. There is
    no guarantee of liquidity at that size. A zero ratio cannot be inverted.
    """
    tick = get_tick_size(price, is_etf=is_etf) if _number(price) else None
    adv = float(avg_volume_5d) if _number(avg_volume_5d, zero=True) else None
    slip = impact = capacity = None
    if tick and _number(spread_pct, zero=True):
        slip = max(0.5, (price * spread_pct / 100) / (2 * tick))
    participation = adv * .025 / 1000 if adv is not None else None
    if tick and _number(illiq_ratio):
        half_tick_pct = .5 * tick / price * 100
        impact = half_tick_pct / illiq_ratio * (100_000_000 / price / 1000)
        impact = impact if math.isfinite(impact) else None
    if participation is not None and impact is not None and slip is not None and math.isfinite(slip):
        capacity = math.floor(min(participation, impact))
    elif slip is not None and not math.isfinite(slip):
        slip = None
    return {
        "available": capacity is not None, "tick_size": tick, "expected_slippage_ticks": slip,
        "avg_volume_5d_shares": adv, "adv_lots": adv / 1000 if adv is not None else None,
        "participation_cap_lots": participation, "half_tick_scenario_lots": impact,
        "scenario_lots": capacity, "safe_single_order_lots": capacity,  # legacy response key
        "algo_guide": ("五日均量 2.5% 與半檔衝擊情境取小值。滑價假設至少半檔，未保證成交。"
                       if capacity is not None else "缺少完整量價、價差或可換算的正流動性比率。"),
    }


def detect_spoofing_and_phantom_walls(highs: List[float],
                                      lows: List[float],
                                      closes: List[float],
                                      volumes: List[float],
                                      cvd_info: Dict[str, Any],
                                      orderbook_depth: Optional[Dict[str, float]] = None,
                                      chip_data: Optional[Dict[str, Any]] = None,
                                      margin_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A bar or depth snapshot contains no add/cancel history or account intent.

    Preserve the old return shape. If provided, report the static depth
    imbalance separately, with no spoofing label or confidence estimate.
    """
    depth = orderbook_depth or {}
    bid, ask = depth.get("bid_volume"), depth.get("ask_volume")
    imbalance = None
    if (all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in (bid, ask))
            and bid + ask > 0):
        imbalance = round((bid - ask) / (bid + ask), 5)
    return {
        "status": "DATA_UNAVAILABLE", "reason": "ORDER_EVENTS_REQUIRED",
        "spoofing_pattern": None, "confidence_pct": None, "estimated_absorbed_lots": None,
        "depth_imbalance": imbalance, "absorber_branches": [], "tactical_warning": None,
        "pattern_label": "缺少逐筆委託與撤單紀錄",
        "desc": "日線和靜態深度無法識別委託修改、撤單或交易意圖。",
    }


def decode_institutional_playbook(symbol: str,
                                  price: float,
                                  micro_data: Dict[str, Any],
                                  chip_data: Optional[Dict[str, Any]] = None,
                                  margin_data: Optional[Dict[str, Any]] = None,
                                  tdcc_data: Optional[Dict[str, Any]] = None,
                                  cost_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return disclosed aggregate observations without imputing specific actors."""
    seg = (cost_data or {}).get("segmented_costs") or {}
    references = {}
    labels = {"trust": "投信", "foreign": "外資", "dealer_prop": "自營"}
    for group in labels:
        value = seg.get(group + "_cost")
        if (seg.get("method") == "POSITIVE_NET_BUY_HLC3" and seg.get("has_" + group + "_cost")
                and type(value) in (float, int) and math.isfinite(value) and value > 0):
            references[group] = value
    return {
        "status": "DESCRIPTIVE" if references else "DATA_UNAVAILABLE",
        "playbook_id": None, "playbook_title": "法人淨買超加權典型價",
        "actor": None, "intensity": None, "tactical_action": None, "references": references,
        "blueprint": "、".join(f"{labels[key]} {p:.2f}" for key, p in references.items()) or "缺少同日法人與量價資料",
    }


def analyze_market_microstructure(
    symbol: str,
    highs: List[float],
    lows: List[float],
    closes: List[float],
    volumes: List[float],
    chip_data: Optional[Dict[str, Any]] = None,
    margin_data: Optional[Dict[str, Any]] = None,
    tdcc_data: Optional[Dict[str, Any]] = None,
    cost_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Describe the last 20 adjacent intervals without backfilling missing bars."""
    window = 20
    rows = _bars(highs, lows, closes, volumes, window + 2)
    # The same observed high, low, close and traded volume must underpin every
    # estimator. Do not replace a missing bar with an earlier complete session.
    h, l, c, v = ([row[i] if row is not None else None for row in rows] for i in range(4))
    curr_price = c[-1] if c else None
    adv_5d = math.fsum(v[-5:]) / 5 if len(v) >= 5 and None not in v[-5:] else None
    cs = calc_corwin_schultz_spread(h, l, window, reference_price=curr_price)
    roll = calc_roll_effective_spread(c, window)
    illiq = calc_amihud_illiquidity(h, l, c, v, window)
    cvd = calc_order_flow_cvd(h, l, c, v, window)
    complete = all(item["samples"] == window for item in (cs, illiq, cvd))
    flags = tw_tick_flags(symbol)
    exec_info = calc_microstructure_execution(
        curr_price if not flags["is_futures"] else None,
        adv_5d, cs["spread_pct"] if cs["samples"] == window else None,
        illiq["illiq_ratio"] if illiq["samples"] == window else None, is_etf=flags["is_etf"],
    )
    status = "SUCCESS" if complete and exec_info["available"] else "PARTIAL"
    if not any(item["samples"] for item in (cs, roll, illiq, cvd)) or curr_price is None:
        status = "DATA_UNAVAILABLE"
    if not complete:
        exec_info["algo_guide"] = (
            f"近 {window} 組價差有 {cs['samples']} 組可用，"
            f"報酬與成交額可比 {illiq['samples']} 筆，收盤位置 {cvd['samples']} 筆。"
            "樣本不完整，未估計單筆容量。"
        )
    spoof = detect_spoofing_and_phantom_walls(
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=volumes,
        cvd_info=cvd,
        orderbook_depth=None,
        chip_data=chip_data,
        margin_data=margin_data
    )

    micro_inter = {'spoofing': spoof, 'cvd': cvd, 'spread': cs}
    playbook = decode_institutional_playbook(
        symbol=symbol,
        price=curr_price,
        micro_data=micro_inter,
        chip_data=chip_data,
        margin_data=margin_data,
        tdcc_data=tdcc_data,
        cost_data=cost_data
    )

    return {
        'symbol': symbol,
        'status': status,
        'current_price': curr_price,
        'corwin_schultz': cs,
        'roll_spread': roll,
        'amihud_illiquidity': illiq,
        'order_flow_cvd': cvd,
        'execution': exec_info,
        'spoofing': spoof,
        'institutional_playbook': playbook
    }


# ==============================================================================
# Taiwan Stock Exchange (TWSE) Advanced Microstructure & Auction Engineering
# Invariants Enforced: Asset Conservation, Zero-Leakage, Microstructure Realism
# ==============================================================================

@dataclass(slots=True)
class TWSEMarketSnapshot:
    """TWSE Format 6 snapshot data structure with Top-5 Level Depths."""
    timestamp_ms: int
    symbol: str
    bid_prices: np.ndarray    # Shape: (5,), float64
    bid_volumes: np.ndarray   # Up to five levels, shares
    ask_prices: np.ndarray    # Shape: (5,), float64
    ask_volumes: np.ndarray   # Shape: (5,), float64
    last_trade_price: float
    last_trade_volume: float
    trade_flag: int           # +1: buyer aggressor, -1: seller aggressor, 0: quote update


def _levels(prices, quantities):
    """Validate matching price/volume vectors and copy the observed levels."""
    px = np.asarray(prices, dtype=float)
    qty = np.asarray(quantities, dtype=float)
    if (px.ndim != 1 or qty.shape != px.shape or not np.isfinite(px).all()
            or not np.isfinite(qty).all() or np.any(px <= 0) or np.any(qty < 0)):
        raise ValueError("Order-book prices and sizes must be aligned, finite and valid")
    return px[:5].copy(), qty[:5].copy()


class TWSEOrderBookMetrics:
    """Five-level order-flow imbalance, microprice and volume bucket imbalance.

    Use one instance for each instrument and session. All sizes are in shares.
    The composite adds signed prints to OFI and can include the same depletion
    in both series. Neither it nor VPIN is a probability of misconduct.
    """

    def __init__(self, adv_shares: float, lambda_decay: float = 0.55):
        if not _number(adv_shares) or not _number(lambda_decay, zero=True):
            raise ValueError("Expected a positive ADV and non-negative depth decay")
        self.adv = float(adv_shares)
        self.lambda_decay = float(lambda_decay)
        weights = np.exp(-self.lambda_decay * np.arange(5))
        self.depth_weights = weights / weights.sum()
        self.num_buckets_per_day = 50
        self.bucket_size = max(1.0, self.adv / self.num_buckets_per_day)
        self.current_bucket_buy = 0.0
        self.current_bucket_sell = 0.0
        self.current_bucket_filled = 0.0
        self.vpin_window_m = 30
        self.bucket_imbalances: List[float] = []
        self.prev_snap: Optional[TWSEMarketSnapshot] = None

    def calculate_multi_level_ofi(self, current: TWSEMarketSnapshot) -> Tuple[float, float]:
        """Bid additions and ask removals contribute positively, and vice versa."""
        from dataclasses import replace

        prev = self.prev_snap
        if prev and (current.symbol != prev.symbol or current.timestamp_ms < prev.timestamp_ms):
            raise ValueError("Expected one chronological order book per symbol")
        if not _number(current.last_trade_volume, zero=True) or current.trade_flag not in (-1, 0, 1):
            raise ValueError("Invalid trade direction or size")
        bp, bq = _levels(current.bid_prices, current.bid_volumes)
        ap, aq = _levels(current.ask_prices, current.ask_volumes)
        if not len(bp) or not len(ap) or ap[0] <= bp[0]:
            raise ValueError("Two non-crossed book sides are required")
        self.prev_snap = replace(current, bid_prices=bp, bid_volumes=bq, ask_prices=ap, ask_volumes=aq)
        if prev is None:
            return 0.0, 0.0
        # A truncated book is not evidence of cancellations beyond the
        # observed levels. Keep the depth weights fixed for comparable units.
        delta = np.zeros(5)
        for side, prices, volumes, old_px, old_vol in (
            (1, bp, bq, prev.bid_prices, prev.bid_volumes),
            (-1, ap, aq, prev.ask_prices, prev.ask_volumes),
        ):
            for i, (p, q, p0, q0) in enumerate(zip(prices, volumes, old_px, old_vol)):
                if p == p0:
                    change = q - q0
                else:
                    change = q if side * (p - p0) > 0 else -q0
                delta[i] += side * change
        ofi = float(np.dot(self.depth_weights, delta))
        composite = ofi + float(current.trade_flag) * float(current.last_trade_volume)
        return round(ofi, 4), round(composite, 4)

    def calculate_stoikov_micro_price(self, snap: TWSEMarketSnapshot) -> Optional[float]:
        """Heuristic microprice within a two-sided spread using paired levels."""
        bp, bq = _levels(snap.bid_prices, snap.bid_volumes)
        ap, aq = _levels(snap.ask_prices, snap.ask_volumes)
        n = min(len(bp), len(ap))
        if not n or ap[0] <= bp[0] or not bq[0] or not aq[0]:
            return None
        denom = bq[:n] + aq[:n]
        imbalance = np.divide(bq[:n] - aq[:n], denom, out=np.zeros(n), where=denom > 0)
        weights = np.array([.42, .25, .16, .10, .07])[:n]
        weighted = float(np.average(imbalance, weights=weights))
        estimate = (bp[0] + ap[0]) / 2 + (ap[0] - bp[0]) / 2 * math.tanh(1.5 * weighted)
        return float(np.clip(round(float(estimate), 3), bp[0], ap[0]))

    def update_vpin(self, trade_price: float, trade_volume: float, trade_flag: int) -> Optional[float]:
        """Return mean unsigned bucket imbalance after 30 complete buckets.

        Quote-only events lack an aggressor, so leave the accumulator intact.
        Keep only the last window of complete buckets even for large prints.
        """
        if trade_flag == 0 or trade_volume == 0:
            return None
        if trade_flag not in (-1, 1) or not _number(trade_price) or not _number(trade_volume):
            raise ValueError("Invalid signed trade")
        rem = float(trade_volume)
        size = self.bucket_size
        space = size - self.current_bucket_filled
        part = min(rem, space)
        if trade_flag > 0:
            self.current_bucket_buy += part
        else:
            self.current_bucket_sell += part
        if rem < space:
            self.current_bucket_filled += part
        else:
            self.bucket_imbalances.append(abs(self.current_bucket_buy - self.current_bucket_sell))
            whole, remainder = divmod(rem - space, size)
            self.bucket_imbalances.extend([size] * min(int(whole), self.vpin_window_m))
            self.bucket_imbalances = self.bucket_imbalances[-self.vpin_window_m:]
            self.current_bucket_buy = remainder if trade_flag > 0 else 0.0
            self.current_bucket_sell = remainder if trade_flag < 0 else 0.0
            self.current_bucket_filled = remainder
        if len(self.bucket_imbalances) < self.vpin_window_m:
            return None
        value = math.fsum(x / size for x in self.bucket_imbalances) / self.vpin_window_m
        return round(min(1.0, value), 4)


class TWSEIcebergAndSpoofDetector:
    """Legacy API for visible quote replenishment and a cancellation statistic.

    Two depth samples cannot identify an iceberg or establish trader intent.
    """

    def __init__(self, min_peak_size: float = 20.0):
        if not _number(min_peak_size, zero=True):
            raise ValueError("Expected a non-negative minimum displayed size")
        self.min_peak_size = float(min_peak_size)
        self.hidden_volume_tracker: Dict[float, float] = {}
        self._symbol = None

    def inspect_iceberg_replenishment(
        self, prev_snap: TWSEMarketSnapshot, curr_snap: TWSEMarketSnapshot,
    ) -> float:
        """Volume replaced at the same price, capped at the displayed depletion."""
        if (prev_snap.symbol != curr_snap.symbol or prev_snap.timestamp_ms > curr_snap.timestamp_ms
                or self._symbol not in (None, curr_snap.symbol)):
            raise ValueError("Supply consecutive levels for the same symbol")
        self._symbol = curr_snap.symbol
        if curr_snap.trade_flag not in (-1, 1) or not _number(curr_snap.last_trade_volume):
            return 0.0
        side = "ask" if curr_snap.trade_flag == 1 else "bid"
        (p0, q0), (p1, q1) = [
            _levels(getattr(row, side + "_prices"), getattr(row, side + "_volumes"))
            for row in (prev_snap, curr_snap)
        ]
        if not len(p0) or not len(p1) or p0[0] != p1[0] or p0[0] != curr_snap.last_trade_price:
            return 0.0
        executed = min(float(q0[0]), float(curr_snap.last_trade_volume))
        added = min(executed, max(0., float(q1[0] - q0[0]) + executed))
        if added < self.min_peak_size or not added:
            return 0.0
        px = float(p1[0])
        self.hidden_volume_tracker[px] = self.hidden_volume_tracker.get(px, 0.0) + added
        return round(added, 2)

    def calculate_spoofing_risk_index(
        self, recent_cancels_l2_l4: float, aggressor_exec_opposite: float, depth_vol: float,
    ) -> Optional[float]:
        """Historical cancellation statistic in size units, not a probability."""
        if not (_number(depth_vol) and _number(recent_cancels_l2_l4, zero=True)
                and _number(aggressor_exec_opposite, zero=True)):
            return None
        return round(recent_cancels_l2_l4 * aggressor_exec_opposite / depth_vol, 4)



class TWSEOpeningAuctionFilter:
    """Separate a pre-open sensitivity calculation from TWSE auction rules."""

    def __init__(self, stock_beta: float = 1.0, prev_close: Optional[float] = None):
        if not math.isfinite(stock_beta) or (prev_close is not None and not _number(prev_close)):
            raise ValueError("Invalid prior close or beta")
        self.stock_beta = float(stock_beta)
        self.prev_close = prev_close

    def estimate_fair_opening_price(
        self, txf_current_return: float, adr_overnight_return: float,
        simulated_match_price: float, simulated_cancel_ratio_last_min: float,
    ) -> Dict[str, Any]:
        """Assumed ADR weight 35%, indicative price weight 30% unless divergent.

        This research scenario does not establish that any order was deceptive.
        """
        if (not _number(self.prev_close) or not _number(simulated_match_price)
                or not _number(simulated_cancel_ratio_last_min, zero=True)
                or simulated_cancel_ratio_last_min > 1
                or not all(math.isfinite(v) for v in (txf_current_return, adr_overnight_return))):
            raise ValueError("Supply valid auction prices, market changes and cancellation ratio")
        macro_drift = self.stock_beta * txf_current_return + .35 * adr_overnight_return
        anchor = self.prev_close * (1 + macro_drift)
        if not _number(anchor):
            raise ValueError("Non-positive macro scenario")
        change = (simulated_match_price - self.prev_close) / self.prev_close
        reasons = []
        if change > .06 and macro_drift < .015:
            reasons.append("試撮價漲幅超過 6%，參考情境漲幅低於 1.5%")
        if simulated_cancel_ratio_last_min >= .20 and change > .03:
            reasons.append("撤單比率達 20% 且試撮價漲幅超過 3%")
        estimated = anchor if reasons else .70 * anchor + .30 * simulated_match_price
        return {
            "estimated_fair_open": round(estimated, 2), "simulated_price": round(simulated_match_price, 2),
            "macro_fair_anchor": round(anchor, 2), "indicative_price_excluded": bool(reasons),
            "is_fake_pump_detected": None, "cancel_ratio": simulated_cancel_ratio_last_min,
            "reasons": reasons, "method": "HEURISTIC_SCENARIO",
        }

    def detect_volatility_interruption(
        self, current_simulated_price: float, previous_simulated_price: float,
        is_closing_window: bool = True, *, opening_cancel_change_ratio: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Regular final-minute auction scenarios for eligible TWSE securities.

        Price movement must exceed 3.5%. At the open, cancellations and size
        changes in the final minute reaching 30% of all pre-open size are an
        independent trigger. Supply the exchange reference if no earlier
        indicative price exists. https://www.twse.com.tw/zh/products/system/trading.html
        """
        from decimal import Decimal

        if opening_cancel_change_ratio is not None and (
            not _number(opening_cancel_change_ratio, zero=True) or opening_cancel_change_ratio > 1
        ):
            raise ValueError("Expected a cancellation and amendment ratio in [0, 1]")
        delta = price_hit = changes_hit = None
        if _number(previous_simulated_price) and _number(current_simulated_price):
            prev = Decimal(str(previous_simulated_price))
            delta = 100 * abs(Decimal(str(current_simulated_price)) - prev) / prev
            price_hit = delta > Decimal("3.5")
        if not is_closing_window and opening_cancel_change_ratio is not None:
            changes_hit = opening_cancel_change_ratio >= .30
        triggered = None
        if price_hit or changes_hit:
            triggered = True
        elif price_hit is False and (is_closing_window or changes_hit is False):
            triggered = False
        schedule = None
        if triggered is not None:
            if is_closing_window:
                schedule = "13:33:00" if triggered else "13:30:00"
            else:
                schedule = "09:02:00" if triggered else "09:00:00"
        return {
            "triggered": triggered, "price_triggered": price_hit, "changes_triggered": changes_hit,
            "threshold_pct": 3.50, "delta_pct": float(delta) if delta is not None else None,
            "delay_minutes": None if triggered is None else (2 if triggered else 0),
            "scheduled_exec_time": schedule,
            "guidance": ("資料不足，無法確認是否暫緩撮合" if triggered is None else
                         f"符合暫緩條件，預定於 {schedule} 撮合" if triggered else "未觸發暫緩條件"),
        }
