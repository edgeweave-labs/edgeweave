---
name: weave-device
description: Use when building, flashing or verifying EdgeWeave device firmware (boards epd154g, lcd349, e1002, metalio) or when updating or reading logs of a device over the air. Everything goes through bin/weave device, never esptool or idf.py flash directly, and acceptance needs live evidence - device id, boot id and a screen read back from the device.
---

# Device firmware (`weave device`)

Device firmware = the portable device core (`firmware/node_core/`, one source for Linux and ESP-IDF) + a platform layer (`firmware/host/` is the Linux build, `firmware/idf/<board>/` the ESP-IDF build of one board).
What each layer owns, where a new capability goes, and how OTA and remote logs relate to the external libraries (Molt, BorrowLink): firmware layering is defined in
[`docs/design/firmware-layers.md`](../../../deps/edgeweave-sdk/docs/design/firmware-layers.md). OTA and remote logging live in Molt; a board's `app_main` never touches them.
Behaviour references: [`docs/reference/sleep-cycle.md`](../../../docs/reference/sleep-cycle.md) (how one wake-up works), [`docs/reference/auth.md`](../../../docs/reference/auth.md) (LAN authentication),
[`docs/capability-contract.md`](../../../deps/edgeweave-sdk/docs/capability-contract.md), [`docs/architecture.md`](../../../docs/architecture.md), and the user-facing steps in [`docs/guides/add-a-device.md`](../../../docs/guides/add-a-device.md).

## Boards

The list in `bin/weave device --help` comes from `BOARDS` in `cli/device.py`; a board's profile is `boards/<id>.toml`.

| Board key | Hardware | Notes |
| --- | --- | --- |
| `epd154g` | Waveshare ESP32-S3 e-paper 1.54G | MAC prefix `70:04:1d` |
| `lcd349` | Waveshare ESP32-S3 Touch LCD 3.49 (V2) | MAC prefix `28:84:85`; USB-Serial/JTAG |
| `e1002` | Seeed reTerminal E1002, 7.3 inch six-colour e-paper | MAC prefix `68:9d:d2`; USB is a CH340 whose `/dev/serial/by-id` name carries no MAC, so `BOARDS` has `usb_by_id` and the MAC prefix is checked after; 32 MB flash; **no wired standby** (it runs the deep-sleep cycle even with USB plugged in, so read logs with `weave device log <device> --wait <seconds>`) |
| `metalio` | Metalio E-Ink 4, 3.97 inch mono e-paper with touch | MAC prefix `10:20:ba`; USB-Serial/JTAG, 16 MB flash; its USB-Serial/JTAG stays in the ROM download mode after esptool's `hard_reset`, so `BOARDS` uses `watchdog_reset` for the final reboot; has a factory rescue image |

Per-board measured facts (power-on, buttons, quirks): [`board-bringup`](../board-bringup/SKILL.md) and its `boards/` notes. A real-values build reads the board's secrets file from `secrets_dir`
(default `~/.config/edgeweave/`, see `bin/weave config`): `edgeweave.env` (epd154g), `edgeweave-touchbar-1.env` (lcd349), `edgeweave-e1002-1.env`, `edgeweave-metalio-1.env`; fields as in `config/edgeweave.env.example`, mode 0600.
`--test-values` needs none of them. Trial code is switched on with `--sdk-opt CONFIG_X=y` (for example `CONFIG_EW_EPD_BENCH=y` or `CONFIG_EW_RT_SELFTEST=y` on Metalio, see [`docs/metalio-epd-bench.md`](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/metalio-epd-bench.md)); an image built with it cannot be announced for OTA.

For a new board or revision, or for "the driver says success and the hardware does nothing" (black screen, only a backlight, I2C NACK), read [`board-bringup`](../board-bringup/SKILL.md) first.
On the Waveshare 3.49, for example, the panel has no power until PWR is long-pressed.

## Rules

1. **Everything goes through `bin/weave device ...`.** Never call `esptool`, `esptool.py` or `idf.py flash` yourself, and never guess a flash address. Reason: `weave device` checks the identity of the board before writing, requires a verified backup, and chooses the right final reset for each board (a wrong reset leaves some boards powered down or in the ROM download mode).
2. **Real-device commands print a plan by default.** `backup`, `flash` and `restore` open the serial port only with `--execute`; read the plan first.
3. **Write nothing before a verified backup exists.** `flash` and `restore` check the `.json` next to the backup file (`verified`, sha256, size) and refuse when it does not match.
4. **An image built from fake values cannot be flashed.** `--test-values` marks the image as test, and `flash` refuses it.
5. **Acceptance needs live evidence; cached evidence does not count.** You need the device id, the `boot_id` (different on every boot) and the screen read back from the device (`weave shot`: the pixel sha256, compared with the simulation).
   "Flashed", "reconnected" and "sent ok" are not acceptance. A simulation or a host (Linux) build result must never be reported as a real-device result.
6. **Secrets never enter the repository, logs, commits or reports.** Wi-Fi name and password and device keys live only in the secrets file (0600). Do not search for or read a real Wi-Fi password; if the file is missing, say so and ask for it. An image holds those secrets, so images and flash backups are secrets too.
7. Command output is a short summary; the full log is under `out/logs/`: search it by keyword, do not read it whole.
8. A board belongs to its owner: ask the owner to press buttons, replug or cut power; use a software reboot when one exists. Do not leave serial-port readers running; a second program on the port makes esptool fail with `The chip stopped responding`.

## Build, flash, back up

```
bin/weave device doctor                          # IDF version, toolchain, serial-port permission, secrets files (says whether they exist, never prints values)
bin/weave device build epd154g --test-values     # builds with fake values: needs no board and no secrets file
bin/weave device build epd154g [--fw-version v0.1.1]   # real values from the board's secrets file; OTA compares --fw-version (default git-<short hash of the board pack>)
                                                 # the build runs on the board pack's own SDK (deps/edgeweave-sdk) and the image lands in <board pack>/build/fw/idf-<board>/ (a line says when the pack's SDK is not the platform's)
bin/weave device ports                           # which serial ports exist (does not open them); with several boards, check which is which by MAC prefix
bin/weave device backup  <board> [--port P] [--wait S]            # plan only
bin/weave device backup  <board> --port P --execute               # reads the whole flash, has the device check it by MD5, writes the .json (verified)
bin/weave device flash   <board> --backup out/backups/<file>.bin [--port P] # plan only
bin/weave device flash   <board> --backup out/backups/<file>.bin --port P --execute
bin/weave device restore <board> --backup out/backups/<file>.bin [--port P] [--execute]   # back to the firmware the backup was taken from
bin/weave device wake    <board> [--hold S]      # wake a wired deep-sleeping device through the serial port and hold it awake
```

- Without `--port`, the command waits (`--wait`, 0 = do not wait) for a board that sleeps and wakes about every 15-30 minutes to show up on a serial port, and picks the one whose MAC prefix matches.
- The intermediate esptool steps use `--after no_reset`; the last step reboots the board in the way that board needs. If a board does not run the new firmware afterwards, power-cycle it (the owner presses PWR or replugs USB).
- A board that sleeps is not always online: to read its screen back, wait until it appears in the pool, call `node.sleep.hold`, then `snapshot` (`weave shot`). The method is in [`docs/reference/sleep-cycle.md`](../../../docs/reference/sleep-cycle.md), "Reading the screen of a sleeping device".
- To keep a board's NVS (for example BLE bonds) while writing a vendor image, you must write the other regions with esptool directly. This is the only exception to rule 1; it is described in `board-bringup/boards/waveshare-esp32-s3-touch-lcd-3.49.md`, and it should be reported whenever used.
- Execution on a real board shows every step's output and leaves evidence: keep what you saw (command output, the `weave shot` hash), and report which layers you did **not** verify.

### What a real-device acceptance covers

The device appears in the pool (`weave pool`: node id, boot id); the screen shows the expected picture and `weave shot` matches the simulation; one awake round is measured; the serial port is quiet during sleep; the device wakes by itself on time (the boot id changes); holding BOOT enters safe mode;
a backup restores the product firmware. What simulation cannot show, and must be reported as not measured when it is not: deep-sleep current (needs a meter).

## Over-the-air update and remote log (no USB cable)

```
bin/weave device ota publish --board lcd349       # announce the image of the latest real-values build (one per board model; the image's project name must match)
bin/weave device ota publish --board e1002 --from-github OWNER/REPO [--tag TAG]   # announce an image taken from a GitHub release (the Hub does not host it)
bin/weave device ota status                       # announced version and each device's progress; a rolled-back version gets a one-sentence reason (decoded crash)
bin/weave device fw <device> [--wait S]           # what the device runs: slot (factory/ota_0/ota_1), version, image, pending, rejected
bin/weave device log <device> [--follow] [--wait S] [--all]   # sys.log through the Hub (see below); does not touch the serial port
bin/weave device timeline <device> [--since 3h] [--until TIME]  # from the Hub trace file: each check-in, wake reason, boot reason, battery mV, time online; gaps over twice the expected interval are marked
bin/weave device health <device> [--since 24h]    # how often it rebooted and why, the log before the last abnormal reboot, uptime (reads trace files only)
bin/weave device build metalio --rescue           # factory rescue image (separate build folder, version v0.0.0-rescue; the build fails above 0x300000)
bin/weave device flash metalio --rescue --backup <file> [--execute]   # writes the rescue image into factory and clears otadata (the only factory write that does not go through OTA)
bin/weave device rescue <device>                  # tell a device through the Hub to go back to the factory rescue image (the Hub then pushes the announced version into an OTA slot)
bin/weave device ota publish --board metalio --image <bad-image> --version drill-bad-1 --drill   # an OTA drill: only drill images (tools/ota_drill.py, builds with --sdk-opt) and versions named drill-...; four scenarios in docs/metalio-ota-drill.md
```

- **Confirm that an OTA took effect**: `weave device fw` shows the `slot` changed, `version` is the new version, and `pending` turns to "no" after the new version connected to the Hub. `rejected = yes` means the bootloader judged a slot bad once (an update was rolled back).
  `image` is a version string stamped into the image (a git hash) and does not come from the same source as the release `version`: two releases built from one commit have the same `image`, so never use it to decide whether an update happened.
- **A silent device**: `weave device timeline <device> --since 24h` for the last time it appeared and its battery, then `weave device log <device> --all` for the tail of the previous boot. The separator `=== boot #N reset=<reason> kept=<lines> ===` names the reason:
  `power_on` = power was cut, `brownout` = voltage dropped, `panic` / `*_wdt` = a crash, `deep_sleep` = it woke from sleep. After a power cut the log is empty and it is boot #1.
- The remote log is the device's RTC-memory ring buffer: it keeps the tail of the previous boot across reboots, crashes and deep sleep, and loses it only when power is cut. Every boot also logs
  `firmware: fw_version=... slot=... image=... pending_verify=... previous_update_rejected=...` and Molt's `ota: running slot=... image=...`.
- A device can be read only while awake (a deep-sleeping device answers offline; a wired one on standby stays awake). Devices connect round by round, so use `--wait <seconds>`: as soon as it shows up it is held with `node.sleep.hold` (with `--follow` the hold is renewed every 20 s and on every wake),
  and the hold is shortened to 1 s at the end so it sleeps once the read is done; a device without `node.sleep` is only waited for.
- The Hub pushes only versions that are explicitly newer releases (`--fw-version v0.1.1`); a development version such as `git-xxxx` is never pushed.
- BLE upload of a 1 MB image (lcd349, about 1.05 MB) measured about 90 s on a unit of that board. The estimate behind it: about 275 chunks of 3.8 KB, each waits for one reply and one flash write; about 40 s at best (connection interval 7.5-15 ms and data length extension), 1-2 minutes typically, about 3 minutes at worst (the central refuses a shorter connection interval and frames are cut to 27 bytes); plus a few seconds to erase the slot before the first chunk.
- An interrupted transfer: the half update on the device is dropped (the old version keeps running, factory is untouched) and starts over on the next wake; a single chunk timeout or a lost reply makes the Hub resume from the `received` position the device reports (at most 3 retries).
- A new version is valid only after it connects to the Hub and announces itself (`mark_valid`); otherwise the bootloader rolls back at the next reboot. The factory partition is never written by OTA.

## Common errors

- Missing secrets file, missing field or mode too open: complete it from `config/edgeweave.env.example` and `chmod 600`.
- No permission on the serial port: the owner must add the user to the `dialout` / `uucp` group; do not use sudo.
- A LAN Hub: `bin/weave hub --listen-lan <address>:<port>`, with a concrete address (never `0.0.0.0`); the machine that runs the Hub needs a fixed address, because devices connect to the IP compiled into their secrets file. See [`docs/reference/auth.md`](../../../docs/reference/auth.md).
- A board does not respond: holding BOOT while it starts enters the ROM download mode (the application does not run; this is the rescue path); a `factory` partition can recover it without any code.
- Reading a serial log: see "Reading the serial port" in [`board-bringup`](../board-bringup/SKILL.md).
