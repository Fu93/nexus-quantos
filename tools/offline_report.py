"""Pack trusted local assets with escaped observations and protect existing files."""
from __future__ import annotations

import json
from pathlib import Path
import re

from core.atomic_storage import atomic_write


def render(root: Path, name: str, data: dict):
    payload = json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    parts = {
        "data": payload.translate({ord(x): f"\\u{ord(x):04x}" for x in "<>&\u2028\u2029"}),
        "css": (root / f"{name}.css").read_text(encoding="utf-8"),
        "js": (root / f"{name}.js").read_text(encoding="utf-8"),
    }
    template = (root / "document.html").read_text(encoding="utf-8")
    return re.sub(r"@@([a-z]+)@@", lambda match: parts[match[1]], template)


def publish(destination, marker: bytes, html: str):
    path = Path(destination)
    if path.suffix.lower() != ".html" or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("INVALID_REPORT_PATH")
    if path.exists():
        with path.open("rb") as handle:
            if handle.read(len(marker)) != marker:
                raise ValueError("REFUSING_TO_OVERWRITE_UNRELATED_FILE")
    content = html.encode("utf-8")
    if not content.startswith(marker):
        raise ValueError("INVALID_REPORT_TEMPLATE")
    atomic_write(path, content)
