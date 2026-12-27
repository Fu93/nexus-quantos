"""Pack one reviewed portfolio into a self-contained, read-only HTML document."""
from __future__ import annotations

import json
from pathlib import Path
import re

from core.atomic_storage import atomic_write

ROOT = Path(__file__).with_name("portfolio_report")
MARKER = b"<!doctype html>\n<!-- QuantOS portfolio review 1 -->\n"


def generate(data: dict):
    if (data.get("status") != "OK" or not data.get("holdings")
            or len(data.get("series", [])) != data["sessions"] + 1
            or data["series"][0]["date"] != data["start"] or data["series"][-1]["date"] != data["end"]):
        raise ValueError("INCOMPLETE_PORTFOLIO_REVIEW")
    payload = json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    parts = {
        "data": payload.translate({ord(x): f"\\u{ord(x):04x}" for x in "<>&\u2028\u2029"}),
        "css": (ROOT / "portfolio.css").read_text(encoding="utf-8"),
        "js": (ROOT / "portfolio.js").read_text(encoding="utf-8"),
    }
    template = (ROOT / "document.html").read_text(encoding="utf-8")
    return re.sub(r"@@([a-z]+)@@", lambda match: parts[match[1]], template)


def export(data: dict, destination):
    path = Path(destination)
    if path.suffix.lower() != ".html" or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("INVALID_REPORT_PATH")
    if path.exists():
        with path.open("rb") as handle:
            if handle.read(len(MARKER)) != MARKER:
                raise ValueError("REFUSING_TO_OVERWRITE_UNRELATED_FILE")
    atomic_write(path, generate(data).encode("utf-8"))
