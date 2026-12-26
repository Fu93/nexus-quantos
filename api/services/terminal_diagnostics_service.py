# -*- coding: utf-8 -*-
"""
api/services/terminal_diagnostics_service.py
================================================================================
T-Terminal 系統診斷與範圍化資料探測服務 (Terminal Diagnostics & Scoped Data Probes)
================================================================================
職責：
- 機構級系統診斷：後端延遲、In-Memory Model Cache 命中統計
- 具名資料集與決策產物的真實內容探測（不是只看表/檔存不存在）
- 明確宣告檢查範圍；不輸出「全庫 Zero-Mock 合規」的結論

2026-10-18 (B-12): 舊碼只檢查 3 張表是否存在/是否有列，卻回傳
`VERIFIED_COMPLIANT` 與「100% Zero-Mock」。那個結論沒有覆蓋決策路徑，
也掃不到特徵合成與 API 預設值。現在改為：
  1. 對 taifex_options_daily / market_breadth_daily 做列數 + 最新日期鮮度檢查
  2. 對 pure_factor_benchmarks.json 做 JSON 結構與因子內容檢查
  3. 對 reports/latest_omni_cycle.json 做決策產物檢查（卡片、覆蓋率、引擎健康）
  4. 讀取 data/daily_chain_report.json 與 data/fundamentals_status.json 的
     持久化狀態（不重新探測 DB，避免第二套 freshness 真相）
  5. status 只能是 SCOPED_CHECKS_PASSED / DEGRADED / UNVERIFIED
  6. 回應同時列出 checked / not_checked / certification=NONE
"""
import json
import time
import logging
from datetime import date
from pathlib import Path
from typing import Any, Dict, Optional

from core.market_time import market_today
from core.paths import FROZEN_DEMO
from core.model_cache import ModelCacheRegistry
from core.db_helper import db_session
from api.services.report_health_service import build_report_health

logger = logging.getLogger("twquant.api.terminal.diagnostics")

_DAILY_STALENESS_DAYS = 7
_BENCHMARK_STALENESS_DAYS = 45


def _as_date(value: Any) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _age_days(value: Any) -> Optional[int]:
    d = _as_date(value)
    if d is None:
        return None
    return (market_today() - d).days


def _check(
    probe: str,
    state: str,
    evidence: Dict[str, Any],
    reason: str = "",
) -> Dict[str, Any]:
    return {
        "probe": probe,
        "state": state,          # PASS / FAIL / UNVERIFIED
        "ok": state == "PASS",
        "evidence": evidence,
        "reason": reason,
    }


class TerminalDiagnosticsService:
    _DIAG_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}

    @classmethod
    def get_system_diagnostics(cls, repo_root: Path, process_start_time: float) -> Dict[str, Any]:
        """機構級系統診斷端點業務邏輯（範圍化，不宣稱全庫合規）"""
        now = time.time()
        if cls._DIAG_CACHE["data"] is not None and (now - cls._DIAG_CACHE["ts"]) < 60.0:
            return cls._DIAG_CACHE["data"]

        t0 = time.perf_counter()
        db_path = repo_root / "data" / "institutional.db"

        # None 代表 count(*) 失敗；與「0 列」區分，失敗不得被吞。
        db_metrics: Dict[str, Optional[int]] = {}
        tables = []
        taifex_oi_pos = 0
        taifex_total = 0
        latest_options_date = None
        latest_breadth_date = None
        db_error = None

        if db_path.exists():
            try:
                with db_session(str(db_path)) as conn:
                    tables = [
                        r[0] for r in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    ]
                    for t in tables:
                        try:
                            cnt = conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                            db_metrics[t] = cnt
                        except Exception as exc:
                            # 2026-10-20 (靜默失效 BUILD): 舊碼裸 pass，失敗的表直接從
                            # db_metrics 消失，診斷畫面看起來像「這張表不存在」。
                            # 現在保留 key（值為 None）並記錄原因，讓缺項看得見。
                            db_metrics[t] = None
                            logger.warning(
                                "[system_diagnostics] count(*) %s 失敗: %s: %s",
                                t, type(exc).__name__, exc,
                            )

                    if "taifex_options_daily" in tables:
                        taifex_total = db_metrics.get("taifex_options_daily", 0)
                        taifex_oi_pos = conn.execute(
                            "SELECT count(*) FROM taifex_options_daily WHERE open_interest > 0"
                        ).fetchone()[0]
                        row_d = conn.execute(
                            "SELECT trade_date FROM taifex_options_daily ORDER BY trade_date DESC LIMIT 1"
                        ).fetchone()
                        if row_d:
                            latest_options_date = str(row_d[0])

                    if "market_breadth_daily" in tables:
                        row_d = conn.execute(
                            "SELECT date FROM market_breadth_daily ORDER BY date DESC LIMIT 1"
                        ).fetchone()
                        if row_d:
                            latest_breadth_date = str(row_d[0])
            except Exception as e:
                db_error = str(e)
                logger.error(f"[system_diagnostics] DB 讀取失敗: {e}")
        else:
            db_error = "data/institutional.db not found"

        checks: Dict[str, Dict[str, Any]] = {}

        # 1. TAIFEX options OI：列數 + 正 OI + 最新日期鮮度
        if db_error:
            checks["taifex_options_oi"] = _check(
                "data/institutional.db::taifex_options_daily", "FAIL",
                {"error": db_error}, db_error,
            )
        elif "taifex_options_daily" not in tables:
            checks["taifex_options_oi"] = _check(
                "data/institutional.db::taifex_options_daily", "FAIL",
                {"table_present": False}, "table missing",
            )
        else:
            age = _age_days(latest_options_date)
            evidence = {
                "rows": taifex_total,
                "positive_oi_rows": taifex_oi_pos,
                "latest_trade_date": latest_options_date,
                "age_days": age,
                "max_staleness_days": _DAILY_STALENESS_DAYS,
            }
            if taifex_oi_pos <= 0:
                state, reason = "FAIL", "no positive open interest"
            elif age is None:
                state, reason = "FAIL", "latest trade date unavailable"
            elif age > _DAILY_STALENESS_DAYS:
                state, reason = "FAIL", f"stale by {age} days"
            else:
                state, reason = "PASS", ""
            checks["taifex_options_oi"] = _check(
                "data/institutional.db::taifex_options_daily", state, evidence, reason
            )

        # 2. Market breadth：列數 + 最新日期鮮度
        #    db_metrics 可能是 None（count(*) 失敗）；None 不是「0 列」。
        breadth_raw = db_metrics.get("market_breadth_daily", 0)
        breadth_count_failed = breadth_raw is None
        breadth_rows = 0 if breadth_count_failed else int(breadth_raw)
        if db_error:
            checks["market_breadth"] = _check(
                "data/institutional.db::market_breadth_daily", "FAIL",
                {"error": db_error}, db_error,
            )
        elif "market_breadth_daily" not in tables:
            checks["market_breadth"] = _check(
                "data/institutional.db::market_breadth_daily", "FAIL",
                {"table_present": False}, "table missing",
            )
        else:
            age = _age_days(latest_breadth_date)
            evidence = {
                "rows": None if breadth_count_failed else breadth_rows,
                "count_failed": breadth_count_failed,
                "latest_date": latest_breadth_date,
                "age_days": age,
                "max_staleness_days": _DAILY_STALENESS_DAYS,
            }
            if breadth_count_failed:
                state, reason = "FAIL", "row count query failed"
            elif breadth_rows <= 0:
                state, reason = "FAIL", "no breadth rows"
            elif age is None:
                state, reason = "FAIL", "latest breadth date unavailable"
            elif age > _DAILY_STALENESS_DAYS:
                state, reason = "FAIL", f"stale by {age} days"
            else:
                state, reason = "PASS", ""
            checks["market_breadth"] = _check(
                "data/institutional.db::market_breadth_daily", state, evidence, reason
            )

        # 3. Pure factor benchmarks：真的解析 JSON 並檢查因子內容
        bench_path = repo_root / "data" / "pure_factor_benchmarks.json"
        bench_meta: Dict[str, Any] = {}
        try:
            with open(bench_path, encoding="utf-8") as f:
                bench = json.load(f)
            if not isinstance(bench, dict):
                raise ValueError("top-level JSON is not an object")
            factors = bench.get("factors")
            if bench.get("status") != "success":
                raise ValueError(f"status={bench.get('status')!r}, expected 'success'")
            if not isinstance(factors, dict) or not factors:
                raise ValueError("factors is empty")
            universe_count = bench.get("stock_universe_count")
            if not isinstance(universe_count, int) or universe_count <= 0:
                raise ValueError(f"invalid stock_universe_count={universe_count!r}")
            valid_factors = [
                name for name, payload in factors.items()
                if isinstance(payload, dict)
                and isinstance(payload.get("mean_rank_ic"), (int, float))
            ]
            if not valid_factors:
                raise ValueError("no factor has a numeric mean_rank_ic")
            generated_at = bench.get("generated_at")
            age = _age_days(generated_at)
            bench_meta = {
                "generated_at": generated_at,
                "age_days": age,
                "stock_universe_count": universe_count,
                "factors": sorted(valid_factors),
            }
            if age is not None and age > _BENCHMARK_STALENESS_DAYS:
                state, reason = "FAIL", f"stale by {age} days"
            else:
                state, reason = "PASS", ""
            checks["pure_factor_benchmarks"] = _check(
                "data/pure_factor_benchmarks.json", state, bench_meta, reason
            )
        except FileNotFoundError:
            checks["pure_factor_benchmarks"] = _check(
                "data/pure_factor_benchmarks.json", "UNVERIFIED" if FROZEN_DEMO else "FAIL",
                {"exists": False}, "Benchmark file is not included in the demo" if FROZEN_DEMO
                else "Benchmark file not found",
            )
        except Exception as e:
            logger.warning("[system_diagnostics] pure_factor_benchmarks error: %s", e)
            checks["pure_factor_benchmarks"] = _check(
                "data/pure_factor_benchmarks.json", "FAIL",
                {"error": type(e).__name__}, f"Benchmark check failed ({type(e).__name__})",
            )

        # 4. 最新 Omni 決策產物：卡片、覆蓋率、引擎健康
        report_path = repo_root / "reports" / "latest_omni_cycle.json"
        cycle_meta: Dict[str, Any] = {}
        if not report_path.exists():
            checks["decision_cycle_report"] = _check(
                "reports/latest_omni_cycle.json", "UNVERIFIED",
                {"exists": False}, "latest decision artifact not found",
            )
        else:
            try:
                with open(report_path, encoding="utf-8") as f:
                    cycle = json.load(f)
                if not isinstance(cycle, dict):
                    raise ValueError("top-level JSON is not an object")
                cards = cycle.get("decision_cards") or []
                coverage = cycle.get("data_coverage")
                health = cycle.get("engine_health") or {}
                failed = health.get("failed_engines") or []
                completeness = health.get("completeness_score")
                cycle_meta = {
                    "as_of_date": cycle.get("as_of_date"),
                    "execution_status": cycle.get("execution_status"),
                    "data_coverage": coverage,
                    "decision_cards": len(cards),
                    "engine_completeness": completeness,
                    "failed_engines": failed,
                }
                if not cards:
                    state, reason = "UNVERIFIED", "no decision cards to verify"
                elif not isinstance(coverage, (int, float)) or not (0.0 < float(coverage) <= 1.0):
                    state, reason = "FAIL", f"invalid data_coverage={coverage!r}"
                elif not all(
                    isinstance(c, dict)
                    and isinstance(c.get("perfect_storm_score"), (int, float))
                    and isinstance(c.get("engine_health_gate"), dict)
                    for c in cards
                ):
                    state, reason = "FAIL", "decision card missing score or engine_health_gate"
                elif failed:
                    state, reason = "FAIL", f"failed engines: {', '.join(map(str, failed))}"
                elif not isinstance(completeness, (int, float)) or float(completeness) < 1.0:
                    state, reason = "FAIL", f"engine completeness={completeness!r}"
                else:
                    state, reason = "PASS", ""
                checks["decision_cycle_report"] = _check(
                    "reports/latest_omni_cycle.json", state, cycle_meta, reason
                )
            except Exception as e:
                logger.warning("[system_diagnostics] decision_cycle_report error: %s", e)
                checks["decision_cycle_report"] = _check(
                    "reports/latest_omni_cycle.json", "UNVERIFIED",
                    {"error": type(e).__name__}, f"Cycle report unreadable ({type(e).__name__})",
                )

        # 5-6. Persisted data-chain / fundamentals reports. Read the artifacts;
        # do not re-probe the databases and create a second freshness truth.
        report_health: Optional[Dict[str, Any]] = None
        try:
            report_health = build_report_health(repo_root)
            daily = report_health["daily_chain"]
            daily_state = (
                "PASS" if daily["status"] == "ok"
                else "UNVERIFIED" if daily["status"] == "unknown"
                else "FAIL"
            )
            checks["daily_data_chain"] = _check(
                "data/daily_chain_report.json", daily_state,
                {
                    "reported_status": daily.get("reported_status"),
                    "target_date": daily.get("target_date"),
                    "expected_tw_date": daily.get("expected_tw_date"),
                    "generated_at": daily.get("generated_at"),
                    "summary": daily.get("summary"),
                    "degraded_domains": daily.get("degraded_domains"),
                    "domains": daily.get("domains"),
                },
                daily.get("reason", ""),
            )

            fund = report_health["fundamentals"]
            fund_state = (
                "PASS" if fund["status"] == "ok"
                else "UNVERIFIED" if fund["status"] == "unknown"
                else "FAIL"
            )
            checks["fundamental_coverage"] = _check(
                "data/fundamentals_status.json", fund_state,
                {
                    "reported_status": fund.get("reported_status"),
                    "generated_at": fund.get("generated_at"),
                    "expected_tw_date": fund.get("expected_tw_date"),
                    "coverage_pct": fund.get("coverage_pct"),
                    "both_covered": fund.get("both_covered"),
                    "universe_size": fund.get("universe_size"),
                    "missing_both": fund.get("missing_both"),
                },
                fund.get("reason", ""),
            )
        except Exception as e:
            logger.error(f"[system_diagnostics] report health 讀取失敗: {e}", exc_info=True)
            for name, probe in (
                ("daily_data_chain", "data/daily_chain_report.json"),
                ("fundamental_coverage", "data/fundamentals_status.json"),
            ):
                checks[name] = _check(
                    probe, "UNVERIFIED", {"error": type(e).__name__}, f"Health probe failed ({type(e).__name__})"
                )

        failures = [name for name, c in checks.items() if c["state"] == "FAIL"]
        unverified = [name for name, c in checks.items() if c["state"] == "UNVERIFIED"]
        if failures:
            compliance_status = "DEGRADED"
        elif unverified:
            compliance_status = "UNVERIFIED"
        else:
            compliance_status = "SCOPED_CHECKS_PASSED"
        degraded_checks = failures + unverified

        cache_stats = ModelCacheRegistry.get().get_all_stats()
        now = time.time()
        uptime_sec = round(now - process_start_time, 1)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        res_payload = {
            "status": "OPERATIONAL",
            "system": "Taiwan Bloomberg Terminal Quant Subsystem",
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "uptime_seconds": uptime_sec,
            "diagnostics_latency_ms": latency_ms,
            "zero_mock_compliance": {
                "status": compliance_status,
                "degraded_checks": degraded_checks,
                "unverified_checks": unverified,
                "policy": "Scoped dataset/decision-artifact probes only; no full-library Zero-Mock certification",
                "scope": {
                    "checked": [
                        "data/institutional.db::taifex_options_daily",
                        "data/institutional.db::market_breadth_daily",
                        "data/pure_factor_benchmarks.json",
                        "reports/latest_omni_cycle.json",
                        "data/daily_chain_report.json",
                        "data/fundamentals_status.json",
                    ],
                    "not_checked": [
                        "all core/api modules",
                        "external live broker fills and exchange feed connectivity",
                        "order execution path and broker fills",
                        "frontend display assumptions",
                    ],
                    "certification": "NONE",
                    "note": "本檢查只證明上述具名資料集/決策產物可用，不代表全庫 Zero-Mock 合規。",
                },
                "checks": checks,
                "taifex_options_oi_available": checks["taifex_options_oi"]["ok"],
                "taifex_options_positive_oi_rows": taifex_oi_pos,
                "taifex_latest_trade_date": latest_options_date or "N/A",
                "market_breadth_available": checks["market_breadth"]["ok"],
                "market_breadth_latest_date": latest_breadth_date or "N/A",
                "pure_factors_benchmarks_available": checks["pure_factor_benchmarks"]["ok"],
                "decision_cycle_verified": checks["decision_cycle_report"]["ok"],
                "daily_data_chain_available": checks["daily_data_chain"]["ok"],
                "fundamentals_complete": checks["fundamental_coverage"]["ok"],
            },
            "data_health": report_health or {
                "status": "unknown",
                "ok": False,
                "degraded": True,
                "reasons": ["REPORT_HEALTH_UNAVAILABLE"],
                "daily_chain": {"status": "unknown", "degraded": True},
                "fundamentals": {"status": "unknown", "degraded": True},
            },
            "model_cache": cache_stats,
            "database_tables": db_metrics,
        }
        cls._DIAG_CACHE["ts"] = now
        cls._DIAG_CACHE["data"] = res_payload

        return res_payload
