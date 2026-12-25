"""Private helper: list which requests Atlas already makes on the 2016 Tiguan, from an unpacked Atlas export.

  python tools/make_baseline.py <folder with Atlas.json> baseline/atlas.json
Keeps requests, item names and answered/refused only: no VIN, values, places or times.
"""
import json
import re
import sys
from pathlib import Path


CAN = {"01": "7E0", "17": "714", "08": "746", "5F": "773"}   # scan rows name units, not addresses


def replies(log):
    """(unit, request, reply) for each answered request in an Atlas log line list."""
    unit = waiting = None
    kwp = False
    for line in log:                                          # "10:22:57.846 > 2200e8070000"
        sent, payload = line[13] == ">", line[15:]
        if sent and payload.startswith("2201") and len(payload) == 12:
            unit, kwp = f"{int.from_bytes(bytes.fromhex(payload[4:]), 'little'):03X}", False
        elif sent and payload.startswith("2200") and len(payload) == 6:
            unit, kwp = "TP" + payload[4:].upper(), True
        elif sent and payload.startswith("21"):
            waiting = payload[10 if kwp else 6:]
        elif not sent and payload.startswith("2100") and len(payload) > 8 and waiting and unit:
            reply = payload[12 if kwp else 8:]
            if reply[:2] == "7f" and reply[4:6] == "78":
                continue
            yield unit, waiting, reply
            waiting = None


def build(export: Path) -> dict:
    items = {}

    def note(key, answered, name=None):
        old = items.get(key, {})
        items[key] = {"name": name or old.get("name"), "answered": answered or old.get("answered", False)}

    vins = set()
    for path in sorted(export.glob("scanner/garage/*/**/*.json")):
        if path.parent.name not in ("sensors",) and not path.parent.name.startswith("vehicle-"):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["car"].get("year"), data["car"].get("model")) != (2016, "Tiguan 1"):
            continue
        vins.add(data["car"]["vin"])
        names = {(f"{r['tx']:03X}", r["request"]): r["name"] for part in ("standard", "maker") for r in data.get(part, [])}
        for unit, request, reply in replies(data["log"]):
            note(f"{unit}:{request}", reply[:2] != "7f", names.get((unit, request)))
    is_request = re.compile(r"(22[0-9a-f]{4}|01[0-9a-f]{2})$")
    for scan in json.loads((export / "Atlas.json").read_text(encoding="utf-8"))["scans"]:
        for row in scan["rows"] if scan.get("vin") in vins else ():
            for field, value in row.items():
                if row["id"] in CAN and is_request.match(field) and value is not None:
                    note(f"{CAN[row['id']]}:{field}", bool(value))
    for path in export.glob("trip*.json"):                     # journeys are all from this car's engine
        for sample in json.loads(path.read_text(encoding="utf-8")).get("samples", []):
            for field in filter(is_request.match, sample):
                if f"7E0:{field}" not in items:
                    note(f"7E0:{field}", True)
    return {"about": "Requests Atlas already makes on this car. Names come from Atlas.", "items": items}


if __name__ == "__main__":
    out = Path(sys.argv[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    result = build(Path(sys.argv[1]))
    out.write_text(json.dumps(result, indent=0, ensure_ascii=False), encoding="utf-8")
    print(len(result["items"]), "requests,", sum(i["answered"] for i in result["items"].values()), "answered")
