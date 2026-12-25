"""One raw CAN test for the real scanner and car.   python -m tiguan_survey.raw_test [--demo]

Questions: do messages nobody asked for reach the diagnostic socket, and can this scanner's raw mode send?
Raw mode starts with its receive filter closed to every ID but 7FF (firmware 1.2.2), so the filter has to be opened first.
Order inside one raw session: open the filter to one eighth of the IDs at a time and listen without sending; open it to all
IDs, listen, send one ordinary read (coolant temperature) and listen again with that same filter untouched. An answer shows
the filter was open to the engine's ID; it does not guarantee that every other ID passes.
Messages dropped inside the scanner cannot be counted, so the link is checked with a battery-voltage query (answered by the
scanner itself, nothing goes to the car) around each listening period, and any sign of loss rules out "none seen".
If broadcasts exist, timed prompts mark
pedal and lever use. Eighths, because every message at once may be more than Bluetooth can carry.

This is NOT a passive test: raw mode is probably normal mode, so the scanner acknowledges messages even while it only
listens. The one message is the only thing it can send in raw mode, the filter lasts only until raw mode closes, it never sets a CAN speed, and no unknown command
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
SLICE, EVERYTHING = 0x700, 0                        # filter masks: which ID bits must match
SETTLE, LISTEN, BEFORE_ALL, ANSWER, AFTER, QUIET = 6.0, 3.0, 5.0, 1.0, 10.0, 0.5            # seconds
GET_READY, HOLD = 3.0, 4.0
ACTIONS = [("brake", "PRESS and HOLD the BRAKE pedal"), ("clutch", "Release the brake. PRESS and HOLD the CLUTCH pedal"),
           ("reverse", "Keep the clutch down and select REVERSE"), ("neutral", "Select NEUTRAL, then release the clutch"),
           ("accelerator", "PRESS and HOLD the ACCELERATOR pedal"), ("released", "Release everything")]
FAULT_UNITS = ("TP1F", "TP03", "7E0")
MOMENT = 0.05        # messages closer together than this count as one arrival: Bluetooth delivers several at once
MOMENTS = 4          # a periodic ID must arrive at this many separate moments ...
STALL, UNEVEN = 0.3, 2.5   # ... with no silence, at either end or between, over 0.3 s or 2.5 average intervals
SLOW_LINK = 1000     # ms; a link check slower than this means messages were queueing up
KEPT = 0.8           # share of an ID's own-group rate that must survive with all IDs open
ALL_BEFORE, ALL_AFTER = "before sending all IDs", "listening again"
BUSY = 150           # messages per second; above this only one eighth of the IDs is recorded during the pedal prompts


def filter_commands(can_id: int, mask: int) -> tuple[bytes, bytes]:
    """Mask first, then ID, which puts both into use. Both are for 11-bit IDs, filter place 0."""
    return b"\x22\x01\x00" + mask.to_bytes(4, "little"), b"\x22\x02\x00\x00" + can_id.to_bytes(4, "little")


FILTERS = {c for n in range(8) for c in filter_commands(n << 8, SLICE)} | set(filter_commands(0, EVERYTHING))


class CannotTest(Exception):
    pass


class RawTestAdapter(ObdElevenAdapter):
    raw_open, raw_used, phase = False, False, ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.frames: list[dict] = []
        self.accepted = self.requests = 0                        # requests: how many have completely left for the scanner
        self.filter = None                                       # the confirmed filter, None while closed or changing
        self.phase_start = 0.0
        self.filter_commands = self.odd = 0                      # odd: raw-mode data that is not a complete CAN message
        self.links: list[dict] = []

    def _check(self, payload, transport) -> None:
        if payload == OPEN_RAW or (self.raw_open and (payload == SEND_RAW or payload in FILTERS)):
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
                now = time.perf_counter()                        # finer than time.monotonic on Windows
                self.frames.append({"t": now, "at": now - self.phase_start, "phase": self.phase, "raw_line": self.records.raw_seq,
                                    "requests": self.requests, "filter": self.filter,
                                    "id": int.from_bytes(payload[4:8], "little") & 0x1FFFFFFF, "data": payload[9:]})
            elif payload[:1] == b"\x21":
                self.odd += 1

    async def link_check(self, when: str) -> bool:
        """Battery voltage from the scanner itself. A reply means the link is alive and shows how far behind it is."""
        started = time.perf_counter()
        volts = await self.voltage()
        ms = round((time.perf_counter() - started) * 1000)
        self.links.append({"when": when, "volts": volts, "ms": ms if volts is not None else None})
        self.records.observation(kind="link_check", **self.links[-1])
        return volts is not None

    async def close(self) -> None:
        if self.raw_open:
            await self.leave_raw()
        await super().close()

    async def idle(self) -> bool:
        """Close whatever session is open and say whether the scanner confirmed it."""
        self.current = None
        return await self._command(CLOSE, None, 4.0) is not None

    async def set_filter(self, can_id: int, mask: int) -> bool:
        self.filter = None
        for command in filter_commands(can_id, mask):
            self.filter_commands += 1
            if await self._command(command, None) is None:
                return False
        self.filter = can_id, mask
        return True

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
        for number, part in enumerate((wire[:20], wire[20:])):
            self.requests += number                              # complete only with the second part; nothing earlier can be its answer
            try:
                await asyncio.wait_for(self.client.write_gatt_char(self.char, part, response=True), 5)
            except Exception as exc:
                raise Disconnected(f"Bluetooth write failed: {type(exc).__name__}: {exc}") from exc


def is_answer(frame: dict) -> bool:
    """The engine's reply to the coolant request (03 41 05 xx), received after a request had completely left."""
    return frame["requests"] > 0 and is_coolant(frame)


def is_coolant(frame: dict) -> bool:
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
    out = {"selected": False, "filter": None, "action_filter": None, "sends": 0, "accepted": 0, "answered": False, "answer_filter": None, "all_ids_held": None, "closed": None, "seconds": {}}

    async def phase(name, seconds, until=None):
        adapter.phase, adapter.phase_start, started = name, time.perf_counter(), time.monotonic()
        for f in adapter.frames:
            if f["phase"] == name and early(f):                  # arrived as the filter opened, just before the clock started
                f["at"] = f["t"] - adapter.phase_start
        records.observation(kind="phase", phase=name, raw_from=records.raw_seq + 1)
        await adapter.wait(seconds, until)
        out["seconds"][name] = round(out["seconds"].get(name, 0) + time.monotonic() - started, 3)

    adapter.frames, adapter.accepted, adapter.requests, adapter.filter, adapter.current = [], 0, 0, None, None
    adapter.links, adapter.filter_commands, adapter.odd = [], 0, 0
    damaged, broken = adapter.damaged, adapter.reader.broken
    adapter.raw_open, adapter.raw_used, adapter.phase = True, True, "opening"
    try:
        out["selected"] = await adapter._command(OPEN_RAW, None) is not None
        if not out["selected"]:
            return out
        say("Raw mode open. Listening to one eighth of the IDs at a time, sending nothing ...")
        for n in range(8):
            adapter.phase, seen = group(n << 8), len(adapter.frames)
            if not await adapter.set_filter(n << 8, SLICE):
                out["filter"] = False
                return out
            await phase(group(n << 8), LISTEN)
            say(f"  IDs {n}00-{n}FF: {len(adapter.frames) - seen} messages")
            if not await adapter.link_check(group(n << 8)):
                return out                                       # a scanner that stops answering is sent nothing more
        adapter.phase, seen = ALL_BEFORE, len(adapter.frames)
        if not await adapter.set_filter(0, EVERYTHING):
            out["filter"] = False
            return out
        out["filter"], held = True, adapter.filter_commands      # from here to the end of the listening the filter is not touched
        say("Listening to all IDs at once, sending nothing ...")
        await phase(ALL_BEFORE, BEFORE_ALL)
        say(f"  all IDs: {len(adapter.frames) - seen} messages")
        if not await adapter.link_check(ALL_BEFORE):
            return out
        while out["sends"] < MAX_SENDS and not out["answered"]:
            out["sends"] += 1
            say("Sending one coolant temperature request ...")
            adapter.phase, adapter.accepted = "after sending", 0
            await adapter.send_once()
            await phase("after sending", ANSWER, lambda: any(map(is_answer, adapter.frames)))
            out["answered"] = any(map(is_answer, adapter.frames))
            out["accepted"] += adapter.accepted
        answer = next(filter(is_answer, adapter.frames), None)
        out["answered"] = answer is not None
        if answer and answer["filter"]:
            out["answer_filter"] = filter_name(*answer["filter"])
        say("  the engine ANSWERED; nothing more will be sent" if out["answered"] else "  no answer")
        say(f"Listening to all IDs for {AFTER:.0f} more seconds, filter unchanged, sending nothing ...")
        await phase(ALL_AFTER, AFTER)
        out["all_ids_held"] = adapter.filter_commands == held and adapter.filter == (0, EVERYTHING)
        if not await adapter.link_check(ALL_AFTER):
            return out
        if broadcasts(adapter.frames, out["seconds"]):
            choice = action_filter(adapter.frames)
            if not await adapter.set_filter(*choice):
                return out
            out["action_filter"] = filter_name(*choice)
            say("\nBROADCASTS FOUND. Follow these prompts; do not press any key on the laptop.")
            for name, text in ACTIONS:
                say(f"  >>> {text}")
                await phase(f"getting ready: {name}", GET_READY)
                await phase(f"action: {name}", HOLD)
            await adapter.link_check("pedal prompts")
    finally:
        out["damaged"], out["broken"], out["odd"] = adapter.damaged - damaged, adapter.reader.broken - broken, adapter.odd
        out["links"] = adapter.links
        out["closed"] = await adapter.leave_raw()
    return out


def filter_name(can_id: int, mask: int) -> str:
    return "all IDs" if mask == EVERYTHING else f"{can_id:03X}-{can_id + 0xFF:03X}"


def early(frame: dict) -> bool:
    return frame["phase"] == "opening" or frame["phase"].startswith("before sending")


def action_filter(frames: list[dict]) -> tuple[int, int]:
    """Everything if Bluetooth can carry it; otherwise 200-2FF, where this platform's engine and pedal messages usually
    are, or the busiest other eighth."""
    count = defaultdict(int)
    for f in filter(early, frames):
        count[f["id"] & SLICE] += 1
    if sum(count.values()) / LISTEN <= BUSY:
        return 0, EVERYTHING
    return (0x200 if count[0x200] else max(count, key=count.get)), SLICE


def timing(times: list[float], window: float) -> dict:
    """Periodic = arrivals spread evenly over the whole listening window. Anything else, bursts included, is irregular."""
    times, moments = sorted(times), []
    for t in times:
        if not moments or t - moments[-1] > MOMENT:
            moments.append(t)
    gaps = [b - a for a, b in zip(moments, moments[1:])]
    mean = sum(gaps) / len(gaps) if gaps else None
    silence = max([b - a for a, b in zip(times, times[1:])] + [times[0], window - times[-1]])
    steady = len(moments) >= MOMENTS and silence <= max(STALL, UNEVEN * mean)
    ms = lambda value: None if value is None else round(value * 1000)
    return {"count": len(times), "moments": len(moments), "window_ms": ms(window), "first_ms": ms(times[0]), "last_ms": ms(times[-1]),
            "average_between_moments_ms": ms(mean), "longest_silence_ms": ms(silence), "pattern": "periodic" if steady else "irregular"}


def timings(frames: list[dict], seconds: dict, phase: str = "") -> dict[int, dict]:
    """Per ID, from the window its own group was listened to (or from one named phase)."""
    times = defaultdict(list)
    for f in frames:
        if f["phase"] == (phase or group(f["id"])):
            times[f["id"]].append(f["at"])
    return {i: timing(t, seconds[phase or group(i)]) for i, t in sorted(times.items()) if (phase or group(i)) in seconds}


def group(can_id: int) -> str:
    return f"before sending {can_id >> 8:X}00-{can_id >> 8:X}FF"


def broadcasts(frames: list[dict], seconds: dict) -> list[int]:
    """IDs that were periodic before anything was sent, in their own group's window or with all IDs open."""
    return sorted({i for phase in ("", ALL_BEFORE) for i, t in timings(frames, seconds, phase).items() if t["pattern"] == "periodic"})


def losses(session: dict, frames: list[dict]) -> list[str]:
    """Every sign that messages may have been lost or never delivered. Empty does not prove that none were."""
    out = [f"{session[key]} {what}" for key, what in (("damaged", "damaged Bluetooth messages"), ("broken", "breaks in the Bluetooth data"),
                                                     ("odd", "incomplete or refused raw messages")) if session.get(key)]
    links = session.get("links", [])
    dead, slow = [k["when"] for k in links if k["ms"] is None], [k["when"] for k in links if k["ms"] is not None and k["ms"] > SLOW_LINK]
    if dead:
        out.append("the scanner stopped answering after: " + ", ".join(dead))
    if slow:
        out.append("the scanner answered late after: " + ", ".join(slow))
    if session["selected"] and session["filter"] and ALL_AFTER not in [k["when"] for k in links]:
        out.append("the listening was not completed")
    alone, together = timings(frames, session["seconds"]), timings(frames, session["seconds"], ALL_BEFORE)
    rate = lambda t: t["count"] / t["window_ms"] if t and t["window_ms"] else 0
    thinner = [i for i, t in alone.items() if t["pattern"] == "periodic" and rate(together.get(i)) < KEPT * rate(t)]
    if thinner:
        out.append(f"{len(thinner)} of the periodic IDs arrived less often, or not at all, with all IDs open")
    return out


def proof(session: dict) -> str:
    """What an answer does and does not show about the receive filter."""
    if not session["answered"]:
        return "The scanner accepted the filter commands, but that was not confirmed by an answer."
    if session["answer_filter"] == "all IDs":
        return ("The answer came with the filter set to all IDs. It confirms that 7E8 passes that setting; "
                "it does not guarantee that every other ID does.")
    return "The answer came while the filter was being changed, so it does not show which setting was open."


def conclude(session: dict, frames: list[dict], control: bool | None) -> dict:
    """Three separate answers. None of them is allowed to stand in for another."""
    steady, lost = broadcasts(frames, session["seconds"]), losses(session, frames)
    before = [f for f in frames if early(f)]
    late = [f for f in frames if not early(f) and not is_answer(f)]
    if not session["selected"]:
        heard = ("UNKNOWN", "The scanner refused to open raw CAN, so it could not listen.")
    elif session["filter"] is None and not steady:
        heard = ("UNKNOWN", "The listening was cut short: " + "; ".join(lost) + ". Nothing was sent.")
    elif not session["filter"] and not steady:
        heard = ("UNKNOWN", "The scanner refused to open its receive filter, so it could not listen properly.")
    elif steady:
        heard = ("YES", f"{len(steady)} message IDs arrived evenly through a whole listening window, before the test sent anything.")
    elif before:
        heard = ("UNCLEAR", "Messages arrived before sending, but none arrived evenly through its listening window. Bursts, slow messages and leftovers of ordinary diagnostics look like this. See the timing below.")
    elif late:
        heard = ("UNCLEAR", "Nothing arrived before sending, but messages other than the engine's answer came afterwards. The request may have caused them.")
    elif session["selected"] and lost:
        heard = ("UNKNOWN", "Nothing but at most the engine's answer arrived, but reception had problems, so broadcasts may have been missed: " + "; ".join(lost) + ".")
    elif session["answered"] and session["answer_filter"] == "all IDs" and session["all_ids_held"]:
        heard = ("NONE SEEN", "Only the engine's answer arrived, the scanner kept responding and no sign of lost messages was found. "
                              "This is evidence against broadcasts at the socket, not proof. " + proof(session))
    elif session["answered"]:
        heard = ("UNKNOWN", "Only the engine's answer arrived, but it is not certain that the filter stayed open to all IDs.")
    else:
        heard = ("UNKNOWN", "Nothing at all was received, not even the engine's answer, so it is not known whether raw mode was hearing the car.")
    if session["answered"] and any(map(is_coolant, before)):
        sends = ("UNCLEAR", "A coolant reply came after the request, but one had also arrived before it, so something else may be asking for it.")
    elif session["answered"]:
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
    out = [f"{'ID':>8}  {'total':>6}  {'before sending':>14}  {'moments':>7}  {'average gap':>11}  {'longest silence':>15}  {'pattern':>9}  different values"]
    known = timings(frames, seconds)
    for can_id, rows in sorted(ids.items()):
        t = known.get(can_id)
        when = f"{t['moments']:>7}  {t['average_between_moments_ms'] or 0:>8} ms  {t['longest_silence_ms']:>12} ms  {t['pattern']:>9}" if t else f"{'-':>7}  {'-':>11}  {'-':>15}  {'-':>9}"
        out.append(f"{can_id:>8X}  {len(rows):>6}  {sum(map(early, rows)):>14}  {when}  {len({f['data'] for f in rows})}")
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
            records.observation(kind="can", id=f"{f['id']:X}", data=f["data"].hex(), phase=f["phase"], at_ms=round(f["at"] * 1000, 1),
                                requests_sent=f["requests"], filter=filter_name(*f["filter"]) if f["filter"] else None, raw_line=f["raw_line"])
        for name in ("", ALL_BEFORE, ALL_AFTER):
            for can_id, evidence in timings(frames, session["seconds"], name).items():
                records.observation(kind="timing", id=f"{can_id:X}", phase=name or group(can_id), **evidence)
        records.observation(kind="raw_session", **session)
        control = after = None
        if session["closed"]:                                    # never mix ordinary diagnostics with an open raw mode
            say("Raw mode confirmed closed. Checking ordinary diagnostics and faults ...")
            control = await exact(adapter, b"\x01\x0c", 2) is not None
            after = await faults(adapter)
        lost = losses(session, frames)
        records.observation(kind="reception", signs_of_loss=lost, links=session["links"])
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
                  "How the filter commands work is known from firmware 1.2.2 only.",
                  f"Requests sent in raw mode: {session['sends']}   Listening time: {sum(session['seconds'].values()):.0f} s, of which {sum(v for k, v in session['seconds'].items() if k.startswith('before')):.0f} s before sending",
                  "Receive filter: " + (proof(session) if session["filter"] else "not opened to all IDs"),
                  "Same all-IDs filter through the request and the listening after it: " + {True: "yes", False: "NO", None: "not reached"}[session["all_ids_held"]],
                  "Signs of lost messages: " + ("; ".join(lost) if lost else "none (messages dropped inside the scanner cannot be counted)"),
                  "Link checks: " + (", ".join("no reply" if k["ms"] is None else f"{k['ms']} ms" for k in session["links"]) or "none"),
                  *([f"Pedal prompts recorded: {session['action_filter']}"] if session["action_filter"] else []),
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
          "This is NOT a passive test. It opens raw CAN once, listens for about 40 seconds, and sends one ordinary read\n"
          "request (a second only if the first gets no answer). It changes no car settings and clears nothing. If broadcasts are found it asks\n"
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
