# Tiguan coverage survey

A separate, read-only experiment for the parked 2016 Tiguan and OBDeleven 3. It finds which
measurements and fault details the car will give, and marks the ones Atlas does not read yet.
It does not change Atlas or the original Tiguan-ReadOnly scanner.

It cannot clear faults, change settings, run output tests or open raw CAN: `tiguan_survey/policy.py`
lists the only requests that can be sent. See `PASSIVE-CAN.md` for why passive CAN is off.

## Before you go to the car

1. Unzip the whole package on the Windows laptop, for example to `Documents\Tiguan-Survey`.
2. Double-click `1-Test-Without-Car.cmd`. It should end with `OK`. No Bluetooth is used.
3. Optional: `2-Demo.cmd` shows the menu with a pretend car.

It uses the same Python 3.11 as the original scanner. Bluetooth support is bundled.

## At the car

Park outdoors on level ground, handbrake on, out of gear. Do not drive during any step.
Plug in the OBDeleven. Close Atlas and the OBDeleven app; turning the phone's Bluetooth off is the
surest way. Turn off lights, heater fan and radio to spare the battery.

Double-click `3-Car-Test.cmd`, type `PARKED`, then work through the menu:

| Step | Engine | What happens | Allow |
|---|---|---|---|
| 1 | Off, ignition on | Faults, freeze frames, standard data, known values, speed comparison | A few minutes |
| 2 | Off, ignition on | Tries unknown read-only items in the units Atlas has not explored | Up to about 20 minutes |
| 3 | Off, ignition on | You press the brake, clutch and so on when asked, and it sees which readings follow | About 10 minutes |
| 4 | Idling, outdoors | Re-reads everything found, to see what changes | A few minutes |
| 5 | Any | Writes the report and a zip | Seconds |

If time is short, do steps 1 and 5. Every step can be stopped with Ctrl+C and chosen again later;
finished readings are not repeated. If step 2 says a time limit was reached, choosing it again carries on.

It stops by itself if the battery falls below 11.8 V, the car moves, or it is a different car.
If that happens on battery voltage, run the engine or charge the battery before continuing.
If a warning light appears that was not there before, stop, switch the ignition off, and send the zip.

## Afterwards

Send back the file ending `-send-to-Claude.zip` from the `results` folder. It holds:

- `raw.jsonl`: every byte sent and received, with timestamps
- `observations.jsonl`: what each request returned, pointing at the raw lines
- `decoded.jsonl`: interpreted values only, each naming its formula source
- `summary.txt` and `coverage.csv`: readable results
- `sha256.json`: fingerprints of the three log files

The tool never asks for the VIN and does not log the scanner address. An unknown item could still
return VIN-like text; the summary says so if one does.

## How results are labelled

- **NEW / already read**: compared with the requests in your Atlas export (`baseline/atlas.json`, private).
- **Follows action**: the bytes changed with the pedal or lever twice and returned to rest. A candidate, not a confirmed decode.
- **Generic formula**: a published VW measuring-group formula that has not been checked on that unit.
- **NOT READ**: the unit was silent. This never means "no faults".

## Adding another adapter

Subclass `Adapter` in `tiguan_survey/adapters.py`: `open`, `close`, `voltage`, `_exchange` and a
`Capabilities` statement. The read-only check runs in the shared `request` method, and the survey
only uses that interface. Only the OBDeleven driver exists today. An ELM327-type adapter would
normally offer `uds` only; VW TP2.0 (`kwp`) units would then be unavailable.
