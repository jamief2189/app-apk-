# Tiguan coverage survey

A separate, read-only experiment for the parked 2016 Tiguan and OBDeleven 3. It finds which
measurements and fault details the car will give, and marks the ones Atlas does not read yet.
It does not change Atlas or the original Tiguan-ReadOnly scanner.

The survey cannot clear faults, change settings, run output tests or open raw CAN: `tiguan_survey/policy.py`
lists the only requests it can send. The separate raw CAN test below is the one exception for raw CAN. See `PASSIVE-CAN.md` for why passive CAN is off.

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
| 0 | No car needed | Lists what Atlas already reads beside what each step would add | Seconds |
| 1 | Off, ignition on | Current fault lists, then only the freeze-frame and fault details Atlas lacks, and a speed comparison | A few minutes |
| 2 | Off, ignition on | Live data from units Atlas has never read: ABS, steering, parking brake, central electrics, battery, gateway | 7.5 minutes at most |
| 3 | Off, ignition on | You press the brake, clutch and so on when asked, and it sees which readings follow | 10 to 15 minutes |
| 4 | Idling, outdoors | Re-reads known and new items with the engine running | A few minutes |
| 5 | Any | Writes the report and a zip | Seconds |
| 6 | Off, ignition on | Optional wide search for unknown identifiers | 12.5 minutes at most |

Requests Atlas has already made are skipped in steps 1, 2 and 6, except the current fault lists.
Steps 3 and 4 do read known items again, because they test something new: which ones follow a pedal,
and what they show with the engine running.

Every step can be stopped with Ctrl+C and chosen again later; finished readings are not repeated.
If a time limit is reached, choosing the step again carries on.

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

## Raw CAN test (separate, optional)

`4-Raw-CAN-Test.cmd` gathers as much as one raw CAN session safely can. **It is not a passive test**: raw mode is
probably normal mode, so the scanner acknowledges messages even while it only listens.

1. Checks: battery at least 12.0 V, engine speed and road speed complete and exactly zero, fault lists read.
2. Closes ordinary diagnostics, waits 6 seconds, checks the battery again.
3. Opens raw mode and its receive filter, one eighth of the IDs at a time, listening 3 seconds to each and sending nothing.
   The filter lasts only until raw mode closes. No CAN speed is set.
4. Opens the filter to all IDs and listens 5 seconds, sending nothing. That filter is then left untouched: one
   coolant-temperature request (a second only if the first gets no answer, never more) and 10 more seconds of listening.
5. If broadcasts were found, prompts for pedals and reverse.
6. Closes raw mode. Ordinary diagnostics and the fault comparison run only if closing is confirmed.

Signs of lost messages that rule out NONE SEEN: damaged or cut-off Bluetooth data, incomplete raw messages, a link check
(the scanner's own battery-voltage reading, nothing goes to the car) that is late or unanswered, or periodic IDs arriving
less often with all IDs open. Messages dropped inside the scanner cannot be counted directly. If a link check gets no reply
before the request, nothing is sent.

Only a coolant reply received after the request has completely left counts as an answer. `observations.jsonl` keeps the
timing evidence for every ID: arrivals, separate moments, average gap, longest silence and the resulting pattern. The filter
commands are known from firmware 1.2.2; their effect on other versions is unverified.

Car parked, handbrake on, neutral, ignition on, engine off, driver's seat. Type `TEST` to start.

| Question | Answer | Meaning |
|---|---|---|
| Broadcasts at the socket? | YES | At least one ID arrived evenly through its whole 3-second window, before anything was sent |
| | NONE SEEN | Only the engine's answer arrived, through the all-IDs filter, with no sign of lost messages. Evidence against broadcasts, not proof: the answer confirms its own ID passes, not every other |
| | UNCLEAR | Bursts, slow or uneven messages, or something the test or ordinary diagnostics may have caused |
| | UNKNOWN | Nothing was received at all, or reception had problems, so broadcasts may have been missed |
| Can raw mode send? | YES | The engine answered, so this mode is not silent |
| | UNCLEAR | A coolant reply came, but one had also arrived before the request |
| | NOT SHOWN | No answer. Not proof of silence |
| | UNKNOWN | The sending check did not run properly |
| Separate silent setting? | NOT TESTED | Always. None is known, and commands are not guessed on a real scanner |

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
