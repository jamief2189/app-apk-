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


def group(data: bytes) -> list[dict] | None:
    """61 <group> then {type, a, b} fields. Other layouts are left raw."""
    if not data or len(data) % 3:
        return None
    out = []
    for i in range(0, len(data), 3):
        kind, a, b = data[i:i + 3]
        unit, formula = GROUP_TYPES.get(kind, (None, None))
        field = {"field": i // 3 + 1, "type": kind, "a": a, "b": b, "value": None, "unit": unit}
        if formula:
            field["value"] = round(formula(a, b), 3)
        elif kind == 16:
            field.update(value=f"{b & a:08b}", unit="bits")
        elif kind == 17 and all(32 <= x < 127 for x in (a, b)):
            field.update(value=chr(a) + chr(b), unit="text")
        out.append(field)
    return out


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
