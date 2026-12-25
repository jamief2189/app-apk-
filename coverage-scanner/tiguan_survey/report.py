"""summary.txt, coverage.csv and a zip to send back. Built only from the saved evidence files."""
from __future__ import annotations

import csv
import re
import zipfile
from pathlib import Path

from . import decode
from .car import BY_KEY, ORDER, UNITS

TOPICS = {
    "Fuel": ("fuel", "consumption"), "Temperatures": ("temp",), "Battery": ("battery", "voltage", "generator"),
    "Fluids": ("oil", "adblue", "reagent", "reducing", "washer", "coolant level"), "Mileage and service": ("odometer", "mileage", "distance", "service"),
    "Brake": ("brake",), "Clutch": ("clutch",), "Gear": ("gear",),
}
VIN = re.compile(rb"W[A-HJ-NPR-Z0-9]{16}")


def write(folder: Path, baseline: dict | None, passive_reason: str) -> Path:
    folder = Path(folder)
    items = (baseline or {}).get("items", {})
    from .records import read_lines
    obs = read_lines(folder / "observations.jsonl")
    decoded = read_lines(folder / "decoded.jsonl")
    requests = [o for o in obs if o["kind"] == "request"]
    latest, idle = {}, {}
    for r in requests:
        if r["purpose"] == "survey":
            latest[r["unit"], r["request"]] = r
        elif r["purpose"] == "idle" and r["status"] == "positive":
            idle[r["unit"], r["request"]] = r
    names = {}
    for d in (d for d in decoded if d["purpose"] == "survey"):
        names.setdefault((d["unit"], d["request"]), []).append(f"{d['name']}={d['value']} {d.get('measure') or ''}".strip())
    for key, r in latest.items():                              # groups are decoded afresh, so older results gain newer names
        if key[1].startswith("21") and r["status"] == "positive":
            fields = decode.group(bytes.fromhex(r["reply"])[2:], key[0], int(key[1][2:4], 16)) or []
            names[key] = [f"{f.get('name') or 'field ' + str(f['field'])}={f['value']} {f['unit'] or ''}".strip() for f in fields if f["value"] not in (None, "-")]
    follows = {}
    actions = [o for o in obs if o["kind"] == "action"]
    for a in actions:
        for c in a.get("candidates", []):
            follows.setdefault((c["unit"], c["request"]), []).append(f"{a['action']} (byte {', '.join(map(str, c['bytes']))})")

    readable = {k: r for k, r in latest.items() if r["status"] == "positive" and
                (k[1][:2] in ("01", "21") or (k[1].startswith("22") and not k[1].startswith("22f1")))
                and not (k[1][:2] == "01" and int(k[1][2:4], 16) % 0x20 == 0)}
    for joined, item in items.items():                         # Atlas has these; the survey did not repeat them
        key = tuple(joined.split(":"))
        if item["answered"] and key[0] in BY_KEY and key not in readable and re.match(r"01|22(?!f1)", key[1]):
            readable[key] = {"unit_name": BY_KEY[key[0]].name, "reply": "", "seq": ""}
    rows = []
    for key, r in sorted(readable.items(), key=lambda kv: (ORDER[kv[0][0]], kv[0][1])):
        base = items.get(":".join(key))
        in_atlas = bool(base and base["answered"])
        first = names.get(key, [""])
        rows.append({"unit": key[0], "unit_name": r["unit_name"], "request": key[1], "reply": r["reply"],
                     "reply_engine_idling": idle.get(key, {}).get("reply", ""),
                     "changed_when_idling": "yes" if key in idle and idle[key]["reply"] != r["reply"] else ("no" if key in idle else ""),
                     "name": (base or {}).get("name") or "", "decoded": "; ".join(dict.fromkeys(first))[:400],
                     "atlas": ("already read" if in_atlas else "NEW") if items else "unknown",
                     "follows_action": "; ".join(follows.get(key, [])), "evidence_line": r["seq"]})
    with open(folder / "coverage.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["unit"])
        writer.writeheader()
        writer.writerows(rows)

    out = ["ATLAS COVERAGE SURVEY - parked 2016 Tiguan", ""]
    for a in [o for o in obs if o["kind"] == "adapter"][-1:]:
        out.append(f"Scanner generation {a.get('generation')}, firmware {a.get('firmware') or 'not reported'}")
    out += [f"Passive CAN: not used. {passive_reason}", ""]
    finished = [o["what"] for o in obs if o["kind"] == "finished"]
    out.append("Steps finished: " + (", ".join(dict.fromkeys(finished)) or "none"))
    for text in dict.fromkeys(o["text"] for o in obs if o["kind"] in ("limit", "stopped")):
        out.append(("Note: " if "does not offer" in text else "NOT COMPLETE: ") + text)
    volts = [o["volts"] for o in obs if o["kind"] == "voltage" and o["volts"]]
    if volts:
        out.append(f"Battery during test: {min(volts)} to {max(volts)} V")
    out += ["", "FAULTS (list for each unit, then any freeze-frame or extended data; raw)"]
    for unit in UNITS:
        key = unit.target.key
        listing = latest.get((key, "1902af" if unit.target.transport == "uds" else "1802ff00"))
        if not listing:
            last = [r for r in requests if r["unit"] == key and r["purpose"] == "survey"]
            out.append(f"  {unit.label} {unit.name}: " + (f"NOT READ ({last[-1]['status']})" if last else "not asked"))
            continue
        if listing["status"] != "positive":
            if listing["status"] != "negative":
                out.append(f"  {unit.label} {unit.name}: NOT READ ({listing['status']})")
                continue
            out.append(f"  {unit.label} {unit.name}: refused (code {listing['nrc']})")
            continue
        message = bytes.fromhex(listing["reply"])
        faults = decode.uds_faults(message) if unit.target.transport == "uds" else decode.kwp_faults(message)
        if not faults and message[3 if unit.target.transport == "uds" else 2:]:
            out.append(f"  {unit.label} {unit.name}: reply layout not understood, raw {listing['reply']}")
            continue
        out.append(f"  {unit.label} {unit.name}: " + ("no faults listed" if not faults else ""))
        for fault in faults:
            out.append(f"      fault {fault.get('number') or fault['id'].upper()} status {fault['status']}")
            for (k, req), r in latest.items():
                if k == key and fault["id"] in req and req[:2] in ("19", "12", "17"):
                    kind = {"1904": "snapshot", "1906": "extended", "1200": "freeze frame", "17": "status"}.get(req[:4], "status")
                    extra = decode.engine_extended(bytes.fromhex(r["reply"])) if key == "7E0" and req.startswith("1906") and r["status"] == "positive" else None
                    frame = decode.kwp_freeze(bytes.fromhex(r["reply"])) if req[:4] == "1200" and r["status"] == "positive" else None
                    if frame:
                        values = ", ".join(f"{v['value']} {v['unit']}" for v in frame["values"] or [])
                        out.append(f"          {frame['kind'] or 'type not known'}; seen {frame['times']} times; at {frame['km']} km, {frame['clock']}"
                                   f", date {frame['date'] or 'not set by the car'}; then: {values}")
                    out.append(f"          {kind}: " + (r["reply"] if r["status"] == "positive" else f"{r['status']} {r['nrc'] or ''}")
                               + (f"  (seen {extra['times']} times, at {extra['km']} km)" if extra else ""))
    for service, title in (("03", "stored"), ("07", "pending"), ("0a", "permanent")):
        r = latest.get(("7E0", service))
        if r and r["status"] == "positive":
            body = bytes.fromhex(r["reply"])[2:]
            codes = [decode.sae_code(body[i:i + 2]) for i in range(0, len(body) - 1, 2) if any(body[i:i + 2])]
            out.append(f"  Emission codes, {title}: {', '.join(codes) or 'none'}")
        else:
            out.append(f"  Emission codes, {title}: not read ({r['nrc'] if r else 'no reply'})")
    frames = [d for d in decoded if d["request"].startswith("02")]
    out.append("  Standard freeze frame: " + ("; ".join(f"{d['name'][14:]} {d['value']} {d['measure']}" for d in frames) if frames else "none stored or not offered"))

    out += ["", f"READABLE ITEMS: {len(rows)}" + (f", of which {sum(r['atlas'] == 'NEW' for r in rows)} are new to Atlas" if items else "")]
    for unit in UNITS:
        mine = [r for r in rows if r["unit"] == unit.target.key]
        if mine:
            out.append(f"  {unit.label} {unit.name}: {len(mine)}" + (f" ({sum(r['atlas'] == 'NEW' for r in mine)} new)" if items else ""))
    named = [(unit, number, f) for unit in UNITS if unit.groups for number in range(1, 256)
             if (r := latest.get((unit.target.key, f"21{number:02x}"))) and r["status"] == "positive"
             for f in decode.group(bytes.fromhex(r["reply"])[2:], unit.target.key, number) or [] if f.get("name")]
    if named:
        out += ["", "NAMED MEASURING-GROUP VALUES (from the first reading)"]
        out += [f"  {u.name} group {n} field {f['field']}: {f['name']} = {f['value']} {f['unit'] if f['unit'] != 'state' else ''} [{f['sure']}]" for u, n, f in named]
    out += ["", "BY TOPIC (named items only; new unnamed items are in coverage.csv)"]
    for topic, words in TOPICS.items():
        named = [r for r in rows if any(w in (r["name"] or r["decoded"]).lower() for w in words)]
        out.append(f"  {topic}: {len(named)} readable" + "".join(f"\n      {r['unit_name']} {r['request']}: {r['name'] or ''} {r['decoded']}".rstrip() for r in named[:12]))
    if actions:
        out += ["", "GUIDED CHECKS (candidates, to be confirmed)"]
        for a in actions:
            out.append(f"  {a['action']}: " + ("skipped" if a.get("skipped") else f"{len(a['candidates'])} of {a['compared']} readings followed it"))
            out += [f"      {BY_KEY[c['unit']].name} {c['request']} byte {c['bytes']}: rest {c['rest']} / active {c['active']}" for c in a.get("candidates", [])[:15]]
    for s in [o for o in obs if o["kind"] == "speed"]:
        if "single" in s:
            verdict = "works" if s["works"] else "NOT reliable"
            out.append(f"\nSeveral values per request ({s['test']}): {verdict}, {s['together']['values_per_second']} values/s against {s['single']['values_per_second']} one at a time")
    if any(VIN.search(bytes.fromhex(r["reply"])) for r in requests):
        out.append("\nPRIVACY: a unit returned text shaped like a VIN. It is in the log files.")
    (folder / "summary.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
    target = folder.parent / (folder.name + "-send-to-Claude.zip")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(folder.iterdir()):
            z.write(p, f"{folder.name}/{p.name}")
    return target
