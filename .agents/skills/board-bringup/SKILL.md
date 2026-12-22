---
name: board-bringup
description: Use when connecting a physical board to EdgeWeave - a new board, a new revision of a board, or a board whose driver reports success while the hardware does nothing (black screen, only a backlight, I2C NACK). Covers confirming the revision, choosing data sources, powering and measuring, using a control experiment to tell software from hardware, and recording the result in boards/*.toml.
---

# Board bring-up: establish the facts first, then write code

This skill is a method; it holds no pin numbers. Pins are recorded only in `boards/<id>.toml`, every entry with its source. The measured, operational facts of each board (how it is powered, what its buttons do, known traps) are in this folder under `boards/<id>.md`.
Flashing and backup follow [`weave-device`](../weave-device/SKILL.md). Where firmware code belongs: [`docs/design/firmware-layers.md`](../../../deps/edgeweave-sdk/docs/design/firmware-layers.md). Profile format: [`docs/reference/board-profile.md`](../../../deps/edgeweave-sdk/docs/reference/board-profile.md).

## Why this skill exists

A touch LCD bar showed not a single pixel and cost a whole day. It turned out to be four mistakes on top of each other, each hiding the others:

| Mistake | What it looked like | The real cause |
| --- | --- | --- |
| Pins of another revision | "Written from the schematic, with a source" | The schematic on the vendor wiki without a revision label was V1's; the board was V2, whose reset and backlight pins differ |
| Backlight polarity inferred from a third-party fork | "The example says `0xff - x`, so it is active low" | That code is never called in the official package, and a bench repo verified on the board had already withdrawn the claim |
| The panel had no power | "Every firmware shows only the backlight", even the official one | With only USB plugged in the panel is unpowered; PWR must be long-pressed. Every control experiment was run unpowered, so all were invalid |
| Hardware state inferred from a log | `send init commands success`, `present ok` | QSPI writes have no acknowledgement: a driver reporting success only means the bytes were sent, not that the panel received them |

Two more inferences were proven invalid: reading panel registers back and getting all 0xFF was taken as "the chip does not answer" (the read method itself was never validated), and "the framebuffer reads back, so the panel shows it" (`weave shot` reads node memory, not the panel).

## Rules

1. **Confirm the revision before you look for data.** Silkscreen, SKU, and the application description of the shipped firmware (`esptool image_info`, or `Project name` / `Compile time` in the boot log). Revisions of one model can change several pins (on the 3.49, V1 to V2 swapped RST/TE and BL/EXIO_INT).
2. **Sources have an order, and revisions are never mixed:**
   1. The official data of that revision: the examples and shipped firmware of the matching revision in the vendor's repository (for example `11_FactoryProgram/main/user_config.h` and `main.cpp` of a `...-V2` repo), and schematics and wiki pages that name the revision.
   2. A repository that has been run on a physical unit of this board (a maintainer's bench repo), used to cross-check; its retractions must be honoured.
   3. A board database already cross-checked against hardware (for example the board list of a bench tool).
   4. Third-party forks, blog posts and AI summaries: leads only, never a source.
   Data without a revision label has no source.
3. **Write the source down to file and revision.** Each comment block in `boards/<id>.toml` says `[V2] repo@commit file: symbol`. Do not delete a retracted claim: strike it through and say why, so nobody derives it again.
4. **Power is the first premise to confirm.** On a board with a battery, a PWR key or a power latch (SYS_EN and the like), "USB is plugged in" does not mean every rail is on. A control experiment counts only when power is certain.
5. **A driver's success is not evidence.** SPI/QSPI writes have no acknowledgement; `ESP_OK` and `send init commands success` only mean "sent". Whether pixels reached the panel has three kinds of evidence: a human looking, a read-back whose method is itself validated, or a measurement.
6. **Every real-device experiment needs a control.** Before you flash your own firmware, show that the official or a known-good firmware works on the same board under the same power conditions. If the control does not work, investigate the hardware and the power-up, not the code.
7. **Make it obvious to a human.** When you ask someone to look at the screen, draw an image that cannot be mistaken for the normal picture (four solid colour bands over the full screen), and say how long to look and what each outcome means.
8. **A board belongs to its owner.** Ask the owner to press keys, replug or cut power; do not ask when a software reboot works.

## Procedure

### 1. Identify (read only)
- `bin/weave device ports`: MAC prefix, serial port.
- Read the application description of the shipped firmware (project name, IDF version, build time): it tells the revision, and it points to the vendor's source.
- Make a complete backup first (`weave device backup ... --execute` reads the flash once and has the device check it by MD5). Write nothing before that.

### 2. Collect facts
- Open the actual files in the order of rule 2; do not rely on summaries. Copy revision, pins, boot order, timings and which lines must or must not be driven (for example the output mask of an I/O expander) into `boards/<id>.toml` one by one, each with its source.
- Compare with a bench repo if there is one. Where they disagree, find out which is wrong; do not compromise.
- Create `boards/<id>.md` in this folder: how it is powered, key behaviour, known traps.

### 3. Build a control (before changing firmware)
- With power certain, flash the official or known-good firmware and have a human confirm the picture and the input.
- `weave device` can write only a whole backup or your own image. To flash a vendor binary while keeping NVS (for example BLE bonds) you have to write the regions around NVS with esptool directly (the 3.49 recipe is in `boards/waveshare-esp32-s3-touch-lcd-3.49.md`). This is the only exception to rule 1 of `weave-device`: report it, and it should become a `weave device` feature.

### 4. Port
- Follow the official order: power-up, expander, reset timing, init commands, how a frame is sent (whole frame or partial, strip size, byte order). Do not "improve" the timing.
- Draw a solid-colour test image at boot first, then hand over to the normal drawing path. Add a counting log to frame sends (every frame for the first few, rate-limited afterwards).
- Pin down the verified facts with source-guard tests (tests that read the source), and make the old wrong behaviour fail them.

### 5. Verify on hardware (shallow to deep)
1. The boot log matches the expected order.
2. The test image appears (a human looks).
3. The real screen appears (a human looks).
4. Device id, boot id and the screen read back by `weave shot` match what is expected.
5. Idle screen-off, wake-up, deep sleep and battery behaviour.

Report the layers you did not verify as such; do not jump upward.

## Reading the serial port

- Do not use `cat`. Use termios at 115200, or pyserial with `dtr=False, rts=False`. Toggling DTR/RTS on open makes a USB-Serial-JTAG reset the board and may leave it in the ROM download mode (the log shows only `waiting for download`).
- The boot log arrives only when someone reads it: with no USB host reading, the ESP's output is dropped. To capture a boot, reboot with `esptool --before default_reset --after hard_reset chip_id` and start reading within 0.3 s.
- The port name can change after USB re-enumeration (ttyACM0 and ttyACM1); find it with a glob.
- A log shows the state at that time, not now: read the timestamps and uptime before concluding.

## Symptoms (check the cheapest first)

| Symptom | Check first |
| --- | --- |
| Every firmware (the official one too) shows only the backlight | Power: PWR key, battery, latch; do not touch the code |
| The official firmware displays, ours does not | Compare line by line: boot order, reset timing, expander mask, how frames are sent, driver version |
| A flash or noise at boot, then black | The panel has power and was reset; the pixels sent afterwards may all be one value (colour table, rotation, indices) |
| The test image appears, the normal screen is black | The content or timing of the normal screen (a picture drawn before the node connected to the Hub, screen off in deep sleep), not the panel |
| Wrong colours, noise at edges | RGB565 byte order (QSPI panels want the high byte first) |
| Touch I2C NACKs at every stage | Confirm with the official firmware that touch works at all; if it does not, it is hardware or power |
| `waiting for download` after every reboot | GPIO0 is held low (BOOT key, the case pressing on it), or DTR/RTS was toggled when the port was opened |

## Boards on file

| Board | Measured notes |
| --- | --- |
| Waveshare ESP32-S3-Touch-LCD-3.49 V2 | [`boards/waveshare-esp32-s3-touch-lcd-3.49.md`](boards/waveshare-esp32-s3-touch-lcd-3.49.md) |
| Seeed reTerminal E1002 V1.2 | [`boards/seeed-reterminal-e1002.md`](boards/seeed-reterminal-e1002.md) |
| Metalio E-Ink 4 | [`boards/metalio-e-ink4.md`](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/.agents/skills/board-bringup/boards/metalio-e-ink4.md) |
