"""Dated TWD risk allocation. No quote poller, placeholder market caps or implicit hedges."""
from __future__ import annotations

import csv
from datetime import date
import math
import re
from statistics import covariance, stdev, variance

from core import paths
from core.card_publication import CardSnapshot, restore_scan_card
from core.decision_policy import last_closed_session, scan_rejection
from core.hrp_optimizer import HierarchicalRiskParityOptimizer
from core.replay_attribution import tail_risk
from core.risk_inputs import INDEX, panel
from core.trading_calendar import has_calendar_coverage, is_trading_day
from core.trading_constants import TRADING_DAYS_PER_YEAR

DEMO_BASKET = "2330,2603,2881,2412"
HOLD_SESSIONS = 20
MAX_ASSETS = 24


def _require(valid, reason):
    if not valid:
        raise ValueError(reason)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _unavailable(reason):
    return {
        "status": "DATA_UNAVAILABLE", "available": False, "reason": reason,
        "optimizer_ok": False, "weights_source": None, "allocations": [], "summary": None,
        "risk_metrics": None, "evaluation": None, "total_market_value_twd": None,
    }


def _basket(symbols):
    _require(isinstance(symbols, str) and len(symbols) <= 600, "INVALID_BASKET")
    assets = []
    tickers = set()
    for field in symbols.split(","):
        token = field.strip().upper()
        if re.fullmatch(r"(?:TW:)?[0-9]{4,6}[A-Z]?", token):
            code = token.removeprefix("TW:")
            key, kind, side = "TW:" + code, "TW_EQUITY", "LONG"
        else:
            match = re.fullmatch(r"CRYPTO:([A-Z0-9]{2,16}USDT):(LONG|SHORT)", token)
            _require(match, "INVALID_BASKET")
            code, side = match.groups()
            key, kind = token, "CRYPTO_PERP"
        _require(code not in tickers, "DUPLICATE_ASSET")
        tickers.add(code)
        assets.append({"asset_id": key, "code": code, "name": code, "asset_class": kind,
                       "side": side, "score": None, "close_price": None})
    _require(2 <= len(assets) <= MAX_ASSETS, "NEED_2_TO_24_ASSETS")
    _require(any(x["asset_class"] == "TW_EQUITY" for x in assets), "TW_ASSET_REQUIRED")
    return assets


def _scan(session):
    """Never promote a stale, denied, corrupted or superseded card into a weight."""
    directory = paths.RUNTIME_ROOT / "reports"
    try:
        snapshot = CardSnapshot.read(directory)
        rows = snapshot.cards
    except FileNotFoundError as exc:
        raise ValueError("NO_SCAN") from exc
    accepted = {}
    for row in rows:
        if row.get("track_type") != "ACTIVE" or row.get("degraded") is not False:
            continue
        if row.get("data_date") != session:
            continue
        code = row["code"]
        card = restore_scan_card(row, session)
        _require(not scan_rejection(card, session, code=code), "INVALID_SCAN_PLAN")
        limit = card.raw_data["plan"]["max_allocation_pct"]
        _require(_number(limit) and 0 < limit <= 100, "INVALID_SCAN_LIMIT")
        _require(code not in accepted, "DUPLICATE_ASSET")
        accepted[code] = row, limit
    _require(len(accepted) >= 2, "NOT_ENOUGH_ACTIVE_CARDS")
    assets = _basket(",".join(accepted))
    for asset in assets:
        row, limit = accepted[asset["code"]]
        asset.update(name=row["name"] or asset["code"], score=row["alpha_score"],
                     scan_close=row["close"], scan_limit_pct=limit)
    return assets, snapshot


def _perpetual(asset, dates):
    """Explicit fully collateralized sleeve values. A directional signal is not a NAV."""
    code, side = asset["code"], asset["side"]
    path = paths.PRICE_CACHE_DIR / f"{code}_{side}_TWD.csv"
    _require(path.is_file() and not path.is_symlink(), "MISSING_TWD_SLEEVE")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        _require(reader.fieldnames == ["close_time", "symbol", "side", "nav_twd"], "INVALID_TWD_SLEEVE")
        closes = {}
        prior = ""
        for row in reader:
            _require(None not in row and row["symbol"] == code and row["side"] == side,
                     "WRONG_TWD_SLEEVE")
            stamp = row["close_time"]
            _require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T13:30:00\+08:00", stamp),
                     "UNSYNCHRONIZED_SLEEVE")
            key = stamp[:10]
            day = date.fromisoformat(key)
            _require(key > prior and has_calendar_coverage(day) and is_trading_day(day), "INVALID_SLEEVE_DATE")
            _require(key <= dates[-1], "FUTURE_SLEEVE_MARK")
            prior = key
            value = float(row["nav_twd"])
            _require(math.isfinite(value) and value > 0, "INVALID_SLEEVE_MARK")
            closes[key] = value
    _require(all(day in closes for day in dates), "INCOMPLETE_TWD_SLEEVE")
    asset["sleeve_nav_twd"] = closes[dates[-1]]
    return [closes[b] / closes[a] - 1 for a, b in zip(dates, dates[1:])]


def _fit(assets, matrix, cap_pct):
    _require(len(matrix) == len(assets) and len({len(series) for series in matrix}) == 1,
             "UNALIGNED_HISTORY")
    _require(all(all(_number(v) and v > -1 for v in series) and variance(series) > 1e-12
                 for series in matrix), "DEGENERATE_HISTORY")
    ids = [a["asset_id"] for a in assets]
    caps = [min(a.get("scan_limit_pct", cap_pct), cap_pct) / 100 for a in assets]
    # The optimizer sees only selected training intervals, never holdout marks or scan scores.
    model = HierarchicalRiskParityOptimizer.from_returns(ids, matrix)
    solution = model.optimize(max_single_weight=cap_pct / 100, asset_bounds=[(0., c) for c in caps])
    w, cash = solution.weights, solution.cash_weight
    _require(solution.symbols == ids and len(w) == len(ids)
             and _number(cash) and 0 <= cash <= 1
             and all(_number(x) and 0 <= x <= c + 1e-10 for x, c in zip(w, caps))
             and math.isclose(math.fsum(w), min(1., math.fsum(caps)), abs_tol=1e-9)
             and math.isclose(math.fsum(w) + cash, 1., abs_tol=1e-9), "INVALID_OPTIMIZER_WEIGHTS")
    return w, cash, solution.solver_name


def _evaluation(assets, history, index, dates, window, cap_pct):
    """Fit once, wait for the next close, then hold both baskets with identical starting cash."""
    w, cash, solver = _fit(assets, [x[:window] for x in history], cap_pct)
    equal = (1 - cash) / len(w)
    anchor = window + 1
    growth = [1.] * len(assets)
    market = 1.
    curve = []
    for i in range(anchor, len(dates)):
        if i > anchor:
            growth = [g * (1 + x[i-1]) for g, x in zip(growth, history, strict=True)]
            market *= 1 + index[i-1]
        hrp = cash + math.fsum(x * g for x, g in zip(w, growth, strict=True))
        control = cash + equal * math.fsum(growth)
        _require(all(_number(x) and x > 0 for x in (hrp, control, market)), "INVALID_HOLDOUT")
        curve.append({"date": dates[i], "hrp_pct": 100 * (hrp - 1) if i > anchor else 0.,
                      "equal_pct": 100 * (control - 1) if i > anchor else 0.,
                      "taiex_pct": 100 * (market - 1)})
    return {
        "fit_from": dates[0], "fit_through": dates[window], "start_date": dates[anchor],
        "end_date": dates[-1], "sessions": len(curve) - 1, "method": "HOLD_FROM_NEXT_CLOSE",
        "solver": solver, "cash_pct": cash * 100, "equal_weight_pct": equal * 100,
        "weights_pct": {a["asset_id"]: x * 100 for a, x in zip(assets, w, strict=True)},
        "curve": curve, "active_pp": curve[-1]["hrp_pct"] - curve[-1]["equal_pct"],
    }


def _risk(assets, matrix, weights, cash):
    # Recompute risk using observed sample returns rather than covariance regularization
    # used inside the optimizer. This is an in-sample, constant-weight loss distribution.
    portfolio = [math.fsum(w * v for w, v in zip(weights, row, strict=True))
                 for row in zip(*matrix, strict=True)]
    var = variance(portfolio)
    _require(_number(var) and var > 1e-14, "DEGENERATE_PORTFOLIO")
    sigma = math.sqrt(var * TRADING_DAYS_PER_YEAR)
    risk = tail_risk([100 * v for v in portfolio])
    for a, w, series in zip(assets, weights, matrix, strict=True):
        contribution = w * covariance(series, portfolio) / var
        a.update(weight_pct=100 * w, volatility_pct=100 * stdev(series) * math.sqrt(TRADING_DAYS_PER_YEAR),
                 variance_share_pct=100 * contribution)
    _require(math.isclose(math.fsum(x["variance_share_pct"] for x in assets), 100., abs_tol=1e-7),
             "UNRECONCILED_VARIANCE")
    tw = math.fsum(x["weight_pct"] for x in assets if x["asset_class"] == "TW_EQUITY")
    perp = math.fsum(x["weight_pct"] for x in assets if x["asset_class"] == "CRYPTO_PERP")
    _require(math.isclose(tw + perp + cash * 100, 100., abs_tol=1e-7), "UNRECONCILED_ALLOCATION")
    diversification = math.fsum(w * a["volatility_pct"] for w, a in zip(weights, assets)) / (100 * sigma)
    summary = {
        "expected_annual_return_pct": None, "sharpe_ratio": None, "diversification_ratio": diversification,
        "portfolio_annual_vol_pct": 100 * sigma, "cvar_95_daily_pct": risk["cvar_95_pct"],
        "tail_count": risk["tail_count"], "tw_equity_allocation_pct": tw, "crypto_perp_allocation_pct": perp,
        "cash_pct": cash * 100, "total_assets_count": len(assets),
    }
    return summary, {
        "annual_volatility": sigma, "cvar_95_daily": risk["cvar_95_pct"] / 100,
        "diversification_ratio": diversification, "sharpe_ratio": None,
    }


class CrossAssetOrchestrator:
    """One research request at a time. No orders, persisted weights or hidden quote substitution."""

    def compute_unified_portfolio(self, symbols=None, *, days=60, cap_pct=40):
        try:
            return self._compute(symbols, days, cap_pct)
        except (ValueError, KeyError, TypeError, OSError, csv.Error, ArithmeticError, RuntimeError) as exc:
            key = str(exc).split(":", 1)[0] if isinstance(exc, ValueError) else ""
            return _unavailable(key if re.fullmatch("[A-Z][A-Z_0-9]{2,63}", key) else "UNVERIFIED_HISTORY")

    def _compute(self, symbols, days, cap_pct):
        _require(type(days) is int and 20 <= days <= 252, "INVALID_WINDOW")
        _require(_number(cap_pct) and 1 <= cap_pct <= 100, "INVALID_ALLOCATION_CAP")
        demo = paths.FROZEN_DEMO
        session = None if demo else last_closed_session()
        snapshot = None
        if symbols is None and not demo:
            _require(session, "NO_CLOSED_SESSION")
            assets, snapshot = _scan(session)
        else:
            assets = _basket(DEMO_BASKET if symbols is None else symbols)
        # A scan picked at the end of the window cannot serve as an ex ante universe.
        count = days if snapshot else days + 1 + HOLD_SESSIONS
        codes = [a["code"] for a in assets if a["asset_class"] == "TW_EQUITY"]
        _require(not demo or len(codes) == len(assets), "NO_DEMO_PERPETUALS")
        _require(demo or session, "NO_CLOSED_SESSION")
        # The isolated demo contains the staged CSVs, including a once-only 0052
        # split adjustment. Never reopen the original archive or splice in a live cache.
        history = panel(codes, source="local", days=count, as_of=session,
                        prices_dir=paths.PRICE_CACHE_DIR if demo else None)
        dates = history.dates
        _require(len(dates) == count + 1 and (demo or dates[-1] == session), "INCOMPLETE_PANEL")
        matrix = []
        for a in assets:
            code = a["code"]
            if a["asset_class"] == "CRYPTO_PERP":
                matrix.append(_perpetual(a, dates))
                continue
            price = history.instruments[code]["close_twd"]
            _require(_number(price) and price > 0, "INVALID_CLOSE")
            if snapshot:
                _require(_number(a["scan_close"]) and math.isclose(price, a["scan_close"], abs_tol=1e-8),
                         "SCAN_CLOSE_MISMATCH")
            a["close_price"] = price
            matrix.append(history.returns[code])
        _require(all(len(row) == count and all(_number(v) and v > -1 for v in row)
                     for row in [*matrix, history.returns[INDEX]]), "INCOMPLETE_PANEL")
        selected = [x[-days:] for x in matrix]
        w, cash, solver = _fit(assets, selected, cap_pct)
        summary, risk = _risk(assets, selected, w, cash)
        evaluation = None
        if snapshot:
            snapshot.require_current()
        else:
            evaluation = _evaluation(assets, matrix, history.returns[INDEX], dates, days, cap_pct)
        return {
            "status": "success", "available": True, "optimizer_ok": True,
            "weights_source": "hierarchical_risk_parity", "solver": solver,
            "universe": "CURRENT_SCAN" if snapshot else "FIXED_BASKET", "source": "demo_csv" if demo else history.source,
            "currency": "TWD", "start_date": dates[-days - 1], "end_date": dates[-1],
            "observations": days, "cap_pct": cap_pct, "total_market_value_twd": None,
            "allocations": assets, "summary": summary, "risk_metrics": risk, "evaluation": evaluation,
            "evaluation_reason": "UNIVERSE_SELECTED_AT_END" if snapshot else None,
        }


def get_unified_portfolio_allocation(symbols=None, *, days=60, cap_pct=40):
    return CrossAssetOrchestrator().compute_unified_portfolio(symbols, days=days, cap_pct=cap_pct)
