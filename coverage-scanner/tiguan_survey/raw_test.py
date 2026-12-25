"""One raw CAN test for the real scanner and car.   python -m tiguan_survey.raw_test [--demo]

Questions: do messages nobody asked for reach the diagnostic socket, and can this scanner's raw mode send?
Order inside one raw session: listen without sending, send one ordinary read (coolant temperature), and only if
something was heard keep listening without sending again. If broadcasts exist, timed prompts mark pedal and lever use.

This is NOT a passive test: raw mode is probably normal mode, so the scanner acknowledges messages even while it only
listens. The one message is the only thing it can send in raw mode, it never sets a CAN speed, and no unknown command
is tried in search of a silent setting. The survey's own policy still refuses raw CAN.
"""
from __future__ import annotations

import asyncio
import sys
import time
import zipfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import ble, decode, framing
from .adapters import Disconnected, ObdElevenAdapter
from .car import BY_KEY, ENGINE
from .records import Records

ROOT = Path(__file__).resolve().parent.parent
OPEN_RAW, CLOSE = b"\x20\x01", b"\x20\x00"
FRAME = (0x7E0).to_bytes(4, "little") + b"\x08" + bytes.fromhex("0201050000000000")     # read coolant temperature
SEND_RAW = b"\x21" + len(FRAME).to_bytes(2, "little") + FRAME
MIN_VOLTS, MAX_SENDS = 12.0, 2
SETTLE, BEFORE, ANSWER, AFTER, QUIET = 6.0, 3.0, 1.0, 10.0, 0.5            # seconds
GET_READY, HOLD = 3.0, 4.0
ACTIONS = [("brake", "PRESS and HOLD the BRAKE pedal"), ("clutch", "Release the brake. PRESS and HOLD the CLUTCH pedal"),
           ("reverse", "Keep the clutch down and select REVERSE"), ("neutral", "Select NEUTRAL, then release the clutch"),
           ("accelerator", "PRESS and HOLD the ACCELERATOR pedal"), ("released", "Release everything")]
FAULT_UNITS = ("TP1F", "TP03", "7E0")
REPEATS = 5          # an ID must turn up this often before anything is sent to count as a broadcast


class CannotTest(Exception):
    pass


class RawTestAdapter(ObdElevenAdapter):
    raw_open, raw_used, phase = False, False, ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.frames: list[dict] = []
        self.accepted = 0

    def _check(self, payload, transport) -> None:
        if payload == OPEN_RAW or (payload == SEND_RAW and self.raw_open):
            return
        super()._check(payload, transport)

    def _notify(self, char, data) -> None:
        before = self.queue.qsize()
        super()._notify(char, data)
        if not self.phase:
            return
        for payload in list(self.queue._queue)[before:]:
            if payload == b"\x21\x00":
                self.accepted += 1
            elif payload[:2] == b"\x21\x00" and len(payload) >= 9 and int.from_bytes(payload[2:4], "little") == len(payload) - 4 \
                    and payload[8] == len(payload) - 9:
                self.frames.append({"t": time.monotonic(), "phase": self.phase, "raw_line": self.records.raw_seq,
                                    "id": int.from_bytes(payload[4:8], "little") & 0x1FFFFFFF, "data": payload[9:]})

    async def close(self) -> None:
        if self.raw_open:
            await self.leave_raw()
        await super().close()

    async def idle(self) -> bool:
        """Close whatever session is open and say whether the scanner confirmed it."""
        self.current = None
        return await self._command(CLOSE, None) is not None

    async def leave_raw(self) -> bool:
        """Confirmed closed = the scanner acknowledged it AND raw messages have stopped."""
        for _ in range(2):
            try:
                if await self.idle():
                    self.phase = "after closing"
                    await self.wait(QUIET)                       # messages already on their way over Bluetooth
                    seen = len(self.frames)
                    await self.wait(QUIET)
                    if len(self.frames) == seen:
                        self.raw_open, self.phase = False, ""
                        return True
            except Exception as exc:
                self.records.raw("note", text=f"leaving raw mode: {type(exc).__name__}: {exc}")
                break
        self.raw_open, self.phase = False, ""
        return False

    async def wait(self, seconds: float, until=None) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and not (until and until()):
            if self.client is None or not self.client.is_connected:
                raise Disconnected("Bluetooth disconnected")
            await asyncio.sleep(min(0.02, seconds))

    async def send_once(self) -> None:
        """The one message is a byte too long for a single Bluetooth write, so it goes out in two."""
        self._check(SEND_RAW, None)
        wire = next(w for key in range(0x80, 0x100) if len(w := framing.encode_with(SEND_RAW, key)) <= 40)
        self.records.raw("tx", payload=SEND_RAW.hex(), wire=wire.hex())
        for part in (wire[:20], wire[20:]):
            try:
                await asyncio.wait_for(self.client.write_gatt_char(self.char, part, response=True), 5)
            except Exception as exc:
                raise Disconnected(f"Bluetooth write failed: {type(exc).__name__}: {exc}") from exc


def is_answer(frame: dict) -> bool:
    """Exactly the engine's reply to the coolant request: 03 41 05 xx."""
    return frame["id"] == 0x7E8 and len(frame["data"]) >= 4 and frame["data"][:3] == b"\x03\x41\x05"


async def exact(adapter, request: bytes, size: int) -> bytes | None:
    """The value only if the reply has exactly the right length."""
    reply = await adapter.request(ENGINE.target, request, 2.0)
    return reply.message[2:] if reply.ok and len(reply.message) == 2 + size else None


async def require_parked(adapter) -> None:
    for request, size, what in ((b"\x01\x0c", 2, "engine speed"), (b"\x01\x0d", 1, "road speed")):
        value = await exact(adapter, request, size)
        if value is None:
            raise CannotTest(f"{what} did not come back as a complete, valid reading")
        if any(value):
            raise CannotTest(f"{what} is not zero; the car must be parked with the engine off and ignition on")


async def require_volts(adapter, records, when: str) -> float:
    volts = await adapter.voltage()
    records.observation(kind="voltage", volts=volts, when=when)
    if volts is None or volts < MIN_VOLTS:
        raise CannotTest(f"battery reads {volts} V {when}; it must be at least {MIN_VOLTS} V")
    return volts


async def faults(adapter) -> dict:
    out = {}
    for key in FAULT_UNITS:
        uds = key == "7E0"
        reply = await adapter.request(BY_KEY[key].target, b"\x19\x02\xaf" if uds else b"\x18\x02\xff\x00", 3.0)
        rows = (decode.uds_faults if uds else decode.kwp_faults)(reply.message) if reply.ok else []
        empty = reply.ok and not reply.message[3 if uds else 2:]
        out[key] = {f["id"]: f["status"] for f in rows} if rows or empty else None
    return out


async def raw_session(adapter, records, say) -> dict:
    out = {"selected": False, "sends": 0, "accepted": 0, "answered": False, "closed": None, "seconds": {}}

    async def phase(name, seconds, until=None):
        adapter.phase, started = name, time.monotonic()
        records.observation(kind="phase", phase=name, raw_from=records.raw_seq + 1)
        await adapter.wait(seconds, until)
        out["seconds"][name] = round(out["seconds"].get(name, 0) + time.monotonic() - started, 3)

    adapter.frames, adapter.accepted, adapter.current = [], 0, None
    adapter.raw_open, adapter.raw_used, adapter.phase = True, True, "before sending"
    try:
        out["selected"] = await adapter._command(OPEN_RAW, None) is not None
        if not out["selected"]:
            return out
        say("Raw mode open. Listening, sending nothing ...")
        await phase("before sending", BEFORE)
        heard = bool(adapter.frames)
        say(f"  {len(adapter.frames)} messages heard before sending anything")
        adapter.accepted = 0
        while out["sends"] < MAX_SENDS and not out["answered"]:
            out["sends"] += 1
            say("Sending one coolant temperature request ...")
            adapter.phase = "after sending"
            await adapter.send_once()
            await phase("after sending", ANSWER, lambda: any(map(is_answer, adapter.frames)))
            out["answered"] = any(map(is_answer, adapter.frames))
        out["accepted"] = adapter.accepted
        say("  the engine ANSWERED; nothing more will be sent" if out["answered"] else "  no answer")
        if out["answered"] or heard:                             # the CAN speed is right, so longer listening is reasonable
            say(f"Listening for {AFTER:.0f} more seconds, sending nothing ...")
            await phase("listening again", AFTER)
        if broadcasts(adapter.frames):
            say("\nBROADCASTS FOUND. Follow these prompts; do not press any key on the laptop.")
            for name, text in ACTIONS:
                say(f"  >>> {text}")
                await phase(f"getting ready: {name}", GET_READY)
                await phase(f"action: {name}", HOLD)
    finally:
        out["closed"] = await adapter.leave_raw()
    return out


def broadcasts(frames: list[dict]) -> list[int]:
    count = defaultdict(int)
    for f in frames:
        if f["phase"] == "before sending":
            count[f["id"]] += 1
    return sorted(i for i, n in count.items() if n >= REPEATS)


def conclude(session: dict, frames: list[dict], control: bool | None) -> dict:
    """Three separate answers. None of them is allowed to stand in for another."""
    steady = broadcasts(frames)
    early = [f for f in frames if f["phase"] == "before sending"]
    late = [f for f in frames if f["phase"] != "before sending" and not is_answer(f)]
    if not session["selected"]:
        heard = ("UNKNOWN", "The scanner refused to open raw CAN, so it could not listen.")
    elif steady:
        heard = ("YES", f"{len(steady)} message IDs repeated steadily before the test sent anything.")
    elif early:
        heard = ("UNCLEAR", "A few messages arrived before sending, but none repeated steadily. They could be leftovers of ordinary diagnostics.")
    elif late:
        heard = ("UNCLEAR", "Nothing arrived before sending, but messages other than the engine's answer came afterwards. The request may have caused them.")
    elif session["answered"]:
        heard = ("NONE SEEN", "Raw mode demonstrably received the engine's answer, and nothing else arrived.")
    else:
        heard = ("UNKNOWN", "Nothing at all was received, so it is not known whether raw mode was hearing the car.")
    if session["answered"]:
        sends = ("YES", "The engine answered a message sent in raw mode, so this mode is not silent.")
    elif session["selected"] and session["accepted"] and control:
        sends = ("NOT SHOWN", "The scanner took the message but no answer came. That can mean silent, a wrong speed or a lost message. It is not proof of silence.")
    else:
        sends = ("UNKNOWN", "The sending check did not run properly, so it says nothing.")
    return {"broadcasts": heard, "can_send": sends,
            "silent_setting": ("NOT TESTED", "Whether some other command selects a silent mode is a separate question. None is known, and guessing commands on a real scanner is unsafe.")}


def table(frames: list[dict], seconds: dict) -> list[str]:
    ids = defaultdict(list)
    for f in frames:
        ids[f["id"]].append(f)
    heard = seconds.get("before sending", 0)
    out = [f"{'ID':>8}  {'total':>6}  {'before sending':>14}  {'per second':>10}  different values"]
    for can_id, rows in sorted(ids.items()):
        early = sum(f["phase"] == "before sending" for f in rows)
        out.append(f"{can_id:>8X}  {len(rows):>6}  {early:>14}  {early / heard if heard else 0:>10.1f}  {len({f['data'] for f in rows})}")
    return out


async def run(adapter, records, say=print) -> tuple[dict, str]:
    await adapter.open()
    try:
        info = await adapter.identify()
        records.observation(kind="adapter", **info)
        say(f"Scanner generation {info['generation']}, firmware {info['firmware'] or 'not reported'}")
        await require_volts(adapter, records, "at the start")
        await require_parked(adapter)
        before = await faults(adapter)
        if None in before.values():
            raise CannotTest("a fault list could not be read before the test, so nothing could be compared afterwards")
        await require_parked(adapter)
        if not await adapter.idle():
            raise CannotTest("the scanner did not confirm closing ordinary diagnostics")
        say(f"Waiting {SETTLE:.0f} seconds so leftovers of ordinary diagnostics die away ...")
        await adapter.wait(SETTLE)
        volts = await require_volts(adapter, records, "just before raw mode")
        session = await raw_session(adapter, records, say)
        frames = adapter.frames
        for f in frames:
            records.observation(kind="can", id=f"{f['id']:X}", data=f["data"].hex(), phase=f["phase"], mono=round(f["t"], 4), raw_line=f["raw_line"])
        records.observation(kind="raw_session", **session)
        control = after = None
        if session["closed"]:                                    # never mix ordinary diagnostics with an open raw mode
            say("Raw mode confirmed closed. Checking ordinary diagnostics and faults ...")
            control = await exact(adapter, b"\x01\x0c", 2) is not None
            after = await faults(adapter)
        result = conclude(session, frames, control)
        changes = []
        for key in FAULT_UNITS if after else ():
            if after[key] is None:
                changes.append(f"{BY_KEY[key].name}: could not be read")
            else:
                changes += [f"{BY_KEY[key].name}: {code} {'NEW' if code not in before[key] else 'status changed'}"
                            for code, status in after[key].items() if before[key].get(code) != status]
        records.observation(kind="raw_result", **{k: v[0] for k, v in result.items()}, control=control, faults_before=before, faults_after=after)
        titles = (("broadcasts", "Do messages nobody asked for reach the socket?"), ("can_send", "Can raw mode send?"),
                  ("silent_setting", "Is there a separate silent setting?"))
        lines = [f"{title}  {result[key][0]}\n    {result[key][1]}" for key, title in titles]
        lines += ["", f"Firmware tested: {info['firmware'] or 'not reported'}   Battery before raw mode: {volts} V",
                  f"Requests sent in raw mode: {session['sends']}   Listening time: {sum(session['seconds'].values()):.0f} s, of which {session['seconds'].get('before sending', 0):.0f} s before sending",
                  "Raw mode closed: " + ("confirmed" if session["closed"] else "NOT CONFIRMED. Ordinary diagnostics were not run. UNPLUG the scanner for 10 seconds."),
                  "Ordinary reading afterwards: " + ("not tried" if control is None else "works" if control else "FAILED. Unplug the scanner for 10 seconds."),
                  "Faults in gateway, ABS and engine: " + ("not checked afterwards" if after is None else "no change" if not changes else "; ".join(changes))]
        if frames:
            lines += ["", f"Messages received: {len(frames)} (Bluetooth may be too slow to pass on every one)"] + table(frames, session["seconds"])
        return result, "\n".join(lines)
    finally:
        await adapter.close()


def main() -> None:
    demo = "--demo" in sys.argv
    print("Raw CAN test" + (" (DEMO: pretend car)" if demo else "") + "\n\n"
          "This is NOT a passive test. It opens raw CAN once, listens, and sends one ordinary read request (a second\n"
          "only if the first gets no answer). It changes no settings and clears nothing. If broadcasts are found it asks\n"
          "you to press pedals and select reverse, so sit in the driver's seat.\n")
    if not demo and input("Car PARKED, handbrake ON, NEUTRAL, ignition ON, engine OFF. Type TEST to go on: ").strip().upper() != "TEST":
        return
    folder = ROOT / "results" / ("raw-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ("-demo" if demo else ""))
    if demo:
        from .simulator import RawSimulatedClient, SimulatedCar

        async def connect():
            return RawSimulatedClient(SimulatedCar(), broadcasts=() if "--quiet" in sys.argv else (0x1A0, 0x280, 0x320))
    else:
        connect = ble.connect
    records = Records(folder)
    adapter = RawTestAdapter(connect, records)
    try:
        text = asyncio.run(run(adapter, records))[1]
    except KeyboardInterrupt:
        text = "NO RESULT: stopped by you. Unplug the scanner for 10 seconds before using it again."
    except Exception as exc:
        text = f"NO RESULT: {exc or type(exc).__name__}" + (
            "\nThis happened after raw mode was opened. UNPLUG the scanner for 10 seconds." if adapter.raw_used else "")
    finally:
        records.close()
    (folder / "result.txt").write_text(text + "\n", encoding="utf-8")
    target = folder.parent / (folder.name + "-send-to-Claude.zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(folder.iterdir()):
            z.write(p, f"{folder.name}/{p.name}")
    print(f"\n{'=' * 60}\n{text}\n{'=' * 60}\n\nSend this file: {target}")


if __name__ == "__main__":
    main()
