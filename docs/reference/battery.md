# Battery readings

How a device reports its battery, what the percentage means, and how to calibrate it. For how a lit screen and USB affect sleeping on battery,
see [sleep cycle](sleep-cycle.md).

## What a device reports

The capability `sense.battery` (in [`contract/capabilities.toml`](../../deps/edgeweave-sdk/contract/capabilities.toml)) has two data points:

| data point | unit | meaning |
| --- | --- | --- |
| `value` | % | charge, computed **on the device** from the voltage |
| `voltage` | mV | the raw battery voltage: the ADC reading after the voltage divider, **not** passed through the percentage curve |

A board that has not calibrated its percentage curve may report only `voltage` (the LCD board `lcd349` does). The Hub remembers the last report
of every device; it appears in `weave device list` and in the workbench, and `weave device timeline <device>` prints each battery report.

## How the percentage is computed

The boards that report a percentage use a straight line between an empty and a full voltage:

| board | empty (0 %) | full (100 %) | note |
| --- | --- | --- | --- |
| `epd154g` | 3300 mV | 4070 mV | measured full voltage, see below |
| `e1002` | 3300 mV | 4200 mV | the line of a Li-ion cell; not calibrated on a real battery |
| `metalio-e-ink4` | 3300 mV | 4330 mV | same kind of line, from the voltage the fuel-gauge chip reports; no filtering or step limiting |

The line is deliberately crude: it drives a coarse warning threshold and a glanceable read-out, not a fuel gauge. A real discharge curve
needs a per-cell measurement. The same goes for any low-battery threshold built on it.
The constants are in the board code (`board_battery.cpp` of the board, or `e1002_logic.c`), so changing them means rebuilding and flashing
(`weave device build`, then `weave device flash`).

## What the number cannot tell you

- **No battery attached.** The divider pin floats and reads about 4.16 to 4.17 V, which shows as 96 to 98 %. A percentage that stays high
  does not prove a battery is there. Never tune a curve with a reading taken without a battery.
- **Charging state.** There is no pin or data point for it; the platform only sees the percentage.
- **ADC error.** The ESP32-S3 ADC is least accurate near the top of its range; the eFuse curve fit corrects only part of it. Without an
  eFuse calibration the firmware logs `no eFuse calibration; voltage is approximate`.

## Calibrating the full voltage

A charger often stops below 4.2 V (a diode in the charge path drops some), so a battery that is full can show a percentage like 86 %.
This happened on the `epd154g` board, which sat on USB with a battery: two wake-ups read 4078 mV and 4086 mV and did not rise any
further, so the charge stopped near 4.08 V. Setting the full voltage to 4070 mV made a full battery read 100 % (4082 mV = 100 %).

To calibrate another board:

1. Read `sense.battery.voltage` over several wake-ups while the battery is known to be full and charging has finished
   (`weave device timeline <device>` shows each report as "battery ... mV").
2. If the value sits still near some level, that level is the full voltage: set the board's full-voltage constant just below it.
   If it drifts slowly, check the hardware first. If it jumps around, suspect a floating pin or a bad contact.
3. Compare against a multimeter on the battery terminals if you have one.
4. Rebuild and flash.

Pin the numbers (empty and full) in the board code with a comment saying where they came from, so the next person can tell a measurement
from a guess.
