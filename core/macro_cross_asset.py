"""Dated US closes, matched TSM parity and a walk-forward TAIEX opening-gap audit."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, datetime
import hashlib
import json
from pathlib import Path

from core import macro_data_fetcher as feed, taiex_gap
from core.atomic_storage import exclusive_lock
from core.data_router import _offline
from core.forming_bar_fix import settled_session
from core.market_time import market_now
from core.paths import DATA_DIR, FROZEN_DEMO

CACHE_FILE = DATA_DIR / "macro_cross_asset.json"
TTL = 1800
SYMBOLS = {
    "TSM": "台積電 ADR", "SOXX": "半導體 ETF", "QQQ": "那斯達克 100 ETF",
    "SPY": "標普 500 ETF", "TWD=X": "美元兌台幣", "^VIX": "VIX 波動率",
    "^TNX": "美債十年殖利率 (%)", "DX-Y.NYB": "美元指數",
}


@dataclass(frozen=True)
class MacroRadarResult:
    timestamp: str
    source: str
    status: str
    missing: list[str]
    risk_regime: str
    risk_multiplier: float | None
    risk_date: str | None
    tsm_adr_price: float | None
    tw_2330_price: float | None
    tw_date: str | None
    usdtwd_rate: float | None
    adr_equivalent_twd: float | None
    adr_premium_pct: float | None
    adr_date: str | None
    adr_basis: str
    twse_gap_point_est: float | None
    twse_gap_range: tuple[float, float] | None
    gap_audit: dict
    quotes: dict
    commentary: list[str]

    def to_dict(self):
        data = asdict(self)
        if self.twse_gap_range is not None:
            data["twse_gap_range"] = list(self.twse_gap_range)
        return data


def _stamp(now):
    return now.timestamp() if now.tzinfo else now.replace(tzinfo=taiex_gap.TAIPEI).timestamp()


def _history(symbol, raw, stamp):
    # Conservative close buffers by venue. Do not assume that a daily
    # timestamp (often the opening time) certifies a completed bar.
    hour = 23 if symbol == "TWD=X" else 18
    return feed._daily(raw, symbol, stamp, close_hour=hour)


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _cached(path, now):
    """Only reuse the original observations. Never trust cached analytics or substituted spot inputs."""
    try:
        payload = feed._read(path)
        if payload.get("version") != 2 or payload.pop("digest", None) != _digest(payload):
            return {}, None
        stamp, source = payload["fetched_at"], payload["observations"]
        if (not feed._positive(stamp) or stamp > now or not isinstance(source, dict)
                or set(source) != set(SYMBOLS)):
            return {}, None
        prices = {key: _history(key, source[key], stamp) for key in SYMBOLS}
        if not all(len(series) >= 2 for series in prices.values()):
            return {}, None
        return prices, stamp
    except (ValueError, TypeError, KeyError, OverflowError):
        return {}, None


def _persist(path, observations, prices, stamp):
    try:
        payload = {"version": 2, "fetched_at": stamp, "observations": observations}
        payload["digest"] = _digest(payload)
        with exclusive_lock(path.with_suffix(".lock")):
            current, saved = _cached(path, _stamp(market_now()))
            if current and (saved > stamp or any(max(prices[k]) < max(current[k]) for k in SYMBOLS)):
                return False
            return feed._publish(path, payload)
    except (ValueError, TypeError, OSError):
        return False


def _quotes(prices):
    result = {}
    for symbol, series in prices.items():
        if len(series) < 2:
            continue
        ordered = list(series)
        day, prior = ordered[-1], ordered[-2]
        close, base = series[day], series[prior]
        result[symbol] = {
            "name": SYMBOLS[symbol], "close": close, "prev": base, "date": day,
            "prev_date": prior, "change_pct": (close / base - 1) * 100,
        }
    return result


def _regime(quotes, last):
    """Retrospective heuristic. Require a single return window and never increase exposure."""
    required = ("SOXX", "QQQ", "^VIX")
    if not all(symbol in quotes for symbol in required):
        return "DATA_UNAVAILABLE", None, None
    dates = {(quotes[k]["prev_date"], quotes[k]["date"]) for k in required}
    if len(dates) != 1:
        return "DATA_UNAVAILABLE", None, None
    prior, day = dates.pop()
    if (date.fromisoformat(day) - date.fromisoformat(prior)).days > 5:
        return "DATA_UNAVAILABLE", None, None
    vix = quotes["^VIX"]["close"]
    score = 50 + 6 * quotes["SOXX"]["change_pct"] + 4 * quotes["QQQ"]["change_pct"]
    score += -30 if vix > 28 else -15 if vix > 22 else 10 if vix < 15 else 0
    label = "RISK_OFF" if score <= 40 else "RISK_ON" if score >= 60 else "NEUTRAL"
    return label, (0.7 if label == "RISK_OFF" else 1.) if day == last else None, day


class MacroCrossAssetEngine:
    """A partial refresh can be shown, but may never replace the last complete cache."""

    TRACKED_SYMBOLS = SYMBOLS

    def __init__(self, timeout: float = 6.0):
        if not feed._positive(timeout) or timeout > 60:
            raise ValueError("INVALID_TIMEOUT")
        self.timeout = timeout

    def _fetch(self, key):
        return feed.MacroDataFetcher._fetch_yahoo_chart_data(key, range_str="2y", timeout=self.timeout)

    def _prices(self, refresh, local_only):
        path = Path(CACHE_FILE)
        stamp = _stamp(market_now())
        if FROZEN_DEMO:
            return {}, None, "OFFLINE"
        cached, at = _cached(path, stamp)
        if local_only or _offline():
            if refresh:
                return {}, None, "OFFLINE"
            return (cached, at, "OFFLINE_CACHE") if cached else ({}, None, "OFFLINE")
        if cached and not refresh and stamp - at < TTL:
            return cached, at, "CACHE"
        with ThreadPoolExecutor(max_workers=4) as workers:
            raw = dict(zip(SYMBOLS, workers.map(self._fetch, SYMBOLS)))
        stamp = _stamp(market_now())
        values = {key: _history(key, raw[key], stamp) for key in SYMBOLS}
        fresh = {key: series for key, series in values.items()
                 if len(series) >= 2 and (not cached or max(series) >= max(cached[key]))}
        if not fresh and cached and not refresh:
            return cached, at, "CACHE_AFTER_ERROR"
        if len(fresh) == len(SYMBOLS):
            if _persist(path, raw, fresh, stamp):
                return fresh, stamp, "YAHOO_FINANCE"
            return fresh, stamp, "UNSAVED"
        return fresh, stamp, "PARTIAL_REFRESH"

    def analyze(self, tw_2330_price=None, force_refresh=False, *, local_only=False) -> MacroRadarResult:
        from core.data_provider import DataProvider

        scenario = tw_2330_price is not None
        if scenario and not feed._positive(tw_2330_price):
            raise ValueError("INVALID_TSMC_PRICE")
        prices, stamp, source = self._prices(force_refresh, local_only)
        now = market_now()
        quotes = _quotes(prices)
        last = settled_session(now).isoformat()
        missing = [k for k in SYMBOLS if k not in quotes]
        tsm, fx = quotes.get("TSM", {}), quotes.get("TWD=X", {})
        adr_day = tsm.get("date") if tsm.get("date") == fx.get("date") else None
        tw, tw_day = tw_2330_price, None
        if not scenario:
            series = DataProvider.get_cached_close_series("2330", days=250)
            if series:
                tw_day = adr_day if adr_day in series[0] else series[0][-1]
                tw = series[1][series[0].index(tw_day)]
                if not feed._positive(tw) or tw_day > last:
                    tw, tw_day = None, None
        equivalent = tsm["close"] * fx["close"] / 5 if adr_day else None
        premium = None
        if equivalent is not None and tw is not None and (scenario or tw_day == adr_day):
            premium = (equivalent / tw - 1) * 100
        basis = ("SCENARIO" if scenario else "DAILY_CLOSES") if premium is not None else "DATA_UNAVAILABLE"

        regime, multiplier, day = _regime(quotes, last)
        audit = taiex_gap.review(prices, now)
        if source == "CACHE_AFTER_ERROR":
            multiplier = None
            audit.update(status="REFRESH_FAILED", estimate_points=None, range_points=None)
        status = "DATA_UNAVAILABLE" if not quotes else "PARTIAL" if missing else "OK"
        remarks = ["各市場依當地收盤日期對齊，收盤時間不同。風險標籤只描述歷史行情。"]
        if premium is None:
            remarks.append("缺少同日的台積電、TSM 或匯率，無法比較溢價。")
        if source == "CACHE_AFTER_ERROR":
            remarks.append("更新失敗，僅顯示上一次完整匯入的觀測值。")
        return MacroRadarResult(
            timestamp=datetime.fromtimestamp(stamp, taiex_gap.TAIPEI).isoformat(timespec="seconds") if stamp else "",
            source=source, status=status, missing=missing, risk_regime=regime, risk_multiplier=multiplier,
            risk_date=day, tsm_adr_price=tsm.get("close"), tw_2330_price=tw, tw_date=tw_day,
            usdtwd_rate=fx.get("close"), adr_equivalent_twd=equivalent, adr_premium_pct=premium,
            adr_date=adr_day, adr_basis=basis, twse_gap_point_est=audit["estimate_points"],
            twse_gap_range=tuple(audit["range_points"]) if audit["range_points"] else None,
            gap_audit=audit, quotes=quotes, commentary=remarks,
        )


def get_macro_cross_asset_summary(force_refresh: bool = False):
    return MacroCrossAssetEngine().analyze(force_refresh=force_refresh).to_dict()
