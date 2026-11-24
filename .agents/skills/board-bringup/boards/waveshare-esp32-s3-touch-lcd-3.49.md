# Waveshare ESP32-S3-Touch-LCD-3.49 (V2): measured notes

Pins and sources: `boards/waveshare-esp32-s3-touch-lcd-3.49.toml` (the only source; not copied here).
Firmware platform layer: `firmware/idf/lcd349/components/lcd_board/`; the verification record and the reasons for retractions are in `SOURCE.md` in that folder.
The facts below were measured or observed on a physical unit of this board.

## Identity

| Item | Value |
| --- | --- |
| Revision | V2 (official repo `waveshareteam/ESP32-S3-Touch-LCD-3.49-V2`). Data from the V1 repo must not be used |
| USB | `303a:1001` USB-Serial-JTAG, MAC prefix `28:84:85` |
| Cross-check | A bench repository run on a physical V2 unit exists (see the sources in the board's `.toml`); its list of "what the panel needs to show anything", the fact that the expander drives only two lines, and its retractions agree with this note |

## Power-up (the most important part)

- **With only USB plugged in, the panel has no power.** Any firmware, including the official V1/V2 firmware, a factory dump and the maintainers' own firmware, then lights only the backlight and shows no pixels.
- **Long-press PWR to power on.** With USB unplugged, a long press first shows a noisy picture; keep holding until the normal picture appears.
- **Pressing RESET turns the backlight off.** A long press of PWR brings it back.
- After boot the firmware must pull TCA9554 EXIO6 (SYS_EN) high as a battery latch; otherwise the board loses power as soon as PWR is released while running on battery. The official firmware does not drive SYS_EN; this comes from a measurement on a real unit.
- Consequence: before you test the display, make sure PWR was long-pressed. "Only the backlight" says nothing about whether the firmware is right.

## Everything the display needs (all of it)

All of the following were seen working on a real unit (test pattern and normal screen):

1. At the very start of boot, set GPIO42 as an output with pull-down and low (brightest), then hand it to LEDC dimming (50 kHz, 8 bit, active low, duty = 255 - round(level x 255 / 100)). GPIO8 is not the backlight; do not run PWM on it. (The older claim "touch it no more, no PWM on any pin" is retracted, see below.)
2. TCA9554 (0x20): TOUCH_INT is an input; only BL_EN (EXIO1) and LCD_RST (EXIO5) are outputs. NS_MODE (EXIO7) is not driven.
3. After the panel object is created and before `esp_lcd_panel_init`, reset through EXIO5: high 30 ms, low 250 ms, high 30 ms. Use `reset_gpio_num=-1` and do not call `esp_lcd_panel_reset` (it sends SWRESET).
4. `use_qspi_interface = 1`. If it is missing the driver silently falls back to SPI, the log still reports success, and the panel shows no pixel.
5. Init commands are only `0x11` and `0x29`, each followed by 100 ms. The driver's built-in sequence ends with `0x22` (all pixels off).
6. RGB order and RGB565 byte swap.
7. In QSPI mode no RASET is sent: `y_start==0` uses RAMWR and later strips use RAMWRC. So always send the whole frame, in full-width strips from row 0 downward (64 rows per strip, internal DMA buffer).
8. Turn BL_EN on only after the first frame has been sent. Brightness is PWM on GPIO42 (contract capability `display.backlight`, level 5-100, kept in an RTC variable so it survives deep sleep). A white background is still glaring: an app should choose colours by whether the screen emits light, and may use dimming.

The panel driver `esp_lcd_axs15231b` sends pixels the same way in 1.0.1 and 2.1.1; the firmware pins 1.0.1 like the reference firmware.

## Withdrawn and must not be used again

- GPIO21 as reset and GPIO8 as backlight PWM: that is V1 wiring. On V2, GPIO21 is LCD_TE and GPIO8 is the TCA9554 interrupt line.
- ~~"Backlight is active low, duty = 0xff - x, comes from a fork and from a `lcd_bl_pwm_bsp` that the official package never calls, so V2 has no PWM"~~ (withdrawn): the polarity and `0xff - x` are real on the V2 official repo.
  `[V2] waveshareteam/ESP32-S3-Touch-LCD-3.49-V2@1c157e6 ESP-IDF/09_LVGL_V8_Test lcd_bl_pwm_bsp.c` (`lcd_bl_pwm_bsp_init` / `setUpduty`, `EXAMPLE_PIN_NUM_BK_LIGHT = GPIO_NUM_42`);
  the shipped firmware's `11_FactoryProgram/components/user_app/user_app.cpp` also calls it (`user_app_init` and the brightness slider). The old conclusion looked only at `11_FactoryProgram/main/main.cpp`, which only pulls the pin low once (`example_lcd_pwm_off_early`).
  Only the fork's pin is V1's GPIO8, and that one is wrong. Lesson: to find whether the official code does X, search the whole repository, not only the entry file.
- Reading the panel registers back over QSPI (commands 0x03/0x0B) to decide whether the chip is alive: it returns all 0xFF, but the read method was never validated, so it is not evidence.
- "NS_MODE selects the working mode of the AXS15231B": withdrawn; that line is actually the speaker amplifier's enable.

## Touch (unresolved)

- Address 0x3B NACKs at every stage on lines 17/18, and a bus scan finds no device at all (external pull-ups are present).
- The reference firmware on the same board fails the same way (`touch_axs15231b_read_data: I2C write failed`, about every 15 ms), so this is currently judged not to be an EdgeWeave problem.
- Not yet checked: whether touch works in the state "PWR long-pressed, official firmware displays". That control comes next.

## Serial port and flashing

- `bin/weave device flash lcd349 --backup <backup .bin> --port <port> --execute`. The final hard reset on this board boots normally.
- Reading a log: pyserial with `dtr=False, rts=False`. Opening with raw termios toggles DTR/RTS, the board reboots, and sometimes stops at `waiting for download`.
- To capture the boot log, reboot with esptool `--before default_reset --after hard_reset chip_id` and start reading within 0.3 s. Use the Python environment of the ESP-IDF install (`python -m esptool`); the system Python has no esptool.
- The board may move between ttyACM0 and ttyACM1; find it with a glob.

## Reference images

| Image | Content | Partitions (NVS is at 0x9000, 24K in all) |
| --- | --- | --- |
| A full dump of the application firmware that was on the board before EdgeWeave firmware was flashed | A bench firmware with two OTA slots | ota_0 0x20000 (4M), ota_1, storage 0x820000 |
| A full dump of the vendor factory firmware | Waveshare factory image | factory 0x10000 (8M) |
| `Firmware/ESP32-S3-Touch-LCD-3.49-V2.bin` in the official V2 repo | A merged image starting at 0x0 | factory 0x10000 (8M) |

Backups may hold credentials: keep them private (mode 0600) and never commit or share them.

To keep NVS (BLE bonds) while writing a vendor image, write only `[0x0, 0x9000)` and `[0xF000, end)`:

```
dd if=<img> of=low.bin  bs=4096 count=9
dd if=<img> of=high.bin bs=4096 skip=15 [count=<number of 4K blocks to the end of the app>]
python -m esptool --chip esp32s3 --port <port> --before default_reset --after hard_reset \
  write_flash 0x0 low.bin 0xF000 high.bin
```

When another program has the serial port open, esptool fails half way (`The chip stopped responding`): close every log reader before flashing.
