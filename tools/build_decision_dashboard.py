"""Publish a self-contained, read-only review of one dated QuantOS stock scan.

The decision engine owns prices and risk limits. This view can only withhold
them. Chart generation reads a single OHLCV revision per symbol and never
calls the decision engine a second time or asks for account information.
"""
from __future__ import annotations

import base64
from copy import deepcopy
from datetime import date
from io import BytesIO
import json
import logging
import math
from pathlib import Path
import re
import sys

BASE_DIR = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(BASE_DIR))

from core.card_publication import CardSnapshot, DASHBOARD, SOURCE
from core.chart_data_service import ChartDataService
from core.chart_observations import pe_scenario, traded_bars
from core.data_provider import DataProvider
from core.decision_policy import last_closed_session, quarter_summary, scan_rejection
from core.paths import RUNTIME_ROOT
from core.regime_sizing_engine import RegimeSizingEngine, SizingInputUnavailable, verified_pause
from core.signals import DecisionCard, MarketRegime, MarketType, SignalDirection
from core.trading_calendar import next_trading_day

DATA_PATH = RUNTIME_ROOT / "reports" / SOURCE
OUTPUT_HTML = RUNTIME_ROOT / "reports" / DASHBOARD
ASSETS = Path(__file__).with_name("decision_dashboard")
VENDOR = BASE_DIR / "frontend/vendor/lightweight-charts.standalone.production.js"
LOGGER = logging.getLogger("twquant.dashboard")
PILLARS = ("sector", "chips", "revenue", "fundamental", "technicals")


def _num(value):
    return value if type(value) in (float, int) and -1e100 < value < 1e100 else None


def _mapping(obj):
    return obj if isinstance(obj, dict) else {}


def _valid_day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _review(item, session):
    """The outer verdict and the inner plan must both authorize the same card."""
    card = _mapping(item.get("decision_card"))
    raw = _mapping(card.get("raw_data"))
    plan = _mapping(raw.get("plan"))
    reasons = plan.get("reasons")
    reasons = [v.strip() for v in reasons if isinstance(v, str) and v.strip()] if isinstance(reasons, list) else []
    result = {"allowed": False, "allocation": 0., "risk": 0., "reasons": reasons, "as_of": session}
    if item.get("data_date") != session:
        if not any("最近收盤日" in r for r in reasons):
            reasons.append("行情或風控日期與最近收盤日不符")
        return result
    if (item.get("track_type") != "ACTIVE" or item.get("degraded") is not False
            or raw.get("execution_masked") or raw.get("plan_status") != "ACTIVE"
            or plan.get("reasons") != [] or plan.get("entry_allowed") is not True):
        if not reasons:
            reasons.append(raw.get("masked_notice") if isinstance(raw.get("masked_notice"), str)
                           and raw["masked_notice"] else "未取得有效進場許可")
        return result
    try:
        data = dict(card)
        for key, enum in (("regime", MarketRegime), ("market", MarketType), ("direction", SignalDirection)):
            data[key] = enum(data[key])
        parsed = DecisionCard(**data)
        if (raw["board"] != item["board"] or parsed.price != item["close"]
                or parsed.confidence != item["alpha_score"] or not isinstance(item["code"], str)):
            raise ValueError("CARD_MISMATCH")
        rejection = scan_rejection(parsed, session, code=item["code"])
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError):
        rejection = "無法核對原始決策卡"
    if rejection:
        reasons.append(rejection)
        return result
    return {
        **result, "allowed": True, "allocation": plan["max_allocation_pct"],
        "risk": plan["account_risk_pct"], "entry": list(parsed.entry_range),
        "stop": parsed.stop_loss, "target": parsed.take_profit,
        "net_rr": plan["net_rr_at_limit"], "slip": plan["exit_slippage_ticks"],
        "model_weight": _num(item.get("portfolio_weight_pct")),
    }


def _comparison(rows):
    """Require a contiguous tail of matched sessions for a daily beta."""
    prices, benchmark = [], []
    later = None
    for row in reversed(rows[-60:]):
        if (not _num(row.get("taiex")) or row["taiex"] <= 0 or not _num(row.get("close"))
                or row["close"] <= 0 or not _valid_day(row.get("date"))):
            break
        day = date.fromisoformat(row["date"])
        if prices and next_trading_day(day) != later:
            break
        later = day
        prices.append(row["close"])
        benchmark.append(row["taiex"])
    if len(prices) < 20:
        prices, benchmark = [], []
    try:
        return RegimeSizingEngine.calculate_stock_beta_and_hedge(
            stock_closes=prices[::-1], twii_closes=benchmark[::-1],
            position_value_twd=0., regime_name="UNKNOWN_REGIME",
        )
    except SizingInputUnavailable as exc:
        return {"status": "DATA_UNAVAILABLE", "reason": exc.reason}


def build_micro_and_risk_profile(c_item, *, session=None):
    """Keep compatibility fields, without inferring tape activity or account size."""
    plan = _review(c_item, session or last_closed_session())
    rows = _mapping(c_item.get("chart_data")).get("candlesticks") or []
    beta = _comparison(rows)
    description = (f"避險資料不可用（{beta.get('reason')}）" if beta["status"] != "success"
                   else "沒有帳戶部位資料，未估算避險口數")
    size = plan["allocation"]
    sizing = "模擬配置上限" if plan["allowed"] else "不建倉"
    # Older callers also use this function as an anonymous two-number
    # stop-distance calculator. It is never a decision or a share count.
    card = _mapping(c_item.get("decision_card"))
    if not c_item.get("code") and not c_item.get("track_type") and not card.get("raw_data"):
        close, stop = _num(c_item.get("close")), _num(card.get("stop_loss"))
        if close and stop and 0 < stop < close:
            size = math.floor(min(15., .5 * close / (close - stop)) * 10) / 10
            sizing = "僅為停損距離試算"
        if beta.get("hedge_100w_desc"):
            description = beta["hedge_100w_desc"]
    elif not rows and beta.get("hedge_100w_desc"):
        description = beta["hedge_100w_desc"]
    risk = {key: beta.get(key) for key in (
        "beta", "beta_raw", "beta_down", "beta_down_raw", "beta_down_status", "effective_beta",
        "effective_beta_source", "alpha_ann_pct", "observations", "r_squared",
    )}
    risk.update(beta_status=beta["status"], beta_unavailable_reason=beta.get("reason"),
                hedge_desc=description, sizing_pct=f"{size:.1f}%", retail_sizing_50w=sizing)
    return {
        "risk": risk, "plan": plan,
        "micro": {"vpin": None, "ofi": None, "status": "TICK_DATA_UNAVAILABLE",
                  "basis": "daily_close_location_volume"},
    }


def _matching(item, kline, market_day):
    if not kline or not kline.closes:
        return False
    card = _mapping(item.get("decision_card"))
    raw = _mapping(card.get("raw_data"))
    symbol = str(card.get("symbol", "")).split()
    return bool(
        kline.board in (".TW", ".TWO") and _valid_day(kline.latest_date)
        and item.get("code") == getattr(kline, "code", None) and symbol and symbol[0] == item["code"]
        and (not market_day or market_day == kline.latest_date)
        and item.get("data_date") == raw.get("data_date") == kline.latest_date
        and item.get("board") == raw.get("board") == kline.board
        and _num(item.get("close")) == _num(card.get("price")) == kline.latest_close
        and _num(card.get("confidence")) == _num(item.get("alpha_score"))
    )


def _series(frame, benchmark):
    """Join by actual session. Indicator warm-up never produces a substitute point."""
    values = {key: {p["time"]: p["value"] for p in frame.get(key, ())}
              for key in ("ma20", "ma60", "ma120", "vol_ma20", "rsi", "accumulation_distribution")}
    for name, data in frame.get("macd", {}).items():
        values[name] = {p["time"]: p["value"] for p in data}
    return [
        {"date": bar["time"], "taiex": benchmark.get(bar["time"]),
         **{k: bar[k] for k in ("open", "high", "low", "close", "volume")},
         **{k: seq[bar["time"]] for k, seq in values.items() if bar["time"] in seq}}
        for bar in frame["candles"]
    ]


def _pattern(raw, bars):
    """Never guess an offset for a pattern calculated on another window."""
    pattern = _mapping(raw.get("chart_pattern"))
    name = pattern.get("pattern_name")
    if not isinstance(name, str) or not name:
        return None
    points = []
    for point in pattern.get("points") or []:
        if not isinstance(point, (tuple, list)) or len(point) < 2:
            return None
        i, price = point[:2]
        if (type(i) is not int or i < 0 or i >= len(bars) or not _num(price)
                or not bars[i]["low"] <= price <= bars[i]["high"] or (points and i <= points[-1]["i"])):
            return None
        points.append({"i": i, "time": bars[i]["date"], "value": price})
    if len(points) < 2:
        return None
    return {"name": name, "points": points, "quality": _num(pattern.get("quality_score"))}

def _chart(item, frame, benchmark, kline):
    daily = _series(frame["daily"], benchmark)
    weekly = _series(frame["weekly"], benchmark)
    smc = frame["smc"]
    raw = item["decision_card"]["raw_data"]
    return {
        "candlesticks": daily, "weekly": weekly,
        "fvg_zones": smc["fvgs"], "profile": smc["profile"], "pattern": _pattern(raw, daily),
        "anchors": [
            {"type": a["type"], "date": a["anchor_date"], "value": a["avwap"]}
            for a in frame["anchors"] if a["anchor_date"] in {r["date"] for r in daily}
        ],
        "price_basis": getattr(kline, "price_basis", "raw"),
        "volume_basis": getattr(kline, "volume_basis", None),
        "excluded": getattr(kline, "excluded_rows", None),
    }


def _fields(data, fields):
    return {key: _num(data.get(key)) for key in fields}


def _industry_observations(evidence, day):
    from core.pit_engine import PointInTimeCalendar

    panel = _mapping(evidence.get("industry"))
    above, count = panel.get("above"), panel.get("sample")
    period, stamp = panel.get("period"), panel.get("classified")
    score = _num(_mapping(evidence.get("scores")).get("sector"))
    if (not _valid_day(stamp) or stamp > day or panel.get("date") != day
            or type(above) is not int or type(count) is not int or not 2 <= count <= 10000
            or not 0 <= above <= count or score != round(100 * above / count, 1)):
        return None
    if period is not None and (period != PointInTimeCalendar.get_available_revenue_month(day)
                               or PointInTimeCalendar.get_revenue_deadline(period) != stamp):
        return None
    return {"count": count, "above": above, "period": period, "classified": stamp}


def _monthly_observations(evidence, day):
    from core.pit_engine import PointInTimeCalendar

    panel = _mapping(evidence.get("monthly"))
    month = PointInTimeCalendar.get_available_revenue_month(day)
    numbers = _fields(panel, ("yoy", "mom", "delta_yoy"))
    if (panel.get("period") != month or None in numbers.values()
            or _num(_mapping(evidence.get("scores")).get("revenue")) is None):
        return None
    return {"period": month, **numbers}


def _reported_revenue(code, day):
    """A monthly disclosure stands on its own when a P/E scenario is unavailable."""
    from core.pit_engine import PITFinancialService, PointInTimeCalendar

    month = PointInTimeCalendar.get_available_revenue_month(day)
    records = PITFinancialService.get_pit_revenue_history(code, as_of_date=day, months=1)
    if not records:
        return None
    row = records[0]
    deadline = PointInTimeCalendar.get_revenue_deadline(month)
    if (row.get("year_month") != month or row.get("filing_deadline") != deadline or deadline > day
            or row.get("pit_compliant") is not True or _num(row.get("yoy_pct")) is None):
        return None
    return {"revenue_month": month, "revenue_yoy_pct": row["yoy_pct"]}


def _momentum_points(funnel):
    from core.scan_review import FACTORS, POSSIBLE, factor_totals

    points = funnel.get("points")
    if isinstance(points, list) and funnel.get("possible_points") == POSSIBLE:
        try:
            score, measured = factor_totals(points)
        except ValueError:
            return None
        if score == _num(funnel.get("momentum_score")) and measured == _num(funnel.get("observed_points")):
            return [{"zh": zh, "en": en, "limit": limit, "value": value}
                    for (zh, en, limit), value in zip(FACTORS, points, strict=True)]
    return None


def _evidence(item):
    """Allow-list observations. Never copy free-form buy instructions or raw models into the UI."""
    card = item["decision_card"]
    raw, day = card["raw_data"], item["data_date"]
    scores = _mapping(raw.get("evidence"))
    if scores.get("as_of") != day or scores.get("issuer", item["code"]) != item["code"]:
        scores = {}
    funnel = _mapping(raw.get("funnel"))
    if funnel.get("as_of") != day:
        funnel = {}
    macro = _mapping(raw.get("taifex_macro"))
    breadth = _mapping(raw.get("market_breadth"))
    if macro.get("date") != day:
        macro = {}
    if breadth.get("date") != day:
        breadth = {}
    close_reference = {}
    filing = None
    if item.get("engine_source") == "historical_demo" and item.get("board") == ".TW":
        from api.services.terminal_reference import closing_valuation, market_context, statement_reference

        close_reference = closing_valuation(item["code"], day, item["close"])
        filing = statement_reference(item["code"], day, item["close"])
        if close_reference and not breadth:
            breadth = market_context(day)
    holders = _mapping(raw.get("tdcc_profile"))
    if (holders.get("stock_id") != item["code"] or not _valid_day(holders.get("date"))
            or holders["date"] > day):
        holders = {}
    pause = verified_pause(raw)
    if pause:
        bars = item["chart_data"]["candlesticks"]
        reference = _num(bars[-1].get("taiex"))
        if (day != pause["as_of"] or reference is None or reference <= 0
                or abs(pause["close"] - reference) > .005):
            pause = None
    valuation = pe_scenario(raw, day)
    reported = None
    if close_reference and not valuation and not funnel:
        reported = _reported_revenue(item["code"], day)
    score = _num(card.get("confidence"))
    observed = _num(scores.get("observed_weight"))
    quarter = quarter_summary(item["code"], day, raw)
    fs = _num(raw.get("fscore")) if scores and raw.get("fscore_status") == "MEASURED" else None
    if "quarter" in scores:
        fs = quarter["fscore"] if quarter else None
    return {
        "score": score if score is not None and 0 <= score <= 100 else None,
        "coverage": observed if observed is not None and 0 <= observed <= 1 else None,
        "scores": _fields(_mapping(scores.get("scores")), PILLARS),
        "weights": _fields(_mapping(scores.get("weights")), PILLARS),
        "original": _fields(_mapping(scores.get("original_weights")), PILLARS),
        "penalties": _num(raw.get("total_penalties")), "base": _num(scores.get("score")),
        "chip_coverage": _num(scores.get("chip_coverage_pct")),
        "fscore": fs if fs is not None and 0 <= fs <= 9 and int(fs) == fs else None,
        "quarter": quarter, "industry": _industry_observations(scores, day),
        "monthly": _monthly_observations(scores, day),
        "valuation": valuation, "market_pause": pause,
        "reported_revenue": reported, "filing": filing,
        "closing_multiples": _fields(close_reference, ("pe", "pb", "yield_pct")) if close_reference else None,
        "screen": {
            "points": _momentum_points(funnel),
            **_fields(funnel, ("momentum_score", "observed_points", "possible_points",
                               "rs_vs_taiex_5d_pp", "volume_to_prior_5d", "inst_5d_lots",
                               "eps", "revenue_yoy_pct", "traded_shares")),
            **{key: funnel.get(key) for key in ("eps_period", "eps_basis", "revenue_month")},
        } if funnel else None,
        "market": {**_fields(macro, ("foreign_tx_net_oi", "foreign_tx_daily_diff", "put_oi", "call_oi")),
                   **_fields(breadth, ("total_advance", "total_decline"))},
        "holders": {**_fields(holders, ("total_shareholders", "large_1000_ratio")),
                    "date": holders.get("date")},
    }


def _png(item, dark):
    """Optional high resolution export from the *same* bars, with no re-analysis."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.ticker import FuncFormatter

    bars = item["chart_data"]["candlesticks"][-90:]
    bg, ink, grid = ("#102029", "#f1f4ee", "#354952") if dark else ("#fffefa", "#12242d", "#d9dfda")
    fig = Figure(figsize=(16, 9), dpi=150, facecolor=bg)
    FigureCanvasAgg(fig)
    main, volume = fig.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": [4, 1], "hspace": .08})
    fig.subplots_adjust(left=.06, right=.92, bottom=.1, top=.85)
    for ax in (main, volume):
        ax.set_facecolor(bg)
        ax.tick_params(colors=ink, labelsize=10)
        ax.yaxis.tick_right()
        ax.grid(axis="y", color=grid, alpha=.7)
        ax.set_axisbelow(True)
        ax.spines[:].set_visible(False)
    fig.text(.06, .91, f"QuantOS     /     {item['code']}{item['board']}    {item['data_date']}",
             fontsize=20, fontweight="bold", color=ink)
    fig.text(.92, .91, f"Daily close    NT$ {item['close']:,.2f}", ha="right", fontsize=18, color=ink)
    fig.text(.06, .03, "Historical observations     /     Red up, green down     /     Volume in shares",
             fontsize=10, color=ink)
    for i, b in enumerate(bars):
        color = "#e35258" if b["close"] >= b["open"] else "#15947a"
        main.vlines(i, b["low"], b["high"], color=color, linewidth=1)
        if b["close"] == b["open"]:
            main.hlines(b["close"], i - .31, i + .31, color=color, linewidth=1.5)
        else:
            main.bar(i, b["close"] - b["open"], bottom=b["open"], width=.62, color=color)
        volume.bar(i, b["volume"], color=color, alpha=.7, width=.62)
    for period, color in ((20, "#ffa444" if dark else "#b05b00"), (60, "#72bddd" if dark else "#2175a6")):
        points = [(i, b[f"ma{period}"]) for i, b in enumerate(bars) if f"ma{period}" in b]
        if points:
            main.plot(*zip(*points), color=color, linewidth=1.6, label=f"MA {period}")
    main.legend(ncols=2, frameon=False, labelcolor=ink, loc="upper left")
    main.set_xlim(-1, len(bars))
    volume.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:,.0f}"))
    ticks = sorted({round(i * (len(bars) - 1) / 6) for i in range(7)})
    volume.set_xticks(ticks, [bars[i]["date"] for i in ticks])
    stream = BytesIO()
    fig.savefig(stream, format="png", metadata={"QuantOS": json.dumps({
        "subject": item["code"] + item["board"], "data_date": item["data_date"],
        "close": item["close"], "bars": len(bars), "unit": "TWD", "trade_plan": None,
    })})
    return base64.b64encode(stream.getvalue()).decode("ascii")


def enrich_cards_with_kline(cards_data, embed_b64: bool = False):
    session = last_closed_session()
    market = DataProvider.get_latest_market_date()
    reference = DataProvider.get_cached_close_series("TWII", days=520)
    benchmark = dict(zip(*reference, strict=True)) if reference else {}
    demo_benchmark = None
    enriched = []
    for item in cards_data:
        code, board = item.get("code"), item.get("board")
        if board not in (".TW", ".TWO") or not isinstance(code, str) or not re.fullmatch(r"\d{4,6}[A-Z]?", code):
            continue
        kline = DataProvider.get_kline(code + board, days=260)
        if not _matching(item, kline, market):
            LOGGER.warning("%s 行情、板別或決策卡不符，保留原始清單", code)
            continue
        frame = ChartDataService.from_kline(code, kline)
        if not frame:
            continue
        out = deepcopy(item)
        matched = benchmark
        if not reference and item.get("engine_source") == "historical_demo":
            from api.services.terminal_reference import benchmark_closes

            if demo_benchmark is None:
                demo_benchmark = benchmark_closes(market)
            matched = demo_benchmark
        out["chart_data"] = _chart(item, frame, matched, kline)
        profile = build_micro_and_risk_profile(out, session=session)
        out.update(risk_data=profile["risk"], micro_data=profile["micro"], review_plan=profile["plan"])
        for field, dark in (("chart_png_b64", False), ("chart_png_b64_dark", True)):
            out[field] = _png(out, dark) if embed_b64 else ""
        enriched.append(out)
    if last_closed_session() != session:
        raise ValueError("SESSION_CHANGED")
    return enriched


def assert_pipeline_integrity_gate(cards_data):
    """A missing optional pattern is fine. A mismatched price or plan is not."""
    if not cards_data or len({item["code"] for item in cards_data}) != len(cards_data):
        raise ValueError("INVALID_CARD_LIST")
    session = last_closed_session()
    for item in cards_data:
        chart = item["chart_data"]
        rows = chart["candlesticks"]
        if (len(rows) < 20 or item["review_plan"] != _review(item, session)
                or item["data_date"] != rows[-1]["date"] or item["close"] != rows[-1]["close"]):
            raise ValueError("CARD_CHART_MISMATCH")
        for series in (rows, chart["weekly"]):
            if not series:
                continue
            columns = traded_bars(*[[row[key] for row in series] for key in
                                    ("date", "open", "high", "low", "close", "volume")])
            if len(columns[0]) != len(series) or (columns[0][-1], columns[4][-1]) != (item["data_date"], item["close"]):
                raise ValueError("CARD_BAR_MISMATCH")
        if chart["weekly"] and sum(b["volume"] for b in rows) != sum(b["volume"] for b in chart["weekly"]):
            raise ValueError("CARD_VOLUME_MISMATCH")


def _public(item):
    return {
        "code": item["code"], "name": str(item.get("name") or ""), "board": item["board"],
        "date": item["data_date"], "close": item["close"],
        "plan": item["review_plan"], "chart": item["chart_data"],
        "demo": item.get("engine_source") == "historical_demo",
        "risk": _fields(item["risk_data"], ("beta_raw", "observations", "r_squared")),
        "research": _evidence(item),
        "images": {"light": item["chart_png_b64"], "dark": item["chart_png_b64_dark"]},
    }


def generate_html(cards_data):
    assert_pipeline_integrity_gate(cards_data)
    payload = json.dumps([_public(item) for item in cards_data],
                         ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    # An HTML parser recognizes a closing script tag even in JSON strings.
    safe = payload.translate({ord(c): f"\\u{ord(c):04x}" for c in "<>&\u2028\u2029"})
    template = (ASSETS / "document.html").read_text(encoding="utf-8")
    components = {
        "vendor": VENDOR.read_text(encoding="utf-8"),
        "style": (ASSETS / "review.css").read_text(encoding="utf-8"),
        "chart": (ASSETS / "plot.js").read_text(encoding="utf-8"),
        "logic": (ASSETS / "review.js").read_text(encoding="utf-8"),
        "payload": safe,
    }
    return re.sub(r"@@([a-z]+)@@", lambda m: components[m[1]], template)


def historical_review(session):
    """Read only the demo's own archive. Never publish over a real or simulated scan."""
    from core.card_publication import scan_record
    from core.decision_policy import withhold_scan_entry
    from core.paths import FROZEN_DEMO
    from core.tick_mesh import tw_tick_flags
    from core.unified_engine import UnifiedAssetEngine

    if not FROZEN_DEMO:
        raise ValueError("NOT_FROZEN_DEMO")
    directory = RUNTIME_ROOT / "data"
    marker = json.loads((directory / "DEMO_SNAPSHOT.json").read_bytes())
    if (not isinstance(marker, dict) or marker.get("mode") != "FROZEN_HISTORICAL_DEMO_SNAPSHOT"
            or marker.get("source") != "examples/demo_snapshot/" or marker.get("bars_only") is not False):
        raise ValueError("INVALID_DEMO_MARKER")
    market_day = DataProvider.get_latest_market_date()
    rows = []
    for source in sorted((directory / "tw_cache").glob("*.json")):
        match = re.fullmatch(r"([0-9]{4})_(TWO?)\.json", source.name)
        if not match or source.is_symlink() or tw_tick_flags(match[1])["is_etf"]:
            continue
        subject = match[1] + "." + match[2]
        history = DataProvider.get_kline(subject, days=260)
        if not history or history.latest_date != market_day:
            continue
        card = UnifiedAssetEngine(subject).analyze()
        if not card or card.raw_data.get("data_date") != market_day:
            raise ValueError("INCOMPLETE_DEMO_REVIEW")
        withhold_scan_entry(card, "唯讀歷史示範")
        rows.append(scan_record(card, session, engine_source="historical_demo"))
    enhanced = enrich_cards_with_kline(rows)
    if len(enhanced) != len(rows) or not enhanced or any(r["review_plan"]["allowed"] for r in enhanced):
        raise ValueError("INCOMPLETE_DEMO_REVIEW")
    return generate_html(enhanced)


def build_snapshot(snapshot: CardSnapshot, *, embed_b64=False) -> bool:
    cards = snapshot.cards
    if not cards:
        return False
    enriched = enrich_cards_with_kline(cards, embed_b64=embed_b64)
    if len(enriched) != len(cards):
        raise ValueError("INCOMPLETE_CARD_RENDER")
    snapshot.write_views(enriched, generate_html(enriched))
    return True


def main(embed_b64: bool | None = None) -> bool:
    if embed_b64 is None:
        embed_b64 = "--embed-b64" in sys.argv
    try:
        snapshot = CardSnapshot.read(Path(DATA_PATH).parent)
    except FileNotFoundError:
        print(f"Missing scan output at {DATA_PATH}")
        return False
    if not build_snapshot(snapshot, embed_b64=embed_b64):
        print("No candidates in the completed scan.")
        return False
    print(f"Updated the decision dashboard at {snapshot.directory / DASHBOARD}")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
