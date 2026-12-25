# Why passive CAN is switched off

Rule for the survey: no passive CAN on the car unless listen-only operation is established for the
adapter and firmware actually in use. **The owner's adapter (firmware 1.0.5) fails this: its raw mode can send.**

## What is known about 1.0.5
No 1.0.5 image or documentation was found, so its CAN mode cannot be examined. The adapter answers the commands
used here (`08 15 1C 20 21 22`) in the same way as 1.2.2, but matching replies say nothing about silent mode.
No reply reports the mode, and a silent and a normal receiver look the same over Bluetooth.

## What is known about 1.2.2 (public image, emulator, `alexislacasse/obdeleven-ble-research` 7f0299e)
- `20 01` (raw CAN) goes on the bus at once in **normal** mode, before any speed is set. The same session can also transmit.
- The firmware does contain a silent option: a byte in its internal CAN settings. It was 0 in every session, and no
  instruction was found that sets it. Forcing it to 1 inside the emulator gave a silent receiver that works, so the
  limit is the command set, not the CAN controller.
- 24,576 settings commands across all session types, and all 256 command numbers with ten arguments each, both with
  no session and in raw CAN, never gave "on the bus and silent". Command `06` reboots the emulated adapter.
- `22 00 <speed>` in a raw session stored a different speed number each run for the same command. A wrong speed in
  normal mode can disturb a bus, so this command must not be tried on a car.
- `20 07` (speed detection) stays off the bus, but reports only a speed, never messages. Unchecked on 1.0.5.

`tools/check_silent_can.py` repeats the settings check on any image.

## The receive filter (1.2.2)
`20 01` starts with a receive filter that passes only ID 7FF, so raw mode hears neither broadcasts nor an engine's answer
until it is opened: `22 01 00 <mask u32>` then `22 02 00 00 <id u32>`; zero and zero pass every 11-bit ID. Closing raw mode
drops the setting. The CAN speed after `20 01` is the one ordinary diagnostics use. The public emulator does not apply
filters, so earlier emulator runs wrongly showed messages arriving. `21 00` after a raw send does not prove that the
message left: the firmware gives it even when the emulated controller never sends.

## Does the socket carry broadcast messages?
**None seen, on the real car and adapter (firmware 1.0.5, 25 December 2026, ignition on, engine off).** With the filter open
the test listened for 29 seconds before sending anything (3 seconds per group of IDs, then 5 with all IDs) and 10 seconds after
one request. Only the engine's answer arrived. No sign of lost messages; ten of ten link checks answered in 110 to 132 ms;
no new faults in the gateway, ABS and engine.

- The filter commands work on 1.0.5: the same request got no answer in the earlier test, which left the filter closed.
- Raw mode is **not silent** on 1.0.5: the engine answered a message sent in it.
- If the filter is an ID and mask as on 1.2.2, 7E8 passing with ID 0 means every bit set in 7E8 was being ignored, so any ID
  made only of those bits passes too. That includes 1A0, 280, 288, 320, 420 and 4A0. This is an inference, not a guarantee
  for every ID.
- Not covered: 29-bit IDs, and messages sent only with the engine running or the car moving.

## Testing the real adapter
The owner has since approved one raw CAN session on the real adapter without proof of silence. `tiguan_survey/raw_test.py`
(see README) opens the filter, listens first, sends one ordinary read, and answers separately: do broadcasts arrive, can raw mode send, and
is there a silent setting (always "not tested"). An answer from the engine proves raw mode is not silent; no answer
proves nothing. Result: it is not silent, and no broadcasts were seen, so passive CAN is closed for this adapter and car.

## Consequence
`policy.py` refuses `20 01` and `20 07` for the survey; only the raw CAN test may open `20 01`. Polling over ISO-TP and TP2.0 is unaffected. `Capabilities.passive_can` lets a
different adapter that can prove listen-only operation offer it, so this is a limit of one adapter, not of the design.
