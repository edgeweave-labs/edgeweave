---
name: weave-app
description: Use when writing, changing or verifying an EdgeWeave app (an app.toml plus main.lua in the workspace, or an example under examples/), including the agent that runs inside the workbench's vibe mode. Work in three steps - confirm the design, verify on simulated devices, then (when hardware exists) on a real device - and go only through bin/weave.
---

# Writing an EdgeWeave app

An app is written against **capabilities**, never against one board. The same app has to run, unchanged, on an e-paper board, on a colour
LCD board, on any future board and in the simulator. Background: [`docs/architecture.md`](../../../docs/architecture.md),
[`docs/capability-contract.md`](../../../deps/edgeweave-sdk/docs/capability-contract.md), words in [`docs/reference/glossary.md`](../../../docs/reference/glossary.md).

- Every operation goes through `bin/weave`, the single entry point. Its output is a short summary; the full output is in `out/logs/`; add `--json` for machine-readable output.
- Never read a long log whole. Search it by keyword (for example `grep app_error out/trace.jsonl`).
- The API of the Lua runtime is generated from the contract: read `build/gen/api.md` (made by `make gen`; `bin/weave demo` and `make test` also make it), do not write from memory.
  Examples to copy from: `examples/comfort/`, `examples/photo-example/` (read only).
- Adding a capability, changing the contract or changing scene rules is not app work. Do not work around them inside an app; read `AGENTS.md` first.

## Vibe mode (the workbench's "say one sentence, get an app")

You are in this mode when your prompt names an app folder (`<name>/`) and the target devices, and the environment variable `WEAVE_VIBE_APP` is set.
The user says what they want and looks only at the result. Writing the code, running the simulation, looking at the pictures and fixing
mistakes are your job, and you finish only when you have looked at the screens read back from the devices and they are right.
Reply to the user in the language they wrote in. Guide: [`docs/guides/vibe-mode.md`](../../../docs/guides/vibe-mode.md).

**What you may do** (enforced by tools, not a courtesy; the guard is `vibe/guard.py`):

- Write only inside your own app folder `<name>/` in the workspace. It is its own git repository: never touch `.git/` or `.vibe/` (the workbench commits).
- Run only these `bin/weave` subcommands, one command per call: `mock`, `shot`, `press`, `set`, `pool`, `doctor`, `vibe`, `icon` (and `fetch`, only when the internet switch in `config/vibe.toml` is on).
  No chaining, no redirects, no `$` and no backticks, no `--hub-file` (the simulated field is already set for you in the environment).
- Output images (`-o`) go only to `out/vibe/<name>/` or `<name>/`.
- Do not touch platform files (`hub/`, `contract/`, `scene/`, `workbench/` ...), do not use the network, do not use git.
- Find files with Glob and Grep, read them with Read. `ls`, `cat`, `&&`, `;` are blocked. When something is blocked, do it the allowed way instead of looking for a side door; what cannot be done is handled under "What the platform cannot do" below.
- Icons: convert a real image from the app's `assets/` with `bin/weave icon <name>/assets/<file>.svg [-o out/vibe/<name>/preview.png]`. It prints one line `name = "<64 hex>",` (a 16x16 bitmap). Do not draw icons by hand.

The simulated field is already running: use `press`, `set`, `shot` and `pool` directly. `<name>/app.toml` and `main.lua` already hold a template (or the existing app).

### The loop

**1. Decide whether a design check is needed.**
- A clear small change (colour, font size, text, spacing, title): skip it and go to step 3.
- The look is not decided yet (a new feature, a big layout change, an ambiguity): do the design check first and **write no app code before it is confirmed**.

**2. Design check (draw pictures).**
1. Read the target-device line of the prompt (node names, sizes, colours, refresh behaviour of each screen), the `boards/*.toml` of those models, and the "Scene" section of `build/gen/api.md`.
2. Think of 2-3 different designs (different layout or emphasis, not only a different colour). For each design and each kind of screen write a scene JSON into `<name>/design/`, then
   `bin/weave mock <model-id> <name>/design/a-epaper.json -o out/vibe/<name>/a-epaper.png`. Non-ASCII text uses the `raster_text` shortcut (see "1. Design check" below). A scene that is rejected is fixed until it passes; no picture, no hand-in.
3. Look at every PNG with Read and throw out the obviously bad ones yourself (clipped text, crowded, colours outside that screen's palette).
4. Hand them in:
   `bin/weave vibe designs --option "Name" "One-line description" out/vibe/<name>/a-epaper.png,out/vibe/<name>/a-c6.png --option "Name two" "Description" ...`
   Each `--option` takes three things: title, description, image files (several images of one design separated by commas, one per kind of screen). Give a new app a plain display name once: `name` in `app.toml`.
5. **Your round ends with the hand-in** (one sentence of reply, no more code). The user picks or types, and the choice arrives in the same conversation.
- When the doubt is about what the user wants and not about the look, ask with `bin/weave vibe choice "Question" --option "Choice one" --option "Choice two"` (clickable options; never ask the user to type) and end the round the same way.

**3. Write.**
- `app.toml`: **`id` must equal the folder name (do not change it)**; `name` is the title people see (at most 40 characters) and `summary` one plain sentence that says what the app does, both in the user's language, no technical words (another language: `[i18n.<language>]` with the same two); `tags`; each capability needed goes in `[needs.<name>]` (screens with `count = "all"`).
  Add the optional `raster.text` for non-ASCII text and the optional `host.status` for the date and time (see "Dates and times").
- `main.lua`: follow "Rules that bite most often" below and the examples. **Lay out with `weave.layout`, and check that the screen has room before you put numbers, text or colours into the scene it returns.**
- A layout function returns a plain Lua table (`{background=..., elements={...}}`) that you may edit: change an element's `color` (only names in that screen's `spec.palette`; check first) or add an element (for example one more `text`).
  A numeric `value` of `big_number` is formatted with one decimal (12 becomes "12.0"); pass a string (`tostring(math.floor(n))`) for an integer. For a small extra line use `footer` or add a `text` element.
- Write the whole app, then verify it. Do not stop half way.

**4. Verify in simulation (look yourself, fix yourself).**
1. Run `bin/weave vibe check`. It restarts your app, waits until it has drawn, reads the picture back **live from every screen node**, saves PNGs (the paths are printed), and lists rejected scenes and app errors. Exit code 0 means the workbench judged it passed.
2. **Read every PNG named in the output** and compare it with what the user asked for: are the expected words there, are the colours right, is anything clipped, crowded or empty. Exit code 0 only means nothing was rejected and nothing raised an error; it does not mean the picture is right.
3. A rejected scene comes with an outline picture (a red box marks the failing element) and "which element, which rule". Fix what it says; do not guess.
4. Interactive apps (buttons, touch, sensor values): `bin/weave press <device> <button>` or `bin/weave set <device> <capability-id> <value>`, then `bin/weave vibe check --no-restart` to read back again and see that the picture changed as expected.
5. Repeat until it passes and the picture is right. When the same problem has resisted three attempts, stop and tell the user where you are stuck instead of forcing it.
- **The workbench reads the screens back once more after you finish and decides by itself** (it does not trust "done"). A failure is handed back to you to fix (at most twice, `max_fix_attempts`). So always run `vibe check` and look at the pictures before you finish.

**5. Report**: one or two plain sentences: what you made, what the screen looks like, what could be adjusted. No code and no command output.

### What the platform cannot do

When an app needs something the platform does not have (sound output, a sensor, a new layout function, a new capability): first make sure it is really missing (`bin/weave pool` for the pool, `build/gen/api.md` for the contract). Then run
`bin/weave vibe needs "what the platform must support first, in one sentence" --why "why it cannot be done today"`, tell the user in a sentence or two (cannot be done, why, what the platform needs first) and end the round.
Do not change any file to pretend it works.

## Writing the app (all modes)

### 1. Design check: pictures before code

Until someone has confirmed what the screen looks like, **do not write the app**. (An explicit small request such as a colour or a margin can go straight to code.)

1. For every kind of screen to support, write a scene JSON by hand (format: "Scene" in `build/gen/api.md`; the bits of a mask go in `bits_hex` or `bits_b64`).
2. Validate it against the model's real screen spec and render it. Model ids are in `boards/*.toml`:

```
bin/weave mock waveshare-esp32-s3-epaper-1.54g scene.json -o out/design-epaper.png
bin/weave mock waveshare-esp32-c6-touch-lcd-1.83 scene.json -o out/design-c6.png
```

- For non-ASCII text (CJK, accented letters) use the `raster_text` shortcut instead of computing a mask: `{"kind":"mask","raster_text":"Usage","px":16,"x":4,"y":4,"color":"black"}`
  (`px` is the glyph height; use `"right": <right edge x>` instead of `x` to right-align). Plain `text` elements may contain only ASCII 0x20-0x7E.
- A scene that does not fit the spec is rejected as a whole and the output says **which element and which rule** (for example `element #1: glyph_missing`); exit code 1, no picture.
- `mock` is a design preview: it did not go through a Hub and was not read back from a node, so it is **not acceptance evidence**.

### 2. Write the app and verify it on simulated devices

```
bin/weave app new <name>             # creates <name>/ in the workspace from the template and makes it a git repository of its own
                                     # (workspace: see `bin/weave config`; refuses to overwrite; --dry-run lists what would be created)
bin/weave app test <name>            # runs the unittests in tests/ of that app's repository (extra arguments go to unittest)
```

Rules (details in `build/gen/api.md`):

- Do not put a board id or a width or height number in `main.lua`. Sizes, palette and font sizes are read from `.spec`; lay out with `weave.layout`.
- Screen count, size and palette are never hard-coded: read them from the `.spec` of each object `weave.need("screen")` returns. E-paper has few colours (white, black, red, yellow), colour LCDs have more; the same app must draw on both. Do not use node names (`epaper`, `c6`) in `main.lua` either.
- Each capability needed goes in `app.toml` under `[needs.<name>]`: `kind`, `count` (`one` or `all`), `optional`, `where`. A missing optional capability makes `weave.need()` return `nil`: test for it.
- Always check `res.ok` after a call. A rejection (scene outside the spec, device offline, missing permission) puts the reason in `res.error`; write it with `weave.log`.
- Text elements are ASCII only. Anything else comes from the optional `raster.text` capability as a mask (fall back to English when it is absent) and goes into a `mask` element.
- Elements and masks have limits (`spec.max_elements`, `spec.max_mask_bytes`); beyond them the whole scene is rejected. `weave.layout` keeps within them for you.
- A "one row per item" screen uses `weave.layout.bar_list` or `notice`, not hand-computed coordinates: they pick font size and colour from the screen and shrink when there are many rows.
- Large screens (800x480 and similar) have full-page layouts: `weave.layout.photo_full`, `photo_sidebar`, `card_grid`, `hero_list`, `bar_panel`, `today` (each has a `*_capacity`; usage and limits are in the header of `runtime/lua/layout_panels.lua`).
  The app passes strings and the layout chooses the glyph height: `local render = weave.layout.renderer(weave.need("text"))` and put `render` into the options; without `raster.text` it falls back to ASCII.
  The app passes the time as a string; the layout never reads a clock. Get a photo area's size from `weave.layout.photo_area` before asking `photo.library` for a picture.
- Pictures (photos, large images) use an `image` element, not a 1 bpp mask built by hand. Only a screen whose `spec.max_image_bytes` has a value accepts it: say so in `app.toml` (`where = { max_image_bytes = { min = 1 } }` on the screen need, as `examples/photo-example` does) so that the store and the install see it; do not skip screens in Lua. Pixels are indices into `spec.palette` (`bpp` 1, 2 or 4), so a photo must first be converted to that screen's palette:
  the app asks `photo.library` (`photos:next(w, h, palette, panel_rgb, "cover", "fs")`, see `examples/photo-example`); for a design, `bin/weave image <file> --node <device>` (or `--board <model>`) writes a scene JSON for `weave mock`.
  The app never touches the file system; the photo folder is a host-side setting (`EDGEWEAVE_PHOTOS_DIR`). Web photos: `photos:next(..., "cover", "fs", source, query)` with `source = "web"` (Wikimedia Commons; empty `query` means featured landscapes) or omitted/`"local"`;
  when the network fails the host falls back to local (the result's `source` and `note` say so); write the result's `credit` into the app log and do not draw it on the screen. Let a setting (`source`, `web_query`) choose, default local.
- Weather: `ha.entity` has the read-only method `forecast` (`ha:forecast("weather.xxx", "daily")` returns `days` with `datetime`, `condition`, `temperature`, `templow`, `precipitation`, plus `now` and `utc_offset_minutes`). Turn it into strings with `weave.forecast` (`runtime/lua/forecast.lua`: day, date, weekday, high/low, rain, condition text, low battery).
  Slow-refresh screens such as the 7.3 inch e-paper should show the forecast only, not a clock or the current temperature.
- Sleeping and e-paper screens: do not `show` when the content did not change (every refresh costs power). Every round still tells the device when to come back, with `node.sleep` `hint(seconds)` or the second argument of `show(scene, seconds)`. Full-page e-paper refresh takes 15-20 s: do not update a clock every minute; update on the hour or show only the date.
  Rules of the sleep cycle: [`docs/reference/sleep-cycle.md`](../../../docs/reference/sleep-cycle.md).
- Settings of the app go in `[settings]` of `app.toml` (the top level may have `interval_minutes`) and are read with `weave.settings`. `app.toml` may have `version = "1.3"` (a label for people, 1-24 characters; the workbench shows it as the app's version).
- Options a user may change on the device's settings page are declared (`[settings.<key>]`, only four `kind`s; the system draws the settings page, an app never builds its own; the single definition of the rules is `hub/settingsdecl.py`):

  ```toml
  [settings.sort]                       # choice: pick one of 2-6 large options
  kind = "choice"
  label = "Sort"                        # name on the settings page (default: the key)
  options = ["Due date", "Added order"]
  default = "Due date"
  [settings.sound]                      # toggle: on / off
  kind = "toggle"
  default = true
  [settings.every]                      # number: integer, min and max are required (adjusted with - / +)
  kind = "number"
  min = 5
  max = 60
  step = 5
  unit = "min"
  default = 30
  [settings.title]                      # text: the device has no keyboard, so the page only shows it; change it from the host or phone
  kind = "text"
  max_len = 32
  default = ""
  ```

  Values are still read with `weave.settings.<key>`. When they change while the app runs, `weave.on_settings(function(settings) ... end)` receives the whole new set (`weave.settings` is already replaced in place).
  `weave deploy set <app> key=value` and the device's settings page use the same validation (a choice must be one of the options, a number within range, text no longer than `max_len`). The old plain `key = value` form is unchanged and does not appear on the settings page.
  An app declares at most 8 options; keep them coarse. A home-screen widget is declared separately with `[widget]`; "show on home: no / small tile / full row" is handled by the system on the same page.
- The sandbox has only `weave`, `string`, `table`, `math`, `coroutine`; no `io` or `os`. `print` is `weave.log`. `require "ui.keys"` loads `ui/keys.lua` of the app's own folder (only its own `.lua` files, same sandbox, loaded once).
- When `main.lua` ends and there is no `weave.every` or `on` callback left, the app ends and its state shows "stopped". An app that draws once and ends is legal; keep a callback if it must update on a timer or react to buttons.
- An app starts only when the capabilities it **needs** are in the pool (plus 0.6 s for devices that came online together). Binding is fixed at start, so an optional capability such as `raster.text` has to be online before the app.

One command for a whole check (the demo app `comfort`; for your own app use the manual steps below):

```
bin/weave demo                              # exit code 0; writes out/epaper.png, out/c6.png, out/trace.jsonl
bin/weave demo --board <model id or .toml>  # adds one more simulated board: the app must show without change or be refused clearly
bin/weave demo --no-host                    # without the host-services device (no raster.text): shows the fallback of the app
bin/weave demo --app <dir>                  # another app: only starts it, waits until it has drawn and reads back every screen
```

Your own app (three terminals, or background processes; keep at most one background process per job and stop them when you finish):

```
bin/weave app run <workspace>/<name>                          # foreground: starts a Hub and loads the app; Ctrl-C ends it
bin/weave sim waveshare-esp32-s3-epaper-1.54g --name epaper   # another terminal: simulated e-paper device
bin/weave sim waveshare-esp32-c6-touch-lcd-1.83 --name c6     # another terminal: simulated colour LCD device
bin/weave pool                                                # the capability pool: which devices, which capabilities, which specs
bin/weave set epaper temp 24.5                                # inject a sensor value (JSON events work for touch)
bin/weave press c6 boot                                       # press a button (down, up, click)
bin/weave shot c6 -o out/c6.png                               # read the screen back from the device into a PNG, with identity evidence
```

### Dates and times

The sandbox has no `os.time`; `weave.now()` is a monotonic clock (for "how long since"), not a date. The only source of **today's date** is the `read()` of the `host.status` capability, whose result carries `now` (epoch seconds) and `utc_offset_minutes`. In `app.toml`:

```toml
[needs.clock]
kind     = "host.status"
count    = "one"
```

and in `main.lua` (the civil-day arithmetic is general):

```lua
local clock = weave.need("clock")
local function days_from_civil(y, m, d)           -- days from 1970-01-01 to y-m-d (proleptic Gregorian)
  if m <= 2 then y = y - 1 end
  local era = (y >= 0 and y or y - 399) // 400
  local yoe = y - era * 400
  local doy = (153 * (m + (m > 2 and -3 or 9)) + 2) // 5 + d - 1
  local doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
  return era * 146097 + doe - 719468
end
local function today()                            -- days from 1970-01-01 to today in local time; nil when it cannot be read
  local r = clock:read()
  if not r.now then weave.log("cannot read the date") return nil end
  return (r.now + r.utc_offset_minutes * 60) // 86400
end
-- days until 2027-01-01: days_from_civil(2027, 1, 1) - today()
```

Keep the target date in `[settings]` of `app.toml` (for example `target_date = "2027-01-01"`, read with `weave.settings.target_date`), not in the code. The date changes, so recompute on a timer with `weave.every(60, fn)` and **do not `show` when the content is unchanged** (an e-paper refresh costs power).
In the simulated field `host.status` returns fixed fake numbers, except `now`, which is the real present time.

### Time-dependent logic (polling, back-off, forced redraw): use the virtual clock, do not really wait

`weave app run` runs in real time; it is only good for looking at "this one" picture. To verify a 15-minute poll, a 30-minute back-off or a 2-hour forced redraw, use the test environment:
`AppHost(hub, folder, virtual_clock=True)` starts `weave-rt --virtual-clock`, and only `host.advance(seconds)` moves time forward. `weave.sleep`, `weave.every` and `weave.now` of the app follow it, and every sleep that falls due on the way wakes at its own moment.
Data sources and the `node.sleep` timing must use the same fake clock (`SimNode(..., clock=)`; a plugin's data source too). Full examples: `tests/support_env.py` (`Env.tick(seconds)`) and `tests/test_photo_example.py`.
Modules loaded with `require` run in this environment as well, so time rules are verified by such end-to-end tests, not by unit tests of single functions.

### Data sources and fake data

An app never runs commands or reaches the network by itself. New data becomes a capability (the platform's example: `photo.library`, core in `hostnode/photos.py`, contract in `contract/capabilities.toml`; your own capabilities belong in a plugin, see [`docs/guides/write-a-plugin.md`](../../../docs/guides/write-a-plugin.md)).

- Tests use fake data in `<app>/fixtures/`; a unit test never calls a real external program.
- To look by hand: `bin/weave service host-services --name host` (photo folder, Home Assistant and host actions read the host's real settings; add `--sandbox` to answer everything with fake data, or `--fixture kind=file` to give a plugin capability fake data).
- Real data may contain account details: put real output only under `/var/tmp`, never commit it; an `@` in a picture or log means something leaked.
- Acceptance pictures: read them back with `weave shot` and keep them under the app's own `shots/`.

### What to look at for acceptance

- **The picture**: on every size, no clipped text, no overlap, colours inside that screen's palette (e-paper: only white, black, red, yellow).
- **The trace** (`out/trace.jsonl`, one JSON per line): `bind` shows who was bound; the `result` of `rpc_reply` shows whether the screen accepted the scene; `app_error` and `app_log` show what the app reported. `grep '"app_error"' out/trace.jsonl` must print nothing.
- **Evidence**: `bin/weave shot <device> --json` returns `node_id`, `boot_id` and the pixel `sha256`. `boot_id` differs on every boot, and it must match the boot id in `bin/weave pool`; only then it is "the live result of this boot". Cached state, "sent ok" and "reconnected" are not acceptance.

### When the app is on a screen schedule (`weave deploy schedule`, [`docs/guides/deploy-an-app.md`](../../../docs/guides/deploy-an-app.md))

An app is not rewritten for a schedule, but know this:

- **When it is not the current page, `show` returns `{ ok = true, held = true }`**: the platform holds it back, does not send it to the device, and it is not an error. Compute your picture as usual and remember that you drew it; when your page comes up the platform redraws your last `show`. Do not retry on `held`, and do not change your "do not redraw when unchanged" logic because of it.
- **The two page-turning keys are borrowed by the platform** (only while a slot has two or more pages; by default the LEFT and RIGHT keys the model declares), so you do not receive their events; other keys reach you only while you are the current page. An app that uses keys finds them by label (`spec.label`), never by a hard-coded key.
- **`next_wake_seconds` may be shortened by the platform** (never beyond the next slot boundary), so do not infer your own interval from it. A deep-sleeping screen is still driven by "woke": answering with `show` or `hint` on wake is fine, and the `hint` of a page that is not on screen is replaced by your last `show`.
- **Freeze slots** (`--slot 01:00-07:00=freeze`): no app may show (your `show` and `hint` return `held`), and the platform lets a sleeping device sleep until the slot ends. You need to do nothing.
- **The page-turn beep** is played by the platform on the device's `audio.tone` (`--page-sound on|off`); the app must not beep for page turns.
- Only apps driven by "woke" can draw on a deep-sleeping screen. A timer-driven app (for example `photo-example`) gets `offline` from `show` on a sleeping screen; this limit existed before schedules.

## Verifying on a real device

Simulation is not hardware. **A simulated result must never be reported as a real-device result.** What only hardware can show: real input, display quality (e-paper ghosting, refresh time), power use and the connection. Verify a real device with the live-evidence rules in
[`weave-device`](../weave-device/SKILL.md), and when you hand in work that was only simulated, say so: "verified on simulated devices only; not verified on hardware: real input, display effect, power, connectivity".

## When something goes wrong

| Symptom | Look first at |
| --- | --- |
| app fails to start, `bind_failed` | `bin/weave pool`: are the needed capabilities in the pool; are `kind` and `where` in `app.toml` right |
| the picture does not update | the `result.error` of that screen's `rpc_reply` in the trace (a rejected scene names the element and the rule) |
| a non-ASCII title turns into English | `raster.text` is not in the pool: the host-services device did not start, or this host has no CJK font (`bin/weave doctor`) |
| `weave-rt` is missing | `make` (or `make build/weave-rt`) |
| need the whole output | the last line of every command: the path of the full output under `out/logs/` |
