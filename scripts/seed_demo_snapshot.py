#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Prepare, inspect or serve an isolated historical QuantOS workspace.

No command copies demo data into the normal price cache or strategy database.
Only an intact, owned workspace is eligible for cleanup. The server works on
a disposable copy so generated reports, WAL files and paper trades never
modify the validated snapshot.
"""

from __future__ import annotations

import argparse
import csv
import logging
import math
import hashlib
import os
import signal
import subprocess
import tempfile
import json
import shutil
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.frozen_prices import DEMO_FORMAT_VERSION, DEMO_SPLIT as _SPLIT, split_history

SRC_SNAP_DIR = REPO_ROOT / "examples" / "demo_snapshot"
DEMO_ROOT = REPO_ROOT / "data" / "quantos-demo"
MARKER = "data/DEMO_SNAPSHOT.json"
MODE = "FROZEN_HISTORICAL_DEMO_SNAPSHOT"
FORMAT_VERSION = DEMO_FORMAT_VERSION
SUPPLEMENTS = {
    "institutional_demo.db": "institutional.db",
    "market_data_demo.db": "market_data.db",
    "roe_monthly.json": "roe_monthly.json",
    "piotroski_monthly.json": "piotroski_monthly.json",
    "daily_chain_report.json": "daily_chain_report.json",
    "fundamentals_status.json": "fundamentals_status.json",
}


class DemoError(ValueError):
    """Refuse unsafe operations without mutating the target."""


def _plan(bars_only: bool) -> dict[str, Path]:
    plan = {}
    for folder, suffix in (("tw_cache", "*.json"), ("price_cache", "*.csv")):
        prefix = "data/tw_cache" if folder == "tw_cache" else folder
        for path in sorted((SRC_SNAP_DIR / folder).glob(suffix)):
            plan[f"{prefix}/{path.name}"] = path
    if not plan:
        raise DemoError(f"Bundled prices missing from {SRC_SNAP_DIR}")
    if not bars_only:
        for src, dst in SUPPLEMENTS.items():
            plan[f"data/{dst}"] = SRC_SNAP_DIR / src
    for path in plan.values():
        if not path.is_file() or path.is_symlink():
            raise DemoError(f"Required input unavailable: {path.name}")
    return plan


# December 22, 2026 only. The supplied daily_quotes table used shares for
# TWSE and lots for TPEx. Both digests cover every sorted quote including
# OHLC. The corrected digest was independently computed from MI_INDEX and
# TPEx dailyQuotes, joined by code and date. Never infer units in other DBs.
_ORIGINAL_QUOTES = "214d0d1297ab73f60574cb6004e090df5b6799d2442d4a3fb6eb457801c1794d"
_SHARE_QUOTES = "b914b8cf01771f0d688e4a8955f5c9013ffd199f72f3d35cfb571ad5a96a282f"
# Listed instruments absent from that day's credit report, verified against
# MI_INDEX. This list belongs only to the pinned snapshot above.
_LISTED_WITHOUT_CREDIT = frozenset("""
020029 020031 020032 020034 020037 020038 1341 2227 2237 2258 2923 2945
4178 4195 6467 6921 6924 6947 6955 6969 6988 7610 7689 7710 7803 7812
7818 7827 7835 7843 7855 7861 7867 7874 7901 8058 8908 9110 911608 911622
""".split())


def _quotes_in_shares(root: Path) -> None:
    """Normalize a private demo copy once, or roll the complete change back."""
    from core.db_helper import db_session

    target = root / "data" / "institutional.db"
    if (not target.is_file() or target.is_symlink()
            or not target.resolve().is_relative_to(root.resolve())
            or target.samefile(SRC_SNAP_DIR / "institutional_demo.db")):
        raise DemoError("Expected a private copy of the demo database")

    def digest(db):
        rows = db.execute(
            "SELECT code, date, open, high, low, close, volume FROM daily_quotes ORDER BY code, date"
        ).fetchall()
        return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()

    with db_session(target) as db:
        db.execute("BEGIN IMMEDIATE")
        before = digest(db)
        if before == _SHARE_QUOTES:
            return
        if before != _ORIGINAL_QUOTES:
            raise DemoError("Unrecognized snapshot. Cannot verify quote units.")
        listed = {row[0] for row in db.execute(
            "SELECT stock_id FROM margin_daily WHERE market='TWSE' AND date='2026-12-22'"
        )} | _LISTED_WITHOUT_CREDIT
        updates = [(round(volume * 1000), symbol) for symbol, volume in db.execute(
            "SELECT code, volume FROM daily_quotes WHERE date='2026-12-22'"
        ) if symbol not in listed]
        if len(updates) != 4952:
            raise DemoError("Unexpected market membership in the demo snapshot.")
        db.executemany("UPDATE daily_quotes SET volume=? WHERE code=? AND date='2026-12-22'", updates)
        if digest(db) != _SHARE_QUOTES:
            raise DemoError("Exchange volume verification failed.")


def _split_history(file: Path, rows: list[dict]) -> list[dict]:
    try:
        return split_history(file, rows)
    except ValueError as exc:
        raise DemoError(str(exc)) from exc


def stage_inputs(root: Path, *, bars_only: bool, complete: bool = False, exchange_volume: bool = False) -> list[str]:
    """Build the two cache formats from the same frozen OHLCV observations.

    The source JSON has holiday placeholders missing in most of the CSVs.
    Rehydrate only the private copy, preserving the supplied exchange suffix.
    """
    plan = _plan(bars_only)
    for rel in plan:
        dest = root / rel
        if dest.exists() or dest.is_symlink() or not dest.resolve().is_relative_to(root.resolve()):
            raise DemoError("Demo staging requires an empty destination within its workspace.")
    for rel, source in plan.items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.parent.name != "tw_cache":
            shutil.copyfile(source, dest)
    if not bars_only:
        _quotes_in_shares(root)
    if complete:
        from core.frozen_prices import completed_rows

        index = root / "price_cache/TAIEX.csv"
        with index.open(encoding="utf-8-sig", newline="") as stream:
            last = completed_rows(index, list(csv.DictReader(stream)))[-1]
        with index.open("a", encoding="utf-8", newline="") as stream:
            csv.writer(stream, lineterminator="\n").writerow([last["date"], last["close"]])
    for rel, source in plan.items():
        if not rel.startswith("data/tw_cache/"):
            continue
        symbol = source.stem.split("_")[0]
        file = root / "price_cache" / f"{symbol}.csv"
        if not file.is_file():
            raise DemoError(f"No reference prices for {symbol}")
        with file.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        split = symbol == _SPLIT["symbol"]
        original_end = rows[-1]["date"]
        if complete:
            rows = completed_rows(file, rows)
        elif split:
            rows = _split_history(file, rows)
        if exchange_volume and not complete:
            from core.frozen_prices import exchange_rows

            # The five-stock stress test retains the shorter original calendar.
            rows = exchange_rows(symbol, [r for r in rows if float(r["volume"]) != 0], allow_subset=True)
        values = {"dates": [], "o": [], "h": [], "l": [], "c": [], "v": []}
        retained = []
        for row in rows:
            dt = row["date"]
            o, h, low, c, v = [float(row[k]) for k in ("open", "high", "low", "close", "volume")]
            if v == 0:
                continue
            if (not all(math.isfinite(x) and x > 0 for x in (o, h, low, c, v))
                    or not low <= min(o, c) <= max(o, c) <= h
                    or (retained and dt <= retained[-1]["date"])):
                raise DemoError(f"Invalid daily bar in {symbol} on {dt}")
            retained.append(row)
            for key, value in zip(values, (dt, o, h, low, c, v), strict=True):
                values[key].append(value)
        if not retained:
            raise DemoError(f"No traded sessions for {symbol}")
        if complete or exchange_volume or split or len(rows) != len(retained) or original_end != retained[-1]["date"]:
            with file.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=retained[0], lineterminator="\n")
                writer.writeheader()
                writer.writerows(retained)
        cache = json.loads(source.read_text(encoding="utf-8"))
        cache.update(values)
        cache["volume_basis"] = "archived_provider"
        if complete or exchange_volume:
            cache.update(volume_basis="exchange", volume_source="TWSE STOCK_DAY", volume_unit="shares")
        if split:
            cache["price_basis"] = "post_split_units"
            cache["split"] = _SPLIT
        (root / rel).write_text(json.dumps(cache, allow_nan=False), encoding="utf-8")
    return list(plan)


def _manifest(root: Path) -> dict[str, str]:
    entries = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise DemoError(f"Refusing a symbolic link: {path}")
        if path.is_dir():
            continue
        if not path.is_file():
            raise DemoError(f"Unexpected file type: {path}")
        rel = path.relative_to(root).as_posix()
        if rel != MARKER:
            entries[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def _directories(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_dir())


def _check_location() -> None:
    if DEMO_ROOT.parent.is_symlink() or DEMO_ROOT.is_symlink():
        raise DemoError("Demo workspace must not be a symbolic link.")
    if DEMO_ROOT.resolve() != REPO_ROOT / "data" / "quantos-demo":
        raise DemoError("Invalid demo workspace.")


def _verified_snapshot() -> dict:
    _check_location()
    marker = DEMO_ROOT / MARKER
    if not marker.is_file() or marker.is_symlink() or marker.parent.is_symlink():
        raise DemoError("Missing managed demo marker. Existing files were left untouched.")
    meta = json.loads(marker.read_text(encoding="utf-8"))
    if not isinstance(meta, dict) or meta.get("mode") != MODE or meta.get("format") not in (3, 4, 5, 6, FORMAT_VERSION):
        raise DemoError("Unrecognized demo format. No changes made.")
    manifest = meta.get("manifest")
    if (not isinstance(manifest, dict) or not manifest or manifest != _manifest(DEMO_ROOT)
            or meta.get("directories") != _directories(DEMO_ROOT)):
        raise DemoError("Demo contains missing, modified or unowned files. No changes made.")
    return meta


def clean_demo(dry_run: bool = False) -> List[str]:
    _check_location()
    if not DEMO_ROOT.exists():
        return []
    meta = _verified_snapshot()
    owned = [*meta["manifest"], MARKER]
    if not dry_run:
        # Match only the preflighted files. Never recursively remove a user's directory.
        for rel in owned:
            (DEMO_ROOT / rel).unlink()
        for rel in reversed(meta["directories"]):
            (DEMO_ROOT / rel).rmdir()
        DEMO_ROOT.rmdir()
    return owned


def _replay_inputs(price_data, omit_symbol=None):
    """Fix the warm-up and scan calendar before excluding a name from the investable set."""
    dates = sorted({d for frame in price_data.values() for d in frame["date"].tolist()})
    if len(dates) <= 65:
        raise DemoError("Insufficient calendar for the historical scan.")
    if omit_symbol is None:
        return dates, price_data
    if omit_symbol not in price_data or len(price_data) < 2:
        raise DemoError("Expected a single known symbol to exclude from the replay.")
    remaining = {code: frame for code, frame in price_data.items() if code != omit_symbol}
    # The first two warm-up dates exist only for 2317. They affect the scan
    # schedule but carry no orders. Never drop a date from the measured period.
    traded = {d for frame in remaining.values() for d in frame["date"].tolist()}
    if not traded.issuperset(dates[65:]):
        raise DemoError("Exclusion changes the measured trading calendar.")
    return dates, remaining


def _compute_real_demo_artifacts(root: Path, demo_codes: List[str], *, target_gap_policy="cap",
                                 omit_symbol: str | None = None) -> dict:
    """Run the authoritative indicator, PIT signal scanner, and T+1 backtest engines on frozen historical bars.

    Strictly Zero-Fake / Zero-Heuristic:
    - Calls taiwan_strategy.facade.scan_market (pit_filter=True, offline=True) directly.
    - Never fabricates fundamental scores (records None when PIT fundamentals DB is absent).
    - Never overrides direction=0 with custom demo fallback rules.
    - Persists exact per-signal confidence, ATR, and stop multiplier into trade_records.
    """
    import pandas as pd
    from core.db_helper import db_session
    from core.indicators import calc_indicators
    from core.pit_engine import PITFinancialService
    from core.securities_master import SecuritiesMaster
    from taiwan_strategy.backtest.bridge import _backtest_stop_multiplier
    from taiwan_strategy.contracts import entry_intent, finite_observation
    from taiwan_strategy.backtest.engine import BacktestConfig, run_backtest
    from taiwan_strategy.db.schema import TABLE_SCHEMAS
    from taiwan_strategy.facade import MIN_SCAN_SESSIONS, get_market_regime_info, scan_market

    from core.paths import STRATEGY_DB_PATH
    if STRATEGY_DB_PATH.resolve() != (root / "strategy.db").resolve():
        raise DemoError("Strategy storage is not isolated. Run this script in a fresh process.")
    daily_scan = root / "data" / "results" / "daily_scan"
    walkforward = root / "data" / "results" / "walkforward"
    sm = SecuritiesMaster()
    price_data: Dict[str, pd.DataFrame] = {}
    for code in demo_codes:
        csv_p = root / "price_cache" / f"{code}.csv"
        if not csv_p.exists():
            continue
        df = pd.read_csv(csv_p)
        if df.empty or len(df) < 70:
            continue
        df["date"] = df["date"].astype(str).str[:10]
        price_data[code] = calc_indicators(df)

    if set(price_data) != set(demo_codes) or not price_data:
        raise DemoError("One or more bundled price series are missing or too short.")
    all_dates, price_data = _replay_inputs(price_data, omit_symbol)
    from core.sector_engine import OFFICIAL_SECTOR_NAMES
    with db_session(root / "data/market_data.db", readonly=True) as db:
        codes = {str(code): str(industry).zfill(2) for code, industry in
                 db.execute("SELECT code, industry FROM market")}
    names, industries = {}, {}
    for code in sorted(price_data):
        security = sm.lookup(code)
        if security is None:
            raise DemoError(f"No bundled security identity for {code}")
        name = "ETF" if security.kind == "ETF" else OFFICIAL_SECTOR_NAMES.get(codes.get(code))
        if not name:
            raise DemoError(f"Missing industry classification for {code}")
        names[code], industries[code] = security.name, name

    # Clear any cached state on scan_market from previous calls in the same process
    if hasattr(scan_market, "_indicator_cache"):
        delattr(scan_market, "_indicator_cache")

    start_date, end_date = all_dates[65], all_dates[-1]

    run_id = f"demo-{uuid.uuid4().hex[:12]}"
    regimes = {}
    coverage = {}
    signals_rows = []
    factor_rows = []
    latest_scan_rows = []
    signal_lookup: Dict[tuple, Dict] = {}

    eval_dates = all_dates[65::3]
    if all_dates[-1] not in eval_dates:
        eval_dates.append(all_dates[-1])

    for step, d_str in enumerate(eval_dates, start=1):
        if step == 1 or step % 20 == 0:
            print(f"[1/3] Historical scan · {step}/{len(eval_dates)} dates · {len(price_data)} symbols", flush=True)
        regime, _ = get_market_regime_info(as_of_date=d_str, offline=True)
        regimes[d_str] = regime
        eligible = []

        # Record real technical factor snapshots for every demo symbol traded on d_str
        for code, full_df in price_data.items():
            sub = full_df[full_df["date"] <= d_str]
            if len(sub) < MIN_SCAN_SESSIONS or str(sub.iloc[-1]["date"]) != d_str:
                continue
            row_last = sub.iloc[-1]
            close_px = float(row_last["close"])
            if close_px <= 0:
                continue
            eligible.append(code)
            rs_20 = round((close_px / float(sub.iloc[-21]["close"]) - 1.0) * 100.0, 2)
            rs_60 = (round((close_px / float(sub.iloc[-61]["close"]) - 1.0) * 100.0, 2)
                     if len(sub) > 60 else None)
            pit_snap = PITFinancialService.resolve_pit_fundamentals(code, d_str, None)
            pit_fund_score = pit_snap.get("fundamental_score") if pit_snap else None
            factor_rows.append((
                code,
                d_str,
                close_px,
                round(float(row_last["rsi"]), 2) if pd.notna(row_last.get("rsi")) else None,
                round(float(row_last["adx"]), 2) if pd.notna(row_last.get("adx")) else None,
                round(float(row_last["atr_percentile"]), 2) if pd.notna(row_last.get("atr_percentile")) else None,
                rs_20,
                rs_60,
                pit_fund_score,
                None,
                None,
                regime,
                "v1.0.0",
            ))

        # Run the authoritative production signal scanner offline with statutory PIT filtering
        coverage[d_str] = len(eligible)
        if not eligible:
            continue
        daily_sigs = scan_market(
            as_of_date=d_str,
            stock_ids=eligible,
            apply_risk_controls=False,
            ignore_regime=False,
            offline=True,
            pit_filter=True,
            db_file=str(STRATEGY_DB_PATH),
            stock_reference=(names, industries),
        )

        for sig in daily_sigs:
            raw_sid = str(sig.get("stock_id", "")).strip()
            code = raw_sid.split()[0] if raw_sid else ""
            if code not in price_data:
                continue
            sub = price_data[code]
            sub = sub[sub["date"] <= d_str]
            if sub.empty or sub.iloc[-1]["date"] != d_str:
                raise DemoError(f"Signal without a traded session for {code} on {d_str}")
            row_last = sub.iloc[-1]
            detail = sig.get("signal_details") or {}
            close_px = finite_observation(sig.get("entry_price", detail.get("close")))
            if close_px is None or not math.isclose(close_px, float(row_last["close"]), abs_tol=0.005):
                raise DemoError(f"Signal price does not match the frozen bar for {code} on {d_str}")
            atr_val = finite_observation(sig.get("atr_at_entry", detail.get("atr_at_entry")))
            if close_px <= 0 or atr_val is None or atr_val <= 0:
                continue

            intent = entry_intent(sig)
            if intent is None:
                continue
            period, direction = intent

            ind = industries[code]
            name = names[code]
            # A measured ATR can precede its percentile window. The scanner
            # reports None then, while a measured zero is a low percentile.
            atr_pct = sig.get("atr_percentile", detail.get("atr_percentile"))
            stop_mult = _backtest_stop_multiplier(period, regime, atr_pct)
            stop_px = round(close_px - direction * stop_mult * atr_val, 2)

            conf_raw = finite_observation(sig.get("confidence"))
            conf_eff = finite_observation(sig.get("confidence_effective", conf_raw))
            if conf_eff is None or not 0 < conf_eff <= 100:
                continue

            pit_snap = PITFinancialService.resolve_pit_fundamentals(code, d_str, None)
            real_fund_score = float(sig["fund_score"]) if (pit_snap and sig.get("fund_score") is not None) else None

            rec = {
                "stock_id": code,
                "name": name,
                "signal_date": d_str,
                "period": period,
                "direction": direction,
                "entry_price": close_px,
                "stop_price": stop_px,
                "atr": round(atr_val, 2),
                "stop_mult": stop_mult,
                "confidence": float(conf_raw) if conf_raw is not None else conf_eff,
                "confidence_effective": conf_eff,
                "fund_score": real_fund_score,
                "industry": ind,
                "regime": regime,
                "supertrend_dir": detail.get("supertrend_dir"),
                "tech_score": detail.get("tech_score"),
                "tech_reason": sig.get("tech_reason") or "",
            }
            signals_rows.append(rec)
            signal_lookup[(code, d_str)] = rec

            if d_str == all_dates[-1]:
                latest_scan_rows.append({
                    "stock_id": f"{code} {name}".strip(),
                    "fund_score": real_fund_score,
                    "confidence": rec["confidence"],
                    "confidence_effective": conf_eff,
                    "direction": "SHORT" if direction == -1 else "LONG",
                    "short": direction if period == "short" else 0,
                    "mid": direction if period == "mid" else 0,
                    "long": direction if period == "long" else 0,
                    "entry_price": close_px,
                    "supertrend_dir": detail.get("supertrend_dir"),
                    "ml_enhanced": int(bool(detail.get("ml_enhanced", False))),
                    "tech_score": detail.get("tech_score"),
                    "valuation_position": sig.get("valuation_position"),
                    "tech_reason": sig.get("tech_reason") or "",
                })

    signals_df = pd.DataFrame(signals_rows)
    cfg = BacktestConfig(
        commit_open=False,  # Preserve the published historical replay.
        start_date=start_date,
        end_date=end_date,
        initial_capital=1_000_000.0,
        entry_mode="T1_open",
        intrabar_policy="sl_first", target_gap_policy=target_gap_policy,
        enable_circuit_breaker=True,
    )
    if signals_df.empty:
        raise DemoError("The bundled scanner produced no signals.")
    print(f"[2/3] T+1 backtest · {len(signals_df)} signals", flush=True)
    bt_res = run_backtest(cfg, signals_df, price_data, regime_at_date=regimes)
    decisions = bt_res.decisions
    if len(decisions) != len(signals_rows) or len(signal_lookup) != len(signals_rows):
        raise DemoError("Expected one decision per symbol and signal date.")
    entries = {(d["stock_id"], d["signal_date"], d["entry_date"]) for d in decisions
               if d["reason"] == "entered"}
    if entries != {(t.stock_id, t.signal_date, t.entry_date) for t in bt_res.trades}:
        raise DemoError("The decision history and executed trades disagree.")
    curve = bt_res.equity_curve
    if curve.empty or not curve["total_equity"].gt(0).all() or not curve["date"].is_unique:
        raise DemoError("The engine returned an invalid daily equity curve.")
    difference = round((curve.iloc[-1]["total_equity"] - cfg.initial_capital) * 100)
    if difference != sum(round(t.pnl_net * 100) for t in bt_res.trades):
        raise DemoError("Closed net P&L does not reconcile to the final engine equity.")
    for trade in bt_res.trades:
        gross = (trade.exit_price - trade.entry_price) * trade.shares * trade.direction
        if round(gross * 100) - round(trade.costs * 100) != round(trade.pnl_net * 100):
            raise DemoError("Trade charges do not reconcile to net P&L.")

    print(f"[3/3] Saving {len(bt_res.trades)} exits and {len(curve)} daily observations", flush=True)
    # Persist real computed results into strategy.db
    with db_session(str(STRATEGY_DB_PATH), commit_on_exit=True) as conn:
        for ddl in TABLE_SCHEMAS.values():
            conn.execute(ddl)

        conn.executemany(
            """
            INSERT OR REPLACE INTO factor_snapshots
            (stock_id, date, close, rsi, adx, atr_percentile, rs_20d, rs_60d,
             fundamental_score, confidence, confidence_effective, regime, strategy_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            factor_rows,
        )

        # Keep the run identity and the exact engine observations together.
        # These tables exist only in this disposable historical database.
        conn.execute("""
            CREATE TABLE demo_equity (
                run_id TEXT NOT NULL, date TEXT NOT NULL, cash REAL NOT NULL,
                market_value REAL NOT NULL, total_equity REAL NOT NULL,
                open_positions INTEGER NOT NULL, daily_return REAL NOT NULL,
                scanned_symbols INTEGER, gross_market_value REAL NOT NULL,
                short_proceeds REAL NOT NULL, locked_margin REAL NOT NULL,
                PRIMARY KEY(run_id, date)
            )
        """)
        conn.executemany("INSERT INTO demo_equity VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            (run_id, r.date, r.cash, r.market_value, r.total_equity, int(r.open_positions),
             r.daily_return, coverage.get(r.date), r.gross_market_value, r.short_proceeds, r.locked_margin)
            for r in curve.itertuples()
        ])
        conn.execute("""
            CREATE TABLE demo_decisions (
                run_id TEXT NOT NULL, signal_date TEXT NOT NULL,
                stock_id TEXT NOT NULL, name TEXT NOT NULL, direction INTEGER NOT NULL,
                period TEXT NOT NULL, close REAL NOT NULL, regime TEXT NOT NULL,
                breaker_active INTEGER NOT NULL, sample_size INTEGER, win_rate REAL, trade_sharpe REAL,
                reason TEXT NOT NULL, entry_date TEXT,
                PRIMARY KEY(run_id, signal_date, stock_id)
            )
        """)
        conn.executemany("INSERT INTO demo_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
            (run_id, d["signal_date"], d["stock_id"], names[d["stock_id"]], d["direction"],
             d["period"], signal_lookup[d["stock_id"], d["signal_date"]]["entry_price"], d["regime"],
             int(d["breaker_active"]), d["sample_size"], d["win_rate"], d["trade_sharpe"],
             d["reason"], d["entry_date"])
            for d in decisions
        ])
        conn.execute("""
            CREATE TABLE demo_fills (
                trade_id INTEGER PRIMARY KEY REFERENCES trade_records(id), run_id TEXT NOT NULL,
                signal_date TEXT NOT NULL, pnl_net REAL NOT NULL, costs REAL NOT NULL,
                entry_reference REAL NOT NULL, exit_reference REAL NOT NULL,
                entry_low REAL NOT NULL, entry_high REAL NOT NULL,
                exit_open REAL NOT NULL, exit_low REAL NOT NULL, exit_high REAL NOT NULL,
                entry_costs REAL NOT NULL, entry_fill REAL NOT NULL, exit_fill REAL NOT NULL,
                fixed_slippage_twd REAL NOT NULL, cash_slippage_twd REAL NOT NULL,
                impact_ticks_twd REAL NOT NULL, commission_twd REAL NOT NULL, tax_twd REAL NOT NULL
            )
        """)
        n_trades = 0
        candles = {code: frame.set_index("date", verify_integrity=True) for code, frame in price_data.items()}
        if bt_res.trades:
            for t in bt_res.trades:
                t_name = names[t.stock_id]
                t_ind = industries[t.stock_id]
                matched_sig = signal_lookup[(t.stock_id, t.signal_date)]
                if t.signal_date >= t.entry_date or matched_sig["regime"] != t.regime_at_entry:
                    raise DemoError("Backtest trade is inconsistent with its point-in-time signal.")

                t_period = getattr(t, "period", None) or matched_sig.get("period", "short")
                t_dir = int(getattr(t, "direction", matched_sig.get("direction", 1)) or 1)
                t_fund = matched_sig.get("fund_score")
                t_conf = matched_sig.get("confidence")
                t_conf_eff = matched_sig.get("confidence_effective")
                t_atr = getattr(t, "atr", None) or matched_sig.get("atr")
                t_stop_mult = matched_sig.get("stop_mult", 2.0)
                t_regime = t.regime_at_entry

                saved = conn.execute(
                    """
                    INSERT INTO trade_records
                    (date, stock_id, name, industry, fund_score, confidence, confidence_effective,
                     short, mid, long, entry_price, atr_at_entry, stop_multiplier, max_hold_days,
                     regime_at_entry, exit_date, exit_price, pnl_pct, exit_reason, quantity, position_value)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(t.entry_date)[:10],
                        t.stock_id,
                        t_name,
                        t_ind,
                        t_fund,
                        t_conf,
                        t_conf_eff,
                        t_dir if t_period == "short" else 0,
                        t_dir if t_period == "mid" else 0,
                        t_dir if t_period == "long" else 0,
                        round(float(t.entry_price), 2),
                        round(float(t_atr), 2) if t_atr is not None else None,
                        float(t_stop_mult),
                        20,
                        t_regime,
                        str(t.exit_date)[:10] if getattr(t, "exit_date", None) else None,
                        round(float(t.exit_price), 2) if getattr(t, "exit_price", None) else None,
                        round(float(t.pnl_pct), 3) if getattr(t, "pnl_pct", None) is not None else None,
                        str(getattr(t, "exit_reason", "closed")),
                        int(getattr(t, "shares", 0) or 0),
                        round(float(t.entry_price) * int(getattr(t, "shares", 0) or 0), 2),
                    ),
                )
                # Never back-fit execution prices to the day's eventual range.
                # Keep observed prices alongside the separate counterfactual fills.
                entry = candles[t.stock_id].loc[t.entry_date]
                exit_bar = candles[t.stock_id].loc[t.exit_date]
                if t.entry_reference != float(entry["open"]):
                    raise DemoError("Fill reference differs from the next opening price")
                conn.execute("INSERT INTO demo_fills VALUES (" + ",".join(["?"] * 20) + ")", (
                    saved.lastrowid, run_id, t.signal_date, t.pnl_net, t.costs,
                    t.entry_reference, t.exit_reference, float(entry["low"]), float(entry["high"]),
                    float(exit_bar["open"]), float(exit_bar["low"]), float(exit_bar["high"]), t.entry_costs,
                    t.entry_fill, t.exit_fill, t.fixed_slippage_twd, t.cash_slippage_twd,
                    t.impact_ticks_twd, t.commission_twd, t.tax_twd,
                ))
                n_trades += 1

        demo_regime = regimes[end_date]
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            INSERT INTO pipeline_runs
            (run_id, run_date, started_at, finished_at, status, stage, universe_size, regime, signal_count, blocked_count, data_completeness)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                end_date,
                now_iso,
                now_iso,
                "SUCCESS [DEMO_SNAPSHOT]",
                "completed",
                len(price_data),
                demo_regime,
                len(latest_scan_rows),
                sum(d["signal_date"] == end_date and d["reason"] in {"bear_long", "circuit_breaker_long"}
                    for d in decisions),
                round(coverage[end_date] / len(price_data) * 100, 2),
            ),
        )

    # SQLite's read-only WAL reader may create -shm/-wal sidecars. Seal the
    # staged database in rollback-journal mode before hashing it. Only the
    # disposable web copy needs concurrent writers.
    with db_session(str(STRATEGY_DB_PATH), wal_mode=False) as conn:
        if conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
            raise DemoError("Could not seal the demo database for read-only inspection.")

    # Write daily scan cache CSV so GET /api/signals responds instantaneously offline
    daily_scan.mkdir(parents=True, exist_ok=True)
    ymd = end_date.replace("-", "")
    scan_cols = [
        "stock_id", "fund_score", "confidence", "confidence_effective", "direction", "short", "mid", "long",
        "entry_price", "supertrend_dir", "ml_enhanced", "tech_score",
        "valuation_position", "tech_reason",
    ]
    pd.DataFrame(latest_scan_rows, columns=scan_cols).to_csv(
        daily_scan / f"daily_short_signals_{ymd}.csv",
        index=False,
        encoding="utf-8-sig",
    )

    # Write Walk-Forward Parquet inputs so GET /api/walkforward computes real IS/OOS windows
    if not signals_df.empty:
        prices_pq_dir = walkforward / "prices"
        prices_pq_dir.mkdir(parents=True, exist_ok=True)
        signals_df.to_parquet(walkforward / "signals.parquet", index=False)
        for code, pdf in price_data.items():
            cols = [c for c in ("date", "open", "high", "low", "close", "volume", "atr") if c in pdf.columns]
            pdf[cols].to_parquet(prices_pq_dir / f"{code}.parquet", index=False)

    return {"signals": len(signals_rows), "trades": n_trades, "scan_date": end_date,
            "run_id": run_id, "initial_capital": cfg.initial_capital}


def stage_replay_inputs(root: Path) -> list[str]:
    """One market and filing vintage for the app, published ledgers and exclusion runs."""
    from scripts.demo_filings import stage_filings

    plan = stage_inputs(root, bars_only=False, complete=True)
    return plan + stage_filings(root)


def _prepare(root: Path, bars_only: bool) -> dict:
    root.mkdir()  # Fresh staging only. Never open an existing account.
    computed = {"signals": 0, "trades": 0}
    if bars_only:
        plan = stage_inputs(root, bars_only=True, complete=True)
    else:
        # The legacy scanner reads both QUANT_HOME and paths relative to cwd.
        # Initialize the modules in this fresh CLI process only after isolation.
        from scripts.demo_runtime import demo_environment

        previous_cwd = Path.cwd()
        env = demo_environment(root)
        old_env = {key: os.environ.get(key) for key in env}
        try:
            os.environ.update(env)
            os.chdir(root)
            plan = stage_replay_inputs(root)
            symbols = [p.stem.split("_")[0] for p in sorted((root / "data/tw_cache").glob("*.json"))]
            from core.logger import logger
            previous_level = logger.level
            try:
                logger.setLevel(logging.WARNING)
                computed = _compute_real_demo_artifacts(root, symbols)
            finally:
                logger.setLevel(previous_level)
        finally:
            os.chdir(previous_cwd)
            for key, value in old_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    report = root / "data/daily_chain_report.json"
    as_of = json.loads(report.read_text(encoding="utf-8")).get("target_date") if report.exists() else None
    meta = {
        "format": FORMAT_VERSION,
        "mode": MODE,
        "bars_only": bars_only,
        "as_of_date": as_of,
        "scan_date": computed.get("scan_date"),
        "initial_capital": computed.get("initial_capital"),
        "run_id": computed.get("run_id"),
        "seeded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "examples/demo_snapshot/",
        "price_basis": "observed_traded_bars_0052_post_split_no_dividends",
        "split": _SPLIT,
        "bar_volume_basis": "TWSE_STOCK_DAY",
        "daily_quote_volume_unit": None if bars_only else "shares",
        "files": list(plan),
        "computed_backtest_signals": computed["signals"],
        "computed_backtest_trades": computed["trades"],
        "manifest": _manifest(root),
        "directories": _directories(root),
    }
    (root / MARKER).write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta


def seed_demo(dry_run: bool = False, bars_only: bool = False) -> dict:
    _check_location()
    if dry_run:
        return {"files": list(_plan(bars_only))}
    if DEMO_ROOT.exists():
        meta = _verified_snapshot()
        if meta["format"] != FORMAT_VERSION:
            raise DemoError("Older demo preserved. Use --serve for the current replay, or inspect --clean --dry-run.")
        if meta.get("bars_only") != bars_only:
            raise DemoError("An intact demo of a different type exists. Inspect --clean --dry-run first.")
        return meta
    DEMO_ROOT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".seed-", dir=DEMO_ROOT.parent) as temp:
        staged = Path(temp) / "snapshot"
        meta = _prepare(staged, bars_only)
        staged.rename(DEMO_ROOT)
    return meta


def _serve_session(host: str, port: int, run_server) -> int:
    from importlib.util import find_spec

    if any(find_spec(package) is None for package in ("fastapi", "uvicorn", "PIL")):
        raise DemoError('Web dependencies are missing. Install from the project with python -m pip install -e ".[web]"')
    _check_location()
    mode = "Command Center" if (REPO_ROOT / "frontend/dist/index.html").is_file() else "Closing report"
    print(f"[DEMO] {mode} + paper trading. Preparing an isolated historical replay…", flush=True)
    with tempfile.TemporaryDirectory(prefix="quantos-demo-") as temp:
        session = Path(temp) / "session"
        if DEMO_ROOT.exists():
            meta = _verified_snapshot()
            if meta.get("bars_only"):
                raise DemoError("Bars-only snapshot cannot serve a full demo. Inspect --clean --dry-run.")
            if meta["format"] == FORMAT_VERSION:
                shutil.copytree(DEMO_ROOT, session)
                _quotes_in_shares(session)
            else:
                print("[DEMO] Keeping the older workspace. Computing the current replay in a temporary directory.")
                meta = _prepare(session, False)
        else:
            meta = _prepare(session, False)
        from scripts.demo_runtime import demo_environment, stage_runtime
        stage_runtime(session, web=True)
        print(f"[DEMO] Isolated paper session. Snapshot {meta['as_of_date']}.", flush=True)
        args = [sys.executable, str(session / "main.py"), "serve", "--host", host, "--port", str(port)]
        env = {**os.environ, **demo_environment(session), "QUANTOS_DEMO_BIND": host}
        return run_server(args, session, env)


def serve_demo(host: str, port: int) -> int:
    """Keep ownership until the isolated server has released its files."""
    child = None
    starting = False
    stopped = False

    def stop(signum, frame):
        nonlocal stopped
        if stopped:
            return
        stopped = True
        if child is not None:
            # POSIX starts the server in its own session. A Windows console
            # already delivers Ctrl+C to both processes.
            if os.name == "posix" or signum != signal.SIGINT:
                child.terminate()
        elif not starting:
            raise KeyboardInterrupt

    def run_server(args, session, env):
        nonlocal child, starting
        starting = True
        with subprocess.Popen(args, cwd=session, env=env, start_new_session=os.name == "posix") as proc:
            child = proc
            if stopped:
                child.terminate()
            code = child.wait()
            return 0 if stopped and code in (-signal.SIGTERM, -signal.SIGINT) else code

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return _serve_session(host, port, run_server)
    except KeyboardInterrupt:
        return 0
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage a separate, frozen QuantOS demo workspace")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--bars-only", action="store_true", help="Only stage bundled OHLCV prices")
    mode.add_argument("--clean", action="store_true", help="Only remove an intact managed demo")
    mode.add_argument("--serve", action="store_true", help="Start a disposable paper session")
    parser.add_argument("--dry-run", action="store_true", help="List planned files, without writing")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    args = parser.parse_args(argv)
    try:
        if not (args.clean or args.bars_only or args.dry_run):
            from scripts.demo_runtime import offline_only
            offline_only()
        if args.serve:
            if args.dry_run:
                parser.error("Use --dry-run without --serve")
            return serve_demo(args.host, args.port)
        if args.clean:
            files = clean_demo(dry_run=args.dry_run)
            if not args.dry_run:
                print(f"[CLEAN] Removed {len(files)} managed files from {DEMO_ROOT}")
        else:
            meta = seed_demo(dry_run=args.dry_run, bars_only=args.bars_only)
            files = meta["files"]
            if not args.dry_run:
                print(f"[OK] {DEMO_ROOT} | {len(files)} inputs | "
                      f"{meta['computed_backtest_signals']} signals, {meta['computed_backtest_trades']} trades")
        if args.dry_run:
            print(f"[DRY RUN] {DEMO_ROOT}")
            if not args.clean and not args.bars_only:
                print("  Generated: strategy.db, data/results/{daily_scan,walkforward}/, manifest")
            for name in files:
                print(f"  {name}")
    except (ValueError, OSError) as exc:
        print(f"[DEMO] {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
