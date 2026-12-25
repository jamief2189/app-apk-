"""Find which readable bytes follow the brake, clutch, gear lever and so on. Engine off, handbrake on.

Order is rest, action, rest, action. A byte is a candidate only if both rests agree, both actions
agree, and the two differ. That is evidence of a link, not a final decode.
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
    ("headlights", "switch the dipped headlights on (rest = off)", (BCM, CLUSTER)),
    ("driver's door", "open the driver's door (rest = closed)", (BCM, CLUSTER, DOOR)),
]


async def snapshot(survey: Survey, items, purpose: str) -> dict:
    out = {}
    for unit, req in items:
        row = await survey.ask(unit, req, purpose=purpose, reuse=False)
        if row["status"] == "positive":
            out[unit.target.key, req.hex()] = (bytes.fromhex(row["reply"]), row["seq"])
    return out


def candidates(passes: list[dict]) -> list[dict]:
    rest1, act1, rest2, act2 = passes
    found = []
    for key in rest1:
        if not all(key in p for p in passes):
            continue
        a, b, c, d = (p[key][0] for p in passes)
        if len({len(a), len(b), len(c), len(d)}) != 1:
            continue
        changed = [i for i in range(len(a)) if a[i] == c[i] and b[i] == d[i] and a[i] != b[i]]
        if changed:
            found.append({"unit": key[0], "request": key[1], "bytes": changed, "rest": a.hex(), "active": b.hex(),
                          "evidence": [p[key][1] for p in passes]})
    return found


async def run(survey: Survey, prompt) -> None:
    rpm = await survey.ask(ENGINE_UNIT, b"\x01\x0c", purpose="safety", reuse=False)
    if rpm["status"] != "positive" or any(bytes.fromhex(rpm["reply"])[2:]):
        raise Stop("the engine must be off (ignition on) for this step")
    if not survey.readable():
        raise Stop("run steps 1 and 2 first, so there is something to compare")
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
            passes.append(await snapshot(survey, items, f"guided {name} {number + 1}"))
        found = candidates(passes)
        survey.records.observation(kind="action", action=name, skipped=False, compared=len(items), candidates=found)
        survey.say(f"  {len(found)} readings followed the {name}. You can let go")
    survey.finish("guided")

