# Devices that sleep: how one wake-up works

A battery device spends almost all of its time in deep sleep: no Wi-Fi, no connection to the Hub. This page describes what happens
in one wake-up, what an app has to do about it, and how to look at the screen of a device that is asleep.

| | |
| --- | --- |
| Capability | `node.sleep` in [`contract/capabilities.toml`](../../deps/edgeweave-sdk/contract/capabilities.toml): data point `woke`, methods `hint`, `status`, `hold`; the optional `next_wake_seconds` argument of `display.scene.show` |
| Device side | `firmware/node_core/node_core.c` (`node_run_cycle`) |
| Fake device for tests (the stand-in on this page) | `tests/fake_device/node.py` (`FakeDevice.cycle`): the same rules, in Python |
| Tests | `tests/test_wake.py` (the stand-in), `tests/test_node_fw.py` (the C core, same scenarios) |

Related: [auth](auth.md) (the device authenticates on every wake-up), [battery](battery.md), [production Hub](production-hub.md),
[glossary](glossary.md).

## The device drives the cycle

A device with a wire is always online, so an app can poll whatever it needs and redraw when it likes. A device that sleeps between
updates is offline most of the time, so the sequence is reversed: **the device wakes up, announces itself, and the apps answer.**

1. The device wakes (timer, button, touch or first boot), joins Wi-Fi, connects to the Hub, authenticates (on a LAN: see [auth](auth.md)),
   sends its capability announcement (with a new `boot_id`) and publishes `woke` on `node.sleep`:

   | field | meaning |
   | --- | --- |
   | `reason` | `first_boot`, `timer`, `button` or `other` |
   | `missed` | how many earlier wake-ups timed out without an answer (reset once somebody answers) |
   | `failures` | how many rounds (one round is one whole connection attempt: Wi-Fi, the Hub, the session, the announcement) failed in a row before this one; kept across reboots |
   | `fail_log` (optional) | why the last few of those rounds failed and how long each ran, `{code, ms}` (`FailCode`: `wifi_no_ap`, `wifi_auth`, `no_ip`, `hub_dns`, `hub_refused`, `hub_timeout`, `window_timeout`, `session`, `hub_auth`, `hub_nak`, `link_lost`, `other`); at most 8, oldest first, only what happened since the last report (RAM on the device, never written to flash), so it can be shorter than `failures` |
   | `offline` | whether the offline marker is on the screen right now |
   | `reset` (optional) | why the chip **booted**: `power_on`, `deep_sleep`, `panic`, `task_wdt`, `brownout`, ... |
   | `boot` (optional) | boot counter; the RTC memory that holds it is lost when power is cut, so it starts again at 1 |
   | `power` (optional) | the power record (`PowerRecord`): battery, awake and asleep time, and the interaction latency; see [power record](#power-record-and-interaction-latency) |

   `reset` and `boot` describe the boot, not the round: a wired device that checks in again during the same boot repeats the same values,
   and a jump in `boot` between two rounds means it rebooted in between. Older firmware leaves both out.
   `weave device timeline <device>` uses them to print what happened over a period.
   `weave device health <device>` turns `fail_log` into a sentence: `最近 5 次同步沒連上：4 次找不到 Wi-Fi、1 次主機沒回應`.
2. An app that subscribes to `woke` decides: send a new picture (`display.scene.show`, with `next_wake_seconds`), or only call `hint`
   when nothing changed (it tells the device when to come back next).
3. The device answers the Hub, which replies right after the picture is validated; the panel is refreshed after that reply, and Wi-Fi
   is switched off before it. Then the device sleeps.
4. If nothing arrives within `wait` (20 s), the device goes back to sleep for the previous interval, adds one to `missed`, and
   reports "nobody answered" in the next `woke`.
5. If Wi-Fi or the Hub cannot be reached (an authentication failure counts too), `failures` goes up and the device sleeps with exponential
   back-off. The screen keeps the last picture. After 3 failures in a row a small offline marker is drawn in the top-right corner (once,
   because it costs a refresh). The next `show` after a successful connection, or one refresh when there is no new picture, erases it.

The Hub keeps no command mailbox. A `show` or `hint` sent while the device sleeps is not stored: the call fails with `offline`.
Apps send only after they see `woke`. When an app is slow, the device simply goes back to sleep with its old interval and tells the
app so (`missed`).

### When the app is still starting

After the Hub was restarted, during an update, or when the device is the first thing its app needs, the process of the app starts while the device is awake. The Hub has two ways to send a
device to sleep: on a screen with a schedule it answers with a `hint` when the current page's app says nothing (after 4 s), and it says `settled` ("nothing more is coming") to a device that
declares it. It uses neither while an app is **starting**; it uses them for an app that is **not there**. `hub/starting.py` is the one place that knows the difference:

| the app | what the Hub does with the device that just woke |
| --- | --- |
| runs | nothing new: the app answers; a slow one gets the holds of the schedule |
| is starting (the Hub comes up, an install or update is under way, its process has not said a word yet) | on a scheduled screen: `hold` for 5 s, again every 4 s; `settled` is not sent |
| failed, crashed, was stopped or removed, or needs another device that is not there | at once: the next page of the slot, its last picture, or a `hint` |

So the wait ends with what became of the start, not with a clock. Only a start that neither succeeds nor fails (a disk that hangs, an app that never subscribes, calls or logs anything) needs
one: after `START_LIMIT` (60 s, counted from the start and not from the wake) the app counts as one that does not answer. The device is held for such an app once, not at every wake, also when the app has several devices that wake in turn.

Only the page whose turn it is is waited for. A firmware without `hold` waits its own 20 s, as before. Without a schedule the Hub does not answer for an app, so the device waits its own 20 s
there too, however long the start takes.

## The numbers

The C core and the stand-in use the same values.

| | value | name in code |
| --- | --- | --- |
| wait for an app after waking (`wait`) | 20 s | `node_config.wait_ms`, `tests.fake_device.node.WAKE_WAIT_SECONDS` |
| sleep when nobody ever gave an interval | 900 s | `default_interval_s`, `DEFAULT_INTERVAL` |
| back-off after a failed connection | 60 s, doubled each time, at most 3600 s | `backoff_base_s`, `backoff_max_s` |
| failures before the offline marker | 3 in a row | `offline_after` |
| `next_wake_seconds` | 1 s to 30 days; outside it the whole call is rejected | contract |
| `hold` | 1 to 600 s; a larger value is rejected (`ok = false`) | `max_hold_s` |
| extra wait after the answer, so a `hold` can still arrive (C core) | 1 s | `linger_ms` |
| minimum sleep (C core) | 30 s | `min_sleep_s` |
| wired check-in interval, at most (C core) | 300 s (0 = off) | `standby_checkin_s` |

The C core subtracts the time it was awake: it sleeps `next_wake_seconds` minus the seconds spent awake, but never less than
`min(next_wake_seconds, min_sleep_s)`. The stand-in is never really awake, so it reports the plain value.
`standby_checkin_s` is set in `node_config_defaults`; a board that needs another value sets it in its own `app_main`.

## What survives sleep

- **Counters** in non-volatile storage (the `state` record, 12 bytes): `failures`, `missed`, the last interval, the offline flag, the number of
  partial refreshes in a row and a "panel content is uncertain" flag.
- **The panel content.** A frame buffer does not survive deep sleep, so the picture is packed to the palette's bit depth and stored (ESP-IDF: the
  `fbstore` partition, five slots written in turn; Linux build: a file), and restored at wake-up, so `snapshot` always reads back what the panel
  really shows. While the device is awake the picture of the panel is also kept packed in RAM: it is what the next refresh is compared with, so a
  refresh never reads flash. The flash copy is written later (`node_persist_flush`: when the device has paused, and always before a deep sleep, an
  OTA or rescue reboot), and a one-byte marker is written to flash before the first refresh after a flush: if the power fails in between, the next
  boot finds the marker, does not trust the stored picture and refreshes the whole page.
- **Room for the picture in RAM.** The platform must allocate `node_fb_needed(board)` bytes (in PSRAM): the frame buffer, the packed frame
  (the baseline) and the staging copy a flush writes. Without the extra bytes there is no baseline: every refresh is a full one, the picture
  is not stored (the core logs `fb: no room for the baseline ...`) and the next wake-up restores a blank picture.

## Reading the screen of a sleeping device

A sleeping device is offline, so its screen cannot be read. The method that works every time:

1. Be connected to the Hub and watch the capability pool.
2. As soon as the device shows up (its `boot_id` changed), call `node.sleep.hold` (at most 600 s). The device stays awake that long.
3. Call `display.scene.snapshot` (the `weave shot <device>` command does this read-back).

`tests/test_node_fw.py` does this in its `grab` helper. The live Hub does it on its own the first time a sleeping device wakes after an install
(`hold` for 30 s). Reading the remote log works the same way:

```
weave device log <device> --wait 120          # wait for the next wake-up, hold, read the last lines
weave device log <device> --wait 120 --follow # keeps holding while it reads; releases at the end
```

The contract has no separate "release". `hold` replaces the previous value, so a `--follow` run ends by setting the hold to 1 second.
`weave device wake <model>` wakes a wired device through the serial port and then holds it.

## Wired standby

When USB is connected, the device does not deep sleep, because the native USB port disappears in deep sleep and the computer could not wake it.
It waits for a serial wake word, a button, a touch or a new BLE link instead. Two details:

- **Scheduled check-in.** Without it, an OTA announced by the Hub or a picture an app wants to push would wait until somebody touched the board. At
  the end of a round the core computes `result.sleep_seconds` (the app's hint, or the previous interval when nobody answered, or the back-off
  when the connection failed). Deep sleep sleeps that long. Wired standby waits that long too, but **at most `standby_checkin_s`** (300 s by
  default) and **at least `min_sleep_s`** (30 s). When the time is up the core runs another round on its own (`reason = timer`): connect,
  authenticate, announce, publish `woke`, let the Hub push its OTA and pictures, return to standby. Failures use the same back-off,
  capped and floored the same way, so there is no tight loop. The scheduling decision is a pure function in the core (`standby_due_s`), tested
  on the host in `tests/test_standby_checkin.py`. The host build takes `--standby-checkin S` (and `--min-sleep`, `--backoff-base`,
  `--backoff-max` to shorten the times in tests).
- **Grace period.** When USB disappears (often the computer suspends an idle port), the device waits up to 5 minutes for it to come back and
  only then deep sleeps. The check-in round also runs during the grace period.

## Battery mode: a lit screen keeps the round open

Boards with a lit display set `node_config.battery_mode = 1` and give the core a `screen_is_on` callback (tests: `tests/test_battery_mode.py`).

- **While the screen is on, the round does not end and the device does not deep sleep.** The connection and the app stay open (touch, pictures
  and RPC keep working) and an app's `show` is drawn at once instead of at the end of the round. This does not depend on the power source: the
  USB signal may come and go when the computer suspends the port, so "is USB present" must not decide whether a lit screen sleeps.
  When the screen goes dark (idle timeout or `display.backlight.off`) the round ends (the 1 s linger starts at that moment) and the device
  sleeps as usual (wired standby with USB, deep sleep without).
- If the connection drops while the screen is still on, the device stays in **screen standby** (no deep sleep): touch, BOOT or a new BLE link
  runs another round, the scheduled check-in runs too (failures back off), and when the screen goes dark it sleeps.
- **"Never turn off the screen" (idle 0) is capped at 300 s on battery only** (`NODE_BATTERY_IDLE_CAP_S`, the pure function
  `node_idle_effective_s`; firmware, host build and stand-in share it). On USB, "never" stays "never".
- A timer wake-up does not light the screen (nobody is looking). BOOT lights it (`why = button`, wake reason `button`). Touch lights it
  (`why = touch`, wake reason `other`, because touch is not a key and no BOOT event is invented), opens a round at once, and swallows the
  touching that woke it ("the first touch after the screen was off only wakes it"; an app that sees `why = touch` can go back to its home page).
- The boot test pattern (R/G/B/W) runs only when the chip has just been powered on (`reset = power_on`), not after OTA, a crash, deep sleep or a touch wake.
- `esp_sleep_get_wakeup_cause()` keeps the previous deep-sleep cause after a software restart, so it is only trusted when the reset reason is a
  deep-sleep wake-up.
- A board that does not store the picture (the LCD board's frame buffer is not saved) reuses the RAM frame buffer within one boot (`fb_live`).
  The blank colour before anything was drawn is black on a self-emitting screen (`spec.emissive`) and `palette[0]` on a reflective one.

### Wake-up sources and noise (LCD board `lcd349`)

These live in the board layer (`firmware/idf/lcd349/main/`), not in `node_core`. The platform only needs the idea: **a wake-up that nobody asked
for must not turn into a loop.**

- *Rate limit while wired.* An automatic wake-up (touch, BLE retry, a new bridge link) must wait for a minimum gap after the previous
  round: 300 ms after a successful round, and after a failed round 1 s doubling up to 30 s (`ble_retry.h`). A new link only waits 300 ms.
  Commands typed by a person (serial wake word, BOOT) are never limited. Without this, touch jitter restarted the round every 130 ms.
- *Touch.* Only a touch-down wakes the device; up, move and tap do not. Down and up are debounced (`touch_debounce.h`: 120 ms without contact
  counts as released, two taps at least 250 ms apart). Only **a new press after a complete release** wakes a round (`touch_wake.h`): after an
  up the line has to be quiet for 1 s, so a finger resting on the panel, or a jittery line, does not start round after round. Whether the touch
  that wakes the round is handed to the app depends on whether the screen was on before: off means it is swallowed; on means it must reach the
  app, so down, move, up and tap are buffered (`touch_replay.h`) and replayed in order when the round's connection is ready.
- *Deep-sleep touch wake.* The touch interrupt goes through an I/O expander to GPIO8, which is added to the `ext1` wake sources only after the
  interrupt line was released (otherwise the board would wake the moment it sleeps). The expander's interrupt also fires for other inputs
  (IMU, RTC), so after 5 touch wake-ups in a row with no real touch it is treated as noise and left out of the next sleep. This part is **not
  verified on hardware**; the fallback is BOOT and timer only.
- During an OTA the device does not poll touch or buttons (events wait until the OTA ends), because each event is a two-frame message and jitter
  would slow the receive loop.

## E-paper: skip when unchanged, partial refresh

At the end of a round (when someone answered `show`) the core does not simply refresh the panel. `node_refresh_decide`
(`firmware/node_core/node_refresh.c`; the stand-in calls the same code through `build/libnode_refresh.so`) first compares the new
picture with the stored previous one pixel by pixel and computes the bounding box of the difference. The first rule that applies wins:

| # | condition | result |
| --- | --- | --- |
| 1 | `show` asked for `refresh = full` | full refresh, ghost debt cleared (even when nothing changed) |
| 2 | no trustworthy previous picture (never stored, cannot be read, last refresh failed) | full |
| 3 | nothing changed | **skip**: no refresh, and the store is not rewritten (log `epd skip unchanged`); exception: `partial_clean`, below |
| 4 | the board does not declare `ghost_hard` | full |
| 5 | `show` asked for `refresh = partial` | partial (ignores the debt and the area; for experiments) |
| 6 | the changed box is larger than `partial_area_pct` of the page (default 50 %; 100 or more = no limit) | full |
| 7 | the update is large (the changed box is at least 40 % of the page) and the highest tile debt on the screen is at least `ghost_low` | full, `why = piggyback` |
| 8 | the highest debt among the tiles the changed box touches is at least `ghost_hard` | full, `why = debt` |
| 9 | otherwise | partial; every changed pixel adds 1 to the debt of its tile |

The ghost debt is a ledger of 16 x 16 pixel tiles (`node_ghost`, same file) kept in the node core: a partial refresh adds one unit per changed
pixel to the tile that contains it, a full refresh clears the tiles it covers (the whole screen). There is no counter of partial refreshes and no
timer. `partial_clean` (a board option, `display.scene.spec.partial_clean`): when nothing changed but the highest debt is at least `ghost_low`, the
whole page is refreshed once (`why = clean`) to wash out the residue partial refreshes leave, then skips again; for boards whose screen is only
updated on wake-up, where nobody watches the refresh. With `clean_fast`, the washes caused by rules 7, 8 and `partial_clean` may use the panel's
fast full waveform; rules 1 and 6 always use the normal one. A board that declares none of these options behaves as before.

Further rules:

- The debt ledger (3000 bytes) is appended to the stored picture (the `fb` record) before every refresh and restored together with it, not
  kept in RTC memory, so deep sleep, reboot and a power cut (the panel keeps its content) all continue counting; a stored picture without a
  stored ledger counts as very dirty once. The "panel uncertain" flag (last refresh failed, or an offline marker was drawn and the stored picture did not
  follow) forces the next refresh to be full and ignores the stored picture.
- A self-emitting screen (`spec.emissive`, LCD or OLED) is never compared and refreshes as always. A board that cannot store the picture
  always refreshes fully.
- The offline marker (10x10 pixels, top-right) is a partial change on boards that support it. The next round that erases it adds that box to the
  difference box.
- **Nightly full refresh is not done by the device.** The Hub does it (`hub/nightwash.py`): for a screen that declares `ghost_hard > 0`, the
  first `show` of the day without a `refresh` (or `auto`) that arrives inside the time window is forwarded with `refresh = full`. The day is
  marked as washed only when the device answers successfully, otherwise the next `show` tries again. An app that sends `full` itself inside
  the window counts as washed. The window is `03:00-05:00` in the Hub computer's local time; set `EDGEWEAVE_WASH_WINDOW=HH:MM-HH:MM`
  (start before end, no midnight crossing) or `off`. The live Hub keeps the record in `<state>/nightwash.json`; a foreground Hub keeps it in memory.
- **Early refresh while held.** A sleeping screen that gets a `show` while the round is certain to stay open (`node.sleep.hold` active, no OTA)
  does not wait for the end of the round: it refreshes at once with the same rules (`early_present_due` in `node_core.c`). Otherwise a Hub that
  sends `hold 40` after every page change would delay a 20-second e-paper refresh by 40 more seconds. The condition does not know any board: a new
  picture is waiting, `hold` is active, no OTA, and `present_settle_ms` (800 ms) passed since the last request arrived. The settle time matters
  because a refresh blocks the main loop for about 20 s with no reply to anything: the `hold` that follows a `show` within milliseconds must be
  processed first, and a burst of `show`s (several key presses) collapses into the last one. Key presses during the refresh are sampled by
  the board layer, queued, and replayed in order afterwards. A round without `hold` still refreshes at the end, as before.
- **Hub timeouts for slow panels.** A device that declares `refresh = "slow"` and `sleepy` does not answer while refreshing, so the Hub raises
  every RPC timeout towards it to at least `SLOW_PANEL_RPC_TIMEOUT` (45 s, `hub/hub.py`), and the Hub's own installer waits 2 s longer than that, so it can read the reason the Hub gives.
  BorrowLink has no keep-alive or idle timeout (only a handshake timeout), so a blocked device is not disconnected.
- Wi-Fi stays on during an early refresh (at the end of a round the core closes the connection and Wi-Fi first). Whether the extra current can
  make the battery voltage sag has not been checked on hardware.

The result of every round is in `node_result` (`present_mode` = none / skip / full / partial, `present_rect`, `ghost_max` = the highest tile debt after the round). The Linux C node's
`cycle` log line and `FakeDevice.cycle()` return the same fields (`present`, `rect`, `ghost_max`), so tests compare them round by round
(`tests/test_epd_refresh.py`).

## Safe mode

On the ESP32 boards (`epd154g`, `lcd349`, `e1002`), holding BOOT for more than 1.5 s after the application starts puts the device into **safe mode**:
no sleep, no network, no flash writes, just a log line on the serial port every 5 seconds, so it can always be reflashed. (Holding BOOT *before* power-up
makes the ROM enter download mode and the application never runs.)

## What only hardware can show

The host build and the stand-in cannot prove these; do not replace them with host results.

- Deep sleep really starts and really wakes: GPIO hold order for the power latches, `ext1` button wake-up, mapping of the wake-up cause, a quiet serial
  port while asleep.
- How long a full refresh of a four-colour panel takes (measured: about 14 to 21 s), ghosting, the deep-sleep current, Wi-Fi connect time.
- Whether a BOOT press during wake-up is taken by the ROM as download mode; whether USB Serial/JTAG works as the console on a given board.
- Whether the main task stack (12 KB) is enough; real reads and writes of non-volatile storage and `fbstore`.
- Touch wake from deep sleep (see above) and the battery current of an early refresh with Wi-Fi on.

## Power record and interaction latency

A device that measures its own power use sends a `PowerRecord` in `woke.power` at every check-in. The Hub keeps it in the trace with the `woke` event (nothing else stores it), and
[`weave device health`](cli.md#weave-device) reads it from there. The fields are in `contract/capabilities.toml` (`PowerRecord`); firmware that does not measure leaves `power` out.

| field | meaning |
| --- | --- |
| `mv`, `pct`, `vbus` | battery voltage (mV), charge (%, optional), external power present (optional) |
| `awake_ms` | list of four: milliseconds awake since boot, by tier (clock minute, sync, user, maintenance such as OTA) |
| `asleep_ms`, `ticks`, `syncs` | milliseconds asleep, clock redraws and syncs, all since boot |
| `wakes`, `wifi_ms` (optional) | times the CPU woke from light sleep (timer, power key, touch) and milliseconds with the Wi-Fi radio on, both since boot; older firmware leaves them out |
| `lat` (optional) | the interaction latency since the last record that was sent; see below |

Everything above `lat` is a **running total since boot**: two records of the same boot are subtracted. `lat` is the opposite: it is **the amount since the last report**, so the Hub adds the
records of a period instead of subtracting them. A device that did not interact since its last report leaves `lat` out, and so does older firmware.

`lat` is a list of `LatEntry`, one for each interaction kind and phase that has at least one sample:

| field | meaning |
| --- | --- |
| `kind` | `tap`, `key` (a physical key, click or long press), `swipe` (a drag: its moves and the release after them) or `unlock` (the slider or the power key on the lock screen) |
| `phase` | `draw`: input to the app's picture in the frame buffer; `queue`: drawn to the panel refresh starting; `epd`: the panel refresh itself |
| `hist` | the number of samples in each bucket; the bucket edges are `[latency] bounds_ms` in the contract (now 50, 100, 200, 400, 800 and 1600 ms, so seven buckets, the last one open-ended) |
| `max` | the longest sample, in milliseconds |

For example (one key press whose picture took 3.6 s to draw, then a normal tap):

```
{"kind": "key", "phase": "draw", "hist": [0, 0, 0, 0, 0, 0, 1], "max": 3600}
{"kind": "tap", "phase": "draw", "hist": [1, 0, 0, 0, 0, 0, 0], "max": 40}
```

The device keeps one accumulator for this in the system layer (`firmware/ew_system/ew_latency.c`) and takes it when it builds the record. It clears it only after the `woke` has been sent: when the
send fails, the next record carries the old samples together with the new ones, so nothing is lost and nothing is counted twice. It does not compute percentiles, because a histogram can be added
across records and a percentile cannot; the Hub does that (`hub/nodehealth.py`). The device still writes one `lat` line per interaction to its log for USB debugging.

Compatibility: `lat` is an optional field of an existing type, so records without it stay valid on a new Hub. The contract check is strict about unknown fields, as it was when `power` itself was added:
**update the Hub before the firmware that sends `lat`**, because an older Hub refuses a `woke` that carries a field it does not know.

## Diagnosing resets and boots

`woke.reset` and `woke.boot` come from `esp_reset_reason()` plus the Molt RTC counter. If a Hub trace shows `reason = timer`, `reset = software`
and the same `boot` every round, the device is in wired standby: it rebooted once (for example after an OTA), never deep slept, and each
check-in is another round of the same boot. After a real deep sleep the reset is `deep_sleep` and `boot` goes up by one (the host build's
`--sim-boot` follows this rule to test the core's reporting). To check on a device: unplug USB, let it sleep one round, then
`weave device timeline <device>` should show `deep_sleep` and a jump in `boot`.
