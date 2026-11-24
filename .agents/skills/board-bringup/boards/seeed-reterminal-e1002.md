# Seeed reTerminal E1002 (V1.2): measured notes

Pins and sources: `boards/seeed-reterminal-e1002.toml` (every entry has its source). This note holds power-up, key behaviour and known traps.
Panel sequence and how it was verified: `firmware/idf/e1002/components/e1002_board/SOURCE.md`.
"Known" below was read from the schematic and the vendor's documents, or measured on a unit of this board where it says so; "to verify on hardware" is not yet verified.

## Identity (read only)

- esptool, read only: ESP32-S3 (QFN56) rev v0.2, 8 MB PSRAM inside the package, 32 MB flash (manufacturer 0xef, device 0x4019), MAC prefix `68:9d:d2`.
- The USB-to-serial chip is a **CH340** (`1a86:7523`, `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0`). The by-id name carries no MAC, so `weave device` finds it through `usb_by_id` in `BOARDS` and then checks identity with the MAC prefix from `chip_id`.
- The whole flash must be backed up before anything is written (rule 3 of [`weave-device`](../../weave-device/SKILL.md)).

## Power and USB

- Known: USB-C goes to the CH340 and to UART0 (GPIO43/44). DTR/RTS reach EN and GPIO0 through two BC817 transistors, so esptool can enter the download mode at any time, **with no key press, even in deep sleep**.
- Known: the chip's native USB pins (GPIO19/20) are used as I2C0; there is no USB Serial/JTAG. The console is UART0, and opening the port with DTR/RTS toggling reboots the board (use `dtr=False, rts=False`, see "Reading the serial port" in [`board-bringup`](../SKILL.md)).
- Known: there are RST and BOOT buttons (schematic page 5, K5 and K4) and a slide switch SW1 (page 4; its function, perhaps power or mode, is unconfirmed). Holding BOOT while starting enters the ROM download mode.
- To verify: whether the panel has power with only USB and no battery (the 3.49 lesson: confirm power first). The panel has no power pin of its own and takes 3.3 V from SYS_3V3, so USB alone is expected to power it.
- **No wired standby**: the chip cannot tell whether a USB host is present, so with USB connected it runs the same deep-sleep cycle. To read logs use `weave device log <device> --wait <seconds>`.

## Panel

- Known: a full refresh takes about 15-20 s with BUSY low throughout. The firmware logs every refresh as `epd refresh mode=full|partial rect=x,y,w,h n=... busy_ms=... drf_ms=...`; `drf_ms` of about 15000-20000 means the panel really refreshed, tens of milliseconds means a wrong BUSY polarity or a panel problem.
- Known: a cold boot (power-on, RST, reboot after flashing) first draws six solid vertical bars, left to right: black, white, yellow, red, blue, green. **Look for about 20 s**; the normal screen refreshes afterwards (another ~20 s). All white or all black does not mean "the driver works": read `drf_ms` in the log.
- Measured on a unit of this board: the bars appear in that order, matching the colour indices (0 black, 1 white, 2 yellow, 3 red, 5 blue, 6 green; index 4 is reserved and must not be used) and the 4-bit packing direction; the vendor's init sequence (Seeed_GFX) is accepted by the panel; a whole 192,000-byte image sent over Wi-Fi in 1.7 s was read back (384,000-byte snapshot) and displayed correctly, which also confirms the BUSY polarity (high = idle, as in Seeed_GFX).
- To verify: whether the picture orientation matches what a person sees (use a picture with text; bars cannot show an upside-down picture).
- **Partial and full refreshes alternate.** A partial refresh (command `0x83`, drives only one window) leaves a **blue-ish gradient** on the picture (seen by eye on a real unit). In `boards/seeed-reterminal-e1002.toml`: `ghost_hard = 1` and `ghost_low = 1` (a tile that was refreshed partially counts as dirty: the next change that touches it, or any large change, is a full refresh, `why=debt` or `why=piggyback`) and `partial_clean = true`
  (a general board option: when the last refresh was partial, the next wake does a full refresh even if the content did not change, `why=clean`, and later unchanged rounds are skipped). With a 30-minute wake interval the cast stays at most one round. The Hub's nightly whitening applies to screens with `ghost_hard>0`, which now includes this one. To return to full-only refresh remove `ghost_hard` and `ghost_low`.
  **Exactly what differs from the old `partial_max = 1`** (decision in `node_refresh_decide`; 2026-11-24):
  - Old: a global count. After any partial refresh the next change anywhere was a full refresh. New: a per-tile (16 x 16 pixel) ledger. After a partial refresh only the tiles it changed are dirty; the next change is full only if it touches a dirty tile, or if it is large (changed box at least 40 percent of the page) and any tile is dirty. A change in a region that has not been partially refreshed since the last full refresh stays partial, so two different widgets can now be updated partially one after the other, where the old rule made the second one a full refresh.
  - Unchanged: a changed box larger than `partial_area_pct` (default 50 percent) is always a full refresh, so a photo frame that redraws the whole screen is a full refresh every time, before and after. Only changes of 50 percent or less can alternate partial and full. `partial_clean` still washes once on the next wake after a partial refresh, even when nothing changed, and then skips; the nightly wash by the Hub, the 15 to 20 s partial time, and the forced `refresh = "full"` / `"partial"` behave as before.
  - A hard cap on how many partials a region may take does not exist any more (with `ghost_hard = 1` one is enough to make the tile dirty, so in practice the same region is never refreshed partially twice in a row).
  - The ledger (3000 bytes) is stored with the picture, so deep sleep and power loss keep it. Firmware v0.1.3 (the shipped one) still declares `partial_max = 1`; the Hub's night wash treats that declaration as before (`declares_partial` in `hub/nightwash.py`). Not verified on hardware.
  To verify on hardware: (a) a partial round logs `epd plan mode=partial why=partial ... debt=0` and the next round, unchanged, is a full one (`why=clean`), and a change on the same area is a full one too (`why=debt`); (b) the blue cast really stays one round and a full refresh washes it out; (c) the battery cost of the extra full refresh (about 20 s) per two rounds; (d) after the wash an unchanged screen logs `epd skip unchanged`.
- Partial refresh and "skip when unchanged": the node core skips a refresh when the content is unchanged, and drives only one window when the change is small (`0x83`, from GxEPD2; Seeed's own library has none; details and what could not be found: "Partial refresh" in the SOURCE.md above). Spectra 6 has no fast waveform, so a partial refresh also takes about 15000 ms `drf_ms`.
  To verify: the same picture sent twice logs `epd skip unchanged` and the panel does not flash; a small change logs `epd refresh mode=partial rect=...`, nothing outside the window moves and there is no ghosting or shift at its edge (the y end `+1` and 8-pixel x alignment of `0x83` are the points to check).
- To verify: ghosting and stability after a refresh; whether a clearing refresh is needed after a long time without updates.

## Keys

- Known: KEY0/KEY1/KEY2 = GPIO 3/4/5, pulled up, low when pressed, with a 100 nF hardware debounce. The firmware debounces another 30 ms and sends `long` after 800 ms.
- Measured on a unit of this board: the **left white key is KEY2 = GPIO5 and the right white key is KEY1 = GPIO4**. The Seeed wiki is right; the Zephyr devicetree's Left/Right are swapped (Zephyr says 3 = Refresh (green), 4 = Left, 5 = Right; the wiki comments say 4 = right (white), 5 = left (white)). Capability ids stay the neutral `key0` / `key1` / `key2`.
- To verify: waking a deep-sleeping board with a key (ext1, low level). After such a wake the core replays down/up/click, because the key is usually already released when the board wakes (measured: `woke reason=button`, `key2 down/up/click`).

## Other

- The green LED on GPIO6 is lit when low; the buzzer on GPIO45 sounds when high (a passive buzzer, resonance about 2.7 kHz, quieter at other frequencies).
- Battery voltage is measured only while `VBAT_EN` (GPIO21) is high. The percentage curve is not calibrated: look at the voltage in mV from `sense.battery` first (measured 4116 mV, shown as 90 %).
- The SHT40 sits close to the battery and the board and may read high; it was not compared with a reference thermometer (a reading of 25.4 C, 58.2 % was plausible).

## Hardware record

- First flash and first boot: the vendor firmware displayed normally before flashing (the control); after flashing, the bars and a photo frame displayed correctly; the board joined the production Hub over Wi-Fi (RSSI -43), registered 13 capabilities, and slept in the deep-sleep cycle. Home Assistant received the board's sensors.
- OTA works end to end through the glue layer (`ew_compat`) and Molt: flashed over USB as v0.1.0 (factory), announced with `weave device ota publish --board e1002` (v0.1.1); after the next wake the board downloaded 855,296 bytes over Wi-Fi in about 14 s, rebooted and reported v0.1.1, slot ota_0, pending no, rejected no. Remote `weave device fw` and `weave device log` work.
- **Version rule**: the Hub pushes an update only when both versions are release versions and the announced one is newer (`hub/molt_release.should_update`); `git-xxxx` development versions are never pushed. Always build with `weave device build e1002 --fw-version vX.Y.Z` and then `ota publish --board e1002`.
- Page-change latency on a real unit: a key press reached the Hub, the Hub sent the new page within 1 s and the node replied ok, then `sleep.hold 40` was set; the node refreshes the panel only in its closing step (before sleep), so the refresh began 40 s after the last key press, then took 20 s.
  The change made for it (not yet verified on hardware): when a `show` arrives while a hold is active, the node presents early (`early_present_due` in `node_core.c`, after requests have been quiet for 800 ms); the board layer keeps sampling keys during a refresh and queues events to replay afterwards; the Hub's RPC timeout for slow sleeping panels is 45 s. The rule is in [`docs/reference/sleep-cycle.md`](../../../../docs/reference/sleep-cycle.md) ("E-paper: skip when unchanged, partial refresh").
  To verify: (1) key press to start of refresh takes about 1 s; (2) no voltage dip or reboot during a refresh (Wi-Fi on, battery); (3) several presses during a refresh are replayed in order and the last page stays on the panel; (4) the Hub connection and the hold's reply do not time out during the 20 s refresh; (5) the real `drf_ms`.
- Not yet measured: the actual `drf_ms` in seconds, deep-sleep current and battery life.
