# Metalio E-Ink 4: notes

Pins and sources: [`boards/metalio-e-ink4.toml`](../../../../boards/metalio-e-ink4.toml) (each entry cites its source: `[CZ]` is the manufacturer's open-source firmware, `[DEV]` is a record from a real unit). This note holds power-up, key behaviour, backup and restore, and known traps.
How the board layer relates to the manufacturer's driver, with every deviation: `firmware/idf/metalio/components/metalio_board/SOURCE.md`.
The EdgeWeave firmware for this board is still in development and has not been fully verified on hardware: "known" means read from the manufacturer's source and from the boot log of a real unit with the manufacturer's firmware; "to verify on hardware" means not yet checked.

## Identity (read only)

- esptool, read only: ESP32-S3 (QFN56) rev v0.2, 8 MB PSRAM (octal), 16 MB flash, MAC prefix `10:20:ba`.
- USB is the chip's built-in USB-Serial/JTAG (`303a:1001`); the `/dev/serial/by-id` name carries the MAC, so `weave device` needs no name hint (like `epd154g` and `lcd349`).
- The unit's manufacturer firmware was v2.0.65 (IDF v5.5.5), newer than the public repository (v2.0.63, `d12f481`): behaviour follows the real unit, and the public source is a reference.

## Manufacturer firmware: backup and restore (the control)

- Take a full 16 MB backup of the manufacturer flash before you write anything (`weave device backup metalio --execute`; `verify_flash` and a sha256 next to the file). **The dump holds the previous owner's Wi-Fi credentials: do not commit it or share it.**
- Restore: `write_flash 0 <backup>` (the whole image, from address 0); `weave device flash metalio` already requires a verified backup.
- Keep the manufacturer's boot log as the control and compare ours with it item by item: TCA9555 `out=0x0a73 in=0x1180`, BQ27220 online at 0x55 with a voltage of about 4362 mV (fully charged), SD card mounted, SSD1677 ready, CST816S ready.

## Power and USB

- Known: a **long press** of the side power key switches on (GPIO3 is a strapping pin, reserved by the system: read only, never driven).
- Known: with the power off, plugging in USB fails enumeration with `error -71`; unplug and replug after the board has started.
- **USB_MUX_SEL (TCA9555 P0.0) must be pulled high at boot**: FSUSB42UMX high = flashing/debug (the built-in USB-Serial/JTAG), low = the USB camera. If it is not high, the next flash is impossible. The firmware sets it high in the first TCA9555 write of board init (guarded by a source-guard test).
- Known: when the SD card is exposed as a USB mass-storage device (MSC), the flashing port disappears (mutually exclusive, GPIO19/20 are shared). The EdgeWeave firmware does not do MSC.
- Power key in the EdgeWeave firmware: a short press enters standby (a short press in standby wakes); **holding 3 s makes the firmware itself power off** (it draws POWER OFF, then PWR_KEY_PULSE 100/100 ms as in the manufacturer's `power_hw.cc`; when USB power cannot be cut it goes into deep sleep after 10 s and waits for the power key). A key already held at power-on is ignored until it is released.
  The manufacturer's description "the power IC hard-powers-off after 3 s" disagrees with its source; do not treat it as fact until it is checked on hardware (item 19 of "Not yet verified on hardware" in SOURCE.md).
- Standby and light sleep: after 3 idle minutes the board enters standby (the lock screen); **on battery** it then light-sleeps in a minute-clock loop (woken by the power key or touch, plus a timer at every minute boundary; waking is not a reboot; every 15 minutes by default, or every hour, one wake is a sync window with Wi-Fi), and **with USB it never enters light sleep**. Deep sleep only below 15 % battery or after 8 hours locked, with `--:--` on the lock screen first. Log keywords: `standby enter`, `light sleep enter`, `light sleep exit ... by=`, `lock tick`, `deep sleep:`.
- Clock: the PCF8563 (0x51) sets the system time at boot; after the network is up, SNTP (`time.google.com`, `pool.ntp.org`) corrects it and writes it back to the RTC; the time zone is fixed at UTC+8; `sys.clock.now` returns `rtc`, `sntp` or `none`.
- To verify: flashing needs the ROM download mode (BOOT held at restart, or esptool resetting through the USB-Serial/JTAG); whether the way `weave device` waits for the port runs smoothly on this board.
  What is known: after esptool's `hard_reset` the built-in USB-Serial/JTAG stays in the ROM download mode on this board, so `weave device` uses `watchdog_reset` as the final reboot here.

## Panel

- Known: 3.97 inch GDEM0397T81, SSD1677, natively landscape 800x480. EdgeWeave registers scenes as portrait 480x800 and the board layer rotates. BUSY high = busy.
- Known: a full refresh uses the fast LUT (0xC7); a partial refresh uses the partial LUT (0xCF) and writes the whole page into RAM every time (the manufacturer's firmware uses no window).
- To verify: the boot test image has an L-shaped marker in each corner and "EdgeWeave" in the middle, to confirm the orientation and no mirroring; ghosting after partial refreshes, whether the ghost debt thresholds (`ghost_hard` 1024, `ghost_low` 512) are suitable, and the real `busy_ms`.
- Display tuning: the manufacturer's five refresh modes are ported, a partial refresh sends only the changed window, and the board `.toml` carries `ghost_hard`, `ghost_low`, `partial_area_pct` and `clean_fast` (cleaning rides along with large updates, there is no standalone cleaning refresh: `docs/design/metalio-ui.md`, "Refresh strategy"). Measure on hardware with `--sdk-opt CONFIG_EW_EPD_BENCH=y`; how to read the result and how to photograph ghosting: [`docs/metalio-epd-bench.md`](../../../../docs/metalio-epd-bench.md).

## Keys and touch

- Known: the three virtual keys on the cover are touch coordinates at Y=900 (outside the panel), x = 80 / 240 / 400. In the manufacturer's `config.h`: HOME = 80, NEXT = 240 (comment: "middle of the cover"), PREV = 400 (comment: "right of the cover").
- To verify: **the manufacturer's diagram and its `config.h` comments disagree**, so press the middle and right key once on hardware to see which is NEXT and which is PREV. Until then `home`/`prev`/`next` follow `config.h`.
- Known: the volume keys are on the TCA9555 (P0.7 = volume down, P1.0 = volume up, active low); BOOT (GPIO0) is the side key `side`. POWER is not sent to node_core.
- Known: touch CST816S at I2C 400 kHz, interrupt GPIO1, RST on TCA9555 P1.1; the manufacturer's boot log shows `CST816S: IC id: 0` (an ID of 0 is normal there).
- To verify: touch orientation (portrait, no mirroring), taps at the four corners, a long press on a virtual key.

## Battery

- Known: BQ27220 plus CX25601N charging. The manufacturer's state of charge is a linear voltage estimate (3.3 V = 0 %, 4.33 V = 100 %), not the chip's SOC register. A fully charged unit measured 4.36 V (the manufacturer's firmware showed 99 %).
- Known: the charger must be initialised as the manufacturer does (D+/D- auto detection off, watchdog off, VREG 4400 mV, ITERM 60 mA, default ICHG 1000 mA) to charge the same way; at 3100 mV or lower with no external power the manufacturer's firmware disconnects the battery (BATFET shutdown, under-voltage protection).
- To verify: the charge curve, the charge current, low-voltage behaviour.

## Other

- The 4G modem (NT26) has an included SIM from another region, which is refused on registration where it was tried; EdgeWeave does not use it. Do not put the SIM's identifiers (ICCID, IMSI, IMEI) in the repository or in logs.
- SD card socket: DAT3 (GPIO46) must stay high (internal pull-up). The SD card is not mounted by the current firmware.
