#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Opt-in frozen historical demo snapshot seeder for Nexus QuantOS.

1. Copies curated real historical TWSE OHLCV bars (2330, 2454, 2317, 2382, 2603,
   0050, 0051, 0052, 1104 + TAIEX benchmark) from examples/demo_snapshot/ into
   gitignored data/tw_cache/ and price_cache/.
2. Executes the real Nexus QuantOS signal scanner & T+1 portfolio backtest engine
   on those historical bars to populate strategy.db, daily scan cache, and
   Walk-Forward Parquet inputs so every Bloomberg Terminal (/terminal) and
   React 19 Command Center (/) view renders authentic computed results offline.
3. Supports --clean to restore the checkout to an empty, strictly fail-closed state.
"""

from __future__ import annotations

import argparse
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

from core.paths import STRATEGY_DB_PATH

SRC_DIR = REPO_ROOT / "examples" / "demo_snapshot" / "tw_cache"
SRC_PRICE_DIR = REPO_ROOT / "examples" / "demo_snapshot" / "price_cache"
SRC_SNAP_DIR = REPO_ROOT / "examples" / "demo_snapshot"
DST_DIR = REPO_ROOT / "data" / "tw_cache"
DST_PRICE_DIR = REPO_ROOT / "price_cache"
MARKER_FILE = REPO_ROOT / "data" / "DEMO_SNAPSHOT.json"
STRAT_DB = Path(STRATEGY_DB_PATH)
DAILY_SCAN_DIR = REPO_ROOT / "data" / "results" / "daily_scan"
WF_DIR = REPO_ROOT / "data" / "results" / "walkforward"

INST_DATA_FILES = [
    ("institutional_demo.db", REPO_ROOT / "data" / "institutional.db"),
    ("market_data_demo.db", REPO_ROOT / "data" / "market_data.db"),
    ("roe_monthly.json", REPO_ROOT / "data" / "roe_monthly.json"),
    ("piotroski_monthly.json", REPO_ROOT / "data" / "piotroski_monthly.json"),
    ("daily_chain_report.json", REPO_ROOT / "data" / "daily_chain_report.json"),
    ("fundamentals_status.json", REPO_ROOT / "data" / "fundamentals_status.json"),
]


def clean_demo() -> List[str]:
    removed: List[str] = []
    for jf in SRC_DIR.glob("*.json"):
        p = DST_DIR / jf.name
        if p.exists():
            p.unlink()
            removed.append(f"data/tw_cache/{jf.name}")
    for cf in SRC_PRICE_DIR.glob("*.csv"):
        p = DST_PRICE_DIR / cf.name
        if p.exists():
            p.unlink()
            removed.append(f"price_cache/{cf.name}")
    for _, dst_p in INST_DATA_FILES:
        for cand in (dst_p, Path(f"{dst_p}-wal"), Path(f"{dst_p}-shm")):
            if cand.exists():
                cand.unlink()
                removed.append(str(cand.relative_to(REPO_ROOT)).replace("\\", "/"))
    for extra in (MARKER_FILE, STRAT_DB, Path(f"{STRAT_DB}-wal"), Path(f"{STRAT_DB}-shm")):
        if extra.exists():
            extra.unlink()
            removed.append(extra.name)
    for folder in (DAILY_SCAN_DIR, WF_DIR):
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
            removed.append(str(folder.relative_to(REPO_ROOT)).replace("\\", "/"))
    return removed


def _compute_real_demo_artifacts(demo_codes: List[str]) -> Dict[str, int]:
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
    from taiwan_strategy.backtest.engine import BacktestConfig, run_backtest
    from taiwan_strategy.db.schema import TABLE_SCHEMAS
    from taiwan_strategy.facade import get_market_regime_info, scan_market

    sm = SecuritiesMaster()
    price_data: Dict[str, pd.DataFrame] = {}
    for code in demo_codes:
        csv_p = DST_PRICE_DIR / f"{code}.csv"
        if not csv_p.exists():
            continue
        df = pd.read_csv(csv_p)
        if df.empty or len(df) < 70:
            continue
        df["date"] = df["date"].astype(str).str[:10]
        price_data[code] = calc_indicators(df)

    if not price_data:
        return {"signals": 0, "trades": 0}

    # Clear any cached state on scan_market from previous calls in the same process
    for attr in ("_indicator_cache", "_factor_db_cache"):
        if hasattr(scan_market, attr):
            delattr(scan_market, attr)

    all_dates = sorted({d for df in price_data.values() for d in df["date"].tolist()})
    start_date, end_date = all_dates[65], all_dates[-1]

    signals_rows = []
    factor_rows = []
    latest_scan_rows = []
    signal_lookup: Dict[tuple, Dict] = {}

    eval_dates = all_dates[65::3]
    if all_dates[-1] not in eval_dates:
        eval_dates.append(all_dates[-1])

    for d_str in eval_dates:
        regime_info = get_market_regime_info(as_of_date=d_str, offline=True)
        regime = regime_info[0] if isinstance(regime_info, tuple) else "bull"

        # Record real technical factor snapshots for every demo symbol traded on d_str
        for code, full_df in price_data.items():
            sub = full_df[full_df["date"] <= d_str]
            if len(sub) < 65 or str(sub.iloc[-1]["date"]) != d_str:
                continue
            row_last = sub.iloc[-1]
            close_px = float(row_last["close"])
            if close_px <= 0:
                continue
            c20 = float(sub.iloc[-20]["close"]) if len(sub) >= 20 else close_px
            rs_20 = round((close_px / c20 - 1.0) * 100.0, 2) if c20 > 0 else 0.0
            c60 = float(sub.iloc[-60]["close"]) if len(sub) >= 60 else close_px
            rs_60 = round((close_px / c60 - 1.0) * 100.0, 2) if c60 > 0 else 0.0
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
        daily_sigs = scan_market(
            as_of_date=d_str,
            stock_ids=list(price_data.keys()),
            apply_risk_controls=False,
            ignore_regime=False,
            offline=True,
            pit_filter=True,
        )

        for sig in daily_sigs:
            raw_sid = str(sig.get("stock_id", "")).strip()
            code = raw_sid.split()[0] if raw_sid else ""
            if code not in price_data:
                continue
            sub = price_data[code]
            sub = sub[sub["date"] <= d_str]
            if sub.empty:
                continue
            row_last = sub.iloc[-1]
            detail = sig.get("signal_details") or {}
            close_px = float(sig.get("entry_price") or detail.get("close") or row_last["close"] or 0.0)
            atr_val = float(sig.get("atr_at_entry") or detail.get("atr_at_entry") or row_last.get("atr") or 0.0)
            if close_px <= 0 or atr_val <= 0:
                continue

            direction = 0
            period = "short"
            for p_key in ("long", "mid", "short"):
                v = sig.get(p_key, 0)
                if v is not None and v != 0:
                    period = p_key
                    direction = 1 if float(v) > 0 else -1
                    break
            if direction == 0:
                continue

            sec = sm.lookup(code)
            ind = sec.sector if sec and sec.sector else str(sig.get("industry") or "")
            name = sec.name if sec and sec.name else code
            atr_pct = sig.get("atr_percentile") or detail.get("atr_percentile") or row_last.get("atr_percentile")
            stop_mult = _backtest_stop_multiplier(period, regime, atr_pct)
            stop_px = round(close_px - direction * stop_mult * atr_val, 2)

            conf_raw = sig.get("confidence")
            conf_eff_raw = sig.get("confidence_effective")
            conf_eff = float(conf_eff_raw if conf_eff_raw is not None else (conf_raw if conf_raw is not None else 0.0))
            if conf_eff <= 0:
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
                    "short": direction,
                    "entry_price": close_px,
                    "supertrend_dir": detail.get("supertrend_dir"),
                    "ml_enhanced": int(bool(detail.get("ml_enhanced", False))),
                    "tech_score": detail.get("tech_score"),
                    "valuation_position": sig.get("valuation_position"),
                    "tech_reason": sig.get("tech_reason") or "",
                })

    signals_df = pd.DataFrame(signals_rows)
    cfg = BacktestConfig(
        start_date=start_date,
        end_date=end_date,
        initial_capital=1_000_000.0,
        entry_mode="T1_open",
        intrabar_policy="sl_first",
        enable_circuit_breaker=True,
    )
    bt_res = run_backtest(cfg, signals_df, price_data) if not signals_df.empty else None

    # Persist real computed results into strategy.db
    with db_session(str(STRAT_DB), commit_on_exit=True) as conn:
        for ddl in TABLE_SCHEMAS.values():
            conn.execute(ddl)
        conn.execute("DELETE FROM factor_snapshots")
        conn.execute("DELETE FROM trade_records")
        conn.execute("DELETE FROM pipeline_runs")

        conn.executemany(
            """
            INSERT OR REPLACE INTO factor_snapshots
            (stock_id, date, close, rsi, adx, atr_percentile, rs_20d, rs_60d,
             fundamental_score, confidence, confidence_effective, regime, strategy_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            factor_rows,
        )

        n_trades = 0
        if bt_res and bt_res.trades:
            for t in bt_res.trades:
                sec = sm.lookup(t.stock_id)
                t_name = sec.name if sec and sec.name else t.stock_id
                t_ind = sec.sector if sec and sec.sector else ""
                sig_date = str(getattr(t, "signal_date", "") or str(t.entry_date))[:10]
                matched_sig = signal_lookup.get((t.stock_id, sig_date))
                if matched_sig is None:
                    # T+1 entry: find the most recent signal strictly prior to entry_date
                    cands = [
                        v for (sc, sd), v in signal_lookup.items()
                        if sc == t.stock_id and sd <= str(t.entry_date)[:10]
                    ]
                    matched_sig = max(cands, key=lambda x: x["signal_date"]) if cands else {}

                t_period = getattr(t, "period", None) or matched_sig.get("period", "short")
                t_dir = int(getattr(t, "direction", matched_sig.get("direction", 1)) or 1)
                t_fund = matched_sig.get("fund_score")
                t_conf = matched_sig.get("confidence")
                t_conf_eff = matched_sig.get("confidence_effective")
                t_atr = getattr(t, "atr", None) or matched_sig.get("atr")
                t_stop_mult = matched_sig.get("stop_mult", 2.0)
                t_regime = matched_sig.get("regime", "bull")

                conn.execute(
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
                n_trades += 1

        # Compute authentic end-date market regime from TAIEX instead of hardcoding "bull"
        demo_regime = "sideway"
        try:
            from taiwan_strategy.facade import get_market_regime_info
            _reg, _ = get_market_regime_info(as_of_date=end_date, offline=True)
            if _reg:
                demo_regime = str(_reg)
        except Exception:
            demo_regime = "sideway"

        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """
            INSERT INTO pipeline_runs
            (run_id, run_date, started_at, finished_at, status, stage, universe_size, regime, signal_count, blocked_count, data_completeness)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"demo-{uuid.uuid4().hex[:8]}",
                end_date,
                now_iso,
                now_iso,
                "SUCCESS [DEMO_SNAPSHOT]",
                "completed",
                len(price_data),
                demo_regime,
                len(latest_scan_rows),
                0,
                100.0,
            ),
        )

    # Write daily scan cache CSV so GET /api/signals responds instantaneously offline
    DAILY_SCAN_DIR.mkdir(parents=True, exist_ok=True)
    ymd = end_date.replace("-", "")
    scan_cols = [
        "stock_id", "fund_score", "confidence", "confidence_effective", "short",
        "entry_price", "supertrend_dir", "ml_enhanced", "tech_score",
        "valuation_position", "tech_reason",
    ]
    pd.DataFrame(latest_scan_rows, columns=scan_cols).to_csv(
        DAILY_SCAN_DIR / f"daily_short_signals_{ymd}.csv",
        index=False,
        encoding="utf-8-sig",
    )

    # Write Walk-Forward Parquet inputs so GET /api/walkforward computes real IS/OOS windows
    if not signals_df.empty:
        prices_pq_dir = WF_DIR / "prices"
        prices_pq_dir.mkdir(parents=True, exist_ok=True)
        signals_df.to_parquet(WF_DIR / "signals.parquet", index=False)
        for code, pdf in price_data.items():
            cols = [c for c in ("date", "open", "high", "low", "close", "volume", "atr") if c in pdf.columns]
            pdf[cols].to_parquet(prices_pq_dir / f"{code}.parquet", index=False)

    return {"signals": len(signals_rows), "trades": n_trades}


def seed_demo(dry_run: bool = False, bars_only: bool = False) -> dict:
    if not SRC_DIR.is_dir():
        raise FileNotFoundError(f"Demo snapshot directory missing: {SRC_DIR}")

    files = sorted(SRC_DIR.glob("*.json"))
    copied: List[str] = []
    demo_codes: List[str] = []
    if not dry_run:
        DST_DIR.mkdir(parents=True, exist_ok=True)
    for fp in files:
        target = DST_DIR / fp.name
        if not dry_run:
            shutil.copy2(fp, target)
        copied.append(fp.name)
        code = fp.stem.split("_")[0]
        if code.isalnum():
            demo_codes.append(code)

    if SRC_PRICE_DIR.is_dir():
        if not dry_run:
            DST_PRICE_DIR.mkdir(parents=True, exist_ok=True)
        for csv_fp in sorted(SRC_PRICE_DIR.glob("*.csv")):
            if not dry_run:
                shutil.copy2(csv_fp, DST_PRICE_DIR / csv_fp.name)
            copied.append(f"price_cache/{csv_fp.name}")

    for src_name, dst_p in INST_DATA_FILES:
        src_p = SRC_SNAP_DIR / src_name
        if src_p.exists():
            if not dry_run:
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_p, dst_p)
            copied.append(str(dst_p.relative_to(REPO_ROOT)).replace("\\", "/"))

    computed = {"signals": 0, "trades": 0}
    if not dry_run and not bars_only:
        computed = _compute_real_demo_artifacts(demo_codes)

    as_of_date = None
    dc_src = SRC_SNAP_DIR / "daily_chain_report.json"
    if dc_src.is_file():
        try:
            as_of_date = str(json.loads(dc_src.read_text(encoding="utf-8")).get("target_date") or "")[:10] or None
        except Exception:
            as_of_date = None

    meta = {
        "mode": "FROZEN_HISTORICAL_DEMO_SNAPSHOT",
        "as_of_date": as_of_date,
        "seeded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "examples/demo_snapshot/",
        "files": copied,
        "computed_backtest_signals": computed["signals"],
        "computed_backtest_trades": computed["trades"],
        "note": "Real frozen historical TWSE OHLCV bars + authentic engine-computed backtest/WFO outputs. Default unseeded boot remains strictly fail-closed.",
    }
    if not dry_run:
        MARKER_FILE.parent.mkdir(parents=True, exist_ok=True)
        MARKER_FILE.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed or clean frozen historical demo snapshot for Nexus QuantOS")
    parser.add_argument("--dry-run", action="store_true", help="List snapshot files without copying")
    parser.add_argument("--bars-only", action="store_true", help="Copy OHLCV bars only without running demo backtest")
    parser.add_argument("--clean", action="store_true", help="Remove seeded demo files and restore fail-closed empty state")
    args = parser.parse_args()

    if args.clean:
        removed = clean_demo()
        print(f"[CLEAN] Removed {len(removed)} demo item(s); repository restored to fail-closed cold-start state.")
        return 0

    meta = seed_demo(dry_run=args.dry_run, bars_only=args.bars_only)
    prefix = "[DRY-RUN]" if args.dry_run else "[OK]"
    extra = (
        ""
        if args.dry_run or args.bars_only
        else f" | Computed {meta['computed_backtest_signals']} historical signals & {meta['computed_backtest_trades']} T+1 trades"
    )
    print(f"{prefix} Demo snapshot ({len(meta['files'])} files){extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
