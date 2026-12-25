"""OBDeleven Bluetooth framing: 0F | escaped(key, scrambled payload, CRC16 LE) | 04."""
from __future__ import annotations

import binascii
import secrets

SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHAR_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"
MAX_WRITE = 20


def scramble(data: bytes, key: int) -> bytes:
    out = bytearray()
    for value in data:
        out.append(value ^ key)
        key = ((key & 1) << 7) | (key >> 1)
    return bytes(out)


def encode_with(payload: bytes, key: int) -> bytes:
    body = bytes([key]) + scramble(payload, key)
    body += binascii.crc_hqx(body, 0).to_bytes(2, "little")
    wire = bytearray([0x0F])
    for value in body:
        if value in (0x04, 0x05, 0x0F):
            wire.append(0x05)
        wire.append(value)
    wire.append(0x04)
    return bytes(wire)


def encode(payload: bytes) -> bytes:
    """Frame a payload. The key is free to choose, so pick one whose escapes fit one BLE write."""
    start = secrets.randbelow(128)
    for offset in range(128):
        wire = encode_with(payload, 0x80 | (start + offset) % 128)
        if len(wire) <= MAX_WRITE:
            return wire
    raise ValueError("payload does not fit one Bluetooth write")


def decode_body(body: bytes) -> bytes | None:
    """Payload, or None if the frame is damaged (the raw bytes stay in the raw log)."""
    if len(body) < 3 or binascii.crc_hqx(body[:-2], 0) != int.from_bytes(body[-2:], "little"):
        return None
    return scramble(body[1:-2], body[0]) if body[0] & 0x80 else bytes(body[1:-2])


class FrameReader:
    """Stream deframer: one frame may span several notifications."""

    def __init__(self, limit: int = 8192):
        self.limit, self.buffer, self.inside, self.escaped = limit, bytearray(), False, False
        self.broken = 0                                          # frames cut short, or bytes that belong to no frame

    def feed(self, packet: bytes) -> list[bytes]:
        done = []
        for value in packet:
            if self.inside and self.escaped:
                self.buffer.append(value)
                self.escaped = False
            elif value == 0x0F:
                self.broken += self.inside
                self.buffer.clear()
                self.inside = True
            elif not self.inside:
                self.broken += 1
                continue
            elif value == 0x05:
                self.escaped = True
            elif value == 0x04:
                done.append(bytes(self.buffer))
                self.inside = False
            else:
                self.buffer.append(value)
            if len(self.buffer) > self.limit:
                self.inside = self.escaped = False
                self.broken += 1
        return done
