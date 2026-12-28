"""Date-aligned observations shared by the JSON, PNG and HTML chart surfaces."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import pandas as pd


def daily_indicators(closes, volumes):
    """Compute on all validated sessions, then let each view select its dates."""
    from core.indicators import macd_series, rsi_series, sma_series

    if len(closes) != len(volumes):
        raise ValueError("Price and volume histories must align")
    dif, dea, histogram = macd_series(closes)
    return {
        **{f"MA{n}": sma_series(closes, n) for n in (20, 60, 120)},
        "VMA20": sma_series(volumes, 20),
        "DIF": dif, "DEA": dea, "MACD_HIST": histogram, "RSI14": rsi_series(closes, 14),
    }


def visible_harmonic(frame: pd.DataFrame):
    """Return the latest complete XABCD in view, with observed pivot dates.

    The detector indexes the tail it scans. Pass only that tail to keep its
    offsets unambiguous. Pivots require five subsequent bars for confirmation.
    """
    from pipelines.harmonic import detect_harmonic

    tail = frame.tail(200)
    found = detect_harmonic(tail.High.tolist(), tail.Low.tolist(), tail.Close.tolist(),
                            window=5, span=len(tail))
    if not found:
        return None
    match = found[-1]
    indices = [match[key] for key in "XABCD"]
    if indices != sorted(set(indices)) or indices[0] < 0 or indices[-1] + 5 >= len(tail):
        return None
    points = []
    for i, (position, value) in zip(indices, match["points"], strict=True):
        if position != i or value not in (round(float(tail.High.iloc[i]), 2), round(float(tail.Low.iloc[i]), 2)):
            return None
        points.append({"time": tail.index[i].date().isoformat(), "value": value})
    return {"pattern": match["pattern"], "direction": match["direction"], "points": points,
            "confirmed": tail.index[indices[-1] + 5].date().isoformat()}


def weekly_bars(daily: pd.DataFrame) -> pd.DataFrame:
    """Label even an unfinished trading week with its last observed session."""
    frame = daily.assign(session=daily.index)
    grouped = frame.resample("W-FRI").agg({
        "session": "last", "Open": "first", "High": "max", "Low": "min",
        "Close": "last", "Volume": "sum",
    })
    return grouped.dropna().set_index("session")


def benchmark_comparison(stock: pd.Series, benchmark: pd.Series) -> tuple[list[float], dict] | None:
    """Scale TAIEX at the first shared close and leave missing observations blank."""
    if not stock.index.is_monotonic_increasing or not stock.index.is_unique or not benchmark.index.is_unique:
        raise ValueError("Ambiguous chart dates")
    panel = pd.DataFrame({"stock": stock, "index": benchmark.reindex(stock.index)}).dropna()
    if len(panel) < 2:
        return None
    if not all(math.isfinite(p) and p > 0 for row in panel.values for p in row):
        raise ValueError("Non-positive or non-finite close")
    start, end = panel.iloc[0], panel.iloc[-1]
    relative = (end / start - 1.0) * 100
    overlay = panel["index"] * (start["stock"] / start["index"])
    return overlay.reindex(stock.index).tolist(), {
        "start": panel.index[0].date().isoformat(),
        "end": panel.index[-1].date().isoformat(),
        "observations": len(panel),
        "stock_pct": float(relative["stock"]),
        "taiex_pct": float(relative["index"]),
        "excess_pp": float(relative["stock"] - relative["index"]),
    }


@dataclass(frozen=True)
class IndexObservation:
    """An observed index level in points, with no trade plan or research score."""
    symbol: str
    price: float
    action: str
    data_date: str

    @property
    def raw_data(self):
        return {"data_date": self.data_date}


def traded_bars(dates, opens, highs, lows, closes, volumes, *, index=False):
    """Read aligned traded bars. Never forward-fill OHLC or repair their range."""
    from datetime import date
    from numbers import Real

    columns = dates, opens, highs, lows, closes, volumes
    if any(col is None or not hasattr(col, "__len__") for col in columns) or len({len(col) for col in columns}) != 1:
        raise ValueError("Unaligned chart series")
    result = tuple([] for _ in columns)
    for day, o, h, low, c, volume in zip(*columns):
        if (isinstance(volume, bool) or not isinstance(volume, Real) or not math.isfinite(volume)
                or volume < 0 or int(volume) != volume):
            raise ValueError("Invalid share volume")
        if not volume and not index:
            continue
        raw = day.isoformat()[:10] if isinstance(day, date) else str(day)
        if date.fromisoformat(raw).isoformat() != raw or (result[0] and raw <= result[0][-1]):
            raise ValueError("Invalid or unordered chart dates")
        if (not all(not isinstance(p, bool) and isinstance(p, Real) and math.isfinite(p) for p in (o, h, low, c))
                or not 0 < low <= min(o, c) <= max(o, c) <= h):
            raise ValueError("Invalid daily range")
        for column, value in zip(result, (raw, float(o), float(h), float(low), float(c), int(volume))):
            column.append(value)
    return result


def close_location_volume(highs, lows, closes, volumes):
    """Accumulation/distribution line, in shares, rebased to the displayed window.

    A flat bar has no directional weight. This convention is explicit because
    quotes contain neither aggressor flags nor individual executions.
    """
    total = 0.0
    levels = []
    for high, low, close, shares in zip(highs, lows, closes, volumes, strict=True):
        span = high - low
        if span > 0:
            total += shares * ((close - low) - (high - close)) / span
        levels.append(round(total, 1))
    return levels


def investor_totals(path, code, dates):
    """Show running net lots only inside a contiguous run of observed reports."""
    from core.institutional_flows import history

    if not dates:
        return None
    series = history(path, code, as_of_date=dates[-1], limit=len(dates))
    by_day = {report.day: report for report in series}
    present = [i for i, d in enumerate(dates) if d in by_day]
    if len(present) < 2:
        return None
    first, last = present[0], present[-1]
    if ([day.day for day in reversed(series) if dates[first] <= day.day <= dates[last]]
            != dates[first:last+1]):
        return None
    foreign = [None] * len(dates)
    trust = [None] * len(dates)
    f = t = 0
    for i in present:
        report = by_day[dates[i]]
        f += report.foreign
        t += report.trust
        foreign[i], trust[i] = f / 1000, t / 1000
    return {"foreign": foreign, "trust": trust, "start": dates[first], "end": dates[last],
            "observations": len(present), "unit": "lots", "measure": "cumulative_net"}


def pe_scenario(raw, latest_date):
    """Suppress a P/E line without the annualized EPS and dated assumptions."""
    from datetime import date
    import re

    from core.pit_engine import PointInTimeCalendar as timing

    inputs = raw.get("valuation_inputs")
    if not isinstance(inputs, dict) or raw.get("valuation_reason"):
        return None
    try:
        quarter, month = inputs["quarter"], inputs["revenue_month"]
        if not (re.fullmatch(r"[0-9]{4}Q[1-4]", str(quarter))
                and re.fullmatch(r"[0-9]{4}-[0-9]{2}", str(month))):
            return None
        day = date.fromisoformat(latest_date)
        year, period = map(int, quarter.split("Q"))
        if ((year, period) != timing.get_available_quarter(day.isoformat())
                or month != timing.get_available_revenue_month(day.isoformat())
                or timing.get_quarterly_deadline(year, period) != inputs["earnings_deadline"]
                or timing.get_revenue_deadline(month) != inputs["revenue_deadline"]):
            return None
        low, high = inputs["pe_range"]
        price, eps, pe, growth = raw["fair_price"], inputs["annualized_eps"], inputs["assumed_pe"], inputs["revenue_yoy_pct"]
        if (not all(type(x) in (int, float) and math.isfinite(x) for x in (price, eps, pe, low, high, growth))
                or not (price > 0 and eps > 0 and 0 < low <= pe <= high)
                or abs(price - eps * pe) > 0.051 * (1 + eps)):
            # forward_pe rounds the published multiple and amount separately.
            return None
    except (KeyError, ValueError, TypeError):
        return None
    return {"price": price, "annualized_eps": eps, "quarter": quarter, "revenue_month": month,
            "revenue_yoy_pct": growth, "assumed_pe": pe, "pe_range": [low, high],
            "input_timing": "statutory_deadlines"}


def scenario_label(levels, is_en):
    scenario = levels.get("valuation_scenario")
    if not scenario:
        return "P/E scenario unavailable" if is_en else "本益比情境資料不足"
    low, high = scenario["pe_range"]
    detail = (f"{scenario['quarter']} " + ("ann. EPS" if is_en else "年化 EPS")
              + f" {scenario['annualized_eps']:.2f} × " + ("P/E" if is_en else "假設本益比")
              + f" {scenario['assumed_pe']:.1f} ({low:g}–{high:g})")
    return ("Scenario" if is_en else "情境價") + f" {scenario['price']:.2f} · {detail}"


def research_levels(card: Any, latest_date: str, close: float) -> dict | None:
    """Publish only levels computed for the same close by the decision engine.

    A pattern is a research observation. It never grants permission to open
    a position or implies that the backtest or a paper account is invested.
    """
    raw = getattr(card, "raw_data", None)
    if not isinstance(raw, dict) or raw.get("data_date") != latest_date:
        return None
    price = getattr(card, "price", None)
    if (not all(type(p) in (int, float) and math.isfinite(p) and p > 0 for p in (price, close))
            or not math.isclose(price, close, abs_tol=1e-6)):
        return None

    if isinstance(card, IndexObservation):
        return dict.fromkeys(("direction", "entry_range", "stop_loss", "tp1", "tp2", "down_target",
                              "fair_price", "valuation_scenario", "volume_weighted_typical_20"))

    def positive(value):
        if type(value) in (float, int) and math.isfinite(value) and value > 0:
            return float(value)
        return None

    valuation = pe_scenario(raw, latest_date)
    pattern = raw.get("chart_pattern") or {}
    bearish = pattern.get("direction") == "bearish"
    entry = card.entry_range
    zone = None
    if not bearish and entry and len(entry) == 2 and all(positive(v) for v in entry) and entry[0] <= entry[1]:
        zone = [float(v) for v in entry]
    stop = positive(card.stop_loss)
    tp1 = positive(raw.get("take_profit_1")) or positive(card.take_profit)
    return {
        "source": "UnifiedAssetEngine",
        "status": "research_only",
        "data_date": latest_date,
        "action": card.action,
        "direction": pattern.get("direction"),
        "entry_range": zone,
        "stop_loss": stop,
        "tp1": None if bearish else tp1,
        "tp2": None if bearish else positive(raw.get("take_profit_2")),
        "down_target": positive(pattern.get("target") or pattern.get("target_price")) if bearish else None,
        "fair_price": valuation["price"] if valuation else None,
        "valuation_scenario": valuation,
        "volume_weighted_typical_20": positive(raw.get("volume_weighted_typical_20")),
        "institutional_cost": None,
        "rr_ratio": None if bearish else positive(getattr(card, "rr_ratio", None)),
        "risk_per_share": round(close - stop, 2) if not bearish and stop and close > stop else None,
    }


def daily_chart_window(code: str, count: int) -> list[dict]:
    """Daily, traded sessions in chronological order with volumes in shares."""
    from core.data_provider import DataProvider

    if type(count) is not int or not 1 <= count <= 500:
        raise ValueError("Invalid daily chart length")
    source = DataProvider.get_kline(code, days=max(260, count))
    if source is None:
        return []
    columns = traded_bars(
        source.dates, source.opens, source.highs, source.lows, source.closes, source.volumes
    )
    return [
        {"time": day, "open": o, "high": h, "low": low, "close": c, "volume": v}
        for day, o, h, low, c, v in zip(*(col[-count:] for col in columns), strict=True)
    ]
