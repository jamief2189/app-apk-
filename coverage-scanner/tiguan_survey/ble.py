"""Windows Bluetooth connection (Bleak, bundled in vendor/). The address stays in local-settings.json."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / "local-settings.json"


def _bleak():
    vendor = str(ROOT / "vendor")
    if vendor not in sys.path:
        sys.path.insert(0, vendor)
    import bleak
    return bleak


async def connect():
    bleak = _bleak()
    try:
        address = json.loads(SETTINGS.read_text(encoding="utf-8")).get("scanner_address")
    except (OSError, ValueError):
        address = None
    device = await bleak.BleakScanner.find_device_by_address(address, timeout=10) if address else None
    if device is None:
        found = await bleak.BleakScanner.discover(timeout=8, return_adv=True)
        matches = [d for d, adv in found.values() if "obdeleven" in (adv.local_name or d.name or "").lower().replace(" ", "")]
        if len(matches) != 1:
            raise RuntimeError(f"Found {len(matches)} OBDeleven scanners. Check it is plugged in, the ignition is on, and "
                               "Atlas and the OBDeleven app are closed (or turn the phone's Bluetooth off).")
        device = matches[0]
    client = bleak.BleakClient(device, timeout=25, winrt={"use_cached_services": False})
    await asyncio.wait_for(client.connect(), 30)
    SETTINGS.write_text(json.dumps({"scanner_address": device.address}), encoding="utf-8")
    return client
