# Write an app for the Hub

This guide is for apps that run on the Hub and use any device of the pool (screens, sensors, buttons). An app that runs on the Metalio PDA itself, with the system status bar, soft keys, network, store and widgets, is in [write-an-app.md](write-an-app.md).

An EdgeWeave app is a small Lua program that shows things on screens and reacts to sensors and buttons. It never talks to a particular
board: it asks for **capabilities** ("a screen", "a thermometer") and the platform connects it to whichever devices offer them. The same app
runs unchanged on an e-paper panel, on a color touch screen and on a simulated device.

This guide builds a small app from nothing, then shows the rest of what you need: settings, Chinese text, dates, devices that sleep,
tests and installing. Words follow [../reference/glossary.md](../reference/glossary.md). If you would rather describe the app in a sentence and let an
agent write it, see [vibe-mode.md](vibe-mode.md); everything below is also what that agent does.

## What an app is

An app is a folder with two files, and the folder is a git repository of its own:

```
room-temp/
  app.toml     name, one-line summary, the capabilities it needs, its settings
  main.lua     the logic
  design/      scene drafts for `weave mock` (optional)
  fixtures/    fake data for tests (optional)
  tests/       unittest of the app (optional; not installed with it)
```

Apps live in your **workspace**, a plain folder (not a repository) that holds one sub-folder per app. `weave config` shows where it is
(default `~/.local/share/edgeweave/apps`); `weave config set workspace <folder>` changes it
([../reference/configuration.md](../reference/configuration.md)). The platform repository only ships a few maintained examples in
[`examples/`](../../examples/README.md); your own apps do not go there.

The version of an app that gets installed on a device is a **git commit** of its repository, so commit when you are happy with a change.

## 1. Create it

```
weave app new room-temp
```

`weave app new` creates `<workspace>/room-temp/` with a template `app.toml`, a `main.lua` that draws a number, a `.gitignore`, runs `git init`
and makes the first commit with your own git identity (it tells you before it writes anything if git does not know who you are). It never
overwrites: if the folder exists it stops with an error. `--dry-run` only lists what it would create.

The template `main.lua` is already a complete app:

```lua
local weave = require "weave"
local screens = weave.need("screen")

for _, s in ipairs(screens) do
  local res = s:show(weave.layout.big_number(s.spec, { title = "room-temp", value = 0, unit = "" }))
  if not res.ok then
    weave.log("screen " .. s.node .. " refused the scene:", res.error)
  end
end
```

Read it once: it asks for the screens, draws one scene per screen and checks the answer. The next sections change each of those parts.

## 2. Say what you need: `app.toml`

```toml
id = "room-temp"                 # must equal the folder name
name = "Room temperature"        # the title people see (at most 40 characters; without it: the id)
summary = "Shows the room temperature on every screen."      # one sentence that says what the app does
tags = ["display", "sensor"]
version = "0.1"                  # optional; shown to people next to the update date
requires_contract = 5            # optional; the lowest contract version the app works with

[settings]
title = "Room"

[needs.screen]                   # every screen
kind  = "display.scene"
count = "all"

[needs.temp]                     # any one thermometer
kind  = "sense.temperature"
count = "one"
```

People in more than one language? `[i18n.zh-TW]` (or another language) with `name` and `summary` gives the workbench the same words in that language.
The words are read from the app's own folder, so a better title or sentence shows up without installing the app again.

Each `[needs.<name>]` section is a **need**. `<name>` is the name you use in `main.lua`; the rest describes the capability:

| Key | Meaning |
| --- | --- |
| `kind` | The kind of capability, for example `display.scene`, `sense.temperature`, `input.button`, `raster.text`. All kinds are in [../capability-contract.md](../../deps/edgeweave-sdk/docs/capability-contract.md). |
| `count` | `"one"` (default): one capability, you get a single object. `"all"`: every matching one, you get an array. |
| `optional` | `true`: when nothing matches, the app still starts and `weave.need` returns `nil`. Without it, a missing capability keeps the app from starting (the reason is in the trace). |
| `where` | Narrow the choice by the capability's `spec`: `where = { label = "BOOT" }`, or for numbers `{ min = 200 }`. |

`requires_contract` is the **lowest** `contract_version` the app works with (the same word and meaning as in a plugin's `plugin.toml`; a whole number, `0` when it is not written). Write it when the app uses
something a newer contract added. A Hub that is older does not install or start the app and says so with both numbers; without the line the same Hub could only say that it does not know a capability. The
version of the platform you are on is `contract_version` in [capabilities.toml](../../deps/edgeweave-sdk/contract/capabilities.toml); what each version added is in
[Versioning](../../deps/edgeweave-sdk/docs/capability-contract.md#versioning).

The app starts when every **required** capability is in the capability pool (`weave pool` prints the pool). Binding happens once, at start;
an optional capability that comes online later is not picked up, so optional ones have to be there first.

## 3. Write `main.lua`

```lua
local weave = require "weave"

local screens = weave.need("screen")
local temp = weave.need("temp")

local function draw(value)
  for _, s in ipairs(screens) do
    local scene = weave.layout.big_number(s.spec, {
      title = weave.settings.title,
      value = value,
      unit = "C",
    })
    local res = s:show(scene)
    if not res.ok then
      weave.log("screen " .. s.node .. " refused the scene: " .. tostring(res.error))
    end
  end
end

draw(nil)                                    -- show "--" until the first reading arrives
temp:on("value", function(v) draw(v) end)    -- redraw on every new reading
```

Four things happen here, and they are most of what apps do:

**Get capabilities.** `weave.need("screen")` returns an array (`count = "all"`), `weave.need("temp")` a single object. Every capability object has
`.node` (the device's name), `.kind` and `.spec`, the capability's own description. For a screen the spec has `width`, `height`, `palette`,
`max_elements`, whether it is `sleepy` and so on. **Read sizes and colors from `.spec`; never write a board name or a pixel size in `main.lua`.**

**Read data points.** `temp:on("value", fn)` calls `fn` on every new value. Buttons publish `event` (`down`, `up`, `click`, `long`), touch screens
publish touch events. Each capability's data points and their types are in the generated reference (see below).

**Call methods.** `s:show(scene)` sends a scene and waits for the answer. It always returns a table; `res.ok` tells whether it worked and, if not,
`res.error` says why (an offline device, a scene the screen rejects, a missing permission). Always check it and log the error. The callbacks and the
main chunk are coroutines: a call pauses only that one, other callbacks keep running.

**Draw with the layout helper.** `weave.layout.big_number(spec, { title, value, unit, footer })` returns a scene that fits that screen: it picks the
font size and colors from the spec. A scene is a plain Lua table (`{ background = ..., elements = { ... } }`) that you may edit before you show
it, but it is validated as a whole: **a scene that does not fit the screen's spec is rejected completely**, nothing is cropped or clamped. The layout
helper keeps you inside the limits. Others in `weave.layout`:

| Function | For |
| --- | --- |
| `big_number(spec, opts)` | a title, one big number and a unit (a numeric `value` is shown with one decimal; pass a string for an integer) |
| `bar_list(spec, opts)` / `bar_list_capacity(spec)` | one row per item with a bar (quotas, progress); `capacity` says how many rows that screen shows legibly |
| `notice(spec, opts)` | a whole-screen message, for example "no data" |
| `theme(spec)` | `{ dark, bg, fg, dim, accent }`: colors to use when you lay out yourself, so you do not test for the kind of screen |
| `card_grid`, `hero_list`, `bar_panel`, `today`, `photo_full`, `photo_sidebar`, ... | whole-page layouts for larger screens; see [`examples/layout-demo`](../../examples/layout-demo/main.lua) and the header of [`runtime/lua/layout_panels.lua`](../../deps/edgeweave-sdk/runtime/lua/layout_panels.lua) |

The rest of what `main.lua` can use: `weave.sleep(seconds)` waits without blocking other callbacks, `weave.every(seconds, fn)` runs `fn` periodically,
`weave.log(...)` writes to the trace (`print` does the same), `weave.now()` is a monotonic clock (how long ago, not what day it is),
`weave.settings.<name>` reads settings, and `weave.store.set(key, value)` / `weave.store.get(key)` keep small values across Hub restarts.
The sandbox has no `io` and no `os`; only `weave`, `string`, `table`, `math` and `coroutine`. An app that ends without registering any callback or
timer simply finishes, which is fine for an app that draws once. To split a long `main.lua`, `require "ui.keys"` loads `ui/keys.lua` from the app's own folder.

The complete list of capabilities, their data points, methods and the exact scene rules is generated from the contract. Run `make gen` and read
`build/gen/api.md` instead of guessing; the narrative is in [../capability-contract.md](../../deps/edgeweave-sdk/docs/capability-contract.md).

## 4. Run it on simulated devices

A simulated device is a program that declares the same capabilities as a board, made from the model file in `boards/`. Three commands, in three
terminals (the default location of the Hub's connection file is `out/hub.json`):

```
weave app run <workspace>/room-temp                         # a Hub, with your app loaded
weave sim waveshare-esp32-s3-epaper-1.54g --name epaper     # a simulated e-paper device
weave pool                                                   # what is in the pool, and the specs
```

Then push a reading in and look at what the screen shows, **read back from the device**:

```
weave set epaper temp 24.5                    # a sensor value (a touch event is JSON)
weave press epaper boot                       # a button: down, up, click
weave shot epaper -o out/epaper.png           # the screen's framebuffer as a PNG
```

`weave shot` prints the evidence with the picture: the device's name and node id, the boot id of this boot and the pixel hash (`--json` gives
them to a script). Open the PNG and look: nothing clipped, nothing overlapping, colors only from that screen's palette. The trace of the run
(`out/trace.jsonl`, one JSON object per line, `--trace FILE` to move it) says what happened: `grep '"app_error"' out/trace.jsonl` should print nothing, and the
`bind` events tell which device each need was connected to.

To try the same app on a second kind of screen, start another simulated device (`weave sim waveshare-esp32-c6-touch-lcd-1.83 --name c6`): the app
binds to both and needs no change. `weave board list` lists the models.

### The workbench shows it all in one place

`weave ui` starts a simulated Hub with two simulated boards, host services and the demo app, and prints a web address. Your apps are listed
next to the examples; with "restart on save" (on by default) the app restarts whenever you save `main.lua` or `app.toml`, so the loop is: edit, save,
look. `weave ui --app room-temp` starts yours instead of the demo app. See [workbench.md](workbench.md).

## 5. Look before you build: `weave mock`

For a new screen design, draw it before writing logic. `weave mock` checks a scene file against a model's real screen spec and renders it,
without a Hub and without an app:

```json
{
  "background": "white",
  "elements": [
    {"kind": "text", "x": 8, "y": 8, "text": "Room", "tier": "medium", "color": "black"},
    {"kind": "rect", "x": 8, "y": 34, "w": 184, "h": 2, "filled": true, "color": "red"},
    {"kind": "mask", "raster_text": "室內溫度", "px": 24, "x": 8, "y": 50, "color": "black"},
    {"kind": "text", "x": 8, "y": 100, "text": "24.5 C", "tier": "large", "color": "red"}
  ]
}
```

```
weave mock waveshare-esp32-s3-epaper-1.54g room-temp/design/a.json -o out/design-a.png
```

A scene that breaks a rule is rejected as a whole, with the number of the element and the rule (for example an element outside the screen),
and exit code 1; no picture is made. The `raster_text` shortcut turns any text into a mask (see "Chinese and other text" below). Put the same
scene on a wider screen, such as the color touch model, to see whether the design holds. The picture is a **design preview**: it did not
go through a Hub and was not read back from a device, so it is never evidence that an app works. `weave image <photo> --node <device>` (or
`--board <model>`) converts a photo into an image scene for a screen's palette.

## Settings

An app's own settings go under `[settings]` in `app.toml`; a top-level `interval_minutes` is the conventional name for "how often". `main.lua`
reads both as `weave.settings.<name>`:

```lua
local minutes = tonumber(weave.settings.interval_minutes) or 60
```

(this line is from [`examples/photo-example`](../../examples/photo-example/main.lua)). The values in `app.toml` are defaults. After the app
is installed they can be changed without a new version: `weave deploy set <app> interval_minutes=30`, or `--set KEY=VALUE` when installing; see
[deploy-an-app.md](deploy-an-app.md). Only keys that exist in the installed version, with the same type, can be set, so put anything a person
might want to change into `[settings]` instead of into the code.

## Chinese and other text

Scene text is limited to ASCII (0x20 to 0x7E); the renderer on the device has no other glyphs. Any other text, including Chinese, is rendered by the
optional capability `raster.text`, which turns text into a 1-bit **mask** that you put into a `mask` element. It is provided by host services, so declare it
optional and fall back to English when it is missing. This is how [`examples/comfort`](../../examples/comfort/main.lua) does it (comments translated):

```lua
local text = weave.need("text")             -- optional: nil when no host service offers raster.text

local function title_mask(spec, zh)
  if not text then return nil end
  local want = weave.layout.title_size(spec)
  local key = zh .. ":" .. want.px .. ":" .. want.max_width
  if mask_cache[key] == nil then
    local r = text:render(zh, want.px, want.max_width)
    if r.ok then
      mask_cache[key] = r
    else
      weave.log("raster.text failed, using the English title:", r.error)
      mask_cache[key] = false
    end
  end
  return mask_cache[key] or nil
end
```

The result goes to the layout helper as `title_mask`; the helper centers it and falls back to the plain `title` when the mask does not fit. The same
file declares the need:

```toml
[needs.text]              # use the Chinese title when raster.text exists, else fall back to English
kind     = "raster.text"
count    = "one"
optional = true
```

`weave doctor` checks that the machine has a Chinese font. Masks have a size limit (`spec.max_mask_bytes`), as does the number of elements
(`spec.max_elements`); the layout helper stays within them.

## Dates and times

`weave.now()` has no calendar. For the date, ask a clock: the capability `sys.clock` (a device's own clock, or the host's in host services) has one
method, `now()`, which returns the local time already broken down.

```toml
[needs.clock]
kind  = "sys.clock"
count = "one"
```

```lua
local clock = weave.need("clock")
local t = clock:now()          -- { epoch, tz_offset_min, y, mo, d, h, mi, s, wday, source }
if t.source == "none" then     -- no trustworthy time yet: do not show the numbers
  weave.log("no trustworthy time yet")
  return
end
local today = string.format("%04d-%02d-%02d", t.y, t.mo, t.d)
```

A complete small app that shows the date in a `bar_list`, redraws only when the text changed and tells the device how long it may sleep (more on
that in the next section):

```lua
local weave = require "weave"
local screens = weave.need("screen")
local clock = weave.need("clock")

local interval = math.floor((tonumber(weave.settings.interval_minutes) or 30) * 60)
local last = {}                       -- node name -> the date text that is on its screen

local function draw()
  local t = clock:now()
  if t.source == "none" then
    weave.log("no trustworthy time yet")
    return
  end
  local text = string.format("%04d-%02d-%02d", t.y, t.mo, t.d)
  for _, s in ipairs(screens) do
    if last[s.node] ~= text then       -- nothing changed: do not redraw (every refresh costs power)
      local cap = weave.layout.bar_list_capacity(s.spec)
      local rows = { { label = "TODAY", value = 50, value_text = text, level = "ok" },
                     { label = "MONTH", value = t.mo * 100 // 12, value_text = tostring(t.mo) .. "/12", level = "warn" } }
      while #rows > cap do rows[#rows] = nil end
      local res = s:show(weave.layout.bar_list(s.spec, { title = "CLOCK", rows = rows }), interval)
      if res.ok then last[s.node] = text else weave.log("refused: " .. tostring(res.error)) end
    end
  end
end

draw()
weave.every(interval, draw)
```

(`app.toml` for it: `interval_minutes = 30`, the `screen` and `clock` needs above.) Run it with
`weave sim waveshare-esp32-s3-epaper-1.54g --name epaper` and `weave service host-services --name host`: the host-services device offers `sys.clock`,
`raster.text` and the other host capabilities.

## Devices that sleep

A battery device is offline almost all the time. Two rules follow, and both are about not wasting the device's power:

1. **Do not redraw when nothing changed.** Every e-paper refresh costs energy (and flashes). Remember what is on each screen (as `last` does above) and skip
   the `show` when the content is the same. The device also compares a new frame with the one on the panel and skips an identical refresh; the check in the app is
   the other half of the same idea.
2. **Tell the device when to come back.** The second argument of `show` is `next_wake_seconds`: "I will need you again in about this many seconds",
   and the device may sleep that long. When there is nothing to draw, call `hint` on the screen's `node.sleep` capability instead:

   ```lua
   local res = s:show(scene, interval)       -- scene accepted, and the device may sleep for `interval` seconds
   local h = c:hint(wait)                    -- nothing to draw: only say when to come back
   ```

A device that sleeps deeply (`spec.deep = true` on its `node.sleep`) is not reachable between wake-ups, so it drives the cycle: when it wakes it publishes
`woke` on `node.sleep`, and the app answers with either a new picture or a `hint`. The Hub does not keep commands for a sleeping device; a `show` sent
while it sleeps fails with `offline`. [`examples/photo-example`](../../examples/photo-example/main.lua) handles both kinds of screen; this is its core (comments shortened):

```lua
local sleeps = weave.need("sleep") or {}               -- optional: node.sleep of every device that has it
...
c:on("woke", function()
  local due = changed_at[s.node] == nil or (weave.now() - changed_at[s.node]) >= interval
  local wait = interval
  if due then
    if change(s) then changed_at[s.node] = weave.now() end
  else
    wait = math.max(60, math.floor(interval - (weave.now() - changed_at[s.node])))
  end
  if not due or not current[s.node] or changed_at[s.node] ~= weave.now() then
    local h = c:hint(wait)                  -- nothing was drawn: tell the node when to come back
    if not h.ok then weave.log("node " .. s.node .. " refused the sleep hint: " .. tostring(h.error)) end
  end
end)
```

Screens that are not asleep between rounds (simulated ones, wired ones) are driven by a timer instead (`weave.sleep(interval)` in a loop). The platform may
shorten `next_wake_seconds`, for example at the edge of a screen schedule, so do not use it to calculate your own interval. The wake-up sequence, the
numbers (the 20 seconds a device waits for an answer, back-off, offline marker) and how to look at a sleeping device are in
[../reference/sleep-cycle.md](../reference/sleep-cycle.md); battery behavior is in [../reference/battery.md](../reference/battery.md).

When the Hub is told that one screen shows several apps at different times of day (`weave deploy schedule`, see [deploy-an-app.md](deploy-an-app.md)), `show` from an
app that is not the current page returns `{ ok = true, held = true }`: the platform keeps the picture and redraws the last one when that page comes
back. That is not an error, so do not retry it.

## Test it

An app can have unit tests in its own repository, in `tests/`:

```
weave app test room-temp                # runs the tests of <workspace>/room-temp/tests/ with unittest
weave app test room-temp -v             # everything after the app name goes to unittest (-k name, -v ...)
```

The tests run with the platform on the import path, so you can use the platform's end-to-end environment, `tests.support_env.Env`: a Hub, simulated
screens and host services, and your app, all on a **virtual clock**. This is a complete test of the first app of this guide:

```python
import asyncio
import os
import unittest
from pathlib import Path

from tests.support_env import EPAPER, Env

APP = Path(os.environ["EDGEWEAVE_APP_DIR"])      # set by `weave app test`: the app's folder


class RoomTempTests(unittest.TestCase):
    def test_it_draws_a_placeholder_and_then_follows_the_thermometer(self):
        async def go():
            async with Env(boards=[EPAPER], app_dir=APP) as env:
                self.assertEqual(env.app_errors(), [])
                self.assertEqual(len(env.shows()), 1)            # the first picture: "--"
                await env.nodes["screen0"].inject("temp", 21.5)
                await env.settle()
                self.assertEqual(len(env.shows()), 2)            # a new reading, a new picture
                self.assertIn("21.5", env.texts(env.shows()[-1]))
        asyncio.run(asyncio.wait_for(go(), 60))


if __name__ == "__main__":
    unittest.main()
```

For logic that depends on time (polling, back-off, a forced redraw every two hours) do not wait for real: `await env.tick(seconds)` advances the
clocks of the app and the simulated devices together, and the sleeps and timers of the app fire in order. `tests/test_photo_example.py` in the platform
repository is a larger example. Use fake data from `fixtures/` in tests instead of calling a real source, and keep real output (which can contain account
details) out of the repository.

## Install it on a device

When the app looks right on simulated devices, commit it and install that version on a physical device:

```
git -C <workspace>/room-temp add -A && git -C <workspace>/room-temp commit -m "Show the temperature"
weave deploy check room-temp --to <device>
weave deploy room-temp --to <device>
```

The check is made before anything is installed (does the device fit, is the screen free, does the app need a new kind of permission, does this version
pass a simulated run on a device of the same model), and a rejected install says which option would allow it. After the install the Hub waits for the device to draw its
first picture and reads it back; **that read-back, not the message "install succeeded", is the proof.** An app is not firmware: installing is
a matter of seconds, takes no flashing and no reboot, and **roll back** (`weave deploy rollback room-temp`) returns to the previous version. All of
it, including the Live Hub, updates and screen schedules, is in [deploy-an-app.md](deploy-an-app.md).

If you add a new kind of data source (a sensor, a service), do not make the app run commands or open connections: define a capability for it and provide it from a
plugin ([write-a-plugin.md](write-a-plugin.md)). To make the platform support a new board, see [add-a-device.md](add-a-device.md).

## Let an agent write it: vibe mode

Everything above can be done by an AI agent in the workbench. In [vibe mode](vibe-mode.md) you describe the app in a sentence, look at two or
three designs it draws with `weave mock`, pick one, and the agent writes `app.toml` and `main.lua`, runs the app on simulated devices, reads the
screens back and fixes what is rejected. Each round that ends is a version (a commit) of the app's repository. The agent works inside the same rules as this guide, and it is
confined by tools to the app's folder and to a few `weave` commands. The rules it reads are in
[`.agents/skills/weave-app/SKILL.md`](../../.agents/skills/weave-app/SKILL.md); the principles behind them are in
[../design/agent-workflow.md](../design/agent-workflow.md).

## Habits that save time

| Habit | Why |
| --- | --- |
| No board names, no pixel sizes in `main.lua`; read `.spec` and use `weave.layout` | The same app then runs on every screen, including ones that do not exist yet. |
| Check `res.ok` after every call and log `res.error` | A rejected scene or an offline device is normal, not an exception; the log is how you find out. |
| Redraw only when the content changed | Power on a battery device; a flicker-free e-paper. |
| Optional needs for anything non-essential (`raster.text`, a second sensor) | The app still runs, with a simpler look, where they are missing. |
| Put tunable values in `[settings]` | They can be changed after install without a new version. |
| Look at the picture read back (`weave shot`), not only at exit codes | Exit code 0 means no error, not that the screen is right. |
| Say what was not verified: simulated devices do not show e-paper ghosting, real refresh times, power use or the real connection | A result from a simulated device is never a result from hardware. |

## Where to go next

- [../architecture.md](../architecture.md): how the Hub, the capability pool, the apps and the devices fit together.
- [../capability-contract.md](../../deps/edgeweave-sdk/docs/capability-contract.md): every capability, its data points, methods and permissions.
- [../reference/cli.md](../reference/cli.md): every `weave` command.
- [workbench.md](workbench.md), [vibe-mode.md](vibe-mode.md), [deploy-an-app.md](deploy-an-app.md), [write-a-plugin.md](write-a-plugin.md), [add-a-device.md](add-a-device.md).
