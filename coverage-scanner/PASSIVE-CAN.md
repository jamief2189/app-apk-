# Why passive CAN is switched off

Rule for this experiment: no passive CAN on the car unless listen-only operation is established.

**Checked:** the public third-generation firmware image 1.2.2 in the emulator from
`alexislacasse/obdeleven-ble-research` (commit 7f0299e), recording writes to the CAN controller's mode register.

| Step | CAN controller | Silent (monitoring) bit |
|---|---|---|
| After connecting | Off the bus | On |
| `20 01`, open raw CAN | On the bus, normal mode | **Cleared by the firmware** |
| `22 00 03`, set bitrate | On the bus, normal mode | Off |
| `20 07` + `22 00 04`, bitrate detection | Stays off the bus | Not applicable |

In normal mode a CAN controller acknowledges other units' frames and can signal errors. Raw CAN also
goes on the bus as soon as it is selected, before a bitrate is set. So it is not listen-only, and no
documented command changes that. `policy.py` refuses `20 01`.

**Limits:** this is an emulator result for one firmware version, not a measurement on the adapter.
Ordinary diagnostics also need normal mode, so this is not a claim that raw CAN is harmful, only that
it does not meet the rule. Bitrate detection looks passive in the emulator, but it only reports a speed,
not data, so it is refused here too.

**Consequence:** Atlas should poll with this adapter. `Capabilities.passive_can` lets another adapter
that can prove listen-only operation be treated differently later.

**Other versions:** the first car test read firmware 1.0.5 from the adapter, not 1.2.2. Version 1.0.5 has not been
checked, so nothing is known about its raw mode and passive CAN stays off there too.
