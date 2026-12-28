"""Verify the local inputs for a requested ordinary-share screen, without scanning."""
from __future__ import annotations

import math
import os
import sqlite3

from core.data_loader import read_exchange_history
from core.funnel_screener import InstitutionalFunnelScreener, _dates_ending, ordinary_share
from core.institutional_flows import five_day_totals
from core.mops_fundamentals import local_quality
from core.regime_sizing_engine import MIN_TWII_BARS
from core.sector_engine import SectorEngine, observed_industry_breadth
from core import regulatory_guardrail as guard
from core.stock_history import resolve_codes


def symbols(codes):
    instruments = resolve_codes(codes)
    if any(sec.kind != "STOCK" or not ordinary_share(sec.code) for sec in instruments.values()):
        raise ValueError("選股限四位普通股代號（1 至 8 開頭），ETF 可用 history 查看日線。")
    return instruments


def _dates(series):
    return [] if series is None or series.empty else [day.isoformat() for day in series.date.dt.date]


def examine(codes):
    """Compare price histories with the same dates, units and filings used by the funnel."""
    selected = symbols(codes)
    engine = InstitutionalFunnelScreener()
    day = engine.session
    expected = _dates_ending(day, 60)
    quotes = engine._local_quotes()
    period, earnings = engine._eps()
    engine._revenues([quotes[code] for code in selected if code in quotes])
    try:
        flows = five_day_totals(engine.database, day) if engine.database.is_file() else {}
    except (sqlite3.Error, OSError, ValueError):
        flows = {}
    index = _dates(read_exchange_history("TAIEX"))
    try:
        notices = guard.regulatory_snapshot(engine.database, as_of_date=day)
    except (TypeError, ValueError, OSError, sqlite3.Error):
        notices = {}
    risk = {
        "benchmark": index[-MIN_TWII_BARS:] == _dates_ending(day, MIN_TWII_BARS),
        "regulatory": notices.get("as_of_date") == day and notices.get("coverage") == "COMPLETE",
    }
    # These slower imports affect research depth only. Do not turn them into
    # mandatory conditions for a screen or the bundled screen synchronization.
    quality = local_quality(engine.root, selected, day)
    sectors = SectorEngine(data_dir=engine.root, as_of=day)
    rows = []
    for code, security in selected.items():
        item = quotes.get(code)
        series = read_exchange_history(code)
        dates = _dates(series)
        close_ok = bool(item and item.data_date == day and item.board == security.board
                        and item.volume_verified and (item.shares >= engine.min_shares
                        or item.trade_value_basis == "exchange"))
        aligned = bool(close_ok and dates and dates[-1] == day
                       and math.isclose(series.close.iloc[-1], item.close, rel_tol=1e-7)
                       and series.volume.iloc[-1] == item.shares)
        required = {
            "history": dates[-60:] == expected, "quote": close_ok, "match": aligned,
            "eps": earnings.get(code, (None,))[0] is not None,
        }
        optional = {
            "index": index[-6:] == expected[-6:], "revenue": bool(item and item.rev_yoy is not None),
            "flow": code in flows,
        }
        profile = sectors.get_stock_profile(code, include_peers=False)
        detail = sectors.analyze_sector(code) if profile.get("classification_date") else None
        breadth, _ = observed_industry_breadth(profile, detail, day)
        sample = None if breadth is None else {
            "above": detail["ma20_above_count"], "total": detail["ma20_samples"],
        }
        rows.append({
            "research": {"quarter": quality.get(code), "industry": sample},
            "code": code, "sessions": len(dates), "last": dates[-1] if dates else None,
            "required": required, "optional": optional, "risk": risk,
            "ready": all(required.values()),
            "complete": all(required.values()) and all(optional.values()) and all(risk.values()),
        })
    return {"as_of": day, "eps_period": period, "items": rows}


def describe(report, output=print):
    """Missing fields are distinct from an evaluated, non-qualifying observation."""
    labels = {"history": "連續 60 日日線", "quote": "同日收盤與成交單位", "match": "日線與行情量價一致",
              "eps": report["eps_period"] + " EPS", "index": "加權指數六日收盤",
              "revenue": "當期營收年增", "flow": "五日法人買賣超",
              "benchmark": f"加權指數 {MIN_TWII_BARS} 日行情", "regulatory": "當日兩市場注意及處置清單"}
    ready = True
    output(f"選股資料基準日 {report['as_of']} · 僅檢查資料，未更新研究清單。")
    for item in report["items"]:
        state = "可掃描" if item["ready"] else "尚未就緒"
        dates = item["last"] or "—"
        output(f"{item['code']} · {state} · 日線 {item['sessions']} 日，最新 {dates}")
        for group, note in (("required", "尚缺或不符"), ("optional", "尚缺的加分資料"),
                            ("risk", "尚缺的風控資料")):
            problems = [labels[k] for k, ok in item[group].items() if not ok]
            if problems:
                output(f"  {note} · " + "、".join(problems))
        if item["ready"]:
            research = item.get("research", {})
            quarter, peers = research.get("quarter"), research.get("industry")
            if quarter:
                output(f"  單季年化 ROE {quarter['roe']:.3f}% · 季度財務檢查 {quarter['checks']}/9")
            else:
                output(f"  選配 · 核對季度明細可用 quantos sync --type quality --codes {item['code']}")
            if peers:
                output(f"  產業內站上 20 日均線 · {peers['above']}/{peers['total']} 家")
            else:
                output("  選配 · 核對產業樣本可用 quantos sync --type sectors")
        ready = ready and item["ready"]
    return ready


def prepare(codes, output=print):
    """Fetch dated public reports and read them back. Do not publish a selection."""
    from core import stock_history
    from core.decision_policy import last_closed_session
    from core.exchange_quotes import quote_day
    from core.market_data_sync import MarketDataSync, source_error

    selected = symbols(codes)
    if os.environ.get("QUANTOS_OFFLINE") == "1" or os.environ.get("QUANTOS_FROZEN_DEMO") == "1":
        raise ValueError("請在可連網的一般工作區同步，或用 scan --check 檢查本機資料。")
    day = quote_day()
    if day != last_closed_session():
        raise ValueError("交易所日報尚在結算，請於台北時間 14:30 後重試。")
    days = _dates_ending(day, 5)
    service = MarketDataSync()
    output(f"[1/6] {day} 兩市場收盤與五個月加權指數")
    quote = service.sync_daily_quotes(day, index_months=5, refresh_cache=False, progress=output)
    error = source_error(quote) or quote.get("index_issue")
    if error or quote.get("trade_date") != day or not quote.get("index_updated"):
        raise ValueError(f"收盤或指數核對失敗 · {error or day}")
    output("[2/6] 兩市場累計 EPS")
    eps = service.sync_official_eps()
    if error := source_error(eps):
        raise ValueError(f"EPS · {error}")
    output(f"  最新申報期 {eps['latest_period']} · {eps['total_updated']:,} 筆")
    # Continue fetching the independent price history if an optional feed fails.
    # The aggregate command still exits non-zero and never publishes a selection.
    failed = []
    errors = (ValueError, OSError, RuntimeError, sqlite3.Error)

    def incomplete(label, source):
        failed.append(label)
        output(f"  {label}核對失敗。可單獨接續 quantos sync --type {source}")

    output("[3/6] 兩市場三個月營收（依申報期限，可能含後續修訂）")
    try:
        revenue = service.sync_revenue_history(day, 3, progress=output)
        if source_error(revenue):
            incomplete("月營收", "revenue --months 3")
        else:
            output(f"  最新申報月 {revenue['latest_ym']} · {revenue['total_updated']:,} 筆")
    except errors:
        incomplete("月營收", "revenue --months 3")
    output("[4/6] 最近五個交易日的三大法人買賣超")
    for session in days:
        output(f"  {session}")
        try:
            report = service.sync_institutional_chips(session)
            if source_error(report) or report.get("trade_date") != session:
                incomplete(f"{session} 法人日報", f"chip --date {session}")
        except errors:
            incomplete(f"{session} 法人日報", f"chip --date {session}")
    output("[5/6] 上市與上櫃注意及處置清單")
    try:
        count = guard.sync_regulatory_status()
        output(f"  有效公告涉及 {count:,} 檔")
    except errors:
        incomplete("當日法規清單", "regulatory")
    output("[6/6] 指定普通股最近五個月的未調整行情")
    try:
        stock_history.update(",".join(selected), day, months=5, screen_database=service.db_path,
                             progress=lambda n, count, label: output(f"  [{n}/{count}] {label}"))
    except (ValueError, OSError, RuntimeError) as exc:
        reuse = " --reuse-reports" if any(sec.board == ".TWO" for sec in selected.values()) else ""
        output(f"單獨接續個股日線可用 quantos sync --type history --codes {','.join(selected)} --months 5{reuse}")
        raise ValueError(f"個股日線未完成 · {exc}") from exc
    if failed:
        raise ValueError("未完成的來源 · " + "、".join(failed))
    result = examine(",".join(selected))
    if result["as_of"] != day or last_closed_session() != day:
        raise ValueError("跨越收盤時間，請依新的交易日重新核對。")
    return result
