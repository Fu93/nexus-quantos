# -*- coding: utf-8 -*-
"""
api/routers/views.py
HTML dashboards, frontend workspaces, and static built asset handlers.
Zero-emoji compliant.
"""
from functools import lru_cache
import logging
from pathlib import Path, PurePosixPath
from threading import Lock
from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse, Response

router = APIRouter(tags=["views"])

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
frontend_dir = REPO_ROOT / "frontend"
dist_dir = frontend_dir / "dist"
reports_dir = REPO_ROOT / "reports"

_ASSET_MIME = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".woff2": "font/woff2",
    ".map": "application/json",
}


_STATIC_ALLOWLIST_FILES = frozenset({"shared.css", "terminal_fdc3.js", "terminal_locale.js", "terminal_panels.js", "terminal_volume.js", "terminal_depth.js", "terminal_execution.js", "terminal_receipts.js", "terminal_options.js", "terminal_options.css",
                                      "terminal_macro.js", "terminal_macro.css",
                                      "terminal_desk.js", "terminal_desk.css",
                                      "terminal_cb.js", "terminal_cb.css",
                                      "terminal_attribution.js", "terminal_attribution.css",
                                      "terminal_quality.js", "terminal_risk.js", "terminal_risk.css"})


@router.get("/static/{file_path:path}")
def serve_static_asset(file_path: str):
    """僅開放白名單中的終端靜態資源，限制在前端目錄內。"""
    clean_rel = file_path.lstrip("/").replace("\\", "/")
    rel_parts = PurePosixPath(clean_rel).parts
    if not rel_parts or any(part in ("..", ".", "") or ":" in part for part in rel_parts):
        return Response("Forbidden", status_code=403)
    fe_root = frontend_dir.resolve()
    if clean_rel in _STATIC_ALLOWLIST_FILES:
        target = (fe_root / clean_rel).resolve()
        if not target.is_relative_to(fe_root):
            return Response("Forbidden", status_code=403)
    elif rel_parts[0] == "vendor" and len(rel_parts) >= 2:
        vendor_root = (frontend_dir / "vendor").resolve()
        target = (fe_root / clean_rel).resolve()
        if not target.is_relative_to(vendor_root):
            return Response("Forbidden", status_code=403)
    else:
        return Response("Not Found", status_code=404)
    if not target.is_file():
        return Response("Not Found", status_code=404)
    media_type = _ASSET_MIME.get(target.suffix.lower(), "application/octet-stream")
    return Response(content=target.read_bytes(), media_type=media_type)


@router.get("/assets/{file_path:path}")
def serve_asset(file_path: str):
    clean_rel = file_path.lstrip("/").replace("\\", "/")
    rel_parts = PurePosixPath(clean_rel).parts
    if not rel_parts or any(part in ("..", ".", "") or ":" in part for part in rel_parts):
        return Response("Forbidden", status_code=403)
    asset_dir = dist_dir / "assets"
    if not asset_dir.is_dir():
        return Response("Not Found", status_code=404)
    asset_root = asset_dir.resolve()
    target = (asset_root / clean_rel).resolve()
    if not target.is_relative_to(asset_root):
        return Response("Forbidden", status_code=403)
    if not target.is_file():
        return Response("Not Found", status_code=404)
    content = target.read_bytes()
    media_type = _ASSET_MIME.get(target.suffix.lower(), "application/octet-stream")
    return Response(content=content, media_type=media_type)


_review_lock = Lock()


@lru_cache(maxsize=1)
def _demo_review(session):
    from tools.build_decision_dashboard import historical_review

    return historical_review(session)


@router.get("/decision")
def serve_decision_dashboard(lang: str = "zh-TW", summary: bool = False):
    """Use an HTML report only when it corresponds to the current scan."""
    from core.card_publication import CardSnapshot, DASHBOARD, SOURCE, scan_summary
    from core.paths import FROZEN_DEMO

    headers = {"Cache-Control": "no-store"}
    lang = "en" if lang == "en" else "zh-TW"
    if FROZEN_DEMO and not (reports_dir / SOURCE).exists():
        from core.decision_policy import last_closed_session
        try:
            with _review_lock:
                review = _demo_review(last_closed_session())
            return HTMLResponse(review, headers=headers)
        except (ValueError, OSError, RuntimeError, TypeError, LookupError) as exc:
            logging.getLogger(__name__).warning("DEMO_REVIEW_UNAVAILABLE %s", type(exc).__name__)
            return HTMLResponse(scan_summary([], lang=lang, missing=True), headers=headers)
    try:
        snapshot = CardSnapshot.read(reports_dir)
        cards = snapshot.cards
        page = snapshot.derived(DASHBOARD) if cards else None
        if page and not summary:
            return HTMLResponse(page, headers=headers)
    except (ValueError, OSError):
        return HTMLResponse(scan_summary([], lang=lang, missing=True), headers=headers)
    return HTMLResponse(scan_summary(cards, lang=lang, review=snapshot.review(),
                                     chart_available=bool(page)), headers=headers)


@router.get("/market")
def serve_market_board():
    return HTMLResponse((frontend_dir / "market.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store"})


@router.get("/terminal")
def serve_terminal_workspace():
    """服務台灣彭博終端工作台 (frontend/terminal.html)"""
    terminal_file = frontend_dir / "terminal.html"
    if terminal_file.exists():
        content = terminal_file.read_text(encoding="utf-8")
        return HTMLResponse(content=content)
    return serve_decision_dashboard()


@router.get("/terminal/popout")
def serve_terminal_popout():
    """服務台灣彭博終端獨立多螢幕彈出視窗 (Multi-Monitor Satellite Window)"""
    terminal_file = frontend_dir / "terminal.html"
    if terminal_file.exists():
        content = terminal_file.read_text(encoding="utf-8")
        return HTMLResponse(content=content)
    return serve_terminal_workspace()


@router.get("/")
def serve_index(lang: str = "zh-TW", symbol: str | None = None):
    from core.paths import FROZEN_DEMO

    candidate = dist_dir / "index.html"
    if not candidate.is_file():
        if FROZEN_DEMO:
            # The chart, historical review and paper ticket need no Node.js build.
            from urllib.parse import urlencode
            params = {"lang": "en" if lang == "en" else "zh-TW"}
            if symbol is not None:
                params["symbol"] = symbol
            return RedirectResponse(f"/decision?{urlencode(params)}", headers={"Cache-Control": "no-store"})
        candidate = frontend_dir / "index.html"
    if candidate.is_file():
        return HTMLResponse(content=candidate.read_text(encoding="utf-8"))
    return HTMLResponse("Frontend not found.", status_code=503)


# HTML5 History API: 支援 React 前端客戶端子路由，防止 F5 重新整理或書籤 404
SPA_ROUTES = [
    "/signals",
    "/charts",
    "/research",
    "/ops",
    "/performance",
    "/strat-health",
    "/execution",
    "/command",
    "/walkforward",
    "/factors",
]

for route_path in SPA_ROUTES:
    router.add_api_route(
        route_path,
        serve_index,
        methods=["GET"],
        response_class=HTMLResponse,
        include_in_schema=False,
    )
