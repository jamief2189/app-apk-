"""What is known about the parked 2016 Tiguan (04L906016CL diesel, manual gearbox inferred: no gearbox unit answers)."""
from __future__ import annotations

from dataclasses import dataclass

from .adapters import Target


@dataclass(frozen=True)
class Unit:
    label: str
    name: str
    target: Target
    ranges: tuple = ()        # identifiers to try, most promising first (inclusive)
    groups: bool = False      # KWP measuring groups 1-255
    seconds: int = 90         # discovery time limit for this unit

    @property
    def priority(self) -> bool:
        return self.groups or self.target.key == "70C"


def u(label, name, tx, rx, ranges=(), seconds=90):
    return Unit(label, name, Target("uds", tx=tx, rx=rx), tuple(ranges), False, seconds)


def k(label, name, node, groups=True):
    return Unit(label, name, Target("kwp", node=node), (), groups, 60)


BODY = ((0x2200, 0x23FF), (0x1000, 0x10FF), (0x2000, 0x21FF), (0x2400, 0x27FF), (0x1800, 0x1AFF), (0x2A00, 0x2AFF))
# Immobiliser, steering lock, keyless access and airbags: faults only. They are security or
# safety units with nothing useful for driving economy, so no unknown identifiers are tried there.
UNITS = [
    u("01", "Engine", 0x7E0, 0x7E8, ((0x1000, 0x1FFF), (0xF400, 0xF4FF), (0x2000, 0x2FFF)), 300),
    k("03", "ABS brakes", 0x03),
    k("44", "Steering assist", 0x09),
    k("53", "Parking brake", 0x19),
    k("09", "Central electrics", 0x20),
    k("61", "Battery regulation", 0x33),
    k("19", "Gateway", 0x1F),
    u("17", "Instrument cluster", 0x714, 0x77E, BODY),
    u("08", "Climate control", 0x746, 0x7B0, ((0x2600, 0x27FF), (0x1000, 0x10FF), (0x2200, 0x25FF))),
    u("16", "Steering column", 0x70C, 0x776, BODY),
    u("76", "Park assist", 0x70A, 0x774, BODY),
    u("42", "Driver door", 0x74A, 0x7B4, BODY, 60),
    u("52", "Passenger door", 0x74B, 0x7B5, BODY, 60),
    u("5F", "Infotainment", 0x773, 0x7DD, BODY, 60),
    k("15", "Airbags", 0x05, groups=False),
    u("25", "Immobiliser", 0x711, 0x77B),
    u("2B", "Steering column lock", 0x731, 0x79B),
    u("05", "Keyless access", 0x732, 0x79C),
]
ENGINE = UNITS[0]
ENGINE_PART = b"04L906016CL"
BY_KEY = {unit.target.key: unit for unit in UNITS}
ORDER = {unit.target.key: index for index, unit in enumerate(UNITS)}
