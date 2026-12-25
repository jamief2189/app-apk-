"""Menu for the Windows package.  python -m tiguan_survey [--demo]"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path

from . import ble, guided, plan, report
from .adapters import ObdElevenAdapter
from .records import Records, read_lines
from .survey import Stop, Survey, load_baseline

ROOT = Path(__file__).resolve().parent.parent
MENU = """
  0  Show what Atlas already has and what each step would add (no car needed)
  1  Faults and freeze-frame details not yet in Atlas  (engine OFF, ignition on)
  2  Units Atlas has never read live data from         (engine OFF, ignition on)
  3  Guided brake, clutch and gear check               (engine OFF, ignition on)
  4  Re-read with the engine idling                    (outdoors)
  5  Finish: write the report and the zip to send
  6  Optional: wide search for unknown identifiers     (engine OFF, ignition on)
  q  Quit
"""


def choose_folder(results: Path, demo: bool, answer=input) -> Path:
    suffix = "-demo" if demo else ""
    earlier = sorted(p for p in results.glob("survey-*") if p.is_dir() and p.name.endswith("-demo") == demo)
    if earlier and answer(f"Continue the earlier test {earlier[-1].name}? (Enter = yes, n = start new): ").strip().lower() != "n":
        return earlier[-1]
    return results / ("survey-" + datetime.now().strftime("%Y%m%d-%H%M%S") + suffix)


async def run_steps(choice: str, adapter, records, baseline, prompt) -> None:
    survey = Survey(adapter, records, baseline)
    try:
        await adapter.open()
        await survey.start("idling" if choice == "4" else "off")
        if choice == "1":
            await survey.faults()
            await survey.standard()
            await survey.speed()
        elif choice == "2":
            await survey.discover(priority=True)
        elif choice == "6":
            await survey.discover(priority=False)
        elif choice == "3":
            await guided.run(survey, prompt)
        elif choice == "4":
            await survey.idle()
        print("\nStep complete.")
    except Stop as exc:
        records.observation(kind="stopped", text=str(exc))
        print(f"\nSTOPPED: {exc}.\nEverything read so far is saved; choose the same step again to continue.")
    finally:
        await adapter.close()


def main() -> None:
    demo = "--demo" in sys.argv
    print(f"Atlas coverage survey {'(DEMO: pretend car, no Bluetooth)' if demo else ''}\n"
          "Read only: it cannot clear faults, change settings or listen to raw CAN.\n")
    if not demo and input("The car must stay PARKED, handbrake ON, out of gear. Type PARKED to go on: ").strip().upper() != "PARKED":
        return
    results = ROOT / "results"
    folder = choose_folder(results, demo)
    baseline = load_baseline(ROOT / "baseline" / "atlas.json")
    if baseline is None:
        print("(No Atlas baseline file: new items will not be marked as new.)")
    if demo:
        from .simulator import SimulatedCar, SimulatedClient
        car = SimulatedCar()

        async def connect():
            car.rpm = 850 if choice == "4" else 0
            return SimulatedClient(car)
    else:
        connect = ble.connect

    async def prompt(text: str) -> str:
        if demo and "you will" in text:                      # the pretend driver presses the right pedal
            car.pressed, car.now = set(), text.split(" - ")[0].strip().lower()
        elif demo:
            car.pressed = {car.now} if "ACTION" in text else set()
        return await asyncio.to_thread(input, text)

    while True:
        done = [o["what"] for o in read_lines(folder / "observations.jsonl") if o["kind"] == "finished"]
        print(MENU + ("  Done so far: " + ", ".join(dict.fromkeys(done)) + "\n" if done else ""))
        choice = input("Choose: ").strip().lower()
        if choice == "q":
            return
        if choice == "0":
            results.mkdir(exist_ok=True)
            (results / "Atlas-versus-scanner.md").write_text(plan.text(baseline), encoding="utf-8")
            print(plan.text(baseline, full=False))
            print(f"Full list: {results / 'Atlas-versus-scanner.md'}")
            continue
        if choice == "5":
            if not (folder / "observations.jsonl").exists():
                print("Nothing has been read yet.")
                continue
            target = report.write(folder, baseline, "Raw CAN has not been shown to be listen-only on any firmware; 1.2.2 failed an emulator check.")
            print((folder / "summary.txt").read_text(encoding="utf-8"))
            print(f"Send this file: {target}")
            continue
        if choice not in ("1", "2", "3", "4", "6"):
            continue
        records = Records(folder)
        try:
            asyncio.run(run_steps(choice, ObdElevenAdapter(connect, records), records, baseline, prompt))
        except KeyboardInterrupt:
            records.observation(kind="stopped", text="stopped by you with Ctrl+C")
            print("\nStopped. Everything read so far is saved.")
        except Exception as exc:   # keep the menu and the evidence alive whatever goes wrong
            records.observation(kind="stopped", text=f"{type(exc).__name__}: {exc}")
            print(f"\nCould not continue: {exc or type(exc).__name__}")
        finally:
            records.close()


if __name__ == "__main__":
    main()
