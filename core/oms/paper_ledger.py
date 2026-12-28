"""Read, check and publish settled paper holdings. A working order is never a holding."""
from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime
from pathlib import Path

from core.atomic_storage import atomic_write, exclusive_lock
from core.market_time import market_now
from core.oms.settlements import checked_open_trades
from core.trading_constants import futures_initial_margin

VERSION = 3


def _number(value, name):
    try:
        if type(value) in (int, float) and math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise ValueError(f"{name} must be a finite number")


def _unique_fields(items):
    obj = {}
    for name, value in items:
        if name in obj:
            raise ValueError(f"duplicate ledger field {name!r}")
        obj[name] = value
    return obj


def _holding(symbol, raw):
    if (not isinstance(symbol, str) or not symbol or any(c.isspace() or not c.isprintable() for c in symbol)
            or symbol.upper().endswith((".TW", ".TWO")) or not isinstance(raw, dict)):
        raise ValueError(f"invalid paper position {symbol!r}")
    shares = raw.get("shares")
    if type(shares) is not int or not 0 < shares <= 2**53 - 1:
        raise ValueError(f"invalid shares for {symbol}")
    lots = raw.get("lots", shares // 1000)
    if type(lots) is not int or lots != shares // 1000:
        raise ValueError(f"inconsistent lots for {symbol}")
    cost = _number(raw.get("avg_cost"), "avg_cost")
    mark = _number(raw.get("last_price"), "last_price")
    margin = _number(raw.get("margin_deposit", 0.0), "margin_deposit")
    side = raw.get("side", "LONG")
    if min(cost, mark) <= 0 or side not in ("LONG", "SHORT") or margin < 0:
        raise ValueError(f"invalid paper position for {symbol}")
    future = futures_initial_margin(symbol) > 0
    asset = "TAIFEX_FUTURE" if future else "EQUITY"
    if raw.get("asset_class", asset) != asset or (future and shares % 1000):
        raise ValueError(f"inconsistent contract for {symbol}")
    if (side == "SHORT" or future) != (margin > 0):
        raise ValueError(f"inconsistent margin for {symbol}")
    pos = {"shares": shares, "lots": lots, "avg_cost": cost, "last_price": mark, "side": side}
    if margin:
        pos.update(margin_deposit=margin, asset_class=asset)
    if set(raw) - {"asset_class", "margin_deposit"} - pos.keys():
        raise ValueError(f"unsupported holding fields for {symbol}")
    return pos


def validate(raw, market):
    if not isinstance(raw, dict):
        raise ValueError("paper ledger must be an object")
    version = raw.get("version")
    if type(version) is not int or version not in (1, 2, VERSION):
        raise ValueError("unsupported paper ledger version")
    numbers = {key: _number(raw.get(key), key)
               for key in ("cash", "initial_equity", "high_water_mark", "realized_pnl_twd")}
    numbers["deficit_liability_twd"] = _number(
        raw.get("deficit_liability_twd", 0 if version == 1 else None), "deficit_liability_twd")
    if (numbers["cash"] < 0 or numbers["initial_equity"] <= 0 or numbers["deficit_liability_twd"] < 0
            or numbers["high_water_mark"] < numbers["initial_equity"]):
        raise ValueError("invalid paper account balances")
    if raw.get("market", "TWSE" if version == 1 else None) != market:
        raise ValueError("paper ledger market mismatch")
    if version >= 2:
        if not isinstance(raw.get("revision"), str) or not re.fullmatch("[a-f0-9]{32}", raw["revision"]):
            raise ValueError("invalid paper ledger revision")
        if datetime.fromisoformat(str(raw.get("saved_at"))).tzinfo is None:
            raise ValueError("paper ledger timestamp requires an offset")
    extra = {"open_trades", "loss_control"} if version == VERSION else set()
    if set(raw) - numbers.keys() - extra - {"positions", "version", "market", "saved_at", "revision"}:
        raise ValueError("unsupported paper ledger fields")
    holdings = raw.get("positions")
    if not isinstance(holdings, dict):
        raise ValueError("positions must be an object")
    positions = {sym: _holding(sym, pos) for sym, pos in holdings.items()}
    if len({sym.upper() for sym in positions}) != len(positions):
        raise ValueError("duplicate paper position")
    if version == VERSION:
        if not isinstance(raw.get("loss_control"), dict):
            raise ValueError("incomplete paper loss control")
        loss_control = raw["loss_control"]
        trades = checked_open_trades(raw.get("open_trades"), positions)
    else:
        # Earlier snapshots have no fill history. Keep each legacy position
        # unscored until it closes. New positions start from a known flat state.
        loss_control = {"losses": 0, "wins": 0, "until": None, "short_exits": {}}
        trades = {symbol: None for symbol in positions}
    return {**numbers, "positions": positions, "open_trades": trades, "loss_control": loss_control}


def read_bytes(path: Path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def decode(content: bytes, market: str):
    raw = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_fields)
    state = validate(raw, market)
    if raw["version"] >= 2 and raw["positions"] != state["positions"]:
        raise ValueError("incomplete current position record")
    return state


def prepare(market: str, balances: dict) -> tuple[dict, bytes]:
    meta = dict(version=VERSION, market=market, revision=uuid.uuid4().hex,
                saved_at=market_now().isoformat(timespec="microseconds"))
    clean = validate({**balances, **meta}, market)
    return clean, json.dumps({**meta, **clean}, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")


def publish(path: Path, expected: bytes | None, content: bytes):
    """Only a reader of this exact revision may replace it. None means create-only."""
    with exclusive_lock(path.with_name(f".{path.name}.lock")):
        if read_bytes(path) != expected:
            raise ValueError("PAPER_LEDGER_CONFLICT: reload the current paper ledger before writing")
        atomic_write(path, content)
