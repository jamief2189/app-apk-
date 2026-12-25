"""A pretend scanner and car for offline tests and the demo. All replies are invented.

It speaks the real byte protocol at the Bluetooth level, and raises if it is ever sent
something that is not a plain read, independently of policy.py.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from . import framing


class SimulatedCar:
    def __init__(self):
        self.rpm, self.speed, self.volts, self.batch = 0, 0, (12, 14), True
        self.pressed: set[str] = set()
        self.firmware: bytes | None = b"1.2.2+Hotfix.Application.Public.Release"
        self.dids = {
            0x7E0: {0xF187: b"04L906016CL ", 0x100C: b"\x05\x14", 0x162D: b"\x0a\xff", 0x16A9: b"\x00\x02\x9f\x5f", 0x1234: b"\x01\x02"},
            0x714: {0xF187: b"5N0920983K  ", 0x2203: b"\x43\x23", 0x22F0: b"\x55"},
            0x746: {0xF187: b"1K8907044BE ", 0x2609: b"\x10"},
            0x70C: {0xF187: b"5K0953521GL "}, 0x70A: {0xF187: b"1K8919475B  "}, 0x74A: {0xF187: b"5N0959701H  "},
            0x74B: {0xF187: b"5N0959702H  "}, 0x773: {0xF187: b"5C0035680C  "}, 0x711: {0xF187: b"5K0953234   "},
            0x731: {0xF187: b"5K0905861D  "}, 0x732: {0xF187: b"5K0959434E  "}}
        self.nodes = (0x03, 0x05, 0x09, 0x19, 0x1F, 0x20, 0x33)

    def pid(self, n):
        pedal = 0xE0 if "accelerator" in self.pressed else 0x23
        return {0x00: b"\x08\x18\x00\x01", 0x20: b"\x00\x00\x00\x01", 0x40: b"\x40\x80\x00\x00", 0x05: b"\x31",
                0x0C: (self.rpm * 4).to_bytes(2, "big"), 0x0D: bytes([self.speed]), 0x42: b"\x2f\x44", 0x49: bytes([pedal])}.get(n)

    def uds(self, tx, req):
        assert req[0] in (0x01, 0x02, 0x03, 0x06, 0x07, 0x09, 0x0A, 0x19, 0x22), f"unsafe request {req.hex()}"
        no = lambda c: bytes([0x7F, req[0], c])
        if tx not in self.dids:
            return None
        if req[0] == 0x22:
            wanted = [int.from_bytes(req[i:i + 2], "big") for i in range(1, len(req), 2)]
            if len(wanted) > 1 and not self.batch:
                return no(0x13)
            got = b"".join(n.to_bytes(2, "big") + self.dids[tx][n] for n in wanted if n in self.dids[tx])
            return b"\x62" + got if got else no(0x31)
        if req[0] == 0x19:
            fault = b"\x00\x50\x4e"
            if req[1] == 2:
                return b"\x59\x02\xff" + (fault + b"\x20" if tx == 0x7E0 else b"")
            return no(0x12) if req[1] == 4 else bytes.fromhex("590600504e2001020602ff02996c0001eb93")
        if tx != 0x7E0:
            return no(0x11)
        if req[0] == 0x01:
            got = b"".join(bytes([n]) + self.pid(n) for n in req[1:] if self.pid(n) is not None)
            return b"\x41" + got if got else no(0x12)
        if req[0] == 0x02:
            data = {0x02: b"\x01\x30", 0x00: b"\x08\x10\x00\x00", 0x05: b"\x7b", 0x0C: b"\x16\x80"}.get(req[1])
            return b"\x42" + req[1:] + data if data else no(0x12)
        if req[0] in (0x03, 0x07):
            return bytes([req[0] + 0x40, 0])
        return None if req[0] == 0x0A else no(0x11)

    def kwp(self, node, req):
        assert req[0] in (0x10, 0x12, 0x17, 0x18, 0x1A, 0x21, 0x22) and (req[0] != 0x10 or req == b"\x10\x89"), f"unsafe {req.hex()}"
        no = lambda c: bytes([0x7F, req[0], c])
        if req[0] == 0x10:
            return b"\x50\x89"
        if req[0] == 0x1A:
            return b"\x5a\x9b5N0614109BN simulated unit with a long name that needs parts"
        if req[0] == 0x18:
            return b"\x58\x01\x06\x1d\x6a" if node == 0x20 else b"\x58\x00"
        if req[0] == 0x21 and node == 0x03 and req[1] == 3:
            return b"\x61\x03" + bytes([7, 100, self.speed, 14, 10, 200 if "brake" in self.pressed else 0, 99, 1, 2])
        if req[0] == 0x21 and node == 0x20 and req[1] == 9:
            return b"\x61\x09" + bytes([6, 121, 100, 16, 255, 1 if "clutch" in self.pressed else 0])
        return no(0x31 if req[0] == 0x21 and node in (0x03, 0x20) else 0x11)


class SimulatedClient:
    """Looks like a connected BleakClient. drop_after closes the link after that many writes."""

    def __init__(self, car: SimulatedCar, drop_after: int | None = None, silent=(), damage_every: int = 0):
        self.car, self.drop_after, self.silent, self.damage_every = car, drop_after, set(silent), damage_every
        self.is_connected, self.writes, self.replies, self.sent = True, 0, 0, []
        self.kind = self.tx = self.node = None
        char = SimpleNamespace(uuid=framing.CHAR_UUID)
        self.services = [SimpleNamespace(uuid=framing.SERVICE_UUID, characteristics=[char])]

    async def start_notify(self, _char, callback):
        self.callback = callback

    async def stop_notify(self, _char):
        pass

    async def disconnect(self):
        self.is_connected = False

    def _send(self, payload: bytes):
        self.replies += 1
        wire = bytearray(framing.encode_with(payload, 0x80 | self.replies % 128))
        if self.damage_every and self.replies % self.damage_every == 0:
            wire[2] ^= 0x40
        for i in range(0, len(wire), 20):
            self.callback(None, bytes(wire[i:i + 20]))

    async def write_gatt_char(self, _char, wire, response=True):
        self.writes += 1
        if self.drop_after is not None and self.writes > self.drop_after:
            self.is_connected = False
            raise OSError("simulated Bluetooth drop")
        assert len(wire) <= 20
        p = framing.decode_body(framing.FrameReader().feed(bytes(wire))[0])
        self.sent.append(p)
        op = p[0]
        assert p not in (b"\x20\x01", b"\x20\x07"), "raw CAN must never be opened"
        if op == 0x08:
            self._send(b"\x08\x00\x03")
        elif op == 0x15:
            self._send(b"\x15\x00" + bytes(self.car.volts))
        elif op == 0x1C:
            if self.car.firmware is not None:
                self._send(b"\x1c\x00" + self.car.firmware)
        elif op == 0x20:
            self.kind = {0: None, 2: "uds", 3: "kwp"}[p[1]]
            self._send(b"\x20\x00")
        elif op == 0x22:
            if self.kind == "uds":
                if p[1] == 1:
                    self.tx = int.from_bytes(p[2:6], "little")
                self._send(b"\x22\x00")
            else:
                self.node = p[2]
                self._send(b"\x22\x00" if self.node in self.car.nodes else b"\x22\xff")
        elif op == 0x21:
            self._send(b"\x21\x00")
            uds = self.kind == "uds"
            if (self.tx if uds else self.node) in self.silent:
                return
            answer = self.car.uds(self.tx, p[3:]) if uds else self.car.kwp(self.node, p[5:])
            if answer is None:
                return
            if uds:
                self._send(b"\x21\x00" + len(answer).to_bytes(2, "little") + answer)
                return
            parts = [answer[:30]] + [answer[:1] + answer[i:i + 29] for i in range(30, len(answer), 29)]
            for i, part in enumerate(parts):
                inner = (len(part) | (0x8000 if i < len(parts) - 1 else 0)).to_bytes(2, "big") + part
                self._send(b"\x21\x00" + len(inner).to_bytes(2, "little") + inner)
        else:
            raise AssertionError(f"unexpected adapter command {p.hex()}")


class RawSimulatedClient(SimulatedClient):
    """For raw_test only: also has a raw mode. late = broadcasts start only after the request; stuck = raw mode never closes.
    Like the real 1.2.2 firmware, raw mode starts with its receive filter closed to everything but 7FF."""

    def __init__(self, car, answers=True, broadcasts=(), once=(), late=False, refuse_raw=False, stuck=False, ignore_first=False, filter_works=True, refuse_filter=False, stale=False, deaf_after=None, drop_all=0, damage_raw=False, **kwargs):
        super().__init__(car, **kwargs)
        self.answers, self.broadcasts, self.once, self.late = answers, broadcasts, once, late
        self.refuse_raw, self.stuck, self.ignore_first, self.requests = refuse_raw, stuck, ignore_first, 0
        self.deaf_after, self.checks, self.drop_all, self.damage_raw = deaf_after, 0, drop_all, damage_raw
        self.stale = stale                                       # a coolant reply is already there before the request
        self.filter_works, self.refuse_filter, self.pending, self.filter = filter_works, refuse_filter, 0x7FF, (0x7FF, 0x7FF)
        self.stream, self.task, self.trouble = framing.FrameReader(), None, []

    def _frame(self, can_id, data):
        if (can_id ^ self.filter[0]) & self.filter[1]:
            return
        if self.drop_all and not self.filter[1] and can_id != 0x7E8:
            self.dropped = getattr(self, "dropped", 0) + 1
            if self.dropped % self.drop_all:
                return                                           # too much at once: most messages are lost in the scanner
        body = can_id.to_bytes(4, "little") + bytes([len(data)]) + data
        self._send(b"\x21\x00" + len(body).to_bytes(2, "little") + body)

    async def _broadcast(self):
        n = 0
        while self.kind == "raw" and self.is_connected:
            for can_id in self.broadcasts:
                self._frame(can_id, bytes([n % 256]) + bytes(7))
            n += 1
            await asyncio.sleep(0.01)

    async def write_gatt_char(self, char, wire, response=True):
        assert self.is_connected and len(wire) <= 20
        bodies = self.stream.feed(bytes(wire))
        if not bodies:
            return                                               # first half of a message sent in two writes
        p = framing.decode_body(bodies[0])
        if self.kind == "raw" and p == b"\x15":
            self.sent.append(p)
            self.checks += 1
            if self.damage_raw and self.checks == 9:
                self.callback(None, bytes.fromhex("0f81aabbccdd04"))
            if self.deaf_after is None or self.checks <= self.deaf_after:
                self._send(b"\x15\x00" + bytes(self.car.volts))
            return
        if self.kind == "raw" and p[0] == 0x22 and p[1] in (1, 2):
            self.sent.append(p)
            if self.refuse_filter:
                return self._send(b"\x22\xff")
            if p[1] == 1:
                self.pending = int.from_bytes(p[3:], "little")
            elif self.filter_works:
                self.filter = (int.from_bytes(p[4:], "little"), self.pending)
            self._send(b"\x22\x00")
            if p[1] == 2:
                for can_id in self.once:
                    self._frame(can_id, b"\xa8")
                if self.stale and self.filter[0] == 0x700:
                    self._frame(0x7E8, b"\x03\x41\x05\x31" + bytes(4))
            return
        if self.kind == "raw" and p not in (b"\x20\x00", bytes.fromhex("210d00e0070000080201050000000000")):
            self.trouble.append(p.hex())                         # ordinary diagnostics while raw mode is open
        if self.kind == "raw" and p == b"\x20\x00" and self.stuck:
            self.sent.append(p)
            return self._send(b"\x20\xff")
        if p != b"\x20\x01" and not (self.kind == "raw" and p[0] == 0x21):
            return await super().write_gatt_char(char, wire, response)
        self.sent.append(p)
        if p == b"\x20\x01":
            if self.refuse_raw:
                return self._send(b"\x20\xff")
            self.kind, self.filter = "raw", (0x7FF, 0x7FF)
            self._send(b"\x20\x00")
            if not self.late:
                self.task = asyncio.ensure_future(self._broadcast())
            return
        self.requests += 1
        self._send(b"\x21\x00")
        if self.late:
            self.task = asyncio.ensure_future(self._broadcast())
        if self.answers and not (self.ignore_first and self.requests == 1):
            self._frame(0x7E8, b"\x03\x41\x05\x31" + bytes(4))
