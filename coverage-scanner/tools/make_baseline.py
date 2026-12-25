"""Private helper: list which requests Atlas already makes on the 2016 Tiguan, from an unpacked Atlas export.

  python tools/make_baseline.py <folder with Atlas.json> baseline/atlas.json
Keeps requests, item names and answered/refused only: no VIN, values, places or times.
"""
import json
import sys
from pathlib import Path


def build(export: Path) -> dict:
    items = {}
    for path in sorted(export.glob("scanner/garage/*/sensors/*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["car"].get("year"), data["car"].get("model")) != (2016, "Tiguan 1"):
            continue
        receive, waiting = None, None
        names = {(f"{r['tx']:03X}", r["request"]): r["name"] for part in ("standard", "maker") for r in data[part]}
        for line in data["log"]:                              # "10:22:57.846 > 2200e8070000"
            sent, payload = line[13] == ">", line[15:]
            if sent and payload.startswith("2201") and len(payload) == 12:
                receive = f"{int.from_bytes(bytes.fromhex(payload[4:]), 'little'):03X}"
            elif sent and payload.startswith("21"):
                waiting = payload[6:]
            elif not sent and payload.startswith("2100") and len(payload) > 8 and waiting and receive:
                reply = payload[8:]
                if reply[:2] == "7f" and reply[4:6] == "78":
                    continue
                key = (receive, waiting)
                items[":".join(key)] = {"name": names.get(key), "answered": reply[:2] != "7f"}
                waiting = None
    return {"about": "Requests Atlas already makes on this car. Names come from Atlas.", "items": items}


if __name__ == "__main__":
    out = Path(sys.argv[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    result = build(Path(sys.argv[1]))
    out.write_text(json.dumps(result, indent=0, ensure_ascii=False), encoding="utf-8")
    print(len(result["items"]), "requests,", sum(i["answered"] for i in result["items"].values()), "answered")
