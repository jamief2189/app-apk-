"""Side by side: what Atlas already has, and what this survey would ask. Built from the real unit table."""
from __future__ import annotations

from .car import UNITS
from .report import TOPICS


def rows(baseline: dict | None) -> list[dict]:
    items = (baseline or {}).get("items", {})
    out = []
    for unit in UNITS:
        key = unit.target.key
        mine = {k.split(":")[1]: v for k, v in items.items() if k.startswith(key + ":")}
        live = {r: v for r, v in mine.items() if (r.startswith("01") or (r.startswith("22") and not r.startswith("22f1"))) and
                not (r.startswith("01") and int(r[2:], 16) % 0x20 == 0)}
        asked = {int(r[2:], 16) for r in mine if r.startswith("22") and len(r) == 6}
        wide = sum(n not in asked for low, high in unit.ranges for n in range(low, high + 1))
        out.append({"unit": unit, "has": {r: v["name"] for r, v in live.items() if v["answered"]},
                    "refused": sum(not v["answered"] for v in live.values()),
                    "new": "255 measuring groups" if unit.groups else f"{wide} identifiers" if wide else "nothing (faults only)",
                    "step": "" if not (unit.groups or wide) else "2" if unit.priority else "6 (optional)",
                    "minutes": unit.seconds / 60 if unit.groups or wide else 0})
    return out


def text(baseline: dict | None, full: bool = True) -> str:
    table = rows(baseline)
    out = ["# Atlas compared with this scanner: 2016 Tiguan", "",
           "| Unit | Atlas reads now | Refused to Atlas | New for this scanner to try | Step |", "|---|---|---|---|---|"]
    out += [f"| {r['unit'].label} {r['unit'].name} | {len(r['has'])} | {r['refused']} | {r['new']} | {r['step']} |" for r in table]
    for step, wanted in (("2", "2"), ("6", "6 (optional)")):
        out.append(("" if step == "6" else "\n") + f"Step {step} time limit: {sum(r['minutes'] for r in table if r['step'] == wanted):.1f} minutes at most.")
    out += ["", "Requests Atlas has already made, answered or refused, are skipped in steps 2 and 6.",
            "What an untried group or identifier contains is unknown until the car answers, so sensor names cannot be promised."]
    if not full:
        return "\n".join(out)
    named = [(r["unit"], req, name) for r in table for req, name in sorted(r["has"].items())]
    out += ["", "# Items Atlas already reads, by topic"]
    used = set()
    for topic, words in [*TOPICS.items(), ("Everything else", ("",))]:
        mine = [n for n in named if n not in used and any(w in (n[2] or "").lower() for w in words)]
        used.update(mine)
        out += ["", f"## {topic}: {len(mine)}", ""] + [f"- {u.name} `{req}`: {name or 'read by Atlas; its name is not in the export'}" for u, req, name in mine]
    return "\n".join(out) + "\n"
