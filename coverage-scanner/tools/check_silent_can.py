"""Offline only: can any command put this firmware image on the CAN bus in silent mode? Never touches a real adapter.

    OBD_FW_GEN3=<flat image, optional> python tools/check_silent_can.py <obdeleven-ble-research folder> [session 0-7]

Needs the emulator from alexislacasse/obdeleven-ble-research and its requirements. It tries every settings
command (22 00-FF, several arguments) in one session type and reads the CAN controllers' mode register after each.
"""
import asyncio
import sys

root, session = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 1
sys.path[:0] = [root, root + "/emu"]
import bench                                                     # noqa: E402
import emu_gen3                                                  # noqa: E402

TAILS = ("", "00", "01", "02", "03", "04", "05", "07", "ff", "0000000000", "0200000000", "ffffffffff")


async def main():
    b = bench.Bench(3)
    client = b.client()
    await client.connect()
    client.response_timeout = 0.12
    if session:
        await client.request(bytes((0x20, session)))
    states, silent, tried = set(), [], 0
    for sub in range(256):
        for tail in TAILS:
            command = bytes((0x22, sub)) + bytes.fromhex(tail)
            await client.request(command)
            tried += 1
            for number, base in enumerate((emu_gen3.FDCAN1, emu_gen3.FDCAN2), 1):
                mode = b.emu.regs[base + 0x18]
                on_bus, monitoring = not mode & 1, bool(mode & 0x20)
                states.add((number, "on bus" if on_bus else "off bus", "silent" if monitoring else "normal"))
                if on_bus and monitoring:
                    silent.append(command.hex())
    print(f"session {session}: {tried} commands, controller states seen: {sorted(states)}")
    print("SILENT AND ON THE BUS after: " + (", ".join(silent[:10]) if silent else "no command"))

asyncio.run(main())
