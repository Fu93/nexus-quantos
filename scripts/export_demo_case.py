#!/usr/bin/env python3
"""Build the GitHub Pages case from a fresh run and isolated paper fills.

The published data contain only fixed historical observations and recorded
outcomes. No local ledger, user configuration, order ID or clock is serialized.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import date
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SYMBOL = "2603"
TABLES = ("case-decisions.csv", "case-exits.csv", "case-daily.csv")
CHARTS = {
    (SYMBOL, "en"): "2603.en.html", (SYMBOL, "zh"): "2603.zh.html",
    ("2330", "en"): "2330.en.html", ("2330", "zh"): "2330_interactive.html",
}
CHART_IMAGES = tuple(f"{code}.{lang}.png" for code, lang in CHARTS)
PUBLISHED = ("case.js", *TABLES, *CHARTS.values())


def order_examples(previous: float, close: float) -> dict:
    from core.oms.router import PaperBrokerClient
    from core.tick_mesh import ordinary_equity_band

    low, high = ordinary_equity_band(previous)
    initial = 10_000_000
    # Record actual responses rather than reimplement the risk gate in JS.
    outcomes = []
    for lots in (1, 2, 5):
        for limit in (220, 260, close, 270, 300):
            broker = PaperBrokerClient(initial_cash=initial)
            args = dict(code=SYMBOL, prev_close=previous, snapshot_close=close, lots=lots, order_type="LMT")
            buy = broker.submit_order(action="BUY", price=limit, **args)
            row = {"lots": lots, "limit": limit, "status": buy["status"]}
            if buy["status"] == "FILLED":
                row.update(price=buy["price"], shares=buy["filled_quantity"],
                           buy_fee=buy["commission_twd"], cash_after_buy=round(broker.cash, 2))
                sale = broker.submit_order(action="SELL", price=close, **args)
                if sale["status"] != "FILLED" or broker.positions.get(SYMBOL, {}).get("shares", 0):
                    raise ValueError("The paper round trip did not close")
                row.update(sell_fee=sale["commission_twd"], tax=sale["tax_twd"],
                           cash_after_sale=round(broker.cash, 2))
                costs = row["buy_fee"] + row["sell_fee"] + row["tax"]
                if row["price"] != close or round(costs, 2) != round(initial - broker.cash, 2):
                    raise ValueError("Paper round trip did not reconcile")
            elif buy["status"] == "REJECTED":
                if broker.cash != initial or broker.positions:
                    raise ValueError("Rejection changed the account")
                row["reason"] = next(key for key in ("PRICE_BAND", "LIMIT_NOT_MARKETABLE")
                                     if key in buy["error_reason"])
            else:
                raise ValueError("Unknown order outcome")
            outcomes.append(row)
    return {"reference": previous, "close": close, "low": low, "high": high, "cash": initial, "orders": outcomes}


def _write_tables(out, review, report):
    """Publish only deterministic fields of the disposable replay. Omit database IDs."""
    def value(v):
        if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
            raise ValueError("Unexpected text in historical CSV")
        if isinstance(v, bool):
            return int(v)
        if isinstance(v, float):
            return round(v, 8)
        return v

    def write(name, columns, records):
        with (out / name).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(columns)
            writer.writerows([value(row[k]) for k in columns] for row in records)

    write(TABLES[0], (
        "stock_id", "name", "signal_date", "close", "direction", "period", "regime", "breaker_active",
        "sample_size", "win_rate", "trade_sharpe", "reason", "entry_date",
    ), reversed(review["decisions"]))
    write(TABLES[1], (
        "stock_id", "signal_date", "entry_date", "direction", "period", "entry_price", "exit_number",
        "exit_date", "exit_reason", "quantity", "exit_price", "gross_twd", "costs_twd", "net_twd",
        "entry_fill", "exit_fill", "fixed_slippage_twd", "cash_slippage_twd",
        "impact_ticks_twd", "commission_twd", "tax_twd",
        "entry_reference", "entry_low", "entry_high", "exit_open", "exit_low", "exit_high",
        "exit_reference", "comparison_exit", "reference_gross_twd", "foregone_gap_twd",
        "entry_drag_twd", "exit_drag_twd", "entry_costs_twd", "exit_costs_twd", "entry_outside", "exit_outside",
    ), ({**p, **f, "stock_id": p["symbol"], "exit_number": i}
        for p in report["trades"] for i, f in enumerate(p["fills"], start=1)))
    write(TABLES[2], (
        "date", "scanned_symbols", "candidates", "risk_blocked", "borrow_blocked", "duplicates", "entries", "exits",
        "open_positions", "cash_twd", "market_value_twd", "short_proceeds_twd", "locked_margin_twd",
        "gross_market_value_twd", "equity_twd", "return_pct", "drawdown_pct",
    ), ({**r, **point} for r, point in zip(review["sessions"], report["risk"]["timeline"], strict=True)))


def _verify_record_replay(root, equity, exits, report):
    """Rebuild the entry cohort from bare T+1 records. Do not feed it the signal dates."""
    from collections import Counter
    import pandas as pd
    from core.db_helper import db_session
    from taiwan_strategy.backtest.bridge import run_v5_backtest_from_records
    from taiwan_strategy.backtest.engine import BacktestConfig

    with db_session(str(root / "strategy.db"), readonly=True) as db:
        records = pd.read_sql_query("SELECT * FROM trade_records", db)
    prices = {code: pd.read_csv(root / "price_cache" / f"{code}.csv")
              for code in set(records.stock_id) if code.isascii() and code.isalnum()}
    cfg = BacktestConfig(report["start_date"], report["end_date"], initial_capital=report["initial_capital_twd"],
                         commit_open=False)
    replay = run_v5_backtest_from_records(records, config=cfg, price_data=prices)
    if (len(replay.decisions) != report["total_settled_trades"] or replay.open_positions
            or replay.metrics["statistical_gate"]["gate_passed"]):
        raise ValueError("A selected cohort must reconcile to positions and cannot validate the strategy")
    expected = Counter((r["stock_id"], r["signal_date"], r["entry_date"], r["exit_date"], r["quantity"],
                        r["entry_price"], r["exit_price"], r["costs"], r["pnl_net"]) for r in exits)
    actual = Counter((t.stock_id, t.signal_date, t.entry_date, t.exit_date, t.shares,
                      t.entry_price, t.exit_price, t.costs, t.pnl_net) for t in replay.trades)
    if actual != expected:
        raise ValueError("Replaying the recorded entries changed the priced exits")
    fields = ("date", "cash", "market_value", "total_equity", "open_positions")
    for recorded, rebuilt in zip(equity, replay.equity_curve.to_dict("records"), strict=True):
        if any(recorded[k] != rebuilt[k] for k in fields):
            raise ValueError(f"Record replay diverged on {recorded['date']}")
    print(f"Reconciled {len(replay.decisions)} recorded entries, {len(exits)} exits and {len(equity)} daily balances.")


def capture(root: Path, *, tables: Path | None = None) -> dict:
    import pandas as pd
    from api.services.equity_service import aligned_performance, historical_review
    from core.replay_attribution import verified_replay

    equity, orders, exits, report = verified_replay(root / "strategy.db")
    review = historical_review(equity, orders, exits)
    if review["net_pnl"] != report["net_twd"] or review["costs"] != report["costs_twd"]:
        raise ValueError("The daily and fill reports disagree")
    if any(d["reason"] not in {"entered", "bear_long", "circuit_breaker_long", "dup_stock",
                               "short_inventory_unavailable"} for d in orders):
        raise ValueError("Unexplained historical decision")
    if tables is not None:
        _verify_record_replay(root, equity, exits, report)
        _write_tables(tables, review, report)
    benchmark = pd.read_csv(root / "price_cache/TAIEX.csv")
    performance = aligned_performance(benchmark, equity, exits, frozen=True)
    daily = review["sessions"]
    last = next(d for d in review["decisions"] if d["stock_id"] == SYMBOL)
    if last["reason"] != "circuit_breaker_long" or last["regime"] != "bear" or last["period"] != "mid":
        raise ValueError("The featured decision has changed. Review the accompanying narrative.")
    # Keep machine epsilon from changing a published file between Python builds.
    last = {**last, "trade_sharpe": round(last["trade_sharpe"], 8)}
    curve = [[p["date"], p["total_equity"], p["benchmark_close"], p["open_positions"],
              p["cash"], p["market_value"]]
             for p in performance["equity_curve"]]
    with (root / f"price_cache/{SYMBOL}.csv").open(encoding="utf-8-sig") as f:
        bars = [[r["date"], *(float(r[k]) for k in ("open", "high", "low", "close", "volume"))]
                for r in csv.DictReader(f)][-30:]
    if not any(b[0] == last["signal_date"] and b[4] == last["close"] for b in bars):
        raise ValueError("Case is outside the displayed stock window")
    return {
        "curve": curve, "decision": last, "bars": bars, "paper": order_examples(bars[-2][4], bars[-1][4]),
        "run": {
            "as_of": json.loads((root / "data/DEMO_SNAPSHOT.json").read_text(encoding="utf-8"))["as_of_date"],
            "start": daily[0]["date"], "end": daily[-1]["date"], "sessions": len(daily),
            "initial": daily[0]["total_equity"], "net": review["net_pnl"], "charges": review["costs"],
            "scans": sum(s["scanned_symbols"] is not None for s in daily),
            "universe": review["universe_size"], "eligible": daily[-1]["scanned_symbols"],
            "latest": daily[-1]["candidates"], "candidates": len(orders), "exits": len(exits),
            "entries": sum(s["entries"] for s in daily),
            "risk": sum(s["risk_blocked"] or 0 for s in daily),
            "borrow_blocked": sum(d["reason"] == "short_inventory_unavailable" for d in orders),
            "execution": report["execution"],
            "duplicates": sum(d["reason"] == "dup_stock" for d in orders),
        },
    }


def verify_window(case: dict) -> None:
    """Publish the full 120-session chart only when every surface ends on the scan date."""
    run, curve, bars = case["run"], case["curve"], case["bars"]
    if (len(curve) != 120 or not bars or run["eligible"] != run["universe"]
            or not curve[-1][0] == bars[-1][0] == run["end"]):
        raise ValueError("Incomplete replay coverage or mismatched closing dates")
    previous = date.min
    for day, equity, index, held, cash, market in curve:
        close = date.fromisoformat(day)
        if (close <= previous or day != close.isoformat()
                or any(type(v) not in (int, float) or not math.isfinite(v) for v in (equity, index, cash, market))
                or min(equity, index) <= 0 or min(cash, market) < 0
                or type(held) is not int or held < 0 or (held == 0) != (market == 0)
                or abs(cash + market - equity) > 0.005):
            raise ValueError(f"Invalid exposure observation on {day}")
        previous = close


def verify_charts(folder: Path, end: str) -> None:
    """Reject partial, mislabeled and stale renders before publishing a set."""
    from PIL import Image
    for (code, lang), report in CHARTS.items():
        image = folder / f"{code}.{lang}.png"
        with Image.open(image) as png:
            meta = json.loads(png.info.get("QuantOS", "{}"))
            if (png.format != "PNG" or png.width < 2048 or png.height < 1080
                    or meta.get("subject") != code + ".TW" or meta.get("bars") != 120
                    or meta.get("data_date") != end):
                raise ValueError(f"Unexpected Chart Studio export in {image.name}")
            png.verify()
        document = (folder / report).read_text(encoding="utf-8")
        if f'<html lang="{lang}' not in document or end not in document:
            raise ValueError(f"Unexpected language or end date in {report}")


def _render(check: bool) -> None:
    from scripts.demo_runtime import offline_only
    offline_only()
    out = ROOT / "output"
    out.mkdir()
    case = capture(ROOT, tables=out)
    verify_window(case)
    record = json.dumps(case, ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
    (out / "case.js").write_text(
        "// Generated by scripts/export_demo_case.py from the bundled snapshot.\n"
        f"window.QUANTOS_CASE = {record};\n", encoding="utf-8",
    )
    if check:
        return
    from core.chart_engine import InstitutionalChartEngine
    engine = InstitutionalChartEngine(output_dir=str(out))
    for (code, language), target in CHARTS.items():
        lang = "zh-TW" if language == "zh" else "en"
        image = engine.generate_chart(code, days=120, dark=True, lang=lang,
                                      output_filename=f"{code}.{language}.png")
        html = out / f"{code}_interactive.html"
        if not image or not html.exists() or '<script src="http' in html.read_text(encoding="utf-8"):
            raise ValueError(f"Offline chart unavailable for {code}")
        # An empty font rule leaves a whitespace-only line in the offline CSS.
        html.write_text(html.read_text(encoding="utf-8").replace("\n        \n        body {", "\n        body {"),
                        encoding="utf-8")
        if html.name != target:
            html.rename(out / target)
    verify_charts(out, case["run"]["end"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Recompute the case and compare without publishing it")
    args = parser.parse_args()
    from scripts.demo_runtime import demo_environment, offline_only, stage_runtime

    if os.getenv("QUANTOS_FROZEN_DEMO") == "1" and os.getenv("QUANT_HOME") == str(ROOT):
        _render(args.check)
        return 0

    from scripts.seed_demo_snapshot import _prepare

    offline_only()
    with tempfile.TemporaryDirectory(prefix="quantos-case-") as temp:
        root = Path(temp).resolve() / "snapshot"
        _prepare(root, bars_only=False)
        stage_runtime(root, web=False)
        script = root / "scripts" / Path(__file__).name
        shutil.copyfile(__file__, script)
        subprocess.run([sys.executable, str(script), *(["--check"] if args.check else [])],
                       cwd=root, env={**os.environ, **demo_environment(root)}, check=True)
        target = ROOT / "docs/site"
        if args.check:
            for name in ("case.js", *TABLES):
                if ((root / "output" / name).read_text(encoding="utf-8") !=
                        (target / name).read_text(encoding="utf-8")):
                    raise ValueError(f"Published case differs from the local replay in {name}")
            case = (target / "case.js").read_text(encoding="utf-8").split("window.QUANTOS_CASE = ", 1)[1]
            verify_charts(target, json.loads(case.strip().removesuffix(";"))["run"]["end"])
            print("Verified every decision, daily balance, exit, common close, chart and paper outcome.")
        else:
            for name in (*PUBLISHED, *CHART_IMAGES):
                shutil.copyfile(root / "output" / name, target / name)
            print("Rebuilt the historical case, three ledgers and four PNG / HTML chart pairs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
