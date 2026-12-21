# -*- coding: utf-8 -*-
"""
api/routers/views.py
HTML dashboards, frontend workspaces, and static built asset handlers.
Zero-emoji compliant.
"""
from pathlib import Path
from fastapi import APIRouter
from fastapi.responses import HTMLResponse, Response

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


@router.get("/assets/{file_path:path}")
def serve_asset(file_path: str):
    asset_dir = dist_dir / "assets"
    if not asset_dir.is_dir():
        return Response("Not Found", status_code=404)
    target = (asset_dir / file_path).resolve()
    if not str(target).startswith(str(asset_dir.resolve())):
        return Response("Forbidden", status_code=403)
    if not target.is_file():
        return Response("Not Found", status_code=404)
    content = target.read_bytes()
    media_type = _ASSET_MIME.get(target.suffix.lower(), "application/octet-stream")
    return Response(content=content, media_type=media_type)


@router.get("/vip")
def serve_vip_dashboard():
    vip_file = frontend_dir / "vip.html"
    if vip_file.exists():
        content = vip_file.read_text(encoding="utf-8")
        return HTMLResponse(content=content)
    return {"message": "VIP Dashboard not found."}


@router.get("/decision")
def serve_decision_dashboard():
    """服務 2K 機構級決策大屏 (reports/decision_dashboard.html)。"""
    dashboard_file = reports_dir / "decision_dashboard.html"
    if dashboard_file.exists():
        content = dashboard_file.read_text(encoding="utf-8")
        return HTMLResponse(content=content)

    try:
        from tools.build_decision_dashboard import main as build_main
        build_main()
        if dashboard_file.exists():
            content = dashboard_file.read_text(encoding="utf-8")
            return HTMLResponse(content=content)
    except Exception:
        pass

    return HTMLResponse(
        "<!DOCTYPE html><html><head><meta charset='utf-8'><title>決策終端</title></head>"
        "<body style='background:#0d1117;color:#c9d1d9;font-family:sans-serif;padding:50px;text-align:center;'>"
        "<h2>[系統通知] 決策終端尚未編譯</h2>"
        "<p style='color:#8b949e;'>目前尚未產出 reports/decision_dashboard.html。<br>請先執行市場掃描 (python main.py scan) 或執行 python tools/build_decision_dashboard.py。</p>"
        "<p style='margin-top:24px;'><a href='/' style='color:#58a6ff;text-decoration:none;'>[台股中控台]</a> &nbsp;|&nbsp; "
        "<a href='/vip' style='color:#bc8cff;text-decoration:none;'>[VIP 跨資產艙]</a></p>"
        "</body></html>"
    )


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
def serve_index():
    for candidate in (dist_dir / "index.html", frontend_dir / "index.html"):
        if candidate.exists():
            content = candidate.read_text(encoding="utf-8")
            return HTMLResponse(content=content)
    return {"message": "Frontend not found."}


# HTML5 History API: 支援 React 前端客戶端子路由，防止 F5 重新整理或書籤 404
SPA_ROUTES = [
    "/signals",
    "/charts",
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
