# Metalio E-Ink 4: power architecture

Status: design, approved direction 2026-11-24 (owner). Replaces the "wake every 10 minutes and stay up about 45 s"
standby of v0.2.x. The current rules live in `firmware/ew_system/power_policy.h`; this document is what they move to.

## Why

Measured on v0.2.6 to v0.2.9:

- About 9 % battery in 1.5 h of light use. Part of that was the idle wrap bug (fixed in v0.2.9), which kept the
  device bouncing in and out of standby and never sleeping.
- In standby the device wakes every 10 minutes and stays awake about 42 s with Wi-Fi up, because
  `EW_POWER_WAKE_GRACE_MS` is 45 s. That is about 7 % duty at Wi-Fi current, only to redraw a clock.
- The CPU runs at a fixed 240 MHz whenever it is awake. The factory firmware enables `CONFIG_PM_ENABLE`, tickless
  idle and per-state CPU frequency; our port left that out.
- The lock screen clock only changes every 10 minutes (`時間每 10 分鐘更新一次`). The owner wants minute accuracy.

The owner's rule: **the clock on the lock screen updates every minute; Wi-Fi, Hub sync and status do not have to.**

## Principle: separate what the screen needs from what the network needs

Every wake has exactly one *reason*. Each reason has its own budget, and the cheap reasons never pay for the
expensive ones.

| Tier | Reason | Radio | Target awake time | Default period |
|------|--------|-------|-------------------|----------------|
| T0 | clock tick: redraw only the time region | off | under 1 s, mostly EPD busy (the CPU sleeps through it) | every minute, on the minute |
| T1 | sync: connect, announce, drain the Hub queue, disconnect | on | 2 to 5 s, plus queued work | every 10 min for now (PWR-3: a setting, default 15 min) |
| T2 | user: a key, the unlock slider, an app in the foreground | on demand | as long as used | n/a |
| T3 | maintenance: OTA, battery bookkeeping | as needed | bounded | OTA only on sync (ghost cleaning is not a tier: it is the debt rule of the refresh, see Phase 2 as built) |

Wi-Fi is **not** part of the clock path. A minute tick that brings up the radio is a bug.

## States

```
 active (T2) --idle standby_min--> standby --(light sleep loop: T0 every minute, T1 every sync period)--+
    ^                                  |                                                                |
    +---- key / slider / USB ----------+<---------------------------------------------------------------+
 standby --battery < 15 % or idle > long_idle--> deep sleep (screen shows "clock paused", key wakes = reboot)
 any --battery < 3200 mV, not charging--> shutdown (factory rule, unchanged)
```

- **Active.** CPU frequency scaling through `esp_pm_configure`, with the same per-state frequencies as the factory
  firmware. Wi-Fi stays connected with `WIFI_PS_MIN_MODEM` while the user is interacting, so Hub apps are live.
- **Locking by the power key is not a policy input.** The policy (`ew_power_next`) locks only by idle (`standby_min`; the retry gate of the power loop belongs to that path alone) and still obeys rule 1 (OTA or `keep_awake` means stay: no idle lock, no sleep). A short press of the power key is forwarded by the power loop to the system layer (`ew_system_power_click`), which decides lock or unlock when it handles the event, from its own lock state; it always toggles, whatever `keep_awake` or an OTA say. The power loop keeps no copy of the lock state for it. The press that wakes the CPU from light sleep is `ew_system_power_wake`: it only unlocks. A long press (3 s) is the shutdown and stays in the power loop. See [Lock screen input](metalio-ui.md#lock-screen-input).
- **Standby.** Explicit light sleep. The wake timer is set to the next minute boundary (every tenth is also a sync window). The GPIO wake sources are the touch interrupt (the slider) and the power key.
- **On USB.** No sleep, as today: USB-Serial/JTAG drops in light sleep, and power is not a concern. "On USB" is one function (`board::usb_present`) with three pieces of evidence, any one of which is enough: the charger's input status, the charger's charging status, and the USB-Serial/JTAG seeing the host's frames; it holds for 300 s after the last evidence. The charger status alone is not reliable: the factory firmware turns the charger's input detection off, so the input status reads 0 even when plugged in, and it reads 0 again once a full battery stops charging (deviation 51).
- **Deep sleep.** Only when it pays off: below 15 % battery, or after `long_idle`. The default is 8 h, so a night on
  the desk still ends in deep sleep. The clock cannot tick in deep sleep, so before sleeping the screen says so.

## T0: the minute tick

Budget per tick: wake from light sleep (about 1 ms), draw the time in C, one partial refresh of the glyphs that changed, then sleep again. As built (phase 2, see "Phase 2 as built"):

- **Region.** Only the clock glyphs are refreshed. The date line is redrawn only when the date changes. Widget snapshots on the lock screen are redrawn only after a sync window (T1) brought new data.
- **Waiting on the EPD.** The CPU does not spin on the panel's BUSY line and does not poll it either: while the radio is off, the wait that ends a refresh is a light sleep with BUSY (low = done) as a wake source and the refresh time as the longest wait; the panel powers itself down at the end of the factory sequence, as in the factory firmware.
- **CPU.** The lowest factory frequency that renders comfortably; layout plus render measured 58 ms at 240 MHz.
- **No Lua on the tick.** The time region is drawn by the system layer in C, the same way the shutdown screen is drawn, so a tick does not run the lock screen app. The lock screen app draws the page once on entry and after a sync window.
- **Ghosting.** Sixty partial refreshes an hour on one spot ghost. There is no scheduled cleaning: the lock screen is an `ambient` update, so it never rides a wash along, and it becomes a fast full refresh only when the ghost debt of the tiles it touches reaches `ghost_hard` (the existing policy). The hourly clean of the earlier design is gone.
- **Time source.** The RTC (PCF8563) and the system clock are kept in sync at boot and after each SNTP sync during T1. A tick needs no network. The wake timer ends at the next minute boundary of the system clock (plus 30 ms); without a trusted clock there is no tick and the device wakes only for the sync window.

## T1: the sync window

A sync is a short transaction, not a grace period.

1. Bring Wi-Fi up. Associate, DHCP, connect to the Hub.
2. Announce. The Hub replies with what it has queued for this node: notifications, widget snapshots, app data and an
   OTA offer.
3. Drain the queue.
4. Once the Hub has said it has nothing more queued and nothing is in flight, sleep immediately. The Hub sends an
   explicit end-of-queue marker after the announce burst, so the node does not have to wait for silence.
5. Hard cap per window, for example 20 s, unless an OTA download is running.

Rules:

- **Period.** Today a constant, 10 minutes (`EW_POWER_SYNC_PERIOD_MS`): every tenth minute wake of the standby loop is also a sync window. PWR-3 makes it a setting under `省電`: `即時`, `每 15 分鐘` (default), `每小時`.
  - `即時` keeps Wi-Fi associated in modem/light sleep. It is the most expensive option and is labelled that way.
- **Waking early.** A user wake (T2) starts a sync at once if the last one is older than 5 minutes.
- **OTA.** Applied only during a sync with battery above 30 % or on USB. It never runs during a T0 tick.
- **Status.** The status shown in standby (`主機已連上`, Wi-Fi) becomes "as of the last sync". The lock screen
  shows the time of the last sync instead of a live indicator.

## T2: active use

- CPU frequency scaling stays on all the time. EPD transfers and other timing-sensitive drivers hold a PM lock for
  their duration, in whatever way the factory firmware does.
- The radio connects on the first interaction that needs the Hub, not on every key.
- Periodic Lua timers in system apps must not run while the screen is in standby. The system layer owns timekeeping for the clock; apps get "the minute changed"
  and "sync finished" events instead of polling. (The lock screen app's 600 s timer is gone since phase 2.)

## T3: maintenance

- No scheduled clean refresh: ghost cleaning is the debt rule of the refresh layer (see T0).
- Battery bookkeeping on each sync: voltage, percent, VBUS, and the awake/asleep milliseconds per tier since the
  last sync.
- Charger task: kick recharge only with VBUS present, with backoff (deviation 45), already done.

## Measurement first

Each sync sends a power record that the Hub stores in the trace:
`{mv, pct, vbus, awake_ms[t0,t1,t2,t3], asleep_ms, ticks, syncs}`.

- `weave device health` shows the drain per hour and the share of each tier.
- Targets are judged against these numbers, not estimates.

Rough budget to aim for in standby on battery:

- light-sleep floor of about 1 mA (to be measured);
- T0 adds about 1 s a minute at a reduced CPU clock;
- T1 adds about 5 s every 15 minutes with the radio on.

## Implementation phases

1. **Base and telemetry.**
   - Factory PM: `CONFIG_PM_ENABLE`, tickless idle, per-state CPU frequency, and PM locks around the EPD.
   - Power record per sync.
   - Remove the 45 s wake grace and replace it with the T1 end-of-queue rule.
2. **Minute clock.** Done, see "Phase 2 as built".
   - T0 in C with the clock region only.
   - Wake timer aligned to the minute.
   - BUSY-wait in light sleep.
   - Ghost cleaning by debt only (no hourly clean).
   - The standby app stops drawing the time itself.
3. **Sync policy.**
   - The sync period setting.
   - Status shown "as of last sync".
   - OTA battery gate.
   - Deep sleep rule (15 % or long idle).
4. **Tune from data.** Adjust periods and frequencies from the power records. This also prepares the later
   "automatic power optimisation" item.

Each phase ships on its own and is verified on the device against the power records before the next one starts.
Deviations from the factory firmware are recorded in `firmware/idf/metalio/components/metalio_board/SOURCE.md`.

## Phase 1 as built

What shipped in phase 1, and the choices behind it. Factory deviations are in `SOURCE.md` entries 46 to 49.

- **Factory PM.** `CONFIG_PM_ENABLE`, tickless idle and `esp_pm_configure` with min equal to max and no automatic light
  sleep, exactly as the factory does. The per-tier frequencies are the factory's: 240 MHz everywhere except the
  radio-off idle tier (T0, phase 2), which takes the factory's idle setting (default 240). The display holds an
  `ESP_PM_APB_FREQ_MAX` lock for a whole refresh, like the factory's `display_update` lock. Honest consequence: the
  factory defaults are all 240 MHz, so PM on its own saves little; the saving comes from the T0 tier and from the short
  sync window below.
- **No fixed wake grace.** `EW_POWER_WAKE_GRACE_MS` (45 s) is gone. A timer wake is a sync window that ends when the Hub
  says it has nothing more queued, after at least 4 s (the lock screen redraw), and never later than 20 s. A user wake
  (touch without a swipe) ends 4 s after the last input (`EW_POWER_TOUCH_IDLE_MS`), without Wi-Fi coming up; the marker does not count there. A deep sleep wake boots into the lock screen and keeps the device awake for at least 15 s.
- **End-of-queue marker.** A new method `node.sleep.settled` (no arguments, replies `ok`). It is the least invasive
  place: `node.sleep` already owns "when does this node sleep", the method is additive, and a node only receives it if
  its manifest declares it, so old firmware is never sent a method it lacks. Old Hubs never send it and the node falls
  back to the 20 s cap. The Hub side is `hub/settle.py`: it sends the marker when no RPC to the node is in flight, none
  was forwarded or answered in the last 2 s, and no OTA push is running (an OTA push is never cut off, and the cap does
  not apply while it runs). If the Hub is still busy after 15 s it sends nothing, so the node never sleeps on a false
  "nothing more".
- **Reconnect at wake.** FreeRTOS ticks do not advance during an explicit light sleep, so the core's leftover
  `vTaskDelay` would be waited out again after waking (up to 30 s). The power loop now wakes the core with a semaphore
  right after Wi-Fi restarts.
- **Power record.** `woke.power` (`PowerRecord`): `mv`, `pct`, `vbus`, `awake_ms[T0..T3]`, `asleep_ms`, `ticks`,
  `syncs`, cumulative since boot. The Hub trace stores it with the `woke` event; `weave device health` differences
  consecutive records inside one boot for drain per hour (battery-only pairs) and the tier shares. The device also logs
  a `stats(...)` line every 10 minutes awake and before every sleep. The optional `lat` field is not cumulative: it is the interaction
  latency histogram since the last record that was sent (cleared by the node core's `power_record_sent` hook once the `woke` went out),
  added up by the Hub over the period; see `docs/reference/sleep-cycle.md`.

## Interaction refreshes and energy (2026-11-24)

Ghost cleaning no longer has a refresh of its own. It used to be a fast full refresh (`why=cap` or `why=budget`, about 1.1 s with a black flash) on every fifth interaction, then (the first fix) a standalone fast full refresh 2 seconds after the last input. Both are gone. A cleaning now happens only inside an update the user is already watching: a large update (a panel switch, a page turn, opening an app) becomes the fast full refresh when the screen carries debt (`why=piggyback`), and a small update becomes one only when the tiles it touches carry too much (`why=debt`). See `docs/design/metalio-ui.md`, "Refresh strategy" and "Interaction latency".

- **Nothing runs while nothing changes.** There is no timer, no owed-wash state and no idle callback: the ui task's wait time no longer includes a cleaning deadline, and the panel is not driven when the user does nothing, however much debt has built up. The cleaning waits for the next real update.
- **Panel time per interaction.** A small interaction is always one partial (about 0.56 s of BUSY), except the rare one that touches a tile whose debt reached the hard threshold. A large interaction is one partial, or one fast full (about 1.02 s) in place of that partial when the screen has debt; it never costs an extra refresh on top. So the panel time is the sum of the refreshes the user's own updates need, with no additional refresh for cleaning. Compared with "one full per five interactions", content that changes a little each time (a clock, a counter) now cleans far less often, while repeated large page swaps clean after the same area has been swapped two to three times (about every fourth swap of the home panels).
- **Standby.** The lock screen is an `ambient` update (phase 2): entering standby is a partial refresh whatever the debt, and so are the minute tick and the unlock; only the debt of the touched tiles can make them a fast full refresh. No separate refresh runs before sleeping.
- **BUSY wait.** The wait for the panel's BUSY line polls every 1 ms for the first 100 ms and every 4 ms after that (`SOURCE.md` deviation 50): about 70 percent fewer wake-ups during a refresh. Not measured on the device (no current measurement is in the trace yet); the saving is an estimate from the wake-up count.
- **RAM and flash.** The debt ledger is 3000 bytes of RAM (30 x 50 tiles of 16 bit) and rides in the same fbstore record as the picture (3000 more bytes in a 98,304-byte slot, no extra flash write; not in NVS); counting the changed pixels of a partial refresh is one pass over the changed rectangle only.

## Phase 2 as built (PWR-2, 2026-11-24)

The factory deviations are in `SOURCE.md` entry 57 (BUSY sleep) and the changed entries 22 and 52 (wake sources). The lock screen behaviour for the user is in `metalio-ui.md` ("Standby (lock screen)", "Lock screen input", "Refresh strategy").

- **Who owns what.** The system layer owns the clock block and the minute (`firmware/ew_system/lockscreen.c`; the ui task's own minute timer is the same one that redraws the status bar of other apps); the power loop owns when the CPU sleeps and when the radio runs (`power_main.cpp`, with the pure rules in `power_policy.c`); the refresh layer owns how a refresh is done (`node_refresh_decide`); the board layer owns how the CPU waits for the panel (`board::busy_sleep`). The lock screen app owns the widgets, the slider and the battery.
- **The wake.** In standby the policy sleeps until the next minute boundary (`ew_power_ms_to_minute`). At every wake the power loop asks `ew_power_sync_due`: 30 s less than the sync period after the last window, the wake is a sync window (radio up, tier T1); otherwise it is a tick (radio off, tier T0) and nothing in that path can start Wi-Fi. The wake calls `system_timer_wake`; the policy keeps the device awake while `system_busy` says the minute is not drawn yet and sleeps again at once afterwards (the power loop looks every 20 ms while busy, every 250 ms otherwise). A sync window ends as before (the Hub says nothing more is queued, or the 20 s cap) and then asks for one redraw of the lock screen (`END_SYNC`), after which the device sleeps. The 4 s floor after a timer wake that waited for the old 10-minute redraw is gone (`EW_POWER_REDRAW_MS`).
- **Time since the last window.** `esp_timer` and the minute sleeps since then, whichever is more, because whether `esp_timer` counts light sleep is not measured on the device (the same insurance as `standby_ms`).
- **BUSY sleep.** The driver's wait that ends a refresh (the `0x20` ACTIVATE) calls a hook that light-sleeps with BUSY, the power key and the touch interrupt as wake sources (`board::busy_sleep`, the same sequence as the standby light sleep, silent). It is allowed exactly while the radio is off: `radio_down` allows it after Wi-Fi stopped, `radio_up` forbids it before Wi-Fi starts, both under the panel lock, so a refresh in flight is never cut and Wi-Fi never runs inside a light sleep. With the USB cable attached the device never light-sleeps (as before) and the wait polls.
- **Wake sources while locked.** The touch interrupt (the slider) and the power key. The volume keys and the side key are no longer wake sources: nothing they do is accepted.
- **Power record.** `ticks` is the number of minute ticks of the lock screen drawn since boot (`ew_system_lock_ticks`); awake time of a tick-only wake is counted in T0, of a sync window in T1; the `stats(...)` line shows `ticks=`.
- **Numbers to expect (not measured).** Per tick: layout and scene render about 60 ms, the SPI transfer of the changed window a few tens of ms, then about 0.56 s of panel time spent in light sleep. Awake time is therefore about 0.1 to 0.2 s a tick, plus the 20 ms polling of the power loop while the system is busy; the budget above (under 1 s) holds even if the BUSY sleep falls back to polling. Verify on the device with the `stats` line and `weave device health`.

## Panic evidence

A panic prints straight to the USB or UART hardware, not through `esp_log`, so the remote log (which the Hub reads after a reboot) never holds it: the Hub's record of the two v0.2.11 panics had only the last ordinary log line before the reset. The factory firmware already turns on ESP-IDF core dump to flash, and the partition table already has a 64 KB `coredump` partition (partition tables cannot be updated over the air, so this is the least invasive route: no table change, no change to the OTA slot sizes, about 20 KB of image). The device reads the summary on the next boot (`main/panic_main.cpp`), writes 2 to 4 lines to the remote log under the tag `lastpanic` (crashed task, exception cause, PC, up to 16 backtrace addresses, the image's ELF sha256 prefix; text made by the pure function `ew_panic_format`), and erases the dump so it is reported once. The Hub's `nodehealth` keeps the lines that follow the boot separator in `resets.jsonl` (`panic`), and `weave device health` prints them with the `addr2line` command to decode them. If a crash left no usable dump (it did not fit 64 KB, or it was never written), one line says so. Resets that never pass through the panic handler (power loss, brown-out) have no record.
