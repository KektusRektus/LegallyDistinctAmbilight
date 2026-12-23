"""Packet format shared with firmware/src/main.cpp. No hardware access here."""
import binascii
import struct

BAUD = 500_000
CHANNELS = 6


def packet(kind: bytes, payload: bytes = b"") -> bytes:
    body = kind + struct.pack(">H", len(payload)) + payload
    return b"LD" + body + struct.pack(">H", binascii.crc_hqx(body, 0))


def hello() -> bytes:
    return packet(b"H")


def config(zones, limit_ma: int, timing: int) -> bytes:
    return packet(b"C", struct.pack(">7HB", *zones, limit_ma, timing))


def frame(seq: int, rgb: bytes) -> bytes:
    return packet(b"F", bytes([seq & 0xFF]) + rgb)
