# App API reference

Everything an app can use on a device: the `weave` module, every app-facing capability, the `app.toml` fields and the UI kit. The tour is in
[../guides/write-an-app.md](../guides/write-an-app.md). The single definition of capabilities is [`contract/capabilities.toml`](../../deps/edgeweave-sdk/contract/capabilities.toml);
`build/gen/api.md` is the same thing generated. This page adds what the contract cannot say: the rules, the events in order and the limits.

Screen texts of the Metalio PDA are in Traditional Chinese and are shown in `code`.

## Conventions

- **One concept, one capability.** An app asks for capabilities with `weave.need("name")` (declared in `app.toml`) and never touches a board. A capability the device does not have itself comes
  from the Hub when the Hub is reachable ([Capabilities from the Hub](#capabilities-from-the-hub)); when no one provides it, a required need stops the launch with a notice and an
  `optional = true` need gives `nil`. When the Hub cannot be asked, the capability is there but offline.
- **Calls.** `cap:method(arg1, arg2, ...)` takes the arguments in the order of the contract, waits for the answer (the coroutine yields, other callbacks keep running) and returns a table.
  `ok` is always there: `true` on success, `false` with `error` otherwise. Only calls from `main` or from a callback may wait; calling from anywhere else raises.
- **Errors.** `error` is a string that starts with a code, then a colon and a human sentence: `bad_args: url must start with http`. The codes are in [Error codes](#error-codes).
  A missing method never crashes the app: it answers `not_supported: <kind>.<method>`. Raised Lua errors stop the app (the system shows the reason on the home page); an error
  *answer* is for the app to handle.
- **Events.** `cap:on("name", fn)` subscribes to a data point; `fn(value)` runs as a callback. Event names are in the tables below. Events are only sent to the foreground app.
- **Contract version.** Everything added to the contract is a new name or an optional field, so old apps run unchanged on new firmware and `contract_version` stays 0.
- **Coordinates.** The screen is 480 x 800, 1 bit (white and black), `y` grows downwards. Touch uses the same space. Text is rasterised through `raster.text`, so it can be Chinese.
- **Permissions.** Three classes need the owner's say: `net` (use the network), `notify` (post notifications), `control` (control other devices). Each is `自動` (automatic), `先問我` (ask) or
  `不允許` (not allowed) per app; see [Permissions](#permissions).

## The `weave` module

| Name | What it does |
|---|---|
| `weave.need(name)` | The capability (or list, for `count = "all"`) declared as `[needs.<name>]`; `nil` for an optional need that is absent. |
| `weave.log(...)` | Writes a line to the device log (and the log of a test run). `print` is the same. |
| `weave.now()` | Monotonic seconds. Only for "how long since"; there is no `os.time`, use `sys.clock`. |
| `weave.sleep(s)` | Waits `s` seconds in the current callback. |
| `weave.defer(fn)` | Runs `fn` after the work that is already queued (the inputs that came in while the panel was busy): a burst of inputs each change their state and ask for one redraw, and the redraw happens once for the whole burst. See [Typing](#typing-and-the-on-screen-keyboard). |
| `weave.every(s, fn)` | Runs `fn` every `s` seconds. Do not use it for the clock: use the `minute` event (aligned, and the system sleeps until it). |
| `weave.settings` | The effective settings table (declared defaults over what the owner changed). Updated in place when changed. |
| `weave.on_settings(fn)` | `fn(settings)` runs after the owner changed one of the app's settings while it runs (see [Settings](#settings)). |
| `weave.store` | The app's own persistent data (see [Store](#store-weavestore)). |
| `weave.layout` | Page layouts for any screen, mostly for Hub apps; also `layout.hit` and `layout.pager`. |
| `weave.ui` | The UI kit (see [UI kit](#ui-kit-weaveui)). |
| `weave.app_id` | The app's id. |
| `weave.metrics` | Character width and height of the built-in text tiers, for apps that draw without `raster.text`. |

`weave.layout`, `weave.ui` and `weave.forecast` (and `weave.nav`, the hit test and pager they share; internal) are built into the runtime as compiled Lua (no debug info) and are loaded the first time an app reads them (the whole-page layouts such as `weave.layout.card_grid` the first time one is asked for), so an app that does not use them does not pay for them in its memory limit (`heap_kb`). A Lua error raised inside these libraries therefore carries no file or line.

## Capabilities on the device

| Capability | Kind | For | Needs permission |
|---|---|---|---|
| Screen | [`display.scene`](#displayscene) | Drawing | no |
| Text | [`raster.text`](#rastertext) | Chinese text as masks | no |
| Touch | [`input.touch`](#inputtouch) | Taps, long press, swipes | no |
| Keys | [`input.button`](#inputbutton) | Keys 2, 3, 5, 6 | no |
| Soft keys | [`sys.softkeys`](#syssoftkeys) | Your own function and label for keys 2 and 3 | no |
| Chrome | [`ui.chrome`](#uichrome) | Status bar, title row, your usable rect | no |
| Lifecycle | [`sys.app`](#sysapp) | foreground, background, keep awake, own info | no |
| Clock | [`sys.clock`](#sysclock) | Date, time, the minute event | no |
| Device | [`sys.status`](#sysstatus) | Battery, version, boot count, memory, storage, 24 hours of power use | no |
| Network state | [`net.status`](#netstatus) | Link, online, last sync | no |
| HTTP | [`net.http`](#nethttp) | Requests | `net` |
| Wi-Fi choice | [`net.wifi`](#netwifi) | Scan, known networks, join, forget (**system apps only**) | no |
| Notifications | [`sys.notify`](#sysnotify) | Post and clear | `notify` |
| Widgets | [`ui.widget`](#uiwidget) | A card on the home page | no |
| Vibration | [`haptic.pulse`](#hapticpulse) | A short buzz (only boards with a motor) | no |
| Overlay | [`sys.overlay`](#sysoverlay) | Draw over the foreground app (a second Lua state of your app) | `overlay` |
| Inspect | [`sys.inspect`](#sysinspect) | What is at a point of the screen | `overlay` |
| Capture | [`sys.capture`](#syscapture) | The foreground picture as a 1 bit bitmap (a blob) | `overlay` |
| Microphone | [`audio.mic`](#audiomic) | Record into a blob (only boards with a microphone driver) | `mic` |
| Apps | [`sys.apps`](#sysapps) | List and open apps | no |
| Settings | [`sys.settings`](#syssettings) | Own settings (system apps: everything) | no |
| Battery sensor | `sense.battery` | `value` and `voltage` data points | no |

A capability marked system-only in its section (for example most of `sys.settings`) answers `denied` to other apps. An app from the SD card or the Hub reaches exactly what a system app reaches:
there is no private API (the old system library `sysui` is gone; its parts are in `weave.ui`).

### `display.scene`

`screen:show(scene, next_wake_seconds, refresh)` draws a scene: `{ background = "white", elements = { ... } }` with up to 128 elements. A scene that fails validation is rejected whole
(`ok = false`, `error` names the element). `screen.spec` has `width`, `height`, `palette`, `max_elements`, `max_mask_bytes`.

On the device the system adds the chrome (up to about 20 elements) after yours, so keep about 100 for your own. Elements: `text`, `rect` (`filled`, `radius` 0 to 8), `polyline` (`points`, `stroke`),
`mask` (1 bit bitmap, `bits` rows padded to bytes, 1 = ink, most significant bit first) and `image`. `refresh` is a hint (`auto`, `full`, `partial`, `ambient`); the system decides, the default is right. `ambient` is for a screen nobody operates (a wall clock, a lock screen): it never rides a cleaning along with a big change and is a partial refresh unless the afterimage debt of the touched area reached the hard limit. The system itself adds it for the lock screen and for the update that leaves it; an app that is a wall clock may ask for it.

The panel refreshes only what changed, and not at all when nothing changed, so redrawing the same page is free.

### `raster.text`

`text:render(str, px, max_width)` returns `{ w, h, bits }`, a mask for `str` at `px` pixels (16, 20, 28 and 96 are built in) wrapped at `max_width`. Use `weave.ui` instead of calling it directly.

### `input.touch`

`touch:on("event", fn)` with `{ kind, x, y }`; `kind` is `down`, `move`, `up` or `tap` (a tap is `down`, `up`, then `tap`). `touch:on("swipe", fn)` with `{ dir, x, y }`:
`dir` is `left`, `right`, `up` or `down`, judged by the system (at least 100 px, the main axis at least twice the other) at the moment the threshold is crossed; the rest of that contact is not sent.
Only apps that subscribe to `swipe` are asked to judge swipes, so other apps lose nothing.

The status bar and the title row belong to the system: a touch that starts there never reaches the app. All event shapes are tables with `x` and `y` in screen coordinates, except the key events.
`weave.ui` has `ui:tap`, `ui:hit` and `ui:on_touch` (taps with hit testing, long press and swipes in one place).

### `input.button`

Keys 2 (middle) and 3 (right) are the previous and next page keys; with the default setting the volume keys 5 and 6 are the same two. `[needs.next]` with `where.label = "NEXT"` and `[needs.prev]`
with `where.label = "PREV"` give them. `key:on("event", fn)` receives a bare string: `down`, `up`, `click` or `long`. With the volume keys set to `調音量` the capabilities `VOL+` and `VOL-` exist too.

Keys 1, 4 and 7 always belong to the system: 1 is home (a long press opens the `通知` panel), 4 is the personal assistant, 7 is power. An app never sees them. The table of keys is in
[../design/metalio-ui.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-ui.md#keys).

### `sys.softkeys`

Gives keys 2 and 3 a function of your own. `sk:set({ k2 = "完成", k3 = "下一題" })` (labels up to 8 characters; a key that is not given stays global) returns `{ ok, usable_h, rect }`.
`sk:on("press", fn)` receives `{ key = 2 or 3, code = "click" or "long" }`. `sk:clear()` gives both keys back. A key becomes yours only while it has a label and you subscribed to `press`;
otherwise it stays the global page key (a key never vanishes). Labels are cleared when the app stops. While a label is set the bottom 36 px belong to the system (a strip with the labels
right above the keys); `rect` is already shorter. Set the labels before you draw. `ui.softkeys(sk, { [2] = {"完成", fn}, [3] = {...} })` does both calls.

### `ui.chrome`

The system draws the **status bar** (time, bell with the unread count, network, battery) on top of every foreground app, and for `full` mode a **title row** under it (the app name or the title you set, and a
gear that opens the app's settings page when the app declares settings). An app never draws them and cannot cover them: the system wipes the area and draws it again on every `show`, and also redraws it by itself
when the minute, the unread count, the network or the battery changed.

| Mode | Draws | Rect `y` |
|---|---|---|
| `full` (default) | status bar and title row | 98 |
| `bare` | status bar only (the app draws its own heading) | 38 |
| `fullscreen` | nothing (reader, lock screen) | 0 |

- `app.toml` sets the mode the app starts in: `[ui] chrome = "bare"`. `chrome:set({ mode = "fullscreen" })` changes it while running.
- `chrome:set({ mode, title, back })` returns `{ ok, mode, rect }`. `title` replaces the app name for the current page (cut to fit one line); `back = true` draws `‹` at the left of the title.
- `chrome:get()` returns `{ mode, title, back, rect }`. `rect = { x, y, w, h }` is the area the app may draw in: below the status bar and title row, above the soft key strip. Coordinates stay absolute.
- `chrome:on("back", fn)`: the `‹` was tapped (`{ title }`). `chrome:on("bell", fn)`: the bell was tapped (`{ unread }`). An app that does not subscribe to `bell` gets the system's behaviour:
  the home page opens on `通知`. The gear is always handled by the system.

### `sys.app`

Lifecycle and the app's own facts. The device has one foreground app and stops the old one when another comes (its Lua state is discarded), so persistent state goes to `weave.store`.

| Name | Meaning |
|---|---|
| `app:on("foreground", fn)` | `{ reason }`: the app is now the foreground app. `launch` after opening, `unlock` after the lock screen; a home app also gets `widgets` (a widget's snapshot is new: read the list again) and, when it keeps its [place](#keeping-the-place), `home` (HOME was pressed with it already in front). Sent after `main` finished, so every handler you registered exists. |
| `app:on("background", fn)` | `{ reason }`: the system is about to stop the app. `home`, `switch` (another app opens) or `lock` (standby). The handler gets one turn to save state with `weave.store`; calls it makes (drawing, network) are not executed. |
| `app:get()` | `{ id, name, system, chrome, version, rev, store, refresh_min_seconds, refresh_max_seconds }` (the last two only when declared). `version` is the `version` of `app.toml` (`""` when none), `rev` the version id the app was installed from (`""` for a built-in app or a copy made by hand), `store` where the app lives: `builtin` (the firmware image), `sd` or `internal`. While an app runs, `get` also carries its own Lua memory in KB: `lua_kb` (now), `lua_peak_kb` (the highest of this run) and `lua_limit_kb` (the limit that stops it, `heap_kb` of `app.toml` or the system default; see [Resources](#resources)). `launch` is the map of arguments the system started this run with (for example `{ mode = "overlay" }`); it is left out when there were none. |
| `app:page(name)` | Says which page the app shows now (a short name, at most 31 bytes; `""` clears it). Only [`sys.inspect`](#sysinspect) reads it. |
| `app:place(at)` | Says where the app is, in its own words (at most 31 bytes, for example a page number; `""` clears it), so that its next start can go there: see [Keeping the place](#keeping-the-place). Returns `{ ok }`; `not_supported` when the device remembers no place. |
| `app:keep_awake(seconds)` | Asks the system not to enter standby for `seconds` (1 to 600, larger is cut to 600); `0` cancels. Each call restarts the timer (no adding up); it ends by itself and when the app leaves the foreground. Returns `{ ok, seconds }` with the granted seconds. Use it while something is happening (a countdown, a transfer), never permanently. |

#### Keeping the place

An app is stopped when it leaves the foreground and starts at its beginning the next time. An app that calls `app:place(at)` gets that text back at its next start as `weave.settings.place` (`nil` when there is none):

```lua
local app = weave.need("sys.app")
local page = tonumber(weave.settings.place) or 1

local function open_page(n)
  page = n
  draw(page)                      -- first the picture ...
  if app.place then app:place(tostring(page)) end       -- ... then the place
end

open_page(page)
app:on("foreground", function(e)
  if e.reason == "home" then open_page(1) end
end)
```

- Call it after the page has been drawn: the picture that is on the screen at that moment is also the one the system shows at the next start, before the app runs. Do not call it for something that lies on top of a page, such as a menu.
- The place is kept in RAM. It is gone after a restart of the device, and when more apps ran since than the device remembers. What must not be lost belongs in `weave.store`.
- A home app that keeps its place and handles `foreground` is not started again when HOME is pressed with it already in front: it gets `foreground` with the reason `home` and goes to its first page itself.
- On firmware that is older than the call, `app.place` is `nil` (calling it stops the app), so test for it as above. `not_supported` means that the device remembers no place. In both cases the app starts at its first page.

When a background-capable app model arrives, `background` will stop meaning "about to be stopped"; handlers written as above keep working.

### `sys.overlay`

A board that declares it only. An app draws over the screen of the foreground app, which stays loaded and paused (no input, no redraw) and goes on where it was when the overlay closes. The overlay is **your app started a second time in its own Lua state**
with the launch arguments `{ mode = "overlay" }` (`app:get().launch.mode`); its heap is smaller than a normal app's. It draws with `show`, not with `display.scene` (that answers `not_supported` in an overlay); the system puts its elements on top of the foreground
scene and refreshes only what changed. All of this needs the `overlay` permission.

| Name | Meaning |
|---|---|
| `overlay:open(mode)` | Asks for an overlay of the calling app (`mode` defaults to `"overlay"`). It opens when the current turn is over. `busy` when one is open; not while locked. |
| `overlay:show(scene)` | Called by the overlay. Only `scene.elements` are used, on top of the foreground scene. At most the number of elements the device gives an overlay (32 on the PDA), and with the foreground's and the system's elements not more than the screen's `max_elements`. A bad scene is refused whole. |
| `overlay:close(notice)` | The overlay closes itself (when its turn is over). `notice` (at most 40 bytes) is one line that the system draws at the top of the foreground app with the redraw that the close makes; it is not in the app's scene and the next draw does not have it. |
| `overlay:on("touch", fn)` | `{ kind, x, y }`: every touch while the overlay is open, the status bar too. |
| `overlay:on("key", fn)` | `{ code }` (`down`, `up`, `click`, `long`): the side key, while this app is the overlay or the foreground app. No other app ever gets that key. |
| `overlay:on("closed", fn)` | `{ why }` (`home`, `key`, `lock`, `switch`, `apps`, `error`, `app`): the system closed the overlay; the app is stopped right after. |

The system closes an overlay on HOME, on the key the device names for it, on lock, when another app is asked for and when the app catalogue changes. Remote calls the paused foreground app had in flight are dropped.

### `sys.inspect`

`inspect:at(x, y)` says what is at a point of the foreground scene (the one under the overlay when you are an overlay). `{ ok, app, version, system, page, element, label }`: `system` is true for a system app and for the status bar, the title row and the soft key strip;
`page` is what the app told `app:page`; `element` is `{ index, kind, rect = { x, y, w, h }, text }` of the top element at the point (none when only the background is there); `label` is the nearest piece of text. Needs `overlay`.

### `sys.capture`

`capture:screen(rect)` returns `{ ok, w, h, blob }`: the foreground scene (system chrome included, the overlay not) as 1 bit per pixel, the top row first, each row padded to a whole byte, the high bit on the left; a set bit is ink (a pixel that is not the scene's background).
`rect` (`{ x, y, w, h }`) crops it. The bytes are not in the result: `blob` is a [handle](#blobs) (a whole 480 x 800 screen is 48,000 bytes). Needs `overlay`.

### `audio.mic`

A board that has a microphone driver only (the PDA does not have one yet). `mic:start(max_seconds)` begins a recording into a [blob](#blobs); `mic:stop()` ends it and returns `{ ok, blob, seconds, samples, rate }` (`audio/pcm16`: 16 kHz, 16 bit, mono, little endian).
A recording stops by itself after `max_seconds` (the most the device allows, 30 s on the PDA; a shorter time may be asked for); the app is told with `mic:on("ended", fn)` (`{ why }`: `max` or `error`) and takes the blob with `stop`. `mic:on("level", fn)` gives `{ level, seconds }` at most once a second (0 to 100),
so a screen need not be redrawn while someone speaks. One recording at a time (`busy`); it belongs to the app that started it and goes when the app stops or an overlay opens over it. Needs `mic`.

### Blobs

Big data of the system layer (a picture from `sys.capture`, a recording from `audio.mic`) is never given to Lua: the call returns a **handle**, `{ ["$blob"] = id, size, type }`. Put the handle where a call to another node takes bytes and the provider receives plain bytes in that field:

```lua
local shot = capture:screen()
local r = assist:submit({ note = { text = "...", screen = { w = shot.w, h = shot.h, bits = shot.blob } } })     -- the provider's `bits` is bytes
```

The system layer sends the bytes to the Hub in chunks first (the call waits for them), up to three handles in one call, at any depth. A handle is single use: it is released when its bytes have been handed over, and with the app (or overlay) that made it. A handle of another app, one that was sent
already or one that was never made is `no_such_blob`; a Hub that refuses the data makes the call fail with `blob_upload: ...` (the blob stays with the app, which may try again). The device limits how many blobs and bytes it holds at once (`busy: too many blobs`). Details: SDK `docs/design/blob.md`.

### `sys.clock`

`clock:now()` returns `{ epoch, tz_offset_min, y, mo, d, h, mi, s, wday, source }`. `source` is `rtc`, `sntp`, `host` or `none`; with `none` the numbers are 0 and must not be shown. The device zone is fixed UTC+8.

`clock:on("minute", fn)`: sent at every :00 second with the same table as `now`. Not sent at launch and not sent while the clock is `none`. It replaces `weave.every(60, ...)`: it is aligned,
all apps share one timer, and the system sleeps until it. The status bar redraws by itself at the same moment, so a screen with no data of its own needs no minute handler. The lock screen's clock is the system's too: the lock screen app has no minute handler and no timer.

### `sys.status`

`status:get()` returns `{ name, version, battery, boots, reset, uptime_s, heap_free_kb, heap_min_kb?, psram_free_kb?, reboots_24h? }`. `battery` is a percentage (`-1` unknown). It is the same value the status bar shows. Network facts moved to `net.status`.
The three optional fields are left out when unknown: `heap_min_kb` (the lowest internal RAM that was free since boot), `psram_free_kb`, and `reboots_24h` (boots in the last 24 hours; left out while the clock is not set).
`status:storage()` and `status:power()` are described under [Resources](#resources).

### Resources

Read-only numbers for an app that shows what the device is using (the resource manager is such an app). Nothing here asks for a permission and nothing can change the device. The numbers come from the owners that already
keep them (the power record that `woke.power` sends, the panel's refresh counter, the app catalogue, `weave.store`, the platform's heap); this API only reads them. Everything is optional, so an app written
before it existed runs as before, and a field that is not known is **left out**, never made up. Sizes are in bytes unless the name says `kb`.

**Measured in the background.** Sizes of storages and apps have to be measured (a directory walk, one read of `weave.store`). A call never does that itself: it reads a cache and, when the cache is stale (never measured,
an app or the card changed, older than 10 minutes), asks the system to measure again. The system measures one unit per round (one storage, then one app) in the ui task's idle time, and not at all while the device is
locked. So the first call answers `ready = false` with what is known so far; ask again after a second or two. The measuring costs the lock screen nothing, because it never runs there.

`status:storage()` returns `{ ready, sd, internal }`; each of the last two is `{ present, total_kb?, used_kb? }`. `present = false` (no card, no slot) has no numbers. `used_kb` is what the file system reports (clusters, not
bytes of files), so it is more than the sum of the app sizes.

`apps:list(true)` is `sys.apps.list` with usage: every entry also has, when measured, `bytes` (the program: for `sd` and `internal` every file under `apps/<id>/`; for `builtin` the Lua sources
in the firmware image, which take flash and no storage), `data_bytes` (the `weave.store` record, kept in the internal storage), `prev_bytes` (the earlier version kept for rollback, only when there is one) and, once the
app ran since boot, `lua_peak_kb` (the highest Lua memory it reached; reset by a reboot). The reply has `ready` as above. `apps:list()` without the argument is unchanged and cheap.

`status:power()` returns the last 24 hours, one point per hour, kept by the device itself (so it works offline):

| Field | Meaning |
|---|---|
| `battery`, `vbus?` | Now. `battery` is the same value as in `get`; `vbus` is whether external power is present. |
| `curve` | 24 integers, the battery percentage at the end of each hour, **oldest first**; the last one is the current hour (the live value). `-1` = no record for that hour. |
| `hours` | How many of the 24 hours have a record. |
| `drain_x10?` | Percent points lost per hour times 10 (`15` is 1.5 %/h): the mean of the drops between two neighbouring hours that were both on battery. Left out with fewer than two such pairs. |
| `remain_h?` | `battery / drain` in whole hours. Left out on external power and when `drain_x10` is missing or zero. |
| `asleep_pct?` | Share of the recorded time spent asleep, 0 to 100. |
| `awake_s` | Four integers, seconds awake in the 24 hours by tier: T0 lock-screen clock, T1 sync, T2 in use, T3 update and maintenance ([the tiers](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-power.md)). |
| `asleep_s`, `wakes`, `refreshes`, `wifi_s` | In the 24 hours: seconds asleep, wake-ups from sleep (timer, power key, touch), panel refreshes (partial and full), seconds with the Wi-Fi radio on. |

Each hour is the difference of two readings of the power record (so `awake_s`, `wakes` and `wifi_s` are what the Hub also sees in `woke.power`), taken at most every 5 minutes while the clock is set; without a trusted clock
nothing is recorded. The record is written to the internal storage once an hour: after a reboot the earlier hours are still there, and a power cut loses at most the hour in progress. A record that does not pass its
check is dropped and the day starts again. The last point of `curve` and the totals include the hour in progress, up to five minutes old.

**Not provided: wake-ups per app.** Nothing in the device counts which app caused a wake: apps cannot wake the device (there is no background app model yet) and the power record has no owner field. So an app list with
a "wakes" column cannot be built today; it needs the refresh and wake accounting of PWR-4 first.

**In tests** (`weave app test`, `SysHost`): the same code answers. The storages are 30 GB (`sd`) and 5408 KB (`internal`) with the real size of the test's folders as used; memory numbers are fixed (`heap_free_kb` 200,
`heap_min_kb` 88, `psram_free_kb` 5632). The power record follows the test's clock (all awake time is T2) until a test adds explicit numbers with `h.power_add(...)`, `h.battery(pct)` and `h.vbus(on)`; `h.step(3600000)` then
moves the clock one hour.

### `net.status`

`net:get()` returns `{ link, online, hub, last_sync }`: `link` is `wifi`, `cellular`, `borrow` or `none` (preferred in that order; 4G comes with NET-1, `borrow` is the host's network reached over BLE when the device has no Wi-Fi: see `net.http`), `online` is `link ~= "none"`,
`hub` is whether the host is reachable, `last_sync` is the Unix second of the last sync (0 unknown): the end of a sync window that reached the host, the moment the device was locked while connected, and, with the sync mode `即時`, every minute while locked. `net:on("changed", fn)`: `{ link, online, hub }` when one of them flips.
`net:on("synced", fn)`: `{ at, requests, failed }` when a sync window ends; a good moment to read data again.

**There is no method that turns the radio on or off.** Apps do not control the radio. They ask for data with `net.http`; the system opens the radio, sends everything that is queued in one sync window,
and closes it, as described in [../design/metalio-power.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-power.md) (tier T1). A window opens as soon as the foreground app has a queued request: an app only runs while the device is in use, and then the radio is up. The sync frequency setting (`即時`, `每 15 分鐘`, `每小時`, in Settings) is the schedule of the *locked* device: when it connects to the host and how often (the one rule is `ew_power_sync_due` in `firmware/ew_system/power_policy.c`). It never changes the API: `net.status` tells the app how old its data is.

### `net.wifi`

Choosing a Wi-Fi network on the device (Metalio Settings › Network). **System apps only:** any other app gets `denied` for every method, and a platform without Wi-Fi does not declare it (`weave.need` of an optional `net.wifi` is `nil`).

| Method | What it does |
|---|---|
| `wifi:scan()` | `{ ok, aps = { { ssid, rssi, level, secure, known, connected }, ... } }`: the networks nearby, one per name (the strongest access point wins), strongest first. `level` is `good`, `fair` or `weak` (the thresholds are the shell's, the same as the status bar's Wi-Fi mark). Hidden networks are not listed. Takes seconds: the call waits, the app's other callbacks keep running. `ok = false` with `busy:` when the radio cannot scan now (it is off, or another scan or join is running). |
| `wifi:saved()` | `{ ok, networks = { { ssid, last_ok, connected, rssi?, level? }, ... } }`: the known networks (at most 8), the most recent success first; `last_ok` is Unix seconds (0 when the clock was not set). The connected one also has `rssi` and `level`. **No passwords, ever.** |
| `wifi:join(ssid, password?, hidden?)` | Connects. `password` 0 to 63 characters (empty or absent for an open network, or to use the password stored for a known network); `hidden = true` joins a hidden network by name. `{ ok, result }`: `result` is `joined` (the network is now remembered), `wrong_password`, `not_found`, `timeout`, `busy` or `failed`; nothing is remembered on a failure. Takes seconds; the home key stops it. |
| `wifi:forget(ssid)` | Removes a known network and its password. Forgetting the network the device is on drops the link; the platform then looks for the next known network. `ok = false` with `not_found:` when it is not in the list. |

The list of known networks and the passwords belong to the platform layer of the board. A password goes in through `join` and is in no log line, no reply and no telemetry; the build-time network of a firmware image is only the seed of the list on the first boot. Which known network the device joins at boot or after a drop is the SDK's rule (`wifi_select.c`): by signal, and within 10 dB of the strongest one left the one that worked most recently.

### `net.http`

```lua
local http = weave.need("http")                     -- [needs.http] kind = "net.http"
local r = http:get("https://example.org/today.json", 10, 8192)
if r.ok and r.status == 200 then local body = r.body end
local r2 = http:request("POST", url, "Content-Type: application/json", payload, 10, 8192)
```

| Argument | Rule |
|---|---|
| `method` | `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD` |
| `url` | `http://` or `https://`, at most 512 bytes |
| `headers` | optional, `Name: value` lines, at most 1 KB |
| `body` | optional, at most 8 KB |
| `timeout_s` | optional, 1 to 30, default 10 |
| `max_bytes` | optional, 1 to 32768, default 8192; the rest of a longer answer is dropped and `truncated = true` |

The answer is `{ ok = true, status, headers, body, truncated? }`. Any HTTP status, also 404 and 500, is `ok = true`: look at `status`. Only `Content-Type`, `Content-Length`, `ETag` and
`Last-Modified` come back in `headers`. At most four requests wait at the same time (`busy` after that). When the app leaves the foreground, waiting requests are dropped.
The home key cancels a request in progress. The call waits until the request is sent and answered; other callbacks keep running meanwhile.

Needs the `net` permission. With `先問我` the first request answers `ask:` and the system opens a question page; see [Permissions](#permissions).

**Which network is the system's business.** With Wi-Fi the request goes out on it. Without Wi-Fi, a device that can borrow its host's network (Metalio, over BLE) asks the host to make the request; the app does not change
and cannot tell which road its request took (`net:get().link` is `borrow` meanwhile). The host applies the same ceilings as the table above, its own owner's policy and this app's `net` permission, and the errors are the same
codes: `offline`, `timeout`, `too_large`, `busy`, `cancelled` and `denied` (the host did not allow it). Requests to the host's own machine (loopback and link-local addresses) are refused; a network address of the home is allowed,
as it is over Wi-Fi. See [borrow-http.md](borrow-http.md) for what the host does.

### `sys.notify`

`notify:post(kind, title, detail)` returns `{ ok, id }`. `kind`: `decide` (needs a decision; it is the only kind that makes the motor buzz, when the system setting `要我決定的` is `震動`), `remind`, `info`.
`update` is for the system only. `title` is cut at 80 bytes, `detail` (the body) at 120. `notify:clear(id)` removes one of your own notifications, `notify:clear()` removes all of them and returns `{ ok, removed }`; other apps'
and the system's notifications are never touched. The list (`notify:list()`, with `unread`, `id`, `app`) and `count` are for reading; `mark_read` is for the home page. The bell in the status bar counts the same list.
Notifications are kept in memory only (up to 16, newest first). Needs the `notify` permission.

### `ui.widget`

A widget is a snapshot card on the home page: `widget:publish(size, scene, h)` replaces the app's snapshot; `widget:clear()` removes it. `size` is `small` (214 x 120) or `wide` (440 wide, `h` 100 to 160); the sizes
must be declared in `app.toml` as `[widget] sizes = ["small", "wide"]`. The scene uses coordinates from the card's top left corner, every element must lie inside the card (else the whole snapshot is rejected,
`error` names the element), at most 16 KB and 40 elements. The home page shows the last snapshot of an app that is not running, marked with its age after 30 minutes. Publish only real data; never placeholders.
`list`, `get`, `place` and `reset` are for the home page and the edit page.

### `haptic.pulse`

`haptic:play(ms)` buzzes for `ms` (default 35, 1 to 200). The capability exists only on boards with a motor (the Metalio E-Ink 4 has one); on others `weave.need` gives `nil` for an optional need.

### `sys.apps`

`apps:list()` returns `{ apps = { { id, name, mark, tag, current, icon?, store?, version?, prev? }, ... } }` (`tag` is `SD` for an app on the SD card, `""` otherwise; `store` says where the app lives, `builtin`, `sd` or `internal`, `version` is the `version` of `app.toml` and `prev` whether a previous version is kept; none of the three for a remote entry); `apps:list(true)` adds each app's space and Lua memory ([Resources](#resources)); `apps:launch(id)` makes it the foreground app after the current turn; `apps:stop()` goes home. `icon` is the app's 288-byte
icon (see [App icons](#app-icons)). Ids that begin with `~` belong to the system. `apps:on("changed", fn)` runs `fn({ op, id, ok })` when an install or update (`install`), a removal (`remove`) or a rollback (`rollback`) has finished, successfully or not, whoever asked (the Hub or the settings page);
read `apps:list()` again to see the result.

### `sys.settings`

A normal app reads and writes only its own settings through the system settings page; it reads them with `weave.settings`. The methods (`system`, `set`, `app`, `app_set`, `app_reset`, `app_home`,
`app_perm`, `open`, `info`, `clear_afterimage`, `app_remove`, `app_rollback`) are for the system apps (settings, home, ask) and answer `denied` to others. `app_remove(id)` removes an app that is not built in (its program, its previous version and
its data) and `app_rollback(id)` swaps it with its previous version; both go through the same installer the Hub uses (`sys.install.remove` and `rollback`), so the rules and the notification (`已移除`, `已退回`) are the same, they work
without the Hub, and the answer only says the request was queued: `apps:on("changed")` says when it is done.

## Capabilities from the Hub

An app on the device may need capabilities the device does not have: another node's sensor, a screen on the desk, and the Hub's own `hub.apps` (the catalogue and the installer; the store app uses it).
The app declares them like any other need (`kind = "sense.temperature"`, `kind = "hub.apps"`) and uses them the same way. The Hub does the binding ([the design](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-remote.md)): the
device's own providers come first, `count = "all"` means every match in the pool, the same words as for an app that runs on the Hub.

```lua
local apps = weave.need("apps")                    -- [needs.apps] kind = "hub.apps"
apps:on_link(function(online) weave.log("hub is " .. tostring(online)) end)
local r = apps:catalog("my-pda")                   -- the same shape as a local call: a table with ok
if r.ok then weave.log(#r.apps .. " apps") else weave.log(r.error) end
```

| | Local capability | Capability from the Hub |
|---|---|---|
| Call | answers a result table with `ok` | the same shape; waits for the network, other callbacks keep running |
| Gone (Hub unreachable, node asleep) | does not happen | `cap.online` is `false`; calls answer `offline: ...`; the app keeps running |
| Back | n/a | `cap.online` is `true` again, the same handle; `found` may carry a new provider (`cap.node`, `cap.id`, `cap.spec` are updated) |
| Started while the Hub is unreachable | n/a | the capability is there, offline (not `nil`) |
| Permission | the three classes below | `control` and `net` classes are checked by the Hub, per app; reading data needs no answer |

`cap:on_link(fn)` calls `fn(online)` each time the capability goes offline (`false`) or comes back (`true`); it is available on every capability. A call can also answer `denied: ...` (the owner said
no), `ask: ...` (the owner is being asked; the app is restarted after the answer), `not_bound: ...`, `timeout: ...`, `too_large: ...` and `busy: ...`.

The arguments of one call are at most 3600 bytes (CBOR); an answer is limited by the receive buffer of the node (128 KiB on the Metalio).

## Settings

An app declares its options in `app.toml` and the system draws the settings page, always the same way (the app never makes one). Four kinds: `choice`, `toggle`, `number`, `text`.

```toml
[settings.sort]
kind    = "choice"
label   = "排序"
options = ["到期日", "加入順序"]
default = "到期日"
```

`weave.settings.sort` is the effective value (a string for `choice` and `text`, a boolean for `toggle`, an integer for `number`); the declared default is used until the owner changes it, and a stored
value that no longer fits the declaration is ignored. When the owner changes a value while the app runs the system sends the change after the current turn: `weave.settings` is updated in place and every
`weave.on_settings(fn)` runs with it. Reaching the page: the gear in the title row of a `full` app (when it declares settings), or `設定` > `App`. The page also shows the app's permissions. The rules of
declarations are in `hub/settingsdecl.py`; `tests/data/settings_vectors.json` holds the shared test vectors.

A few settings are set by the system, not declared: `weave.settings.pass` is `"1"` while the system runs a widget-only pass (publish and quit; do not draw), `weave.settings.panel` and
`weave.settings.open` are used by system apps, and `weave.settings.place` is what the app said with
[`app:place`](#keeping-the-place) in its last run.

## Store (`weave.store`)

Small persistent data of the app: `weave.store.get(key)` returns a copy (or `nil`); `weave.store.set(key, value)` returns `true`, or `false, "store_full: ..."` when the whole store would pass the cap;
`weave.store.set(key, nil)` deletes. A key is 1 to 64 characters of `A-Z a-z 0-9 _ . : -`. A value is a boolean, a number, a string or a table of those (depth at most 6); anything else raises.
`weave.store.limit()` is the cap in bytes and `weave.store.used()` the size now, both computed as the CBOR encoding.

| | Device | Hub |
|---|---|---|
| Where | `sys` partition, one record per app | one JSON file per app |
| Cap | 16 KB | 256 KB |
| Written | at the end of the turn that changed it (many `set` calls in one turn make one write), and before the app stops | after each `set` |
| Lifetime | survives reboots and firmware updates; deleted with the app (`ew_system_app_removed`) | |

`get` reads the copy loaded at start and never waits. Keep documents small and put large data on the host.

## Permissions

| Key | Label | Needed for |
|---|---|---|
| `net` | `連網路` | `net.http` |
| `notify` | `發通知` | `sys.notify.post` |
| `control` | `控制其他裝置` | controlling other devices through borrowed capabilities |
| `overlay` | `疊在畫面上、看畫面` | `sys.overlay`, `sys.inspect`, `sys.capture` (the row only shows for an app that uses them) |
| `mic` | `麥克風` | `audio.mic` |

Each is `自動`, `先問我` or `不允許` per app. Built-in system apps are always `自動`. Other apps (from the SD card, pushed by the Hub) start with `先問我`. With `先問我`, the first use answers
`ask: ...` and the system replaces the app with the question page (`權限`: the app name, what it wants, `允許` and `不允許`); the answer is stored and the app is restarted, so its next try works.
When the first refusal is an overlay's, the question page asks **every class the app's needs will use and that is still `先問我`** at once (one line each, one answer for all), and the answer brings back what the user was looking at with the overlay on it again, not the app in the foreground.
The owner can change any answer in `設定` > `App` > the app. `denied: ...` is the answer when the owner said no. An app that does not need a class shows `用不到` there.

## `app.toml`

| Key | Meaning |
|---|---|
| `id`, `name`, `mark`, `summary`, `tags`, `version` | Identity. `name` is shown, `mark` is one character, `id` equals the folder name (on the device at most 27 characters). `summary` is one sentence that says what the app does. Without a `name` the id is shown; without a `mark` the first character of the name. `version` ("1.3") is compared as dotted numbers to decide which copy of an app wins; see [../design/metalio-apps.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-apps.md). |
| `[i18n.<language>]` | `name`, `mark` and `summary` in another language (`zh-TW`, `en`), for the workbench; what is missing there falls back to the main one. The package for a device carries the main `name` and `mark`. |
| `icon`, `icon_color` | `icon = "icon.png"`: 48 x 48, black and white, for devices; `icon_color = "icon-color.png"`: in colour, for the workbench. See [App icons](#app-icons). |
| `[ui] chrome` | `full` (default), `bare` or `fullscreen`. |
| `[refresh] min_seconds, max_seconds` | How often the data needs refreshing at the fastest and at the slowest. Accepted and stored now (`app:get()` reads it back); the automatic power scheduler (PWR-4) will use it, the app only declares. |
| `[widget] sizes` | `["small"]`, `["wide"]` or both: the widget sizes the app publishes. |
| `[settings.<key>]` | Declared settings, see [Settings](#settings). |
| `[needs.<name>]` | `kind`, `count` (`one` or `all`), `optional`, `where` (match on the capability's `spec`). |
| `system`, `hidden`, `order`, `heap_kb` | For apps built into the firmware (`system = false` makes an ordinary app). |

### App icons

An app may bring two pictures, both optional and both next to `app.toml`:

| Key | Who shows it | Format | Limits |
|---|---|---|---|
| `icon = "icon.png"` | A device, on black and white and on colour e-paper; the workbench when there is no `icon_color` | PNG (or SVG, when the machine that makes the package has `rsvg-convert`) | Exactly 48 x 48, 1 bit: a gray pixel is rounded to black or white, transparent is white |
| `icon_color = "icon-color.png"` | The workbench: the App page, the home page, a device's page, an app's own page | PNG | Square, 96 to 256 pixels a side, at most 32 KB |

Without either, everybody shows a tile with the app's `mark` (or the first character of its name). A file outside the limits is refused when the app is loaded, with the key and the
reason (the App page shows it for an app in development, an installation is refused with it).

- **A device always gets the 1 bit icon, also a colour one.** A small picture dithered to the few colours of an e-paper is hard to read, 48 x 48 dots of black are not. So an app that is meant for a
  device brings `icon`; `icon_color` alone leaves the tile with the character there, and it is not part of the package.
- `tools/appicon.py` holds these numbers and converts `icon` into 288 bytes (48 rows of 6 bytes, most significant bit first, `1` = ink), the exact format of a `mask` element. `sys.apps.list` and
  `hub.apps.catalog` carry the bytes in `icon`, and `ui:app_icon` of `weave.ui` draws them or the tile.
- The lists of the Hub (`hub.control.apps_list`, `hub.deploy.status`) carry only `icon {id, color}`; `hub.control.app_icon` gives the PNG of an id.
- The workbench rounds the corners and shows the icon at 22 to 48 pixels: fill the whole square of `icon_color` with one colour and keep the drawing in the middle four fifths.

To make a set that belongs together (the examples of this repository follow it): draw on a 48 x 48 grid between 4 and 44, 2 pixel lines, small solid accents, at most one dithered area, no letters and
no numbers. It says what the app is, not what it shows now. Draw your own picture: another company's logo is not an app icon. `design/icon.svg` in each example is the source of its colour picture; what is in
`design/` is not installed.

## UI kit (`weave.ui`)

The parts every system app is made of, built in like `weave.layout`, so an app from the SD card has the same as one built in. It draws elements, so nothing happens on screen until `ui:flush()`.

```lua
local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
```

| Group | Methods |
|---|---|
| Basics | `ui:text(x, y, str, px, {right, center, color, max_width})` returns `w, h`; `ui:text_h`, `ui:mask`; `ui:rect`, `ui:frame`, `ui:box`, `ui:rule`, `ui:line`; `ui:icon(name, x, y)` (`bell`, `wifi` and `wifi_fair`, `wifi_weak`, `wifi_none`, `wifi_sleep`, `lock`, `gear`, `chevron_right`, `dot_on`, `dot_off`); `ui:battery`, `ui:pill`, `ui:dashed` |
| Frame | `ui:flush()` shows the page; `ui:take()` returns the elements without showing (widget snapshots); `ui:redraw(fn)` makes overlapping redraws safe |
| Lists | `ui:row(x, y, w, title, sub, {fn, tag, chevron})` (80 high), `ui:kv(x, y, w, label, value, last)` (52), `ui:section(x, y, str)` (34) |
| Input | `ui:button(x, y, w, h, label, {fn, filled, dashed, px})` (`dashed`: pressing does nothing now, drawn with a dashed frame), `ui:segmented(x, y, w, labels, sel, pick)`, `ui:choice(x, y, w, label, labels, sel, pick)`, `ui:toggle(x, y, w, label, on, pick)`, `ui:stepper(x, y, w, label, value, unit, lo, hi, step, pick)`, `ui:field(x, y, w, label, value)` |
| Paging | `ui.paginate(blocks, avail)` splits blocks `{ h, draw }` into pages; `ui:page_mark(cur, total, right, y)`; `ui:dots(n, cur, cx, cy)`; `ui.pager{ total, per_page, page }` (the same as `weave.layout.pager`) for the key paging rule, `ui.hit_test(regions, x, y)` (the same as `weave.layout.hit`) |
| Empty state | `ui:empty(rect, str)`: one short line, never an explanation |
| App icon | `ui:app_icon(app, x, y)`: draws `app.icon` or the default glyph (`app` is a `sys.apps.list` entry) |
| Touch | `ui:hotspot(x, y, w, h, id, fn, z)` (`fn(region, x, y)`: the tap point comes along, a big region such as the keyboard needs it), `ui:clear_hotspots()`, `ui:hit(x, y)`, `ui:tap(x, y)`, `ui:on_touch(touch, { tap, long, swipe })`; the widgets above register their own hotspots |
| Keyboard | `weave.ui.keyboard{ labels }` (the state: page, Shift, the key just pressed; no screen), `ui:draw_keyboard(kb, x, y, w)` (draws it, 224 px high, and registers a hotspot), `ui:text_field(x, y, w, h, text, { secret, reveal, focus })`; see [Typing](#typing-and-the-on-screen-keyboard) |
| Keys | `ui.softkeys(sk, spec)` |
| Home cards | `ui.pack_cells`, `ui:draw_cell`, `ui.load_widgets`, `ui.stamp_text` (render widget snapshots) |
| Time text | `ui.clock_text(clock)`, `ui.date_text(clock)`: `nil` or `""` while the clock is `none` |

Each input widget returns the height it used, so a page is `y = y + ui:row(...)`. Widgets register hotspots as they draw; call `ui:clear_hotspots()` at the start of a page.
`ui.SEG_H`, `ui.CELL_W`, `ui.CELL_H` and `ui.ICON_SIZE` are the sizes.

### Typing and the on-screen keyboard

`weave.ui.keyboard()` is an English QWERTY keyboard that any app can use: four rows (`qwertyuiop`, `asdfghjkl`, Shift and `zxcvbnm` and delete, `123` space done), a number and symbol page (`123`) with a second symbol page (`#+=`), and `ABC` back. The three pages carry every printable ASCII character. Shift is for one letter; two quick taps (within 0.5 s) lock it (caps lock); a page change drops it. At 480 px a character key is 44 px wide.

```lua
local kb = weave.ui.keyboard()                      -- labels = { del = "刪除", space = "空白", done = "完成" } by default
local text, pending = "", false
kb.on_event = function(ev)                          -- ev.text (one character; space too), ev.del, ev.done, or only ev.changed (Shift, a page); every event has ev.key
  if ev.text then text = text .. ev.text elseif ev.del then text = text:sub(1, -2) end
  if not pending then pending = true; weave.defer(function() pending = false; draw() end) end
end
-- in draw(): ui:text_field(20, 500, 440, 56, text, { secret = true }); ui:draw_keyboard(kb, 0, 568, ui.W)
```

**On e-paper, never redraw per key.** A refresh takes about half a second and the next key arrives meanwhile; it waits in the input queue (96 events; a tap is three). A key handler changes the state and asks `weave.defer` for the redraw: the system finishes everything that is queued first, so a burst of keys is one redraw, no key is lost, and the panel refreshes only what changed (the field and the pressed keys), not the keyboard. Keep the field directly above the keyboard and the rest of the page still while typing: the changed area of a keystroke should stay under 40 % of the page, or the system may treat it as a big update. The key just pressed is drawn inverted once (`kb.last`) and put back by the next redraw: no refresh of its own. The interaction latency table counts the redraw as the tap that started the burst.

## Error codes

| Code | Means |
|---|---|
| `bad_args` | An argument is missing or out of range; the text says which. |
| `not_supported` | The capability has no such method (an older firmware, or a method that does not exist). |
| `denied` | The app may not do this (permission, or a system-only method). |
| `ask` | The permission is `先問我`; the system is asking the owner and restarts the app after the answer. |
| `offline` | No network, or the capability's source is gone (the Hub is unreachable, the node that provides it is gone). |
| `not_bound` | The Hub does not know this app as the one bound on this device (a request that skipped the binding). |
| `timeout` | The request did not finish in `timeout_s`. |
| `dns`, `tls` | Name resolution or TLS failed. |
| `too_large` | A limit (request, headers, answer, store) was exceeded. |
| `store_full` | `weave.store.set` would pass the cap. |
| `busy` | Too many queued requests, or out of memory. |
| `cancelled` | The request was cancelled by the home key. |
| `no_such_handle`, `local_call_failed`, `result_too_large` | The call could not be carried out; not normal. |

## What an app cannot do

Control the radio, draw the status bar, take keys 1, 4 and 7, run in the background (the next model keeps today's calls), reach another app's store, notifications or settings, or touch the board.
