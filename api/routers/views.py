# -*- coding: utf-8 -*-
"""
api/routers/views.py
HTML dashboards, frontend workspaces, and static built asset handlers.
Zero-emoji compliant.
"""
from pathlib import Path, PurePosixPath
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


_STATIC_ALLOWLIST_FILES = frozenset({"shared.css", "terminal_fdc3.js", "terminal_locale.js", "terminal_volume.js", "terminal_depth.js", "terminal_execution.js"})


@router.get("/static/{file_path:path}")
def serve_static_asset(file_path: str):
    """白名單靜態資源服務：僅開放終端所需資產 (shared.css, terminal_fdc3.js, terminal_locale.js, terminal_volume.js, terminal_depth.js, terminal_execution.js, vendor/*)，嚴格防止路徑遍歷。"""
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


def _scan_summary(rows, *, lang, missing=False):
    """A ready-to-read view while chart rendering is pending or unavailable."""
    from html import escape
    import math
    import re

    en = lang == "en"
    title = "Scan results" if en else "掃描結果"
    if missing:
        status = "No verified scan is available." if en else "目前沒有可核對的掃描結果。"
    elif not rows:
        status = "No candidates passed the latest scan." if en else "本次掃描沒有符合條件的標的。"
    else:
        status = ("Showing the latest scan. The matching chart report is unavailable." if en else
                  "以下為本輪掃描結果。對應的圖表報告尚未就緒。")
    columns = ["Symbol", "Session", "Close", "Status"] if en else ["標的", "資料日期", "收盤價", "狀態"]
    table = ""
    if rows:
        table = "<table><thead><tr>" + "".join(f"<th>{x}</th>" for x in columns) + "</tr></thead><tbody>"
        for row in rows:
            code = str(row.get("code") or "")
            name = escape(str(row.get("name") or ""))
            label = escape(code)
            if re.fullmatch(r"[0-9]{4,6}[A-Z]?", code):
                label = f'<a href="/terminal?symbol={code}&amp;lang={lang}">{label}</a>'
            day = escape(str(row.get("data_date") or "—"))
            state = escape(str(row.get("track_type") or "—"))
            p = row.get("close")
            close = f"{p:,.2f}" if type(p) in (int, float) and 0 < p < 10**15 and math.isfinite(p) else "—"
            table += (f"<tr><td>{label} <small>{name}</small></td><td>{day}</td>"
                      f"<td>{close}</td><td>{state}</td></tr>")
        table += "</tbody></table>"
    home = "Overview" if en else "戰情總覽"
    desk = "Research terminal" if en else "研究終端"
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Nexus QuantOS</title>
<style>
body {{margin:0;background:#080f19;color:#eef4fb;font:16px/1.6 system-ui,sans-serif}}
main {{max-width:900px;margin:5vw auto;padding:24px}} nav {{display:flex;flex-wrap:wrap;gap:20px}}
a {{color:#85e1ec;text-underline-offset:4px}} h1 {{font-size:clamp(28px,4vw,40px);margin:36px 0 6px}}
p,small {{color:#bbcede}} small {{display:block}} section {{overflow:auto}}
table {{width:100%;font-variant-numeric:tabular-nums;border-collapse:collapse}}
th,td {{text-align:left;vertical-align:top;padding:14px 10px;white-space:nowrap;border-bottom:1px solid #293d52}}
th {{color:#f9c577;background:#102036;font-size:14px}} td:nth-child(3),th:nth-child(3) {{text-align:right}}
</style></head><body><main><nav><strong>Nexus QuantOS</strong><a href="/?lang={lang}">{home}</a>
<a href="/terminal?lang={lang}">{desk}</a></nav><h1>{title}</h1><p>{status}</p>
<section tabindex="0" aria-label="{title}">{table}</section></main></body></html>"""


@router.get("/decision")
def serve_decision_dashboard(lang: str = "zh-TW"):
    """Use an HTML report only when it corresponds to the current scan."""
    from core.card_publication import CardSnapshot, DASHBOARD

    headers = {"Cache-Control": "no-store"}
    lang = "en" if lang == "en" else "zh-TW"
    try:
        snapshot = CardSnapshot.read(reports_dir)
        cards = snapshot.cards
        page = snapshot.derived(DASHBOARD) if cards else None
        if page:
            return HTMLResponse(page, headers=headers)
    except (ValueError, OSError):
        return HTMLResponse(_scan_summary([], lang=lang, missing=True), headers=headers)
    return HTMLResponse(_scan_summary(cards, lang=lang), headers=headers)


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
