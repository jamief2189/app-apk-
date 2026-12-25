"""Does this scanner's raw CAN mode send onto the bus, or is it silent?   python -m tiguan_survey.mode_test [--demo]

A silent CAN controller cannot send. So: select raw mode, send ONE ordinary read (coolant temperature) and see
whether the engine answers. An answer proves raw mode is not silent. No answer proves nothing by itself.

This is the only place that opens raw CAN, and it is NOT a passive test: it opens a mode that is probably normal
mode, for about a second at a time. It can send exactly one raw message and never sets a CAN speed. The first round
must succeed before it is repeated. The survey's own policy still refuses raw CAN.
"""
from __future__ import annotations

import asyncio
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

from . import ble, decode, framing
from .adapters import Disconnected, ObdElevenAdapter
from .car import BY_KEY, ENGINE
from .records import Records

ROOT = Path(__file__).resolve().parent.parent
OPEN_RAW = b"\x20\x01"
FRAME = (0x7E0).to_bytes(4, "little") + b"\x08" + bytes.fromhex("0201050000000000")     # read coolant temperature
SEND_RAW = b"\x21" + len(FRAME).to_bytes(2, "little") + FRAME
ROUNDS, LISTEN, MIN_VOLTS = 3, 1.0, 12.0
FAULT_UNITS = ("7E0", "TP03", "TP1F")


class CannotTest(Exception):
    pass


class ModeTestAdapter(ObdElevenAdapter):
    raw_open = False

    def _check(self, payload, transport) -> None:
        if payload == OPEN_RAW or (payload == SEND_RAW and self.raw_open):
            return
        super()._check(payload, transport)

    async def close(self) -> None:
        if self.raw_open:
            await self.leave_raw()
        await super().close()

    async def _send_raw(self) -> None:
        """The one message is a byte too long for a single Bluetooth write, so it goes out in two."""
        self._check(SEND_RAW, None)
        wire = next(w for key in range(0x80, 0x100) if len(w := framing.encode_with(SEND_RAW, key)) <= 40)
        self.records.raw("tx", payload=SEND_RAW.hex(), wire=wire.hex())
        for part in (wire[:20], wire[20:]):
            try:
                await asyncio.wait_for(self.client.write_gatt_char(self.char, part, response=True), 5)
            except Exception as exc:
                raise Disconnected(f"Bluetooth write failed: {type(exc).__name__}: {exc}") from exc

    async def leave_raw(self) -> bool:
        self.raw_open = False
        try:
            return await self._command(b"\x20\x00", None) is not None
        except Exception as exc:
            self.records.raw("note", text=f"leaving raw mode: {type(exc).__name__}: {exc}")
            return False

    async def raw_round(self) -> dict:
        """Open raw mode, send the one read, collect everything for LISTEN seconds, close raw mode."""
        out = {"selected": False, "accepted": False, "answer": None, "others": [], "closed": False}
        self.current, self.raw_open = None, True
        try:
            out["selected"] = await self._command(OPEN_RAW, None) is not None
            if not out["selected"]:
                return out
            await self._send_raw()
            deadline = time.monotonic() + LISTEN
            while (payload := await self._next(0x21, deadline)) is not None:
                if payload == b"\x21\x00":
                    out["accepted"] = True
                elif payload[1:2] == b"\x00" and len(payload) >= 9 and int.from_bytes(payload[2:4], "little") == len(payload) - 4:
                    can_id, data = int.from_bytes(payload[4:8], "little"), payload[9:9 + payload[8]]
                    if can_id == 0x7E8 and data[1:3] == b"\x41\x05":
                        out["answer"] = data.hex()
                    else:
                        out["others"].append([f"{can_id:X}", data.hex()])
        finally:
            out["closed"] = await self.leave_raw()
        return out


async def normal_read(adapter) -> bool:
    """The control: the same engine, the ordinary way. A different value, so a late reply cannot be mistaken."""
    return (await adapter.request(ENGINE.target, b"\x01\x0c", 2.0)).ok


async def faults(adapter) -> dict:
    out = {}
    for key in FAULT_UNITS:
        reply = await adapter.request(BY_KEY[key].target, b"\x19\x02\xaf" if key == "7E0" else b"\x18\x02\xff\x00", 3.0)
        parse = decode.uds_faults if key == "7E0" else decode.kwp_faults
        out[key] = sorted(f["id"] for f in parse(reply.message)) if reply.ok else None
    return out


def verdict(rounds: list[dict], control_after: bool) -> tuple[str, str]:
    answers = sum(r["answer"] is not None for r in rounds)
    if answers:
        return "NOT SILENT", (f"Raw mode sent a message and the engine answered it ({answers} of {len(rounds)} rounds). A silent "
                              "controller cannot send, so this scanner's raw mode is normal mode, not listen-only.")
    if not rounds or not rounds[0]["selected"]:
        return "NO RAW MODE", "The scanner refused to open raw CAN, so it cannot listen passively this way."
    if not control_after:
        return "NO RESULT", "Ordinary reading also failed afterwards, so the missing answer means nothing. Unplug the scanner and try again."
    if not rounds[0]["accepted"]:
        return "NO RESULT", "The scanner opened raw mode but never confirmed taking the message, so the missing answer means nothing."
    return "NOT PROVEN", ("Raw mode opened but no answer came, while ordinary reading works. That fits a silent mode, but also a wrong "
                          "speed or a message the scanner never sent. It is NOT proof that listening is safe.")


async def run(adapter, records, say=print) -> tuple[str, str]:
    rounds = []
    await adapter.open()
    try:
        info = await adapter.identify()
        records.observation(kind="adapter", **info)
        say(f"Scanner generation {info['generation']}, firmware {info['firmware'] or 'not reported'}")
        volts = await adapter.voltage()
        records.observation(kind="voltage", volts=volts)
        if volts is None or volts < MIN_VOLTS:
            raise CannotTest(f"battery reads {volts} V; it should be at least {MIN_VOLTS} V")
        for request, what in ((b"\x01\x0c", "engine must be off"), (b"\x01\x0d", "car must be still")):
            reply = await adapter.request(ENGINE.target, request, 2.0)
            if not reply.ok or any(reply.message[2:]):
                raise CannotTest(f"the {what}, with the ignition on, and the engine unit must answer")
        before = await faults(adapter)
        if None in before.values():
            raise CannotTest("a fault list could not be read before the test, so nothing could be compared afterwards")
        for number in range(1, ROUNDS + 1):
            say(f"Round {number}: one read through raw mode ...")
            result = await adapter.raw_round()
            rounds.append(result)
            records.observation(kind="raw_round", round=number, **result)
            say("  the engine ANSWERED" if result["answer"] else "  no answer")
            if not result["answer"] or not result["closed"]:
                break
        control = await normal_read(adapter)
        after = await faults(adapter)
        name, text = verdict(rounds, control)
        others = sorted({can_id for r in rounds for can_id, _ in r["others"]})
        new = {k: sorted(set(after[k]) - set(before[k])) if after[k] is not None else "could not be read" for k in after}
        records.observation(kind="mode_result", result=name, control_after=control, faults_before=before, faults_after=after,
                            other_ids=others, other_messages=sum(len(r["others"]) for r in rounds))
        lines = [f"RESULT: {name}", text, "", f"Firmware tested: {info['firmware'] or 'not reported'}",
                 "Messages nobody asked for: " + (f"{sum(len(r['others']) for r in rounds)}, from IDs {', '.join(others[:30])}" if others else
                                                 "none" + (" (so no sign of broadcasts at the socket while raw mode was open)" if name == "NOT SILENT" else "")),
                 "New faults in engine, ABS and gateway: " + ("none" if not any(new.values()) else "; ".join(f"{BY_KEY[k].name}: {v}" for k, v in new.items() if v)),
                 "Ordinary reading afterwards: " + ("works" if control else "FAILED")]
        return name, "\n".join(lines)
    finally:
        await adapter.close()


def main() -> None:
    demo = "--demo" in sys.argv
    print("Scanner mode check" + (" (DEMO: pretend car)" if demo else "") + "\n\n"
          "This asks one question: is your scanner's raw CAN mode silent?\n"
          "It is NOT a passive test. It opens raw mode for about 1 second, up to 3 times, and sends one ordinary\n"
          "read request each time. It changes no settings and clears nothing.\n")
    if not demo and input("Car PARKED, handbrake ON, NEUTRAL, ignition ON, engine OFF. Type TEST to go on: ").strip().upper() != "TEST":
        return
    folder = ROOT / "results" / ("mode-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ("-demo" if demo else ""))
    if demo:
        from .simulator import RawSimulatedClient, SimulatedCar

        async def connect():
            return RawSimulatedClient(SimulatedCar(), silent_raw="--silent" in sys.argv)
    else:
        connect = ble.connect
    records = Records(folder)
    try:
        text = asyncio.run(run(ModeTestAdapter(connect, records), records))[1]
    except KeyboardInterrupt:
        text = "RESULT: NONE\nStopped by you."
    except Exception as exc:
        text = f"RESULT: NONE\nCould not finish: {exc or type(exc).__name__}"
        records.observation(kind="stopped", text=text)
    finally:
        records.close()
    (folder / "result.txt").write_text(text + "\n", encoding="utf-8")
    target = folder.parent / (folder.name + "-send-to-Claude.zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(folder.iterdir()):
            z.write(p, f"{folder.name}/{p.name}")
    print(f"\n{text}\n\nSend this file: {target}")


if __name__ == "__main__":
    main()
