"""Adapter interface. A new adapter (ELM327, OBDLink, WiCAN) implements the four _methods.

The read-only check sits in Adapter.request, so no driver can skip it, and the survey only
ever talks to Adapter. Capabilities are statements with evidence, never guesses from a name.
"""
from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from . import framing, policy


class AdapterError(RuntimeError):
    pass


class Disconnected(AdapterError):
    pass


@dataclass(frozen=True)
class Target:
    """One control unit. uds: 11-bit CAN pair tx/rx. kwp: VW TP2.0 node."""
    transport: str
    tx: int = 0
    rx: int = 0
    node: int = 0

    @property
    def key(self) -> str:
        return f"{self.tx:03X}" if self.transport == "uds" else f"TP{self.node:02X}"


@dataclass
class Reply:
    status: str               # positive / negative / no_response / rejected (by the adapter)
    message: bytes = b""      # full reply from the car, including the service byte
    nrc: int | None = None
    raw_from: int = 0         # raw.jsonl lines that prove it
    raw_to: int = 0
    ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status == "positive"


@dataclass
class Capabilities:
    name: str
    transports: tuple[str, ...]
    max_request: int                       # longest diagnostic request in bytes
    passive_can: bool = False              # may the app listen without being asked?
    passive_reason: str = "not tested"
    details: dict = field(default_factory=dict)


class Adapter(ABC):
    capabilities: Capabilities

    @abstractmethod
    async def open(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def voltage(self) -> float | None: ...

    @abstractmethod
    async def _exchange(self, target: Target, req: bytes, timeout: float) -> Reply: ...

    async def identify(self) -> dict:
        """Optional information. Must never raise for a missing answer."""
        return {}

    async def request(self, target: Target, req: bytes, timeout: float = 1.5) -> Reply:
        policy.check_request(req, target.transport)
        if target.transport not in self.capabilities.transports:
            raise AdapterError(f"{self.capabilities.name} does not support {target.transport}")
        return await self._exchange(target, bytes(req), timeout)


def answers(req: bytes, message: bytes) -> bool:
    """Is this the car's reply to this request, rather than a late reply to an earlier one?"""
    if message[:1] == b"\x7f":
        return len(message) == 3 and message[1] == req[0]
    if message[:1] != bytes([(req[0] + 0x40) & 0xFF]):
        return False
    sid = req[0]
    if sid == 0x22 and len(req) > 3:          # several identifiers: refused ones may be left out
        return any(message[1:3] == req[i:i + 2] for i in range(1, len(req), 2))
    if sid == 0x01 and len(req) > 2:
        return message[1:2] in [req[i:i + 1] for i in range(1, len(req))]
    echo = {0x22: 2, 0x01: 1, 0x02: 2, 0x06: 1, 0x09: 1, 0x21: 1, 0x1A: 1, 0x10: 1}.get(sid, 0)
    if sid == 0x19:
        echo = 1 if req[1] in (0x01, 0x02) else 4
    return message[1:1 + echo] == req[1:1 + echo]


class ObdElevenAdapter(Adapter):
    """OBDeleven over Bluetooth LE. `connect` returns a connected BleakClient-like object."""

    def __init__(self, connect, records, setup_timeout: float = 2.0):
        self.connect, self.records, self.setup_timeout = connect, records, setup_timeout
        self.capabilities = Capabilities(
            "OBDeleven", ("uds", "kwp"), 7, passive_can=False,
            passive_reason="Not shown to be listen-only on any firmware. 1.2.2 turns silent mode off for raw CAN (emulator).")
        self.client = self.char = None
        self.current: Target | None = None

    async def open(self) -> None:
        self.reader, self.queue, self.current, self.damaged = framing.FrameReader(), asyncio.Queue(), None, 0
        self.client = await self.connect()
        char = next((c for s in self.client.services if s.uuid.lower() == framing.SERVICE_UUID
                     for c in s.characteristics if c.uuid.lower() == framing.CHAR_UUID), None)
        if char is None:
            raise AdapterError("this Bluetooth device does not have the OBDeleven data channel")
        self.char = char
        await asyncio.wait_for(self.client.start_notify(char, self._notify), 5)
        self.records.raw("note", text="bluetooth connected")

    async def close(self) -> None:
        if self.client is None:
            return
        try:
            if self.client.is_connected:
                if self.current is not None:
                    await self._command(b"\x20\x00", None)
                await asyncio.wait_for(self.client.stop_notify(self.char), 5)
        except Exception as exc:
            self.records.raw("note", text=f"close: {type(exc).__name__}: {exc}")
        try:
            await asyncio.wait_for(self.client.disconnect(), 6)
        except Exception as exc:
            self.records.raw("note", text=f"disconnect: {type(exc).__name__}: {exc}")
        self.current = self.client = None

    def _notify(self, _char, data) -> None:
        raw = bytes(data)
        payloads = [framing.decode_body(b) for b in self.reader.feed(raw)]
        self.damaged += payloads.count(None)
        self.records.raw("rx", wire=raw.hex(), payloads=[p.hex() if p is not None else None for p in payloads])
        for payload in payloads:
            if payload:                       # None = damaged frame: kept as raw evidence, never used
                self.queue.put_nowait(payload)

    def _check(self, payload: bytes, transport: str | None) -> None:
        policy.check_obdeleven(payload, transport)

    async def _write(self, payload: bytes, transport: str | None) -> None:
        self._check(payload, transport)
        if self.client is None or not self.client.is_connected:
            raise Disconnected("Bluetooth disconnected")
        while not self.queue.empty():
            self.queue.get_nowait()
        wire = framing.encode(payload)
        self.records.raw("tx", payload=payload.hex(), wire=wire.hex())
        try:
            await asyncio.wait_for(self.client.write_gatt_char(self.char, wire, response=True), 5)
        except Exception as exc:
            raise Disconnected(f"Bluetooth write failed: {type(exc).__name__}: {exc}") from exc

    async def _next(self, command: int, deadline: float) -> bytes | None:
        while (left := deadline - time.monotonic()) > 0:
            try:
                payload = await asyncio.wait_for(self.queue.get(), min(left, 0.5))
            except asyncio.TimeoutError:
                if not self.client.is_connected:
                    raise Disconnected("Bluetooth disconnected while waiting") from None
                continue
            if payload[0] == command:
                return payload
        return None

    async def _command(self, payload: bytes, transport: str | None, timeout: float | None = None) -> bytes | None:
        """Adapter command. Returns the data after the status byte, or None if refused/silent."""
        await self._write(payload, transport)
        reply = await self._next(payload[0], time.monotonic() + (timeout or self.setup_timeout))
        return reply[2:] if reply and reply[1:2] == b"\x00" else None

    async def identify(self) -> dict:
        out = {"generation": None, "firmware": None}
        generation = await self._command(b"\x08", None)
        firmware = await self._command(b"\x1c", None, 1.0)
        if generation:
            out["generation"] = generation[0]
        if firmware:
            out["firmware"] = firmware.decode("ascii", "replace").strip("\x00 ")
        self.capabilities.details.update(out)
        return out

    async def voltage(self) -> float | None:
        data = await self._command(b"\x15", None)
        return round(data[0] + data[1] / 100, 2) if data and len(data) >= 2 and data[1] < 100 else None

    async def _select(self, target: Target) -> bool:
        if self.current == target:
            return True
        self.current = None
        if target.transport == "uds":
            steps = [b"\x20\x02", b"\x22\x00" + target.rx.to_bytes(4, "little"), b"\x22\x01" + target.tx.to_bytes(4, "little")]
        else:
            steps = [b"\x20\x03", bytes([0x22, 0x00, target.node])]
        for step in steps:
            if await self._command(step, target.transport, 4.0) is None:
                return False
        self.current = target
        if target.transport == "kwp":
            # Standard session. One unit on this car refuses it but still answers reads, so carry on.
            await self._talk(target, b"\x10\x89", 2.0)
        return True

    async def _exchange(self, target: Target, req: bytes, timeout: float) -> Reply:
        first, started = self.records.raw_seq + 1, time.monotonic()
        reply = await self._talk(target, req, timeout) if await self._select(target) else Reply("rejected")
        if target.transport == "kwp" and reply.status in ("no_response", "rejected"):
            self.current = None               # the TP2.0 channel may have closed: reopen it next time
        reply.raw_from, reply.raw_to = first, self.records.raw_seq
        reply.ms = round((time.monotonic() - started) * 1000, 1)
        return reply

    async def _talk(self, target: Target, req: bytes, timeout: float) -> Reply:
        body = req if target.transport == "uds" else len(req).to_bytes(2, "big") + req
        await self._write(b"\x21" + len(body).to_bytes(2, "little") + body, target.transport)
        deadline, pending, parts = time.monotonic() + timeout, 0, []
        while True:
            payload = await self._next(0x21, deadline)
            if payload is None:
                return Reply("no_response")
            if payload[1:2] != b"\x00":
                return Reply("rejected")
            data = payload[4:]
            if len(payload) < 4 or int.from_bytes(payload[2:4], "little") != len(data) or not data:
                continue                      # 21 00 alone: the adapter accepted it; not the car's answer
            if target.transport == "kwp":
                header, part = int.from_bytes(data[:2], "big"), data[2:]
                if header & 0x7FFF != len(part):
                    continue
                parts.append(part)
                if header & 0x8000 and len(parts) < 64:
                    continue
                message = parts[0] + b"".join(p[1:] for p in parts[1:])   # later parts repeat the service byte
                parts = []
            else:
                message = data
            if not answers(req, message):
                continue                      # late reply to an earlier request: raw log only
            if message[:1] == b"\x7f":
                if message[2] == 0x78 and pending < 5:
                    pending, deadline = pending + 1, time.monotonic() + max(timeout, 3.0)
                    continue
                return Reply("negative", message, message[2])
            return Reply("positive", message)
