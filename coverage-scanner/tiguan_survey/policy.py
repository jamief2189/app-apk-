"""The only place that decides what may be sent. Anything not listed here is refused.

Two independent checks:
  check_request  - diagnostic requests, applied to EVERY adapter by adapters.Adapter.request
  check_obdeleven - OBDeleven adapter commands, applied just before a frame is written

There is no fault clearing, coding, adaptation, output test, routine, reset, security access
or session change (except KWP 10 89, the standard session TP2.0 reads need).
"""
from __future__ import annotations

VIN_REQUESTS = {bytes.fromhex(h) for h in ("22f190", "0902", "1a90")}   # not needed, so never asked


class Refused(ValueError):
    pass


def check_request(req: bytes, transport: str) -> None:
    req = bytes(req)
    if req in VIN_REQUESTS:
        raise Refused("this tool does not read the VIN")
    if transport == "uds":
        sid, n = req[0] if req else None, len(req)
        ok = (
            (sid == 0x22 and n in (3, 5, 7) and not any(req[i:i + 2] == b"\xf1\x90" for i in range(1, n, 2)))
            or (sid == 0x01 and 2 <= n <= 7)                       # current data
            or (sid == 0x02 and n == 3 and req[2] == 0)            # freeze frame 0
            or (sid in (0x03, 0x07, 0x0A) and n == 1)              # stored / pending / permanent codes
            or (sid == 0x06 and n == 2)                            # on-board monitor results
            or (sid == 0x09 and n == 2)                            # vehicle information (VIN excluded above)
            or (sid == 0x19 and n == 3 and req[1] in (0x01, 0x02))  # fault count / list by status
            or (sid == 0x19 and n == 6 and req[1] in (0x04, 0x06))  # snapshot / extended data of one fault
        )
    elif transport == "kwp":
        ok = (
            req in (b"\x10\x89", b"\x1a\x9b", b"\x18\x02\xff\x00")
            or (len(req) == 2 and req[0] == 0x21 and req[1] != 0)  # read measuring group
            or (len(req) == 3 and req[0] == 0x17)                  # status of one fault
            or (len(req) == 5 and req[:3] == b"\x12\x00\x04")      # freeze frame of one fault
            or req in (b"\x22\xf1\x87", b"\x22\xf1\x97")
        )
    else:
        ok = False
    if not ok:
        raise Refused(f"{transport} request {req.hex()} is not on the read-only list")


def check_obdeleven(payload: bytes, transport: str | None) -> None:
    """Raw CAN (20 01) and bitrate detection (20 07) are refused on purpose: see PASSIVE-CAN.md."""
    p = bytes(payload)
    if p in (b"\x08", b"\x15", b"\x1c", b"\x20\x00", b"\x20\x02", b"\x20\x03"):
        return
    if p[:1] == b"\x22" and transport == "uds" and len(p) == 6 and p[1] in (0, 1):
        if 0x700 <= int.from_bytes(p[2:], "little") <= 0x7FF:
            return
    if p[:2] == b"\x22\x00" and transport == "kwp" and len(p) == 3 and 1 <= p[2] <= 0x7F:
        return
    if p[:1] == b"\x21" and len(p) >= 4 and int.from_bytes(p[1:3], "little") == len(p) - 3:
        body = p[3:]
        if transport == "kwp":
            if int.from_bytes(body[:2], "big") != len(body) - 2:
                raise Refused("KWP length mismatch")
            body = body[2:]
        check_request(body, transport or "")
        return
    raise Refused(f"adapter command {p.hex()} is not allowed")
