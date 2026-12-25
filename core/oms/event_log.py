# -*- coding: utf-8 -*-
"""
core/oms/event_log.py
================================================================================
Deterministic Append-Only SHA-256 Hash-Chained OMS Audit Journal
--------------------------------------------------------------------------------
Provides tamper-evident regulatory audit trail (MiFID II / institutional desk
standard) for every OMS order fill, rejection, cancellation, and forced margin
liquidation. Every entry hashes `prev_hash + canonical_json(payload)` so any
post-hoc alteration or missing event immediately breaks `verify_chain()`.
"""
from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class OMSJournalEntry:
    seq: int
    timestamp_utc: str
    event_type: str          # ORDER_FILLED | ORDER_REJECTED | FORCED_LIQUIDATION | STATE_RESET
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


def _canonical_digest(prev_hash: str, body: Dict[str, Any]) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(f"{prev_hash}|{canonical}".encode("utf-8")).hexdigest()


class OMSEventJournal:
    """Thread-safe in-memory (optionally JSONL-backed) hash-chained OMS audit ledger."""

    def __init__(self, max_entries: int = 10_000, persist_path: Optional[Path] = None) -> None:
        self._entries: List[OMSJournalEntry] = []
        self._last_hash: str = GENESIS_HASH
        self._seq: int = 0
        self._max_entries = max(100, int(max_entries))
        self._persist_path = Path(persist_path) if persist_path is not None else None
        self._lock = threading.Lock()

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
            self._seq += 1
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            body = {
                "seq": self._seq,
                "timestamp_utc": ts,
                "event_type": str(event_type),
                "order_id": str(order_id),
                "symbol": str(symbol),
                "action": str(action),
                "quantity": int(quantity),
                "price": round(float(price), 6),
                "cash_after": round(float(cash_after), 4),
                "realized_pnl_after": round(float(realized_pnl_after), 4),
                "deficit_after": round(float(deficit_after), 4),
                "reason": str(reason or ""),
            }
            prev = self._last_hash
            eh = _canonical_digest(prev, body)
            entry = OMSJournalEntry(prev_hash=prev, entry_hash=eh, **body)
            self._last_hash = eh
            self._entries.append(entry)
            if len(self._entries) > self._max_entries:
                self._entries.pop(0)
            if self._persist_path is not None:
                self._persist_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._persist_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry.to_dict(), ensure_ascii=True) + "\n")
            return entry

    def verify_chain(self) -> Tuple[bool, str]:
        """Recompute every SHA-256 link in the retained journal; detect any tampering or gap."""
        with self._lock:
            if not self._entries:
                return True, "EMPTY_CHAIN_VALID"
            expected_prev = GENESIS_HASH if self._entries[0].seq == 1 else self._entries[0].prev_hash
            for idx, e in enumerate(self._entries):
                if e.prev_hash != expected_prev:
                    return False, f"CHAIN_LINK_BROKEN at seq={e.seq}"
                if idx > 0 and e.seq != self._entries[idx - 1].seq + 1:
                    return False, f"SEQ_GAP at seq={e.seq}"
                body = {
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
                recomputed = _canonical_digest(e.prev_hash, body)
                if recomputed != e.entry_hash:
                    return False, f"HASH_MISMATCH at seq={e.seq}"
                expected_prev = e.entry_hash
            return True, f"VERIFIED_{len(self._entries)}_EVENTS"

    def summary(self, limit: int = 25) -> Dict[str, Any]:
        valid, verdict = self.verify_chain()
        with self._lock:
            fills = sum(1 for e in self._entries if e.event_type == "ORDER_FILLED")
            rejects = sum(1 for e in self._entries if e.event_type == "ORDER_REJECTED")
            liqs = sum(1 for e in self._entries if e.event_type == "FORCED_LIQUIDATION")
            recent = [e.to_dict() for e in self._entries[-max(1, int(limit)):]]
            return {
                "chain_valid": valid,
                "verdict": verdict,
                "total_events": self._seq,
                "retained_events": len(self._entries),
                "fills": fills,
                "rejections": rejects,
                "forced_liquidations": liqs,
                "head_hash": self._last_hash,
                "recent_events": recent,
            }
