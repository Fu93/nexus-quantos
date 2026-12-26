#!/usr/bin/env python3
"""Build the GitHub Pages case from a fresh run and isolated paper fills.

The published data contain only fixed historical observations and recorded
outcomes. No local ledger, user configuration, order ID or clock is serialized.
"""
from __future__ import annotations

import argparse
import csv
import json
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
PUBLISHED = ("case.js", "2603.en.html", "2603.zh.html", "2330_interactive.html")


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


def capture(root: Path) -> dict:
    import pandas as pd
    from api.services.equity_service import aligned_performance, historical_review
    from core.db_helper import db_session

    with db_session(root / "strategy.db", readonly=True, row_factory=True) as db:
        def rows(sql):
            return [dict(r) for r in db.execute(sql)]

        equity = rows("SELECT e.*, p.universe_size FROM demo_equity e JOIN pipeline_runs p USING(run_id)")
        orders = rows("SELECT * FROM demo_decisions")
        exits = rows("SELECT d.*, t.stock_id, t.date AS entry_date, t.exit_date FROM demo_fills d "
                     "JOIN trade_records t ON t.id=d.trade_id")
    review = historical_review(equity, orders, exits)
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
            "duplicates": sum(d["reason"] == "dup_stock" for d in orders),
        },
    }


def _render(check: bool) -> None:
    from scripts.demo_runtime import offline_only
    offline_only()
    out = ROOT / "output"
    out.mkdir()
    record = json.dumps(capture(ROOT), ensure_ascii=False, allow_nan=False, indent=2, sort_keys=True)
    (out / "case.js").write_text(
        "// Generated by scripts/export_demo_case.py from the bundled snapshot.\n"
        f"window.QUANTOS_CASE = {record};\n", encoding="utf-8",
    )
    if check:
        return
    from core.chart_engine import InstitutionalChartEngine
    engine = InstitutionalChartEngine(output_dir=str(out))
    for code, lang, target in ((SYMBOL, "en", "2603.en.html"), (SYMBOL, "zh-TW", "2603.zh.html"),
                               ("2330", "zh-TW", "2330_interactive.html")):
        image = engine.generate_chart(code, days=120, dark=True, lang=lang)
        html = out / f"{code}_interactive.html"
        if not image or not html.exists() or '<script src="http' in html.read_text(encoding="utf-8"):
            raise ValueError(f"Offline chart unavailable for {code}")
        if html.name != target:
            html.rename(out / target)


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
            if ((root / "output/case.js").read_text(encoding="utf-8") !=
                    (target / "case.js").read_text(encoding="utf-8")):
                raise ValueError("Published case differs from the local replay")
            print("Verified the published decision, common-close NAV and paper fills.")
        else:
            for name in PUBLISHED:
                shutil.copyfile(root / "output" / name, target / name)
            print("Rebuilt the historical case and three self-contained charts.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
