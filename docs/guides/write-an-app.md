# Write an app for the Metalio PDA

An app for the Metalio E-Ink 4 is a small Lua program that runs on the device itself. It draws on a 480 x 800, 1 bit e-paper screen, reads touch and keys, and uses the device's
OS API: status bar, soft keys, network, storage, settings, notifications, widgets. It never touches the board: it asks for **capabilities** with `weave.need`, the same way
every EdgeWeave app does, and the system connects them.

This guide is a tour of that API with one complete example, [`examples/metalio-brief`](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/examples/metalio-brief/main.lua). Every call and every limit is in
[../reference/app-api.md](../reference/app-api.md). The interface rules (what a page may show, the keys, refresh) are in [../design/metalio-ui.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-ui.md).
Apps for the Hub, which use any device of the pool, are in [write-a-hub-app.md](write-a-hub-app.md); the Lua language and `weave.need` are the same.

## What an app is

```
metalio-brief/
  app.toml     id, name, icon, the capabilities it needs, settings, chrome mode, refresh and widget declarations
  main.lua     the logic
  icon.png     48 x 48, black and white, for the device (optional; without it the system draws a default icon)
  icon-color.png  square, 96 to 256 pixels, for the workbench (optional; not installed with it)
  tests/       unittest of the app (optional; not installed with it)
```

System apps live in `firmware/sysapps/` and are embedded in the firmware image; apps from the SD card (APP-1) and from the Hub (APP-3) use the same loader and the same API. There is no private
API for system apps: the home page, the settings and the lock screen are written with exactly what is described here.

## The rules that decide the design

- **The system owns the chrome.** The status bar (time, bell with the unread count, network, battery) is drawn by the system on top of every app. You never draw it. You choose how much chrome you want (`full`,
  `bare` or `fullscreen`) and the system tells you your usable rectangle.
- **One foreground app.** When another app opens, the system stops yours. Keep what must survive in `weave.store` and save it in the `background` event.
- **Apps do not control the radio.** You ask for data with `net.http`; the system sends all queued requests in one sync window (this is how the battery lasts).
- **Keys 1, 4 and 7 are the system's** (home, assistant, power). Keys 2 and 3 are the page keys unless you give them your own function with soft keys.
- **No explanatory text on the screen.** Titles, data, action labels and, at most, one short line for an empty state. Reasons and how-it-works belong in docs.
- **Draw only what you have.** No data means no card, never invented numbers.

## 1. The folder and `app.toml`

```toml
id = "metalio-brief"                 # equals the folder name
name = "簡報"                      # shown in the App panel and in the title row
mark = "簡"                        # one character, used by the default icon
icon = "icon.png"                  # 48 x 48 PNG, black and white: the device
icon_color = "icon-color.png"      # square PNG, 96 to 256 pixels, at most 32 KB: the workbench
system = false                     # an ordinary app: permissions start at 先問我

[ui]
chrome = "full"                    # full: status bar + title row; bare: status bar; fullscreen: nothing

[refresh]
min_seconds = 900                  # how fresh the data should be at best ...
max_seconds = 3600                 # ... and at worst (the power scheduler will use it; today it is recorded)

[widget]
sizes = ["small"]                  # the home page cards the app publishes

[settings.items]                   # declared settings: the system draws the page
kind = "number"
label = "顯示幾則"
min = 3
max = 20
step = 1
default = 8

[needs.http]                       # one section per capability; the name is what weave.need uses
kind = "net.http"
count = "one"
```

`[needs.<name>]` takes `kind`, `count` (`one` or `all`), `optional = true` and `where` (match on the capability's `spec`). A required need the device cannot meet stops the launch with a notice; an
optional need gives `nil`. The keys 2 and 3 are `input.button` with `where.label = "NEXT"` and `"PREV"`.

## 2. The first screen

```lua
local weave = require "weave"
local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
local chrome = weave.need("chrome")

local rect = chrome:get().rect                 -- { x = 0, y = 98, w = 480, h = 702 } in full mode
ui:text(rect.x + 20, rect.y + 20, "Hello", 28)
ui:flush()
```

The system has already drawn the status bar and the title row (the app name). `rect` is where you may draw; coordinates stay absolute. Anything you draw above `rect.y` is wiped. `chrome:set({ title =
"Settings", back = true })` changes the title and draws a `‹` that sends you the `back` event when tapped; `chrome:set({ mode = "fullscreen" })` hides everything (a reader, for example) and gives you `y = 0`.

## 3. Touch, keys and soft keys

```lua
ui:row(20, y, 440, "Title", "second line", { fn = function() ... end })     -- registers a hotspot
touch:on("event", function(t) if t.kind == "tap" then ui:tap(t.x, t.y) end end)
```

`ui:tap` finds the hotspot under the finger (the top one wins) and calls its `fn`. `ui:on_touch(touch, { tap = ..., long = ..., swipe = ... })` covers taps, a long press and swipes in one call; the system
judges swipes, so you only get `swipe` when you ask for it. The event shapes never change: touch is `{ kind, x, y }`, swipe is `{ dir, x, y }`, soft keys are `{ key, code }`, keys are the strings `down`, `up`, `click`, `long`.

Keys 2 and 3 page your list by default (`weave.layout.pager` implements the rule). To give them your own meaning, use soft keys; the system prints the labels right above the physical keys:

```lua
weave.ui.softkeys(softkeys, {
  [2] = { "更新", function(code) if code == "click" then refresh() end end },
  [3] = { "全部已讀", function(code) ... end },
})
```

A key is yours only while it has a label and you subscribed. The bottom 36 px belong to the system while a label is set; the `rect` you get already excludes them. The volume keys 5 and 6 are page keys too
(or `VOL+`, `VOL-` when the owner chose `調音量`).

## 4. Lists, buttons and choices (the UI kit)

`weave.ui` has the parts every system app is made of: `ui:row`, `ui:kv`, `ui:section`, `ui:button`, `ui:choice`, `ui:toggle`, `ui:stepper`, `ui:empty`, `ui:page_mark`, `ui:app_icon`, the home card renderer
and more (the table is in the reference). Each returns the height it used, so a page is a column of `y = y + ui:row(...)`. For more than one screen of rows, split them with `ui.paginate(blocks, rect.h)` or use
a vertical swipe as `metalio-brief` does.

## 5. The network

```lua
local r = http:get(weave.settings.url, 10, 8192)        -- waits for the next sync window
if r.ok and r.status == 200 then ... else weave.log("failed: " .. tostring(r.error or r.status)) end
```

`ok` is about the transport, `status` is the HTTP status. The error text begins with a code (`offline`, `timeout`, `dns`, `tls`, `too_large`, `denied`, `ask`, `busy`). `net:get()` tells the link
(`wifi`, `cellular`, `borrow` or `none`), whether the host is reachable and when the last sync ended; `net:on("synced", fn)` says when a window finished. There is no call that opens or closes the radio.

A new app is asked about: with `system = false` the first request answers `ask:` and the system shows a question page (`允許` or `不允許`), stores the answer and restarts the app. The owner can change it under
`設定` > `App`. `metalio-brief` handles this by doing nothing special: after the restart its `foreground` event fetches again.

## 6. Keeping data (`weave.store`)

```lua
local state = weave.store.get("brief") or { lines = {}, done = {}, at = 0 }
weave.store.set("brief", state)           -- true, or false, "store_full: ..." when the 16 KB cap would be passed
```

The store survives reboots and firmware updates and is deleted with the app. Many `set` calls in one turn are one flash write. Values are booleans, numbers, strings and tables of those. Keep documents small.

## 7. Time and lifecycle

```lua
clock:on("minute", function() draw() end)                 -- every :00 second; replaces weave.every(60, ...)
app:on("foreground", function(e) ... end)                  -- e.reason: launch or unlock
app:on("background", function(e) save() end)               -- the system stops the app after this turn
app:keep_awake(120)                                        -- do not enter standby for 120 s (cap 600), 0 cancels
```

The status bar redraws by itself every minute, so a page whose own content does not depend on the time needs no minute handler. A minute event is not sent at launch and not while the clock has never been set.

## 8. Settings, notifications, widget

- `weave.settings.items` is the value the owner chose (the declared default until then). `weave.on_settings(fn)` runs when it changes while you run. The gear in the title row opens the page.
- `notify:post("info", "title", "detail")` returns `{ ok, id }`; `notify:clear()` removes your own. Only `decide` makes the motor buzz. Needs the `發通知` permission (asked the first time, like the network).
- `widget:publish("small", scene)` replaces your card on the home page; the card stays there after the app stops, with its age. Draw it in card coordinates (`0, 0` is its top left corner), publish only real
  data, and declare the size in `app.toml`.

## 9. The complete example

[`examples/metalio-brief`](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/examples/metalio-brief/main.lua) is a short list fetched over HTTP: a `full` chrome app with two soft keys (`更新`, `全部已讀`), rows built with `weave.ui`, a vertical swipe
for paging, `net.http`, a `weave.store` document, three declared settings, one notification when something new arrived, the minute event for the age text, a home widget with the unread count, `[refresh]`
and an icon. Read `main.lua` from the top: the state and the widget first, then `draw`, `refresh` and the key and touch wiring. It is a normal `system = false` app, so its first request asks for permission.

## 10. Testing without a device

The Linux build of the device (`build/fw/edgeweave-sys-host`) runs the same system layer, Lua runtime and apps as the firmware, with fake time, a fake network and a fake motor. Tests drive it through
`tests/support_sys.py` (`SysHost`): `h.cmd("launch metalio-brief")`, `h.touch(x, y)`, `h.key("middle")`, `h.step(60000)` to move the clock, `h.cmd("http_set <url prefix> 200 <body>")` to script the network,
`h.cmd("link none")`, `h.fb(path)` to read the screen back, `h.logs` for `weave.log` lines, `h.info()` for the state. Start the host with `SysHost("--net", "--haptic", kv=True)` to give it a network
provider, a motor and persistent storage; `examples=True` puts the apps of `examples/metalio-*` on its SD card (packed by `hub/apppack.py`, loaded by the same loader the device uses), and `sd=True` / `internal=True` give you the card and the internal storage as folders (`h.sd_dir`) to fill with `tests/support_apps.py`.

```
make                                          # builds the host
bin/weave app test examples/metalio-brief     # the app's own tests (the folder path, because it is not in the workspace)
python3 -m unittest tests.test_app_api        # the platform's tests of the API itself
```

Before you flash anything, look at the screen: write the framebuffer with `h.fb(...)` and convert it with `cli.imaging.to_image` (see the tests for the few lines). Hardware is for what tests cannot show:
real touch and keys, how the panel looks, power and the radio.

## Checklist

- The page uses `chrome:get().rect`, not fixed numbers for the top and bottom.
- About 100 elements at most (the chrome adds up to about 20 of the 128).
- Every network call handles `ok = false` (offline is normal on a device that sleeps).
- State that must survive is in `weave.store`, saved in `background`.
- No text on the screen that explains instead of informing; an empty state is one short line.
- Settings are declared, not drawn.
- The icon is 48 x 48, black and white, and the colour one is square, 96 to 256 pixels (or leave them out); see [App icons](../reference/app-api.md#app-icons).
