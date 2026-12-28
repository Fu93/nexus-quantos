"""Immutable chart pairs. A reader can pin the files it inspected in metadata."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

from core.market_time import market_now

_NAME = re.compile(r"[0-9a-f]{32}")
_MAX_AGE = 300


def source_revision(root: Path, code: str) -> str:
    """Bound reuse by the Taipei session and the local input files.

    Include WALs because the latest database update need not have checkpointed.
    """
    today = market_now()
    parts = [today.date().isoformat(), today.hour >= 14, os.environ.get("QUANTOS_FROZEN_DEMO")]
    symbol = code.split(".")[0]
    files = [
        f"price_cache/{symbol}.csv", "price_cache/TAIEX.csv",
        f"data/tw_cache/{symbol}_TW.json", f"data/tw_cache/{symbol}_TWO.json",
        "data/tw_cache/TWII_index.json", "data/monthly_revenue.json", "data/DEMO_SNAPSHOT.json",
        "config/trading_calendar.json", "config/security_master_instruments.json",
        "core/chart_engine.py", "core/chart_observations.py", "core/unified_engine.py",
        "core/anchored_vwap_engine.py", "core/institutional_flows.py",
        "core/indicators.py", "pipelines/harmonic.py", "pipelines/patterns.py",
        "frontend/vendor/lightweight-charts.standalone.production.js",
    ]
    for name in ("institutional", "market_data"):
        files.extend((f"data/{name}.db", f"data/{name}.db-wal"))
    for name in files:
        try:
            item = (root / name).stat()
        except FileNotFoundError:
            continue
        # Read-only SQLite connections can recreate an empty WAL on every open.
        # Its inode is not a revision. A nonempty WAL or its removal still is.
        if not (name.endswith("-wal") and item.st_size == 0):
            parts.append((name, item.st_size, item.st_mtime_ns, item.st_ino))
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class Publication:
    folder: Path
    png: Path
    html: Path

    @property
    def generation(self):
        return self.folder.name


class ChartCache:
    """Call under the chart renderer's process lock. Rename one whole directory."""

    def __init__(self, root, code, days, dark, lang):
        if (not re.fullmatch(r"[A-Za-z0-9^_-]{1,24}(?:\.TWO?)?", code) or lang not in ("en", "zh-TW")
                or type(days) is not int or not 30 <= days <= 500):
            raise ValueError("Invalid chart identity")
        self.root = Path(root)
        self.code = code
        self.days = days
        self.dark = bool(dark)
        self.lang = lang
        self.base = self.root / "reports" / "charts" / ".quantos-pairs"
        if any(path.is_symlink() for path in (self.base, self.base.parent, self.base.parent.parent)):
            raise ValueError("Chart cache requires an ordinary directory")
        self.base.mkdir(parents=True, exist_ok=True)
        self.stem = f"{code}_{days}d_{lang}_{'dark' if dark else 'light'}"

    def pair(self, folder):
        return Publication(folder, folder / (self.stem + ".png"), folder / (self.stem + ".html"))

    def _valid(self, pair, revision=None):
        receipt = pair.folder / "receipt.json"
        try:
            if pair.folder.is_symlink() or any(p.is_symlink() or not p.is_file() for p in (receipt, pair.png, pair.html)):
                return False
            meta = json.loads(receipt.read_bytes())
            if not isinstance(meta, dict) or meta.get("stem") != self.stem:
                return False
            if revision is not None and (
                meta.get("revision") != revision or not 0 <= time.time() - receipt.stat().st_mtime < _MAX_AGE
            ):
                return False
            return meta.get("png") == _digest(pair.png) and meta.get("html") == _digest(pair.html)
        except (ValueError, OSError):
            return False

    def _existing(self):
        folders = []
        for path in self.base.iterdir():
            if _NAME.fullmatch(path.name) and not path.is_symlink() and path.is_dir():
                try:
                    folders.append((path.stat().st_mtime_ns, path.name))
                except FileNotFoundError:
                    continue
        return [self.base / name for _, name in sorted(folders, reverse=True)]

    def lookup(self, generation=None):
        if generation is not None:
            if not _NAME.fullmatch(generation):
                return None
            pair = self.pair(self.base / generation)
            return pair if self._valid(pair) else None
        revision = source_revision(self.root, self.code)
        for folder in self._existing():
            pair = self.pair(folder)
            if not (pair.png.is_file() or pair.html.is_file()):
                try:
                    receipt = folder / "receipt.json"
                    if receipt.is_symlink() or not receipt.is_file():
                        continue
                    info = json.loads(receipt.read_bytes())
                except (OSError, ValueError):
                    continue
                if not isinstance(info, dict) or info.get("stem") != self.stem:
                    continue
            # Never fall back to a superseded revision after a failed integrity check.
            return pair if self._valid(pair, revision) else None
        return None

    def render(self, renderer, validate_png):
        revision = source_revision(self.root, self.code)
        with tempfile.TemporaryDirectory(dir=self.base, prefix=".staging-") as temp:
            folder = Path(temp) / "pair"
            folder.mkdir()
            staged = self.pair(folder)
            generated = renderer(output_dir=str(folder)).generate_chart(
                self.code, days=self.days, dark=self.dark, lang=self.lang,
                output_filename=staged.png.name, html_filename=staged.html.name,
            )
            if not generated or Path(generated) != staged.png:
                return None
            if any(p.is_symlink() or not p.is_file() for p in (staged.png, staged.html)):
                return None
            body = staged.html.read_text(encoding="utf-8")
            if ("LightweightCharts.createChart" not in body or "</html>" not in body
                    or '<script src="http' in body or not validate_png(staged.png, self.dark)):
                return None
            meta = {"stem": self.stem, "revision": revision, "png": _digest(staged.png), "html": _digest(staged.html)}
            (folder / "receipt.json").write_text(json.dumps(meta), encoding="utf-8")
            published = self.pair(self.base / uuid.uuid4().hex)
            folder.rename(published.folder)
        self._prune()
        return published

    def _prune(self, keep=40):
        """Remove only complete cache entries with the exact set of owned files."""
        try:
            obsolete = self._existing()[keep:]
        except OSError:
            return
        for folder in obsolete:
            try:
                receipt = folder / "receipt.json"
                if not receipt.is_file() or receipt.is_symlink():
                    continue
                entry = json.loads(receipt.read_bytes())
                if (not isinstance(entry, dict) or not isinstance(entry.get("stem"), str)
                        or set(entry) != {"stem", "revision", "html", "png"}):
                    continue
                stem = entry["stem"]
                files = list(folder.iterdir())
                if ({p.name for p in files} != {"receipt.json", stem + ".png", stem + ".html"}
                        or any(p.is_symlink() or not p.is_file() for p in files)):
                    continue
                if not all(_digest(folder / f"{stem}.{ext}") == entry[ext] for ext in ("png", "html")):
                    continue
                for path in files:
                    path.unlink()
                folder.rmdir()
            except (OSError, ValueError):
                # A damaged or concurrently removed entry must not block cleanup.
                continue
