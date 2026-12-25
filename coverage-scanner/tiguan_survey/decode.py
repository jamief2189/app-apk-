"""Interpretation only. Every formula says where it comes from; anything else stays raw."""
from __future__ import annotations

SAE = "SAE J1979"
INFERRED = "scaling worked out from raw/value pairs in the Atlas export"
GENERIC = "generic VW measuring-group formula, not checked on this unit"


def _u(d: bytes) -> int:
    return int.from_bytes(d, "big")


# pid: (name, unit, length, formula)
PIDS = {
    0x01: ("Warning lamp commanded", "", 4, lambda d: "ON" if d[0] & 0x80 else "off"),
    0x04: ("Engine load", "%", 1, lambda d: d[0] / 2.55),
    0x05: ("Coolant temperature", "°C", 1, lambda d: d[0] - 40),
    0x0B: ("Intake manifold pressure", "kPa", 1, lambda d: d[0]),
    0x0C: ("Engine speed", "rpm", 2, lambda d: _u(d) / 4),
    0x0D: ("Vehicle speed", "km/h", 1, lambda d: d[0]),
    0x0F: ("Intake air temperature", "°C", 1, lambda d: d[0] - 40),
    0x10: ("Mass air flow", "g/s", 2, lambda d: _u(d) / 100),
    0x11: ("Throttle position", "%", 1, lambda d: d[0] / 2.55),
    0x1F: ("Run time since start", "s", 2, _u),
    0x21: ("Distance with lamp on", "km", 2, _u),
    0x23: ("Fuel rail pressure", "kPa", 2, lambda d: _u(d) * 10),
    0x2F: ("Fuel level", "%", 1, lambda d: d[0] / 2.55),
    0x30: ("Warm-ups since codes cleared", "", 1, lambda d: d[0]),
    0x31: ("Distance since codes cleared", "km", 2, _u),
    0x33: ("Barometric pressure", "kPa", 1, lambda d: d[0]),
    0x42: ("Control module voltage", "V", 2, lambda d: _u(d) / 1000),
    0x45: ("Relative throttle position", "%", 1, lambda d: d[0] / 2.55),
    0x46: ("Ambient temperature", "°C", 1, lambda d: d[0] - 40),
    0x49: ("Accelerator pedal D", "%", 1, lambda d: d[0] / 2.55),
    0x4A: ("Accelerator pedal E", "%", 1, lambda d: d[0] / 2.55),
    0x4C: ("Commanded throttle", "%", 1, lambda d: d[0] / 2.55),
    0x5C: ("Engine oil temperature", "°C", 1, lambda d: d[0] - 40),
    0x5E: ("Engine fuel rate", "L/h", 2, lambda d: _u(d) / 20),
}

_K = lambda d: _u(d) / 10 - 273.1
# (unit key, identifier): (name, unit, length, formula)
DIDS = {
    ("7E0", 0x100C): ("Fuel level", "L", 2, lambda d: _u(d) / 100),
    ("7E0", 0x105E): ("Battery voltage", "V", 2, lambda d: _u(d) / 50),
    ("7E0", 0x11BC): ("Engine oil level", "mm", 2, lambda d: _u(d) / 250),
    ("7E0", 0x11BE): ("Engine oil temperature", "°C", 2, _K),
    ("7E0", 0x162D): ("Fuel temperature", "°C", 2, _K),
    ("7E0", 0x1628): ("Intercooler outlet temperature", "°C", 2, _K),
    ("7E0", 0x16A9): ("Odometer (engine)", "km", 4, _u),
    ("7E0", 0x1A6C): ("AdBlue tank volume", "L", 2, lambda d: _u(d) / 500),
    ("7E0", 0x114F): ("DPF soot, calculated", "g", 2, lambda d: _u(d) / 100),
    ("7E0", 0x114E): ("DPF soot, measured", "g", 2, lambda d: _u(d) / 100),
    ("7E0", 0x1156): ("Distance since DPF regeneration", "km", 4, lambda d: _u(d) / 1000),
    ("7E0", 0x11B2): ("DPF inlet temperature", "°C", 2, _K),
    ("7E0", 0x10F9): ("DPF outlet temperature", "°C", 2, _K),
    ("714", 0x2203): ("Odometer (cluster)", "km", 2, lambda d: _u(d) * 10),
    ("714", 0x2206): ("Fuel level (cluster)", "L", 1, lambda d: d[0]),
    ("714", 0x202F): ("Oil temperature (cluster)", "°C", 1, lambda d: d[0] - 58),
    ("714", 0x2294): ("Distance to empty", "km", 2, _u),
}


def _value(entry, data: bytes, source: str) -> dict | None:
    name, unit, length, formula = entry
    if len(data) != length:
        return None
    value = formula(data)
    return {"name": name, "value": round(value, 3) if isinstance(value, float) else value, "measure": unit, "source": source}


def pid(number: int, data: bytes) -> dict | None:
    return _value(PIDS[number], data, SAE) if number in PIDS else None


def did(key: str, number: int, data: bytes) -> dict | None:
    if key == "7E0" and 0xF400 <= number <= 0xF4FF:
        return pid(number - 0xF400, data)
    entry = DIDS.get((key, number))
    return _value(entry, data, INFERRED) if entry else None


def bitmap(base: int, data: bytes) -> list[int]:
    return [base + i + 1 for i in range(32) if _u(data) >> (31 - i) & 1] if len(data) == 4 else []


# Measuring-group field type: (unit, formula of a and b). Only long-established public ones.
GROUP_TYPES = {
    1: ("rpm", lambda a, b: a * b / 5), 2: ("%", lambda a, b: a * b / 500), 3: ("°", lambda a, b: a * b / 500),
    5: ("°C", lambda a, b: a * (b - 100) / 10), 6: ("V", lambda a, b: a * b / 1000),
    7: ("km/h", lambda a, b: a * b / 100), 8: ("", lambda a, b: a * b / 10),
    12: ("ohm", lambda a, b: a * b / 1000), 14: ("bar", lambda a, b: a * b / 200),
    15: ("ms", lambda a, b: a * b / 100), 18: ("mbar", lambda a, b: a * b / 25), 19: ("L", lambda a, b: a * b / 100),
    21: ("V", lambda a, b: a * b / 1000), 22: ("ms", lambda a, b: a * b / 1000), 24: ("A", lambda a, b: a * b / 1000),
    26: ("°C", lambda a, b: b - a), 35: ("L/h", lambda a, b: a * b / 100), 36: ("km", lambda a, b: a * 2560 + b * 10),
    54: ("count", lambda a, b: a * 256 + b),
}


_S = lambda a, b: int.from_bytes(bytes((a, b)), "big", signed=True)
# Facts taken from open-source KWP1281/KWP2000 documentation (KLineKWP1281Lib and AndrOBD describe the same scheme).
# 83 and 81 were also checked on this car: two units gave the same pressure, and the same steering angle.
GROUP_TYPES.update({
    23: ("%", lambda a, b: a * b / 256), 33: ("%", lambda a, b: 100 * b / a if a else 0.0),
    40: ("A", lambda a, b: (a * 255 + b - 4000) / 10), 41: ("Ah", lambda a, b: a * 255 + b),
    81: ("°", lambda a, b: _S(a, b) * 0.04375), 82: ("m/s²", lambda a, b: _S(a, b) * 0.00981),
    83: ("bar", lambda a, b: _S(a, b) / 100), 84: ("m/s²", lambda a, b: _S(a, b) * 0.0973),
    85: ("°/s", lambda a, b: _S(a, b) * 0.002865), 93: ("Nm", lambda a, b: (b - 128) * a / 1000),
    94: ("Nm", lambda a, b: a * (b - 128) / 10), 103: ("V", lambda a, b: a + b / 20),
    116: ("rpm", _S), 167: ("mOhm", lambda a, b: a * b / 1000),
})
# Type 37 is a number into VW's shared list of status texts. Only the ones this tool uses; others keep their number.
STATES = {0x00: "-", 0x32: "ignition off", 0x31: "ignition on", 0x62: "brake lights on", 0x63: "brake lights off", 0x87: "on",
          0x88: "off", 0xA7: "not operated", 0xAD: "door closed", 0xB3: "unlocked", 0xC0: "no", 0xBF: "yes", 0xC2: "ok", 0xF8: "not installed"}

PROVEN = "PROVEN on this car"
AGREES = "agrees with another unit on this car"
DOCUMENTED = "same group documented for other VW/Audi models"
FORMAT = "unit is certain, name is not"
# (unit, group, field): (name, how sure)
FIELDS = {
    ("TP03", 1, 1): ("Wheel speed 1", FORMAT), ("TP03", 1, 2): ("Wheel speed 2", FORMAT),
    ("TP03", 1, 3): ("Wheel speed 3", FORMAT), ("TP03", 1, 4): ("Wheel speed 4", FORMAT),
    ("TP03", 4, 1): ("Steering angle", AGREES), ("TP03", 4, 2): ("Lateral acceleration", DOCUMENTED),
    ("TP03", 4, 3): ("Turn rate", DOCUMENTED), ("TP03", 4, 4): ("Lengthways acceleration", DOCUMENTED),
    ("TP03", 5, 1): ("Brake pressure", PROVEN), ("TP03", 5, 4): ("Brake light switch", PROVEN),
    ("TP09", 1, 1): ("Power steering temperature", FORMAT), ("TP09", 2, 1): ("Power steering supply voltage", AGREES),
    ("TP09", 7, 1): ("Steering angle", AGREES),
    ("TP19", 6, 3): ("Parking brake supply voltage", AGREES), ("TP19", 7, 3): ("Brake light switch", PROVEN),
    ("TP19", 8, 1): ("Clutch pedal position, raw", PROVEN), ("TP19", 8, 2): ("Reverse gear", PROVEN),
    ("TP20", 38, 1): ("Central electrics voltage 1", AGREES), ("TP20", 38, 2): ("Central electrics voltage 2", AGREES),
    ("TP20", 38, 3): ("Central electrics voltage 3", AGREES),
    ("TP20", 45, 1): ("Brake light output 1", PROVEN), ("TP20", 45, 2): ("Brake light output 2", PROVEN),
    ("TP20", 45, 3): ("Brake light output 3", PROVEN), ("TP20", 46, 1): ("Reversing light output 1", PROVEN),
    ("TP20", 46, 2): ("Reversing light output 2", PROVEN), ("TP20", 50, 3): ("Brake pedal state", PROVEN), ("TP20", 55, 1): ("Reverse gear", PROVEN),
    ("TP33", 18, 1): ("Battery voltage", AGREES), ("TP33", 18, 2): ("Battery current (minus = draining)", DOCUMENTED),
    ("TP33", 18, 3): ("Battery temperature 1", DOCUMENTED), ("TP33", 18, 4): ("Battery temperature 2", DOCUMENTED),
    ("TP33", 19, 1): ("Battery charge", DOCUMENTED), ("TP33", 19, 2): ("Battery charge as displayed", DOCUMENTED),
    ("TP33", 19, 3): ("Battery ageing value 1", DOCUMENTED), ("TP33", 19, 4): ("Battery ageing value 2", DOCUMENTED),
    ("TP33", 20, 1): ("Battery internal resistance", DOCUMENTED), ("TP33", 20, 2): ("Battery internal resistance, standard", DOCUMENTED),
    ("TP33", 20, 3): ("Battery capacity value", DOCUMENTED),
}


def group(data: bytes, unit: str = "", number: int = 0) -> list[dict] | None:
    """61 <group> then {type, a, b} fields, or {5f, length, text}. Other layouts are left raw."""
    out, i = [], 0
    while i < len(data):
        if data[i] == 0x5F and i + 1 < len(data) and i + 2 + data[i + 1] <= len(data):
            end = i + 2 + data[i + 1]
            out.append({"field": len(out) + 1, "type": 95, "a": data[i + 1], "b": 0, "unit": "text",
                        "value": "".join(chr(c) if 32 <= c < 127 else "." for c in data[i + 2:end])})
            i = end
            continue
        if i + 3 > len(data):
            return None
        kind, a, b = data[i:i + 3]
        i += 3
        measure, formula = GROUP_TYPES.get(kind, (None, None))
        field = {"field": len(out) + 1, "type": kind, "a": a, "b": b, "value": None, "unit": measure}
        if formula:
            field["value"] = round(formula(a, b), 3)
        elif kind == 16:
            field.update(value=f"{b & a:08b}", unit="bits")
        elif kind == 17 and all(32 <= x < 127 for x in (a, b)):
            field.update(value=chr(a) + chr(b), unit="text")
        elif kind == 37:
            field.update(value=STATES.get(a * 256 + b, f"state {a * 256 + b}"), unit="state")
        out.append(field)
    for field in out:
        if (unit, number, field["field"]) in FIELDS:
            field["name"], field["sure"] = FIELDS[unit, number, field["field"]]
    return out or None


FAULT_KINDS = {1: "short to plus", 7: "short to ground", 10: "open circuit or short to plus", 11: "open circuit"}


def kwp_freeze(message: bytes) -> dict | None:
    """52 00 6c 01 | status priority frequency reset | km (3) | time flags (2) | packed date and time (4) | group fields | number of the fault."""
    if len(message) < 20 or message[0] != 0x52 or message[2:4] != b"\x6c\x01":
        return None
    stamp = _u(message[13:17])
    year, month, day = stamp >> 26, stamp >> 22 & 15, stamp >> 17 & 31
    clock = f"{stamp >> 12 & 31:02d}:{stamp >> 6 & 63:02d}:{stamp & 63:02d}"
    return {"status": f"{message[4]:02x}", "kind": FAULT_KINDS.get(message[4] & 15), "priority": message[5], "times": message[6],
            "reset_counter": message[7], "km": _u(message[8:11]), "clock": clock,
            "date": f"20{year:02d}-{month:02d}-{day:02d}" if 1 <= month <= 12 and 1 <= day else None,   # this car's date is not set properly
            "values": group(message[17:-3])}


def sae_code(two: bytes) -> str:
    v = _u(two)
    return "PCBU"[v >> 14] + f"{v >> 12 & 3}{v & 0xFFF:03X}"


def uds_faults(message: bytes) -> list[dict]:
    body = message[3:]
    if len(body) % 4:
        return []
    return [{"id": body[i:i + 3].hex(), "status": f"{body[i + 3]:02x}"} for i in range(0, len(body), 4)]


def kwp_faults(message: bytes) -> list[dict]:
    body = message[2:]
    if len(message) < 2 or len(body) != message[1] * 3:
        return []
    return [{"id": body[i:i + 2].hex(), "status": f"{body[i + 2]:02x}", "number": f"{_u(body[i:i + 2]):05d}"}
            for i in range(0, len(body), 3)]


def engine_extended(message: bytes) -> dict | None:
    """59 06 of this engine. Count and km agree with what Atlas shows for the same bytes; the rest stays raw."""
    if len(message) < 14 or message[:2] != b"\x59\x06" or message[6:7] != b"\x01":
        return None
    return {"times": message[8], "km": _u(message[11:14])}
