# -*- coding: utf-8 -*-
"""
core/oms/event_log.py
================================================================================
Deterministic Append-Only SHA-256 Hash-Chained OMS Audit Journal
--------------------------------------------------------------------------------
Provides tamper-evident regulatory audit trail (MiFID II / institutional desk
standard) for every OMS order fill, rejection, cancellation, forced margin
liquidation, and ledger state reset. Every entry hashes
`prev_hash + canonical_json(payload)` so any post-hoc alteration, deletion, or
restart splice immediately breaks `verify_chain()` / `verify_file()`.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class OMSJournalEntry:
    seq: int
    timestamp_utc: str
    event_type: str  # ORDER_FILLED | ORDER_REJECTED | ORDER_CANCELLED | FORCED_LIQUIDATION | STATE_RESET
    order_id: str
    symbol: str
    action: str
    quantity: int
    price: float
    cash_after: float
    realized_pnl_after: float
    deficit_after: float
    reason: str
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _safe_float(val: Any, ndigits: int = 6) -> float:
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(fv):
        return 0.0
    return round(fv, ndigits)


def _entry_body(e: OMSJournalEntry) -> Dict[str, Any]:
    return {
        "seq": e.seq,
        "timestamp_utc": e.timestamp_utc,
        "event_type": e.event_type,
        "order_id": e.order_id,
        "symbol": e.symbol,
        "action": e.action,
        "quantity": e.quantity,
        "price": e.price,
        "cash_after": e.cash_after,
        "realized_pnl_after": e.realized_pnl_after,
        "deficit_after": e.deficit_after,
        "reason": e.reason,
    }


def _canonical_digest(prev_hash: str, body: Dict[str, Any]) -> str:
    canonical = json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )
    return hashlib.sha256(f"{prev_hash}|{canonical}".encode("utf-8")).hexdigest()


def _verify_entries(entries: List[OMSJournalEntry], require_genesis: bool = False) -> Tuple[bool, str]:
    if not entries:
        return True, "EMPTY_CHAIN_VALID"
    if require_genesis and entries[0].seq != 1:
        return False, f"GENESIS_SEQ_INVALID at seq={entries[0].seq}"
    expected_prev = GENESIS_HASH if (require_genesis or entries[0].seq == 1) else entries[0].prev_hash
    for idx, e in enumerate(entries):
        if e.prev_hash != expected_prev:
            return False, f"CHAIN_LINK_BROKEN at seq={e.seq}"
        if idx > 0 and e.seq != entries[idx - 1].seq + 1:
            return False, f"SEQ_GAP at seq={e.seq}"
        recomputed = _canonical_digest(e.prev_hash, _entry_body(e))
        if recomputed != e.entry_hash:
            return False, f"HASH_MISMATCH at seq={e.seq}"
        expected_prev = e.entry_hash
    return True, f"VERIFIED_{len(entries)}_EVENTS"


def _parse_jsonl_entries(path: Path) -> List[OMSJournalEntry]:
    entries: List[OMSJournalEntry] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                entries.append(
                    OMSJournalEntry(
                        seq=int(d["seq"]),
                        timestamp_utc=str(d["timestamp_utc"]),
                        event_type=str(d["event_type"]),
                        order_id=str(d["order_id"]),
                        symbol=str(d["symbol"]),
                        action=str(d["action"]),
                        quantity=int(d["quantity"]),
                        price=float(d["price"]),
                        cash_after=float(d["cash_after"]),
                        realized_pnl_after=float(d["realized_pnl_after"]),
                        deficit_after=float(d["deficit_after"]),
                        reason=str(d["reason"]),
                        prev_hash=str(d["prev_hash"]),
                        entry_hash=str(d["entry_hash"]),
                    )
                )
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(f"Corrupt journal entry at {path}:{line_no}: {exc}") from exc
    return entries


class OMSEventJournal:
    """Thread-safe in-memory (optionally JSONL-backed with safe reload) hash-chained OMS audit ledger."""

    def __init__(self, max_entries: int = 10_000, persist_path: Optional[Path] = None) -> None:
        self._entries: List[OMSJournalEntry] = []
        self._last_hash: str = GENESIS_HASH
        self._seq: int = 0
        self._max_entries = max(100, int(max_entries))
        self._persist_path = Path(persist_path) if persist_path is not None else None
        self._lock = threading.Lock()
        if self._persist_path is not None and self._persist_path.is_file():
            self._reload_from_disk()

    def _reload_from_disk(self) -> None:
        assert self._persist_path is not None
        loaded = _parse_jsonl_entries(self._persist_path)
        if not loaded:
            return
        ok, verdict = _verify_entries(loaded, require_genesis=True)
        if not ok:
            raise ValueError(f"Persisted OMS journal failed integrity verification ({self._persist_path}): {verdict}")
        self._seq = loaded[-1].seq
        self._last_hash = loaded[-1].entry_hash
        self._entries = loaded[-self._max_entries :]

    @classmethod
    def verify_file(cls, path: Path) -> Tuple[bool, str]:
        """Verify an entire persisted JSONL journal file from genesis without mutating state."""
        p = Path(path)
        if not p.is_file():
            return False, f"FILE_NOT_FOUND: {p}"
        try:
            entries = _parse_jsonl_entries(p)
        except ValueError as exc:
            return False, f"PARSE_ERROR: {exc}"
        return _verify_entries(entries, require_genesis=True)

    def append(
        self,
        *,
        event_type: str,
        order_id: str,
        symbol: str,
        action: str,
        quantity: int,
        price: float,
        cash_after: float,
        realized_pnl_after: float,
        deficit_after: float = 0.0,
        reason: str = "",
    ) -> OMSJournalEntry:
        with self._lock:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            body = {
                "seq": self._seq + 1,
                "timestamp_utc": ts,
                "event_type": str(event_type),
                "order_id": str(order_id),
                "symbol": str(symbol),
                "action": str(action),
                "quantity": int(quantity),
                "price": _safe_float(price, 6),
                "cash_after": _safe_float(cash_after, 4),
                "realized_pnl_after": _safe_float(realized_pnl_after, 4),
                "deficit_after": _safe_float(deficit_after, 4),
                "reason": str(reason or ""),
            }
            prev = self._last_hash
            eh = _canonical_digest(prev, body)
            entry = OMSJournalEntry(prev_hash=prev, entry_hash=eh, **body)
            if self._persist_path is not None:
                self._persist_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._persist_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry.to_dict(), ensure_ascii=True, allow_nan=False) + "\n")
            # A failed append must leave the last published event intact.
            self._seq = entry.seq
            self._last_hash = eh
            self._entries.append(entry)
            if len(self._entries) > self._max_entries:
                self._entries.pop(0)
            return entry

    def verify_chain(self) -> Tuple[bool, str]:
        """Recompute every SHA-256 link in the retained journal; detect any tampering or gap."""
        with self._lock:
            return _verify_entries(self._entries, require_genesis=False)

    def summary(self, limit: int = 25) -> Dict[str, Any]:
        valid, verdict = self.verify_chain()
        with self._lock:
            fills = sum(1 for e in self._entries if e.event_type == "ORDER_FILLED")
            rejects = sum(1 for e in self._entries if e.event_type == "ORDER_REJECTED")
            cancels = sum(1 for e in self._entries if e.event_type == "ORDER_CANCELLED")
            liqs = sum(1 for e in self._entries if e.event_type == "FORCED_LIQUIDATION")
            recent = [e.to_dict() for e in self._entries[-max(1, int(limit)) :]]
            return {
                "chain_valid": valid,
                "verdict": verdict,
                "total_events": self._seq,
                "retained_events": len(self._entries),
                "fills": fills,
                "rejections": rejects,
                "cancellations": cancels,
                "forced_liquidations": liqs,
                "persisted": self._persist_path is not None,
                "head_hash": self._last_hash,
                "recent_events": recent,
            }
