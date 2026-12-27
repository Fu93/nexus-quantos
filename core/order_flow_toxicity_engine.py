"""Descriptive order-book pressure and volume-bucket imbalance.

Cont, Kukanov & Stoikov (2014) define order flow imbalance from changes
in the best quotes. Additional levels below are weighted by reciprocal rank.
Quote changes do not identify executions or the motives of participants.

For closing bars we report a bulk-volume-classification (BVC) *proxy*
following Easley, López de Prado & O'Hara (2012). The bar path has no
trade directions. For execution streams see microstructure_factors.calculate_vpin.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from statistics import stdev


@dataclass
class OFIAnalysisResult:
    level1_ofi: float | None = None
    multi_level_ofi: float | None = None
    rolling_ofi_sum: float | None = None
    ofi_zscore: float | None = None
    order_flow_state: str = "DATA_UNAVAILABLE"
    bid_flow_component: float | None = None
    ask_flow_component: float | None = None
    levels_used: int = 0
    prior_intervals: int = 0
    status: str = "DATA_UNAVAILABLE"
    reason: str | None = None
    narrative: str = "缺少可核對的連續雙邊委託簿。"


@dataclass
class VPINAnalysisResult:
    """Legacy field names refer to estimated bar fractions only."""
    vpin: float | None = None
    toxicity_level: str = "DATA_UNAVAILABLE"
    is_toxicity_hazard: bool | None = None
    bucket_volume: int | None = None
    num_buckets: int = 0
    buy_volume_total: float | None = None
    sell_volume_total: float | None = None
    adverse_selection_risk: str | None = None
    narrative: str = "無法估計等成交量區間的量價不平衡。"
    buy_ratio: float | None = None
    sell_ratio: float | None = None
    flow_direction: str = "DATA_UNAVAILABLE"
    is_toxic_sell_hazard: bool | None = None
    is_toxic_buy_momentum: bool | None = None
    status: str = "DATA_UNAVAILABLE"
    reason: str | None = None
    basis: str = "bar_close_bvc"
    volume_unit: str = "shares"
    completed_buckets: int | None = None
    excluded_buckets: int | None = None
    partial_shares: int | None = None
    unclassified_shares: int | None = None
    requested_buckets: int | None = None
    bar_interval: str | None = None


@dataclass
class MicrostructureToxicityCard:
    symbol: str
    ofi: OFIAnalysisResult
    vpin: VPINAnalysisResult
    is_flow_veto_triggered: bool | None
    veto_reason: str
    verdict: str

    def to_dict(self) -> dict:
        return asdict(self)


def _number(value) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _valid_book(bids, asks) -> bool:
    for side, sign in ((bids, -1), (asks, 1)):
        if not isinstance(side, (list, tuple)) or not side:
            return False
        prior = None
        for quote in side:
            if not isinstance(quote, (list, tuple)) or len(quote) != 2:
                return False
            price, size = quote
            if (not _number(price) or price <= 0 or not _number(size)
                    or not 0 < size < 2**53 or int(size) != size
                    or (prior is not None and sign * price <= sign * prior)):
                return False
            prior = price
    return bids[0][0] < asks[0][0]


def _price_level_delta(now, previous, side):
    price, size = now
    last_price, last_size = previous
    if price == last_price:
        return side * (size - last_size)
    return side * (size if side * price > side * last_price else -last_size)


class OrderFlowToxicityEngine:
    """Observed depth and descriptive price-volume estimates stay separate."""

    OFI_EXTREME_SELL_Z = -1.80
    OFI_EXTREME_BUY_Z = 1.80

    @classmethod
    def compute_level_ofi(
        cls, bids_curr, asks_curr, bids_prev, asks_prev, depth_levels: int = 5,
        historical_ofi_series=None,
    ) -> OFIAnalysisResult:
        """Compare ordered, uncrossed books in the same unit for one instrument."""
        if type(depth_levels) is not int or not 1 <= depth_levels <= 5:
            return OFIAnalysisResult(reason="INVALID_DEPTH")
        if not (_valid_book(bids_curr, asks_curr) and _valid_book(bids_prev, asks_prev)):
            return OFIAnalysisResult(reason="INVALID_BOOK_PAIR")
        depth = min(depth_levels, len(bids_curr), len(bids_prev), len(asks_curr), len(asks_prev))
        bids = [_price_level_delta(bids_curr[i], bids_prev[i], 1) / (i + 1) for i in range(depth)]
        asks = [_price_level_delta(asks_curr[i], asks_prev[i], -1) / (i + 1) for i in range(depth)]
        bid, ask = math.fsum(bids), math.fsum(asks)
        value = bid + ask
        history = [] if historical_ofi_series is None else historical_ofi_series
        if not isinstance(history, (list, tuple)) or any(
                not _number(v) or abs(v) >= 2**57 for v in history[-60:]):
            return OFIAnalysisResult(reason="INVALID_OFI_HISTORY")
        # Only earlier measurements can be part of the reference distribution.
        prior = history[-60:]
        sigma = stdev(prior) if len(prior) >= 5 else None
        z = (value - math.fsum(prior) / len(prior)) / sigma if sigma else None
        if z is not None and not math.isfinite(z):
            z = None
        if z is None:
            state = "UNSCORED"
        elif z >= cls.OFI_EXTREME_BUY_Z:
            state = "BID_PRESSURE"
        elif z <= cls.OFI_EXTREME_SELL_Z:
            state = "ASK_PRESSURE"
        else:
            state = "WITHIN_RANGE"
        return OFIAnalysisResult(
            level1_ofi=bids[0] + asks[0], multi_level_ofi=value,
            rolling_ofi_sum=math.fsum([*prior[-59:], value]), ofi_zscore=z,
            order_flow_state=state, bid_flow_component=bid, ask_flow_component=ask,
            status="OBSERVED", reason="NO_REFERENCE_DISTRIBUTION" if z is None else None,
            levels_used=depth, prior_intervals=len(prior),
            narrative=f"比較 {depth} 檔掛單變動，加權淨變化 {value:+.2f}。快照無法區分成交與撤單。",
        )

    @classmethod
    def compute_vpin_from_bars(
        cls, closes, volumes, adv_20_volume: float | None = None, num_buckets: int = 20,
        *, bar_interval: str = "DAILY",
    ) -> VPINAnalysisResult:
        """Compute a descriptive BVC estimate over completed whole-share buckets.

        The caller selects ADV in shares and the bar frequency in advance.
        A daily bucket covers one ADV. For intraday bars a full window spans
        roughly one ADV. The initial bar has no preceding change and therefore
        contaminates every bucket it touches. Discard the trailing partial bucket.
        """
        result = VPINAnalysisResult()
        if not isinstance(closes, (list, tuple)) or not isinstance(volumes, (list, tuple)):
            result.reason = "MISSING_SERIES"
        elif len(closes) != len(volumes) or len(closes) < 5:
            result.reason = "INSUFFICIENT_OR_UNALIGNED_BARS"
        elif type(num_buckets) is not int or not 1 <= num_buckets <= 10_000:
            result.reason = "INVALID_WINDOW"
        elif not isinstance(bar_interval, str) or bar_interval not in ("DAILY", "INTRADAY"):
            result.reason = "INVALID_BAR_INTERVAL"
        elif not _number(adv_20_volume) or not 1 <= adv_20_volume < 2**53:
            result.reason = "ADV_IN_SHARES_REQUIRED"
        elif any(not _number(c) or c <= 0 for c in closes):
            result.reason = "INVALID_PRICE"
        elif any(not _number(v) or not 0 < v < 2**53 or int(v) != v for v in volumes):
            result.reason = "INVALID_SHARE_COUNT"
        if result.reason:
            return result

        size = math.ceil(adv_20_volume / (num_buckets if bar_interval == "INTRADAY" else 1))
        counts = [int(v) for v in volumes]
        full, partial = divmod(sum(counts), size)
        skip = (counts[0] + size - 1) // size
        result.bucket_volume = size
        result.requested_buckets = num_buckets
        result.bar_interval = bar_interval
        result.completed_buckets = full
        result.excluded_buckets = min(skip, full)
        result.unclassified_shares = counts[0]
        result.partial_shares = partial
        if full - skip < num_buckets:
            result.reason = "INSUFFICIENT_COMPLETE_BUCKETS"
            return result

        # A partial last bar completely outside the scored window must not
        # affect sigma. Include prior changes only through the last used bar.
        left, right = (full - num_buckets) * size, full * size
        end = counts[0]
        changes = []
        for i in range(1, len(closes)):
            if end >= right:
                break
            changes.append(closes[i] - closes[i - 1])
            end += counts[i]
        try:
            sigma = stdev(changes) if len(changes) >= 4 else None
        except OverflowError:
            sigma = None
        if not sigma or not math.isfinite(sigma):
            result.reason = "UNAVAILABLE_PRICE_SCALE"
            return result

        # Clip the volume clock before splitting a bar. Work is proportional
        # to bars + requested buckets even if one print spans billions of buckets.
        estimates = [0.0] * num_buckets
        position = counts[0]
        for change, volume in zip(changes, counts[1:]):
            stop = min(position + volume, right)
            cursor = max(left, position)
            buy_fraction = 0.5 * (1 + math.erf(change / sigma / math.sqrt(2)))
            while cursor < stop:
                index, offset = divmod(cursor - left, size)
                amount = min(size - offset, stop - cursor)
                estimates[index] += amount * buy_fraction
                cursor += amount
            position += volume

        total = size * num_buckets
        buys = math.fsum(min(size, max(0.0, value)) for value in estimates)
        ratio = buys / total
        result.buy_volume_total = buys
        result.sell_volume_total = total - buys
        result.buy_ratio, result.sell_ratio = ratio, 1 - ratio
        result.num_buckets = num_buckets
        result.vpin = min(1.0, math.fsum(abs(2 * value - size) for value in estimates) / total)
        result.status = "ESTIMATE"
        result.toxicity_level = "UNASSESSED"
        result.flow_direction = "POSITIVE_PROXY" if ratio >= 0.58 else "NEGATIVE_PROXY" if ratio <= 0.42 else "BALANCED"
        result.narrative = (
            f"以收盤價變化和成交股數估計，{num_buckets} 個完整等量區間的不平衡度為 {result.vpin:.2%}。"
            "此估計無法辨識成交方向或交易者身分。"
        )
        return result

    @classmethod
    def evaluate_microstructure_toxicity(
        cls, symbol: str, bids_curr=None, asks_curr=None, bids_prev=None, asks_prev=None,
        closes=None, volumes=None, adv_20_volume: float | None = None, *,
        historical_ofi_series=None, bar_interval: str = "DAILY",
    ) -> MicrostructureToxicityCard:
        """Only a measured depth anomaly can activate the existing OFI policy."""
        ofi = cls.compute_level_ofi(
            bids_curr, asks_curr, bids_prev, asks_prev,
            historical_ofi_series=historical_ofi_series,
        )
        proxy = cls.compute_vpin_from_bars(closes, volumes, adv_20_volume, bar_interval=bar_interval)
        z = ofi.ofi_zscore
        veto = z <= -2.5 if z is not None else None
        reason = f"委託簿淨變化 Z 值 {z:+.2f} 達風控門檻。" if veto else ""
        if veto is None:
            verdict = "缺少可比較的委託簿資料，無法評估掛單變化風險。"
        else:
            verdict = reason or "本次掛單變化未達 OFI 否決門檻。"
        return MicrostructureToxicityCard(symbol, ofi, proxy, veto, reason, verdict)
