"""Find which readable bytes follow the brake, clutch, gear lever and so on. Engine off, handbrake on.

Order is rest, action, rest, action. A byte is a candidate if the rests sit together, the actions sit
together, and the gap between them is clearly wider than either spread (so a position sensor counts,
not only a switch). If the first pair shows no change, a large change in the second pair is kept as
"half": a pedal was probably pressed at the wrong moment. All of it is evidence, not a final decode.
"""
from __future__ import annotations

from .car import ENGINE as ENGINE_UNIT
from .survey import Stop, Survey

ENGINE, ABS, EPB, BCM, CLUSTER, COLUMN, PARK, DOOR = "7E0", "TP03", "TP19", "TP20", "714", "70C", "70A", "74A"
ACTIONS = [
    ("accelerator", "press the accelerator pedal right down (this one checks the method works)", (ENGINE,)),
    ("brake", "press and hold the brake pedal firmly", (ENGINE, ABS, EPB, BCM, COLUMN)),
    ("clutch", "press and hold the clutch pedal right down", (ENGINE, EPB, BCM, COLUMN)),
    ("first gear", "hold the clutch down and select 1st gear (rest = neutral, clutch still down)", (ENGINE, EPB, BCM, CLUSTER)),
    ("third gear", "hold the clutch down and select 3rd gear (rest = neutral, clutch still down)", (ENGINE, EPB, BCM, CLUSTER)),
    ("reverse gear", "hold the clutch down and select reverse (rest = neutral, clutch still down)", (ENGINE, EPB, BCM, CLUSTER, PARK)),
    ("headlights", "put the gear lever in NEUTRAL first, then switch the dipped headlights on (rest = off)", (BCM, CLUSTER)),
    ("driver's door", "open the driver's door (rest = closed)", (BCM, CLUSTER, DOOR)),
]


async def snapshot(survey: Survey, items, purpose: str, silent: set) -> dict:
    out = {}
    for unit, req in items:
        if (unit.target.key, req) in silent:                  # each silent item costs seconds, every pass
            continue
        row = await survey.ask(unit, req, purpose=purpose, reuse=False)
        if row["status"] == "no_response":
            silent.add((unit.target.key, req))
        if row["status"] == "positive":
            out[unit.target.key, req.hex()] = (bytes.fromhex(row["reply"]), row["seq"])
    return out


def follows(a: int, b: int, c: int, d: int) -> str | None:
    """a, c = rest; b, d = action."""
    gap = max(min(b, d) - max(a, c), min(a, c) - max(b, d))
    if gap > 0 and gap >= 3 * max(abs(a - c), abs(b - d)):
        return "yes"
    if abs(a - b) <= 1 and abs(c - d) >= 32:
        return "half"
    return None


def candidates(passes: list[dict]) -> list[dict]:
    rest1, act1, rest2, act2 = passes
    found = []
    for key in rest1:
        if not all(key in p for p in passes):
            continue
        a, b, c, d = (p[key][0] for p in passes)
        if len({len(a), len(b), len(c), len(d)}) != 1:
            continue
        results = {i: follows(a[i], b[i], c[i], d[i]) for i in range(len(a))}
        for result in ("yes", "half"):
            changed = [i for i, r in results.items() if r == result]
            if changed:
                rest, active = (a, b) if result == "yes" else (c, d)
                found.append({"unit": key[0], "request": key[1], "result": result, "bytes": changed, "rest": rest.hex(),
                              "active": active.hex(), "evidence": [p[key][1] for p in passes]})
                break
    return found


async def run(survey: Survey, prompt) -> None:
    rpm = await survey.ask(ENGINE_UNIT, b"\x01\x0c", purpose="safety", reuse=False)
    if rpm["status"] != "positive" or any(bytes.fromhex(rpm["reply"])[2:]):
        raise Stop("the engine must be off (ignition on) for this step")
    if not survey.readable():
        raise Stop("run steps 1 and 2 first, so there is something to compare")
    silent: set = set()
    for name, how, keys in ACTIONS:
        items = survey.readable(set(keys))
        if not items:
            continue
        if (await prompt(f"\n{name.upper()} - you will {how}.\nAbout {len(items)} readings, four times. "
                         "Get into the REST position, then press Enter (s = skip): ")).strip().lower() == "s":
            survey.records.observation(kind="action", action=name, skipped=True)
            continue
        await survey.require_stationary()
        passes = []
        for number, text in enumerate(("", "Now ACTION: do it and HOLD, then press Enter: ",
                                       "Back to REST, then press Enter: ", "ACTION again and HOLD, then press Enter: ")):
            if text:
                await prompt(text)
            survey.say("  reading, hold still ...")
            passes.append(await snapshot(survey, items, f"guided {name} {number + 1}", silent))
        found = candidates(passes)
        survey.records.observation(kind="action", action=name, skipped=False, compared=len(items), candidates=found)
        if any(f["result"] == "half" for f in found):
            survey.say("  Something changed only the second time. Was it already pressed at the first REST? That is fine, carry on.")
        survey.say(f"  {len(found)} readings followed the {name}. You can let go")
    survey.finish("guided")

