"""Keep the scan, enriched cards and HTML on a single observation.

The raw list is authoritative, including a completed scan with zero rows.
Publish individual files by rename and the three content digests last.
Readers can always fall back to the raw observations while charts compile.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

SOURCE = "latest_cards.json"
ENRICHED = "latest_enriched_cards.json"
DASHBOARD = "decision_dashboard.html"
MANIFEST = "decision_snapshot.json"

logger = logging.getLogger("twquant.api.cards")


def _atomic(path: Path, content: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False)
    name = Path(stream.name)
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def _encode(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def _reject_constant(value):
    raise ValueError(f"Non-finite JSON number {value}")


def _cards(payload: bytes) -> list[dict]:
    values = json.loads(payload, parse_constant=_reject_constant)
    if not isinstance(values, list) or not all(
            isinstance(v, dict) and re.fullmatch(r"[0-9]{4,6}[A-Z]?", str(v.get("code", "")))
            for v in values):
        raise ValueError("Invalid card list")
    if len({str(row["code"]) for row in values}) != len(values):
        raise ValueError("Duplicate stock code in card list")
    # JSON exponents such as 1e400 also decode to infinity.
    json.dumps(values, allow_nan=False)
    return values


def _digest(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


@dataclass(frozen=True)
class CardSnapshot:
    directory: Path
    source: bytes

    @property
    def cards(self) -> list[dict]:
        # Give each consumer its own copy. Enrichment adds derived fields.
        return _cards(self.source)

    @classmethod
    def publish(cls, directory, cards) -> CardSnapshot:
        snapshot = cls(Path(directory), _encode(cards))
        _cards(snapshot.source)
        _atomic(snapshot.directory / SOURCE, snapshot.source)
        return snapshot

    @classmethod
    def read(cls, directory) -> CardSnapshot:
        directory = Path(directory)
        return cls(directory, (directory / SOURCE).read_bytes())

    def _current(self) -> bool:
        try:
            return self.source == (self.directory / SOURCE).read_bytes()
        except FileNotFoundError:
            return False

    def write_views(self, enriched: list[dict], html: str):
        """Commit both derived outputs together. Reject partial and mixed card sets."""
        compact = [{**item, "chart_png_b64": "", "chart_png_b64_dark": ""} for item in enriched]
        summary = _encode(compact)
        raw = self.cards
        parsed = _cards(summary)
        if not raw or len(parsed) != len(raw) or not html.strip():
            raise ValueError("INCOMPLETE_CARD_RENDER")
        for item, extra in zip(raw, parsed, strict=True):
            for key in ("code", "board", "data_date", "close", "alpha_score", "track_type"):
                if item.get(key) is not None and item[key] != extra.get(key):
                    raise ValueError(f"CARD_MISMATCH: {key}")
            original = item.get("decision_card") or {}
            after = extra.get("decision_card") or {}
            for key in ("direction", "entry_range", "stop_loss", "take_profit", "confidence", "price",
                        "staged_entry", "staged_ladder", "staged_exit"):
                if original.get(key) != after.get(key):
                    raise ValueError(f"CARD_MISMATCH: {key}")
            for key in ("execution_masked", "plan_status", "data_date", "plan"):
                if (original.get("raw_data") or {}).get(key) != (after.get("raw_data") or {}).get(key):
                    raise ValueError(f"CARD_MISMATCH: {key}")
        page = html.encode("utf-8")
        if not self._current():
            raise ValueError("CARD_SNAPSHOT_SUPERSEDED")
        _atomic(self.directory / ENRICHED, summary)
        _atomic(self.directory / DASHBOARD, page)
        if not self._current():
            raise ValueError("CARD_SNAPSHOT_SUPERSEDED")
        _atomic(self.directory / MANIFEST, _encode({
            SOURCE: _digest(self.source), ENRICHED: _digest(summary), DASHBOARD: _digest(page),
        }))

    def derived(self, filename: str, payload: bytes | None = None) -> bytes | None:
        if filename not in (ENRICHED, DASHBOARD):
            raise ValueError("Unknown dashboard artifact")
        try:
            index = json.loads((self.directory / MANIFEST).read_bytes())
            if not isinstance(index, dict) or index.get(SOURCE) != _digest(self.source):
                return None
            if payload is None:
                payload = (self.directory / filename).read_bytes()
            if index.get(filename) == _digest(payload) and self._current():
                return payload
        except FileNotFoundError:
            return None
        except (ValueError, OSError) as error:
            logger.warning("讀取 %s 失敗 (%s)", filename, type(error).__name__)
        return None


def terminal_cards(directory) -> list[dict]:
    """Use a matching, fully written enhancement only when there are source rows."""
    directory = Path(directory)
    try:
        payload = (directory / ENRICHED).read_bytes()
        details = _cards(payload)
    except FileNotFoundError:
        details = None
    except (OSError, ValueError) as error:
        logger.warning("讀取 %s 失敗 (%s)", ENRICHED, type(error).__name__)
        details = None

    try:
        snapshot = CardSnapshot.read(directory)
        raw = snapshot.cards
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        logger.warning("讀取 %s 失敗 (%s)", SOURCE, type(error).__name__)
        return []
    if raw and details and snapshot.derived(ENRICHED, payload) is not None:
        return details
    return raw
