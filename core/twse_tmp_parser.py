# -*- coding: utf-8 -*-
"""Binary fixtures for local order-flow and security-master replay.

The field layout and additive check in this project define a local test format.
No exchange feed compatibility or access is assumed.
"""

import math
import re
import struct
from typing import List, Optional, Tuple
from dataclasses import dataclass


# Binary Pack Formats (Network Byte Order / Big-Endian '>'):
# Header: Subsystem (uint16), MsgType (uint16), BodyLen (uint16), SeqNum (uint32) -> 10 Bytes
HEADER_FORMAT = ">HHHI"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)

# Format 6 Body:
# Symbol (6s), MatchTime (Q: uint64), StatusFlags (B: uint8),
# CumVol (I: uint32), MatchPrice (I: uint32), MatchVol (I: uint32),
# 5 Bids (5 * (II) -> 10I: 40B), 5 Asks (5 * (II) -> 10I: 40B), Checksum (H: uint16)
# Total Format 6 Body: 6 + 8 + 1 + 4 + 4 + 4 + 40 + 40 + 2 = 109 Bytes
FORMAT_6_BODY = ">6sQ B I I I 10I 10I H"
FORMAT_6_BODY_SIZE = struct.calcsize(FORMAT_6_BODY)

# Format 1 Body (Securities Master / Price Limits):
# Symbol (6s), RefPrice (I: uint32), LimitUp (I: uint32), LimitDown (I: uint32),
# IndustryCode (2s), ParValue (I: uint32), Status (B: uint8), Checksum (H: uint16)
FORMAT_1_BODY = ">6s I I I 2s I B H"
FORMAT_1_BODY_SIZE = struct.calcsize(FORMAT_1_BODY)


@dataclass
class TMPHeader:
    subsystem: int
    msg_type: int
    body_length: int
    sequence_number: int


@dataclass
class TMPPriceLevel:
    price: float
    quantity: int


@dataclass
class TMPFormat6Message:
    header: TMPHeader
    symbol: str
    match_time_us: int
    is_continuous: bool
    is_volatility_interruption: bool
    is_halt: bool
    is_terminal_sweep: bool
    cumulative_volume: int
    match_price: float
    match_volume: int
    bids: List[TMPPriceLevel]
    asks: List[TMPPriceLevel]
    checksum: int


@dataclass
class TMPFormat1Message:
    header: TMPHeader
    symbol: str
    reference_price: float
    limit_up_price: float
    limit_down_price: float
    industry_code: str
    par_value: float
    status: int
    checksum: int


class TWSETMPParser:
    """
    Encoder and decoder for the project's fixed-width replay format.
    """

    @staticmethod
    def parse_header(raw_bytes: bytes, offset: int = 0) -> Optional[Tuple[TMPHeader, int]]:
        """Unpack 10-byte TMP Header."""
        if type(offset) is not int or offset < 0 or len(raw_bytes) - offset < HEADER_SIZE:
            return None
        subsys, msg_type, body_len, seq_num = struct.unpack_from(HEADER_FORMAT, raw_bytes, offset)
        return (
            TMPHeader(
                subsystem=subsys,
                msg_type=msg_type,
                body_length=body_len,
                sequence_number=seq_num
            ),
            offset + HEADER_SIZE
        )

    @classmethod
    def parse_format_6(cls, raw_bytes: bytes, offset: int = 0) -> Optional[Tuple[TMPFormat6Message, int]]:
        """
        Decode one complete match frame without consuming the following frame.
        """
        hdr_res = cls.parse_header(raw_bytes, offset)
        if not hdr_res:
            return None
        header, body_offset = hdr_res

        if (header.subsystem != 1 or header.msg_type != 6 or header.sequence_number == 0
                or header.body_length != FORMAT_6_BODY_SIZE or len(raw_bytes) - body_offset < FORMAT_6_BODY_SIZE):
            return None

        unpacked = struct.unpack_from(FORMAT_6_BODY, raw_bytes, body_offset)
        (
            sym_raw, match_time_us, flags, cum_vol, px_raw, vol_raw,
            *rest
        ) = unpacked

        symbol = sym_raw.decode("ascii", errors="replace").rstrip(" ")
        if (not re.fullmatch(r"[A-Z0-9]{1,6}", symbol) or flags & ~0x0F or not match_time_us
                or not px_raw or not vol_raw or cum_vol < vol_raw):
            return None
        match_price = round(px_raw / 100.0, 2)
        match_volume = vol_raw

        # Decode status flags bitmask
        is_continuous = bool(flags & 0x01)
        is_vol_interruption = bool(flags & 0x02)
        is_halt = bool(flags & 0x04)
        is_terminal_sweep = bool(flags & 0x08)

        # rest contains: 10 integers for 5 Bids (px, qty), 10 integers for 5 Asks (px, qty), 1 checksum
        bid_ints = rest[0:10]
        ask_ints = rest[10:20]
        checksum = rest[20]

        if checksum != (px_raw + vol_raw + cum_vol) & 0xFFFF:
            return None
        bids, asks = [], []
        for raw, side, sign in ((bid_ints, bids, -1), (ask_ints, asks, 1)):
            for i in range(0, 10, 2):
                cents, qty = raw[i:i+2]
                if not cents and not qty:
                    continue
                if (not cents or not qty or len(side) != i // 2
                        or (side and (cents / 100 - side[-1].price) * sign <= 0)):
                    return None
                side.append(TMPPriceLevel(price=cents / 100, quantity=qty))
        if bids and asks and bids[0].price >= asks[0].price:
            return None

        msg = TMPFormat6Message(
            header=header,
            symbol=symbol,
            match_time_us=match_time_us,
            is_continuous=is_continuous,
            is_volatility_interruption=is_vol_interruption,
            is_halt=is_halt,
            is_terminal_sweep=is_terminal_sweep,
            cumulative_volume=cum_vol,
            match_price=match_price,
            match_volume=match_volume,
            bids=bids,
            asks=asks,
            checksum=checksum
        )
        return (msg, body_offset + FORMAT_6_BODY_SIZE)

    @classmethod
    def parse_format_1(cls, raw_bytes: bytes, offset: int = 0) -> Optional[Tuple[TMPFormat1Message, int]]:
        """
        Unpack Format 1 Securities Master and Daily Price Limits.
        """
        hdr_res = cls.parse_header(raw_bytes, offset)
        if not hdr_res:
            return None
        header, body_offset = hdr_res

        if (header.msg_type != 1 or header.body_length != FORMAT_1_BODY_SIZE
                or len(raw_bytes) - body_offset < FORMAT_1_BODY_SIZE):
            return None

        unpacked = struct.unpack_from(FORMAT_1_BODY, raw_bytes, body_offset)
        sym_raw, ref_px, lim_up, lim_down, ind_raw, par_raw, status, checksum = unpacked

        symbol = sym_raw.decode("ascii", errors="replace").strip()
        industry = ind_raw.decode("ascii", errors="replace").strip()

        msg = TMPFormat1Message(
            header=header,
            symbol=symbol,
            reference_price=round(ref_px / 100.0, 2),
            limit_up_price=round(lim_up / 100.0, 2),
            limit_down_price=round(lim_down / 100.0, 2),
            industry_code=industry,
            par_value=round(par_raw / 100.0, 2),
            status=status,
            checksum=checksum
        )
        return (msg, body_offset + FORMAT_1_BODY_SIZE)

    @staticmethod
    def pack_format_6(
        symbol: str,
        match_time_us: int,
        match_price: float,
        match_volume: int,
        cumulative_volume: int,
        bids: List[Tuple[float, int]],
        asks: List[Tuple[float, int]],
        seq_num: int = 1,
        is_continuous: bool = True,
        is_terminal_sweep: bool = True
    ) -> bytes:
        """
        Serialize a match and depth into a local replay frame.
        """
        flags = 0
        if is_continuous:
            flags |= 0x01
        if is_terminal_sweep:
            flags |= 0x08

        def uint(value, bits=32):
            if type(value) is not int or not 0 < value < 2**bits:
                raise ValueError("Invalid positive replay integer")
            return value

        def price(value):
            if type(value) not in (int, float) or not (0 < value < 2**32 / 100) or not math.isfinite(value):
                raise ValueError("Invalid replay price")
            scaled = value * 100
            if abs(scaled - round(scaled)) > 1e-6:
                raise ValueError("Replay prices require whole cents")
            return uint(round(scaled))

        def levels(side, sign):
            if len(side) > 5:
                raise ValueError("Replay frame holds five levels per side")
            result = [0] * 10
            for i, (px, qty) in enumerate(side):
                cents = price(px)
                if i and (cents - result[2*i - 2]) * sign <= 0:
                    raise ValueError("Invalid depth ordering")
                result[2*i:2*i+2] = [cents, uint(qty)]
            return result

        if (not isinstance(symbol, str) or not re.fullmatch(r"[A-Z0-9]{1,6}", symbol)
                or type(is_terminal_sweep) is not bool or type(is_continuous) is not bool):
            raise ValueError("Invalid replay symbol or flags")
        hdr = struct.pack(HEADER_FORMAT, 1, 6, FORMAT_6_BODY_SIZE, uint(seq_num))
        uint(match_time_us, 64)
        sym_bytes = symbol.encode("ascii").ljust(6, b" ")
        px_int = price(match_price)
        vol_int = uint(match_volume)
        cum_int = uint(cumulative_volume)
        bid_ints, ask_ints = levels(bids, -1), levels(asks, 1)
        if vol_int > cum_int or (bid_ints[0] and ask_ints[0] and bid_ints[0] >= ask_ints[0]):
            raise ValueError("Inconsistent replay match or depth")

        checksum = (px_int + vol_int + cum_int) & 0xFFFF

        body = struct.pack(
            FORMAT_6_BODY,
            sym_bytes,
            match_time_us,
            flags,
            cum_int,
            px_int,
            vol_int,
            *bid_ints,
            *ask_ints,
            checksum
        )
        return hdr + body
