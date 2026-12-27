# -*- coding: utf-8 -*-
"""
api/services/report_health_service.py
=====================================
Read the persisted data-chain / fundamentals reports and expose one normalized
health view for the existing API surfaces.

Why this exists
---------------
`core/daily_data_chain.py` writes `data/daily_chain_report.json` with per-domain
latest / expected / coverage / source / error, and `core/fundamental_coverage.py`
writes `data/fundamentals_status.json` with partial coverage and its reasons.
Those artifacts are the source of truth.  The health API must not re-probe the
databases and invent a second freshness truth, and it must not report a missing
or stale report as healthy.

Rules
-----
- A missing / unreadable / malformed report is `unknown`.
- A report whose target is older than the current expected trading day is
  `stale` (for fundamentals, freshness is the report's generation date).
- Per-domain status and the persisted error strings are passed through, never
  recomputed.
- Only fresh `overall_status=ok` / `status=complete` reports are `ok`.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_DAILY_CHAIN_REL = Path("data") / "daily_chain_report.json"
_FUNDAMENTALS_REL = Path("data") / "fundamentals_status.json"

_DAILY_STATUSES = {"ok", "stale", "error"}
_FUNDAMENTAL_STATUSES = {"complete", "partial", "unavailable"}


def _as_date(value: Any) -> Optional[date]:
    """Parse an ISO date/datetime prefix without accepting partial garbage."""
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def current_expected_tw_date() -> str:
    """The expected latest TW daily bar day, from the existing calendar owner."""
    try:
        from core.daily_data_chain import expected_tw_date

        return expected_tw_date()
    except Exception:
        # Keep a deterministic weekday fallback; callers can inject a date.
        d = datetime.now().date()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d.isoformat()


def _unknown(source: str, reason: str, **extra: Any) -> Dict[str, Any]:
    payload = {
        "source": source,
        "status": "unknown",
        "ok": False,
        "degraded": True,
        "reason": reason,
    }
    payload.update(extra)
    return payload


def _read_json(path: Path) -> tuple[Optional[Any], Optional[str]]:
    if not path.exists():
        return None, "REPORT_MISSING"
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f), None
    except Exception as exc:  # malformed JSON must not become healthy
        return None, f"REPORT_UNREADABLE:{type(exc).__name__}:{exc}"


def _domain_reason(domain: Dict[str, Any]) -> str:
    name = str(domain.get("domain") or "unknown")
    status = str(domain.get("status") or "unknown").lower()
    reason = domain.get("error") or domain.get("reason")
    return f"{name}:{reason}" if reason else f"{name}:{status}"


def load_daily_chain_report(
    path: Path,
    *,
    expected_tw_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Normalize `data/daily_chain_report.json` without re-probing domains."""
    source = _DAILY_CHAIN_REL.as_posix()
    expected_day = expected_tw_date or current_expected_tw_date()
    raw, read_error = _read_json(path)
    if read_error:
        return _unknown(source, read_error, expected_tw_date=expected_day)
    if not isinstance(raw, dict):
        return _unknown(source, "REPORT_NOT_OBJECT", expected_tw_date=expected_day)

    overall = str(raw.get("overall_status") or "").lower()
    domains_raw = raw.get("domains")
    if overall not in _DAILY_STATUSES:
        return _unknown(
            source,
            f"INVALID_OVERALL_STATUS:{raw.get('overall_status')!r}",
            expected_tw_date=expected_day,
        )
    if not isinstance(domains_raw, list) or not domains_raw:
        return _unknown(source, "DOMAINS_MISSING", expected_tw_date=expected_day)
    domains = [d for d in domains_raw if isinstance(d, dict)]
    if not domains or len(domains) != len(domains_raw):
        return _unknown(source, "DOMAINS_INVALID", expected_tw_date=expected_day)
    domain_statuses = [str(d.get("status") or "").lower() for d in domains]
    if any(s not in _DAILY_STATUSES for s in domain_statuses):
        return _unknown(source, "DOMAIN_STATUS_INVALID", expected_tw_date=expected_day)

    target_date = raw.get("target_date")
    target = _as_date(target_date)
    expected = _as_date(expected_day)
    stale_reasons: List[str] = []
    if target is None:
        return _unknown(
            source,
            "TARGET_DATE_MISSING",
            expected_tw_date=expected_day,
            overall_status=overall,
            domains=domains,
        )
    if expected is not None and target < expected:
        stale_reasons.append(
            f"REPORT_STALE:target_date={target.isoformat()} < expected={expected.isoformat()}"
        )

    generated_at = raw.get("generated_at")
    generated = _as_date(generated_at)
    if generated is not None and generated < target:
        stale_reasons.append(
            f"REPORT_TIME_INCONSISTENT:generated_at={generated.isoformat()} < target_date={target.isoformat()}"
        )

    degraded_domains = [
        d for d in domains
        if str(d.get("status") or "").lower() != "ok" or d.get("error")
    ]
    reasons: List[str] = list(stale_reasons)
    reasons.extend(_domain_reason(d) for d in degraded_domains)
    if overall == "error":
        reasons.append("DAILY_CHAIN_ERROR")
    elif overall == "stale":
        reasons.append("DAILY_CHAIN_STALE")

    if overall == "error" or "error" in domain_statuses:
        status = "error"
    elif overall == "stale" or "stale" in domain_statuses or stale_reasons:
        status = "stale"
    else:
        status = "ok"

    return {
        "source": source,
        "status": status,
        "ok": status == "ok",
        "degraded": status != "ok",
        "reported_status": overall,
        "generated_at": generated_at,
        "target_date": target_date,
        "expected_tw_date": expected_day,
        "summary": raw.get("summary") if isinstance(raw.get("summary"), dict) else {},
        "degraded_domains": [str(d.get("domain") or "unknown") for d in degraded_domains],
        "domains": domains,
        "reason": "; ".join(dict.fromkeys(reasons)) if reasons else "ALL_DOMAINS_OK",
    }


def load_fundamentals_report(
    path: Path,
    *,
    expected_tw_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Normalize `data/fundamentals_status.json`; preserve partial + reasons."""
    source = _FUNDAMENTALS_REL.as_posix()
    expected_day = expected_tw_date or current_expected_tw_date()
    raw, read_error = _read_json(path)
    if read_error:
        return _unknown(source, read_error, expected_tw_date=expected_day)
    if not isinstance(raw, dict):
        return _unknown(source, "REPORT_NOT_OBJECT", expected_tw_date=expected_day)

    reported = str(raw.get("status") or "").lower()
    if reported not in _FUNDAMENTAL_STATUSES:
        return _unknown(
            source,
            f"INVALID_STATUS:{raw.get('status')!r}",
            expected_tw_date=expected_day,
        )

    generated_at = raw.get("generated_at")
    generated = _as_date(generated_at)
    if generated is None:
        return _unknown(
            source,
            "GENERATED_AT_MISSING",
            expected_tw_date=expected_day,
            reported_status=reported,
        )

    expected = _as_date(expected_day)
    stale = expected is not None and generated < expected
    reason = str(raw.get("reason") or "").strip()
    reasons: List[str] = []
    if stale:
        reasons.append(
            f"REPORT_STALE:generated_at={generated.isoformat()} < expected={expected.isoformat()}"
        )
        status = "stale"
    else:
        status = "ok" if reported == "complete" else reported
    if status != "ok" and reason:
        reasons.append(reason)

    return {
        "source": source,
        "status": status,
        "ok": status == "ok",
        "degraded": status != "ok",
        "reported_status": reported,
        "generated_at": generated_at,
        "expected_tw_date": expected_day,
        "reason": "; ".join(dict.fromkeys(reasons)) if reasons else "COMPLETE",
        "universe": raw.get("universe"),
        "universe_size": raw.get("universe_size"),
        "required_filing_month": raw.get("required_filing_month"),
        "coverage_pct": raw.get("coverage_pct"),
        "roe_covered": raw.get("roe_covered"),
        "fscore_covered": raw.get("fscore_covered"),
        "both_covered": raw.get("both_covered"),
        "missing_both": raw.get("missing_both"),
        "missing_roe": raw.get("missing_roe"),
        "missing_fscore": raw.get("missing_fscore"),
        "sources": raw.get("sources"),
    }


def _check_local_filings(data_dir, report, expected):
    """Verify the issuer set independently of the provider's successful downloads.

    A report can be missing or stale even when fresh local filings exist. Show
    both facts. Local observations can downgrade a healthy report, never heal
    a broken daily pipeline. Keep the original files unchanged.
    """
    from core.fundamental_coverage import compute_status

    roe, score = data_dir / "roe_monthly.json", data_dir / "piotroski_monthly.json"
    if not any(p.exists() for p in (roe, score, data_dir / "name_map.json", data_dir / "tw_cache")):
        return report
    try:
        local = compute_status(roe_path=roe, fs_path=score, as_of=expected, sources={})
    except (OSError, TypeError, ValueError):
        return _unknown(report["source"], "FILING_SCOPE_UNREADABLE", expected_tw_date=expected)
    if not local["universe_size"] and not (roe.exists() or score.exists() or data_dir.joinpath("name_map.json").exists()):
        return report
    verified = dict(report, local_coverage_status=local["status"])
    for field in ("universe", "universe_size", "coverage_pct", "roe_covered", "fscore_covered",
                  "both_covered", "missing_both", "missing_roe", "missing_fscore", "required_filing_month"):
        verified[field] = local[field]
    # The main health payload is polled. Bound the example lists.
    for key in ("missing_roe_codes", "missing_fscore_codes"):
        verified[key] = local[key][:12]
    if local["status"] != "complete":
        count, size = local["both_covered"], local["universe_size"]
        reason = f"FILING_COVERAGE:{count}/{size}"
        if report["ok"]:
            verified.update(status=local["status"], ok=False, degraded=True, reason=reason)
        else:
            verified["reason"] = report["reason"] + "; " + reason
    return verified


def _load_demo_snapshot_meta(root: Path) -> Optional[Dict[str, Any]]:
    """Detect intentional frozen demo snapshot seeded via scripts/seed_demo_snapshot.py."""
    marker = root / "data" / "DEMO_SNAPSHOT.json"
    if not marker.is_file():
        return None
    try:
        raw = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        if raw.get("mode") != "FROZEN_HISTORICAL_DEMO_SNAPSHOT":
            return None
        as_of = str(raw.get("as_of_date") or "").strip()[:10]
        if not as_of:
            dc_path = root / _DAILY_CHAIN_REL
            if dc_path.is_file():
                dc_raw = json.loads(dc_path.read_text(encoding="utf-8"))
                as_of = str(dc_raw.get("target_date") or "").strip()[:10]
        return {
            "is_demo": True,
            "mode": "FROZEN_HISTORICAL_DEMO_SNAPSHOT",
            "as_of_date": as_of or None,
            "scan_date": raw.get("scan_date"),
            "run_id": raw.get("run_id"),
            "source": str(raw.get("source") or "examples/demo_snapshot/"),
            "note": str(raw.get("note") or "Frozen real TWSE historical snapshot for offline demo."),
        }
    except (OSError, ValueError, TypeError) as exc:
        import logging as _logging
        _logging.getLogger(__name__).warning("DEMO_SNAPSHOT.json unreadable (%s): %s", type(exc).__name__, exc)
        return None


def build_report_health(
    repo_root: Optional[Path | str] = None,
    *,
    expected_tw_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Combine both reports into one aggregate used by all health surfaces."""
    root = Path(repo_root) if repo_root is not None else _REPO_ROOT
    live_expected = expected_tw_date or current_expected_tw_date()
    demo_meta = _load_demo_snapshot_meta(root)
    if demo_meta and demo_meta.get("as_of_date") and expected_tw_date is None:
        # 凍結官方示範快照模式：對齊快照基準日核驗內部完整性，並透過 snapshot_mode 誠實揭露非即時實盤
        expected = str(demo_meta["as_of_date"])
        snapshot_mode = {
            **demo_meta,
            "live_expected_tw_date": live_expected,
        }
    else:
        expected = live_expected
        snapshot_mode = {
            "is_demo": False,
            "mode": "LIVE_PRODUCTION",
            "as_of_date": None,
            "live_expected_tw_date": live_expected,
            "source": None,
            "note": None,
        }

    daily = load_daily_chain_report(root / _DAILY_CHAIN_REL, expected_tw_date=expected)
    fundamentals = load_fundamentals_report(
        root / _FUNDAMENTALS_REL, expected_tw_date=expected
    )

    fundamentals = _check_local_filings(root / "data", fundamentals, expected)
    reasons: List[str] = []
    for label, component in (("daily_chain", daily), ("fundamentals", fundamentals)):
        if component.get("degraded"):
            reasons.append(f"{label}:{component.get('reason')}")

    components = (daily, fundamentals)
    if any(c.get("status") == "unknown" for c in components):
        aggregate = "unknown"
    elif all(c.get("status") == "ok" for c in components):
        aggregate = "ok"
    else:
        aggregate = "degraded"

    return {
        "status": aggregate,
        "ok": aggregate == "ok",
        "degraded": aggregate != "ok",
        "stale": any(c.get("status") == "stale" for c in components),
        "expected_tw_date": expected,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "reasons": reasons,
        "snapshot_mode": snapshot_mode,
        "daily_chain": daily,
        "fundamentals": fundamentals,
    }
