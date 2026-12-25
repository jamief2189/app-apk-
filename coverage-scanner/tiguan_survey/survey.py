"""The survey steps. Everything is resumable: an answered or refused request is not asked again."""
from __future__ import annotations

import asyncio
import json
import time

from . import decode
from .adapters import AdapterError, Disconnected
from .car import BY_KEY, ENGINE, ENGINE_PART, ORDER, UNITS

LOW_VOLTS = 11.8
CHECK_EVERY = 45          # seconds between voltage checks
RECONNECT_WAITS = (2, 4, 8, 15)
FINAL = ("positive", "negative")   # outcomes that need no second try after a resume


class Stop(RuntimeError):
    """A safety limit or lost connection ended the step. Everything recorded so far is kept."""


class Survey:
    def __init__(self, adapter, records, baseline: dict | None = None, say=print, sleep=asyncio.sleep, low_volts=LOW_VOLTS):
        self.adapter, self.records, self.say, self.sleep, self.low_volts = adapter, records, say, sleep, low_volts
        self.baseline = (baseline or {}).get("items", {})
        self.done, self.finished = {}, set()
        for row in records.observations():
            if row.get("kind") == "request" and row["purpose"] == "survey" and row["status"] in FINAL:
                self.done[row["unit"], row["request"]] = row
            elif row.get("kind") == "finished":
                self.finished.add(row["what"])
        self.last_check, self.low_count, self.reconnects = 0.0, 0, 0

    # -- plumbing ----------------------------------------------------------
    async def _reconnect(self) -> None:
        self.reconnects += 1
        if self.reconnects > 20:
            raise Stop("Bluetooth dropped more than 20 times")
        for wait in RECONNECT_WAITS:
            self.say(f"  Bluetooth dropped. Reconnecting in {wait} s ...")
            await self.adapter.close()
            await self.sleep(wait)
            try:
                await self.adapter.open()
                return
            except Exception as exc:
                self.records.raw("note", text=f"reconnect failed: {type(exc).__name__}: {exc}")
        raise Stop("Bluetooth could not be restored")

    async def _resilient(self, action):
        """Run one adapter action, reconnecting and repeating it if Bluetooth drops."""
        for _ in range(3):
            try:
                return await action()
            except Disconnected:
                await self._reconnect()
        raise Stop("Bluetooth keeps dropping on the same request")

    async def check_voltage(self, force=False) -> None:
        if not force and time.monotonic() - self.last_check < CHECK_EVERY:
            return
        self.last_check = time.monotonic()
        volts = await self._resilient(self.adapter.voltage)
        self.records.observation(kind="voltage", volts=volts)
        if volts is not None and volts < self.low_volts:
            again = await self._resilient(self.adapter.voltage)
            self.records.observation(kind="voltage", volts=again)
            if again is not None and again < self.low_volts:
                raise Stop(f"battery is at {again} V, below the {self.low_volts} V limit. Run the engine or charge it, then resume")

    async def ask(self, unit, req: bytes, purpose="survey", reuse=True, timeout=1.5) -> dict:
        key = (unit.target.key, req.hex())
        if reuse and key in self.done:
            return self.done[key]
        await self.check_voltage()
        reply = await self._resilient(lambda: self.adapter.request(unit.target, req, timeout))
        if reply.status in ("no_response", "rejected") or reply.nrc == 0x21:   # one retry for silence, refusal by the adapter, or "busy"
            await self.sleep(0.1)
            reply = await self._resilient(lambda: self.adapter.request(unit.target, req, timeout))
        row = {"kind": "request", "purpose": purpose, "unit": key[0], "unit_name": unit.name, "request": key[1],
               "status": reply.status, "reply": reply.message.hex(), "nrc": f"{reply.nrc:02x}" if reply.nrc is not None else None,
               "raw": [reply.raw_from, reply.raw_to], "ms": reply.ms}
        row["seq"] = self.records.observation(**row)
        if purpose == "survey" and reply.status in FINAL:
            self.done[key] = row
        self._decode(row)
        return row

    def _decode(self, row) -> None:
        if row["status"] != "positive":
            return
        req, msg, value = bytes.fromhex(row["request"]), bytes.fromhex(row["reply"]), None
        if req[0] == 0x01 and len(req) == 2:
            value = decode.pid(req[1], msg[2:])
        elif req[0] == 0x02:
            value = decode.pid(req[1], msg[3:])
            if value:
                value["name"] = "Freeze frame: " + value["name"]
        elif req[0] == 0x22 and len(req) == 3:
            value = decode.did(row["unit"], int.from_bytes(req[1:], "big"), msg[3:])
        if value:
            self.records.decoded(observation=row["seq"], unit=row["unit"], request=row["request"], purpose=row["purpose"], **value)
        if req[0] == 0x21:
            for f in decode.group(msg[2:]) or []:
                if f["value"] is not None:
                    self.records.decoded(observation=row["seq"], unit=row["unit"], request=row["request"], purpose=row["purpose"],
                                         name=f"group {req[1]} field {f['field']}", value=f["value"], measure=f["unit"], source=decode.GENERIC)

    def finish(self, what: str) -> None:
        self.finished.add(what)
        self.records.observation(kind="finished", what=what)

    def limit(self, text: str) -> None:
        self.records.observation(kind="limit", text=text)
        self.say("  " + text)

    # -- before anything else ----------------------------------------------
    async def start(self, engine_state: str) -> None:
        info = await self._resilient(self.adapter.identify)
        self.records.observation(kind="adapter", **info, engine_state=engine_state)
        self.say(f"Scanner generation {info.get('generation') or 'unknown'}, firmware {info.get('firmware') or 'not reported (not needed)'}")
        await self.check_voltage(force=True)
        part = await self.ask(ENGINE, b"\x22\xf1\x87", purpose="identity", reuse=False)
        if part["status"] != "positive":
            raise Stop("the engine unit did not answer. Is the ignition fully on?")
        if ENGINE_PART not in bytes.fromhex(part["reply"]):
            raise Stop("this is not the 2016 Tiguan this package was made for; nothing else was read")
        await self.require_stationary()

    async def require_stationary(self) -> None:
        speed = await self.ask(ENGINE, b"\x01\x0d", purpose="safety", reuse=False)
        if speed["status"] != "positive":
            raise Stop("vehicle speed could not be read, so the car cannot be confirmed as parked")
        if bytes.fromhex(speed["reply"])[2] != 0:
            raise Stop("the car is moving. This test is for a parked car only")

    # -- step 1: faults, freeze frames, standard data ------------------------
    async def faults(self) -> None:
        for unit in UNITS:
            self.say(f"Faults: {unit.label} {unit.name}")
            if unit.target.transport == "uds":
                await self.ask(unit, b"\x22\xf1\x87")
                row = await self.ask(unit, b"\x19\x02\xaf")
                if row["status"] == "positive":
                    for fault in decode.uds_faults(bytes.fromhex(row["reply"])):
                        code = bytes.fromhex(fault["id"])
                        await self.ask(unit, b"\x19\x04" + code + b"\xff", timeout=3)
                        await self.ask(unit, b"\x19\x06" + code + b"\xff", timeout=3)
            else:
                await self.ask(unit, b"\x1a\x9b")
                row = await self.ask(unit, b"\x18\x02\xff\x00", timeout=3)
                if row["status"] == "positive":
                    for fault in decode.kwp_faults(bytes.fromhex(row["reply"])):
                        code = bytes.fromhex(fault["id"])
                        await self.ask(unit, b"\x12\x00\x04" + code)
                        await self.ask(unit, b"\x17" + code)
        self.finish("faults")

    async def _supported(self, service: int) -> list[int]:
        """Follow a 00/20/40... bitmap chain."""
        found, base = [], 0
        while base <= 0xE0:
            row = await self.ask(ENGINE, bytes([service, base]) + (b"\x00" if service == 2 else b""))
            if row["status"] != "positive":
                break
            data = bytes.fromhex(row["reply"])[3 if service in (2, 9) else 2:]
            page = decode.bitmap(base, data)
            found += [p for p in page if p % 0x20]
            if base + 0x20 not in page or service == 9:
                break
            base += 0x20
        return found

    async def standard(self) -> None:
        self.say("Standard engine data, freeze frame and self-test results")
        for service in (0x03, 0x07, 0x0A):
            await self.ask(ENGINE, bytes([service]))
        for number in await self._supported(0x01):
            await self.ask(ENGINE, bytes([0x01, number]))
        frame = await self.ask(ENGINE, b"\x02\x02\x00")
        if frame["status"] == "positive" and any(bytes.fromhex(frame["reply"])[3:]):
            for number in await self._supported(0x02):
                await self.ask(ENGINE, bytes([0x02, number, 0x00]))
        for number in await self._supported(0x06):
            await self.ask(ENGINE, bytes([0x06, number]))
        for number in await self._supported(0x09):
            if number != 0x02:                                    # 02 is the VIN
                await self.ask(ENGINE, bytes([0x09, number]))
        self.finish("standard")

    async def known(self) -> None:
        wanted = [(BY_KEY[key.split(":")[0]], bytes.fromhex(key.split(":")[1])) for key, item in self.baseline.items()
                  if item["answered"] and key.split(":")[0] in BY_KEY and key.split(":")[1].startswith("22") and not key.split(":")[1].startswith("22f1")]   # identity, VIN
        wanted += [(BY_KEY[key], b"\x22" + number.to_bytes(2, "big")) for key, number in decode.DIDS]
        self.say(f"Values Atlas already reads: {len({(u.target.key, r) for u, r in wanted})}")
        for unit, req in sorted({(u.target.key, r): (u, r) for u, r in wanted}.values(), key=lambda w: (ORDER[w[0].target.key], w[1])):
            await self.ask(unit, req)
        self.finish("known")

    # -- step 2: discovery ---------------------------------------------------
    async def _batch_works(self, unit) -> bool:
        """Several identifiers per request are only trusted for ruling out unknown ones if this unit
        still answers when a known-good one sits first, and last, beside identifiers it refuses."""
        good = [r[2:] for (key, r), row in self.done.items() if key == unit.target.key and r.startswith("22") and len(r) == 6 and row["status"] == "positive"]
        bad = [r[2:] for (key, r), row in self.done.items() if key == unit.target.key and r.startswith("22") and len(r) == 6 and row["nrc"] == "31"]
        for number in range(0x1000, 0x1040):        # find two refused ones if none are known yet
            if len(bad) >= 2:
                break
            row = await self.ask(unit, b"\x22" + number.to_bytes(2, "big"))
            if row["nrc"] == "31":
                bad.append(row["request"][2:])
        if not good or len(bad) < 2:
            return False
        for order in ([good[0], *bad[:2]], [*bad[:2], good[0]]):
            row = await self.ask(unit, bytes.fromhex("22" + "".join(order)), purpose="batch-check", reuse=False)
            if row["status"] != "positive" or not row["reply"].startswith("62" + good[0]):
                return False
        return True

    def _untried(self, unit) -> list[int]:
        key = unit.target.key
        ruled_out = {n for n in (int(k.split(":")[1][2:], 16) for k, item in self.baseline.items()
                                 if k.startswith(key + ":22") and not item["answered"])}
        for row in self.records.observations():
            if row.get("kind") == "ruled_out" and row["unit"] == key:
                ruled_out.update(int(x, 16) for x in row["identifiers"])
        return [n for low, high in unit.ranges for n in range(low, high + 1)
                if n not in ruled_out and (key, f"22{n:04x}") not in self.done]

    async def discover(self) -> None:
        for unit in UNITS:
            what = "discover " + unit.target.key
            if what in self.finished or not (unit.ranges or unit.groups):
                continue
            await self.require_stationary()
            started, before = time.monotonic(), sum(r["status"] == "positive" for r in self.done.values())
            complete = await (self._groups(unit, started) if unit.groups else self._identifiers(unit, started))
            found = sum(r["status"] == "positive" for r in self.done.values()) - before
            self.say(f"  {unit.name}: {found} new readable items" + ("" if complete else " so far"))
            if complete:
                self.finish(what)

    async def _silent(self, unit, misses: int) -> bool:
        if misses < 6:
            return False
        self.limit(f"{unit.name} stopped answering; moved on. A later run tries it again")
        return True

    async def _groups(self, unit, started) -> bool:
        self.say(f"Measuring groups: {unit.label} {unit.name}")
        misses = refused = 0
        for number in range(1, 256):
            row = await self.ask(unit, bytes([0x21, number]))
            misses = misses + 1 if row["status"] in ("no_response", "rejected") else 0
            if await self._silent(unit, misses):
                return False
            refused = refused + 1 if row["nrc"] == "11" else 0
            if refused >= 3:                                       # 11 = the unit has no such service at all
                self.limit(f"{unit.name} does not offer measuring groups")
                return True
            if time.monotonic() - started > unit.seconds:
                self.limit(f"{unit.name}: time limit reached at group {number}; resume to continue")
                return number == 255
        return True

    async def _identifiers(self, unit, started) -> bool:
        await self.ask(unit, b"\x22\xf1\x87")
        size = 3 if self.adapter.capabilities.max_request >= 7 and await self._batch_works(unit) else 1
        todo = self._untried(unit)
        self.say(f"Unknown identifiers: {unit.label} {unit.name}, {len(todo)} to try, {size} at a time")
        misses = 0
        for at in range(0, len(todo), size):
            if time.monotonic() - started > unit.seconds:
                self.limit(f"{unit.name}: time limit reached with {len(todo) - at} identifiers left; resume to continue")
                return False
            chunk = todo[at:at + size]
            req = b"\x22" + b"".join(n.to_bytes(2, "big") for n in chunk)
            row = await self.ask(unit, req, purpose="survey" if len(chunk) == 1 else "batch")
            if len(chunk) > 1 and row["nrc"] == "31":
                self.records.observation(kind="ruled_out", unit=unit.target.key, identifiers=[f"{n:04x}" for n in chunk], evidence=row["seq"])
            elif len(chunk) > 1 and row["status"] in FINAL:
                for n in chunk:
                    await self.ask(unit, b"\x22" + n.to_bytes(2, "big"))
            misses = misses + 1 if row["status"] in ("no_response", "rejected") else 0
            if await self._silent(unit, misses):
                return False
        # silent identifiers in an otherwise answering unit are left untried, so report honestly
        return not self._untried(unit)

    # -- step 3: can several values per request speed Atlas up? ----------------
    async def speed(self) -> None:
        self.say("Comparing one value per request with several")
        tests = {"standard": [bytes([1, p]) for p in (0x0C, 0x0D, 0x05, 0x04, 0x0B, 0x0F)],
                 "vw": [b"\x22" + n.to_bytes(2, "big") for n in (0x100C, 0x162D, 0x16A9)]}
        for name, singles in tests.items():
            rows = [await self.ask(ENGINE, r, purpose="speed", reuse=False) for r in singles]
            usable = [(r, row) for r, row in zip(singles, rows) if row["status"] == "positive"]
            if len(usable) < 2:
                self.records.observation(kind="speed", test=name, works=False, reason="too few single values")
                continue
            together = usable[0][0][:1] + b"".join(r[1:] for r, _ in usable)
            expected = {r[1:]: len(row["reply"]) // 2 - len(r) for r, row in usable}
            result = {}
            for label, requests in (("single", [r for r, _ in usable]), ("together", [together])):
                started, good, total = time.monotonic(), 0, 0
                for _ in range(10):
                    for req in requests:
                        row = await self.ask(ENGINE, req, purpose="speed", reuse=False)
                        total += 1
                        good += row["status"] == "positive" and (label == "single" or split_reply(bytes.fromhex(row["reply"]), expected) is not None)
                result[label] = {"good": good, "requests": total,
                                 "values_per_second": round(len(usable) * 10 * good / total / max(time.monotonic() - started, 1e-6), 1)}
            self.records.observation(kind="speed", test=name, works=result["together"]["good"] == 10, values=len(usable), **result)
        self.finish("speed")

    # -- step 4: same items with the engine idling ------------------------------
    def readable(self, keys=None) -> list[tuple]:
        """Answered live items: identifiers, groups and standard values."""
        out = []
        for (key, req), row in self.done.items():
            live = (req.startswith("22") and not req.startswith("22f1") and len(req) == 6) or req.startswith("21") or \
                   (req.startswith("01") and int(req[2:4], 16) % 0x20)
            if row["status"] == "positive" and live and key in BY_KEY and (keys is None or key in keys):
                out.append((BY_KEY[key], bytes.fromhex(req)))
        return sorted(out, key=lambda x: (ORDER[x[0].target.key], x[1]))

    async def idle(self) -> None:
        rpm = await self.ask(ENGINE, b"\x01\x0c", purpose="safety", reuse=False)
        if rpm["status"] != "positive" or not any(bytes.fromhex(rpm["reply"])[2:]):
            raise Stop("the engine is not running. Start it, leave the car parked, and choose this step again")
        items = self.readable()
        self.say(f"Re-reading {len(items)} items with the engine idling")
        unit = None
        for item, req in items:
            if item is not unit:
                await self.require_stationary()
                unit = item
            await self.ask(item, req, purpose="idle", reuse=False)
        self.finish("idle")


def split_reply(message: bytes, lengths: dict[bytes, int]) -> dict[bytes, bytes] | None:
    """Split a several-values reply using lengths learned from single replies. None if anything does not fit."""
    out, at = {}, 1
    while at < len(message):
        name = next((n for n in lengths if n not in out and message[at:at + len(n)] == n), None)
        if name is None or at + len(name) + lengths[name] > len(message):
            return None
        at += len(name)
        out[name] = message[at:at + lengths[name]]
        at += lengths[name]
    return out if len(out) == len(lengths) else None


def load_baseline(path) -> dict | None:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


__all__ = ["Survey", "Stop", "AdapterError", "split_reply", "load_baseline"]
