"""Small, disposable runtime for the offline tour and demo server.

Several legacy engines resolve storage relative to __file__, not QUANT_HOME.
Copy just the code and shipped static assets, never an existing runtime tree,
configuration secrets, accounts, caches, or reports.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]


def stage_runtime(root: Path, *, web: bool) -> None:
    inputs = [
        "config/security_master_instruments.json",
        "config/trading_calendar.json",
        "config/branch_supplement.json",
        "scripts/demo_runtime.py",
        "examples/demo_twse_shares.csv",
        "frontend/vendor/lightweight-charts.standalone.production.js",
    ]
    for package in ("core", "taiwan_strategy", "pipelines", "api"):
        inputs.extend(p.relative_to(SOURCE).as_posix() for p in (SOURCE / package).rglob("*.py"))
    if web:
        inputs.extend(("main.py", "app.py", "examples/txo_index_reference.json",
                       "examples/tx_session_reference.json", "examples/terminal_close_reference.json",
                       "examples/demo_completion.json",
                       "tools/build_decision_dashboard.py",
                       "tools/decision_dashboard/document.html", "tools/decision_dashboard/review.css",
                       "tools/decision_dashboard/plot.js", "tools/decision_dashboard/review.js",
                       "frontend/market.html", "frontend/terminal.html", "frontend/terminal_fdc3.js",
                       "frontend/terminal_locale.js", "frontend/terminal_panels.js", "frontend/terminal_volume.js", "frontend/terminal_depth.js",
                       "frontend/terminal_options.js", "frontend/terminal_options.css",
                       "frontend/terminal_macro.js", "frontend/terminal_macro.css",
                       "frontend/terminal_desk.js", "frontend/terminal_desk.css",
                       "frontend/vendor/OFL-IBM-PLEX-LICENSE.txt",
                       "frontend/vendor/ibm-plex-mono-latin-400-normal.woff2",
                       "frontend/vendor/ibm-plex-mono-latin-500-normal.woff2",
                       "frontend/vendor/ibm-plex-mono-latin-600-normal.woff2",
                       "frontend/terminal_cb.js", "frontend/terminal_cb.css",
                       "frontend/terminal_attribution.js", "frontend/terminal_attribution.css",
                       "frontend/terminal_quality.js", "frontend/terminal_risk.js", "frontend/terminal_risk.css",
                       "frontend/terminal_execution.js", "frontend/terminal_receipts.js", "frontend/index.html", "frontend/shared.css"))
        inputs.extend(p.relative_to(SOURCE).as_posix() for p in (SOURCE / "frontend/dist").rglob("*")
                      if p.is_file())
    else:
        inputs.extend(("examples/quickstart_flagship_tour.py", "scripts/benchmark_fixture.py"))
    for name in inputs:
        source = SOURCE / name
        target = root / name
        if source.is_symlink() or not source.resolve().is_relative_to(SOURCE) or target.exists():
            raise ValueError(f"Invalid runtime entry: {name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def demo_environment(root: Path) -> dict[str, str]:
    return {
        "QUANT_HOME": str(root),
        "QUANTOS_STRATEGY_DB_PATH": str(root / "strategy.db"),
        "QUANTOS_OMS_JOURNAL_PATH": "",
        "QUANTOS_FROZEN_DEMO": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(root),
    }


def offline_only() -> None:
    """Stop outbound Python DNS/connection fallbacks in this server process only."""
    def guard(event: str, args: tuple) -> None:
        if event == "socket.connect" and isinstance(args[1], tuple):
            raise OSError("Outbound connections are disabled in offline mode")
        if event == "socket.getaddrinfo" and args[0] not in (
            None, "", "localhost", "127.0.0.1", "0.0.0.0", "::", "::1", os.getenv("QUANTOS_DEMO_BIND")
        ):
            raise OSError("External lookups are disabled in offline mode")

    sys.addaudithook(guard)


def offline_app():
    """Install the offline guard before importing the app in a reload worker."""
    offline_only()
    from app import app
    return app
