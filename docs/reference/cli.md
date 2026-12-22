# The `weave` command line

`bin/weave` is the one entry point of the EdgeWeave platform for people and for coding agents. Every command prints a short summary,
writes the full output to `out/logs/` (in the platform repository) and exits with a code a script can test.

```
bin/weave --help                 # the command list
bin/weave <command> --help       # options of one command
bin/weave <command> <verb> --help
```

Words in the output follow the [glossary](glossary.md).

`weave --version` says which platform this is: the git commit of the checkout (`-dirty` when files were changed since), the SDK commit it is pinned to and the contract version; "unknown" when git cannot tell.
There is no version number yet. The Live Hub keeps the answer of its start in `hub.json` (`platform`), because the checkout may have been updated since.

## Conventions

**`--json`.** Every command accepts `--json` (before or after the command name). The output is then one JSON document instead of a summary, for agents
and scripts. It always has `"ok"` (true or false) and, for most commands, `"log"` (the path of the full output); a refused command prints
`{"ok": false, "error": "..."}`.

**Exit codes.**

| Code | Meaning |
| --- | --- |
| `0` | Done, and the check (if any) passed |
| `1` | The command ran but the result is a failure: a check did not pass, a scene was rejected, no Hub is running, the Hub refused |
| `2` | Bad usage or bad input: unknown name, missing argument, a file that cannot be read |
| `130` | Stopped with Ctrl-C |

Two commands pass on the exit code of something else: `weave app test` returns the unit-test result, `weave vibe check` returns `0` only when
every screen was read back and judged good.

**Which Hub.** Commands that talk to a running Hub (`pool`, `press`, `set`, `shot`, `sim`, `ble-bridge`, `vibe`, `image --node`, `ui`) find it through a
connection file, `out/hub.json` by default. A Hub started in the foreground (`weave hub`, `weave app run`, `weave demo`) writes it and removes it when it
stops. Point at another Hub with `--hub-file PATH`, or set `WEAVE_HUB_FILE`. The **Live** Hub keeps its file in its state folder
(`<state-dir>/hub.json`); `weave deploy` and `weave device list|show|...` read it from there (`--state-dir`, or `EDGEWEAVE_STATE_DIR`), so for those
you do not need `--hub-file`. Everything else about the Live Hub is in [production Hub](production-hub.md).

**Language.** Output is English unless `EDGEWEAVE_LANG` (or `LC_ALL`, `LC_MESSAGES`, `LANG`) says `zh-TW`.

## Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `EDGEWEAVE_LANG` | every command | `en` or `zh-TW`. Falls back to `LC_ALL`, `LC_MESSAGES`, `LANG`, then English. |
| `EDGEWEAVE_CONFIG` | every command | Path of the settings file (default `~/.config/edgeweave/edgeweave.toml`). See [configuration](configuration.md). |
| `EDGEWEAVE_PLUGINS` | every command | Plugin folders, separated by `:`; replaces `plugins` in the settings file; empty means none. |
| `EDGEWEAVE_WORKSPACE` | apps, ui, hub | Folder that holds your apps (default `~/.local/share/edgeweave/apps`). |
| `EDGEWEAVE_BOARDS_DIR` | board, sim, ui | Folder of your own models (default `~/.local/share/edgeweave/boards`). |
| `EDGEWEAVE_HA_ENV` | host services | Home Assistant credentials file (default `<secrets_dir>/ha.env`). |
| `EDGEWEAVE_STATE_DIR` | hub `--production`, deploy, device | State folder of the Live Hub (default `~/.local/state/edgeweave`). `--state-dir` wins. |
| `WEAVE_HUB_FILE` | every command that connects to a Hub | Default for `--hub-file`. |
| `EDGEWEAVE_HOST_ACTIONS_CONFIG` | host services | The host's action catalogue ([host actions](host-actions.md)). |
| `EDGEWEAVE_HA_CONFIG` | host services | Home Assistant settings file (default `~/.config/edgeweave/ha.toml`). |
| `EDGEWEAVE_PHOTOS_DIR` | host services | Photo folder of `photo.library` (default `~/Pictures/edgeweave-frame/`). |
| `EDGEWEAVE_PHOTO_WEB_PROVIDER`, `EDGEWEAVE_PHOTO_WEB_DIR` | host services | Web photo source (default `commons`) and its cache folder. |
| `EDGEWEAVE_WASH_WINDOW` | hub | The nightly full-refresh window for partial-refresh e-paper screens: `HH:MM-HH:MM` (default `03:00-05:00`, Hub's local time) or `off`. See [sleep cycle](sleep-cycle.md). |
| `EDGEWEAVE_NODE_NAME`, `EDGEWEAVE_NODE_KEY`, `EDGEWEAVE_NODE_KEYS` | hub `--listen-lan` | Device names and keys for LAN devices, read from the secrets file. See [auth](auth.md). |
| `EDGEWEAVE_DEVICE_BUILD` | `weave device build\|flash\|ota` | Folder that replaces the board pack's `build/` (the image is `<folder>/<board>/fw/idf-<board>/`). For tests and scratch builds. |
| `EDGEWEAVE_WIFI_SSID`, `EDGEWEAVE_WIFI_PASSWORD`, `EDGEWEAVE_HUB_HOST`, `EDGEWEAVE_HUB_PORT`, `EDGEWEAVE_IDF_DIR`, `EDGEWEAVE_FW_VERSION` | `weave device build` | Values baked into a firmware build and the ESP-IDF location; see [add a device](../guides/add-a-device.md). |

Set by the platform for what it starts, not by you: `EDGEWEAVE_ROOT` and `EDGEWEAVE_APP_DIR` (inside `weave app test`), `WEAVE_VIBE_APP`,
`WEAVE_VIBE_OUT` and `WEAVE_VIBE_REPLY` (inside the workbench's vibe agent).

## Try things

None of these needs hardware.

### `weave demo`

Runs a complete scripted session in one command: a Hub, two simulated boards, host services and an app; reads every screen back, saves PNGs
and a trace. The quickest check that the install works.

| Option | Meaning |
| --- | --- |
| `--out DIR` | Output folder (default `out`) |
| `--board ID_OR_PATH` | Add one more simulated board (repeatable) |
| `--app DIR` | Run another app instead of `examples/comfort` (it is started, waited for, and every screen read back) |
| `--no-host` | Leave out host services, to see how an app copes without `raster.text` |
| `--photos FOLDER` | Photo folder for host services (for the photo frame example) |

```
bin/weave demo --app examples/photo-example --photos ~/Pictures
```

Exit code `1` when a screen was rejected or the script reported a problem.

### `weave ui`

The web workbench: devices and their screens, apps, debugging, the model library, and vibe mode. With no Hub running it starts a **simulated** Hub of
its own (two simulated boards, host services and the `comfort` app); with a Hub running it attaches to that one. See
[the workbench](../guides/workbench.md).

| Option | Meaning |
| --- | --- |
| `--host HOST`, `--port PORT` | Address to listen on (default `127.0.0.1`, any free port). There is no login; do not put it on an open network. |
| `--allow-host NAME` | Also accept being opened by this name (repeatable) |
| `--state-dir DIR` | Where the Hub it starts itself keeps its state (default: `ui-state` next to the connection file) |
| `--no-vibe` | Do not offer vibe mode |

```
bin/weave ui --port 8770
bin/weave --hub-file ~/.local/state/edgeweave/hub.json ui      # attach to the Live Hub
```

### `weave hub`, `weave sim`, `weave app run`

Build the same thing `weave ui` does, piece by piece, in separate terminals.

```
bin/weave hub --app examples/comfort           # terminal 1: a simulated Hub, with an app (Ctrl-C stops it)
bin/weave sim waveshare-esp32-s3-epaper-1.54g  # terminal 2: one simulated device (id or .toml path of a model)
bin/weave pool                                 # terminal 3: what the Hub sees
```

`weave hub` options: `--app DIR` (repeatable), `--trace FILE` (default `out/trace.jsonl`), `--port PORT` (default: any free port),
`--listen-lan ADDRESS:PORT` (also accept HMAC-authenticated LAN devices; never `0.0.0.0`; keys from `--secrets FILE`; see [auth](auth.md)).
`weave hub --production` is the **Live** Hub; it adds `--state-dir DIR` and `--workspace DIR` and is described in [production Hub](production-hub.md).
`weave app run DIR` is `weave hub --app DIR`.

`weave sim MODEL` options: `--name NAME` (default: the model id), `--sandbox` (answer everything from fake data, never touch the host: for demos and
acceptance runs), `--fixture KIND=FILE` (let a plugin's capability answer from a file).

### `weave service`

`weave service MODEL` runs a **host service** of this computer in the foreground: a model with `chip = "host"`, such as `host-services` (text pictures, photos,
Home Assistant, the computer's state and actions). It joins the running Hub like a device, but it is not one and there is nothing on it to press. The
options are those of `weave sim` above. A device model is refused.

### `weave pool`

Prints the **capability pool** of the running Hub: every device and what it offers. `--demo` runs the demo script first.

### `weave press`, `weave set`

Make a *simulated* device do something. `press DEVICE BUTTON` clicks a button (by capability id or label); `set DEVICE CAP VALUE` injects a sensor value
(a number) or a touch event (JSON).

```
bin/weave press epaper boot
bin/weave set epaper temp 23.5
bin/weave set c6 touch '{"kind":"tap","x":40,"y":80}'
```

### `weave shot`

Reads a device's screen back from the device itself (`display.scene.snapshot`) and saves it as a PNG, together with the evidence that it really came
from that device: device id, boot id, checksum. Exits `1` when the identity or the checksum does not match.

```
bin/weave shot epaper -o out/epaper.png
```

`--cap CAP` picks the screen when a device has several.

### `weave show`

Shows a scene file (JSON, the same format `weave mock` reads) on a device's screen through the running Hub (`display.scene.show`).

```
bin/weave show aipassport-1 scene.json --preview out/aipassport-1.png
```

**Host rendering.** A screen that draws only images declares no font tiers and a `max_image_bytes` (the AI Passport recovery node: its ESP32-C3 has no
room for the renderer's framebuffer). For such a screen the host draws the scene with the same renderer the simulator uses, as if the screen had every font
tier, and sends image elements: the box around everything that is not the background, with the fewest bits per pixel that hold the colors used, or, when
that is too big, the box in strips of rows (at most `max_elements`) with the bits each strip needs. The device pastes them onto its panel band by band.
Together they must fit in `max_image_bytes`, the device's whole frame budget: a scene that needs more is refused before anything is sent (draw less, or
use two colors: one bit per pixel). The Hub does the same for apps, on the Hub or on a device: `weave.need("display.scene")` offers such a screen with
every font tier, and the app draws as on any other screen; a refused picture comes back as `{ok = false, error = "too_big: ..."}`. In `weave show`,
`--host-render` forces host rendering for any screen,
`--no-host-render` sends the scene as it is; `--preview PNG` saves the host's drawing, to compare with a picture read back from the device.

### `weave mock`

Design check without a Hub: validate a **scene file** (JSON) against the screen specification of a model and draw it. The output is a preview, not
evidence from a device.

```
bin/weave mock waveshare-esp32-s3-epaper-1.54g scene.json -o out/preview.png
```

In the scene file a mask element may carry `bits_hex` or `bits_b64`, or `raster_text` (with `px`) to have text rendered for you. A scene that breaks a
rule prints which element and which rule, and exits `1`.

## Apps

An app is a folder with `app.toml` and `main.lua` that is its own git repository in your workspace
(see [configuration](configuration.md#the-workspace)).

### `weave app new NAME`

Creates `<workspace>/<NAME>/` from the template, makes it a git repository and commits it with your own git identity. Never overwrites an existing
folder. `--dry-run` only lists what would be created.

### `weave app test APP [unittest args]`

Runs the unit tests in the app's own `tests/` folder with the platform on the import path and the loaded plugins available. `APP` is a name (workspace
first, then `examples/`) or a folder. Everything after it goes to `unittest`. The exit code is the test run's.

```
bin/weave app test photo-frame -k web -v
```

### `weave app pack APP --to ROOT [--rev REV]`

Writes the package of an app to `ROOT/apps/<id>/`: its files and `app.cbor`, the compiled manifest the device reads (see [apps on the device](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-apps.md)).
`ROOT` is the SD card's folder (or any storage root); the device loads what it finds there at boot. `--rev` is the version id recorded in the manifest (default: the app repository's HEAD commit).
An app id longer than 27 characters, more than 16 files or more than 1 MB is refused.

```
bin/weave app pack examples/metalio-brief --to /run/media/me/SDCARD
```

### `weave app install|remove|rollback APP --device DEVICE`, `weave app on --device DEVICE`

For a device that keeps apps itself (the Metalio PDA): the live Hub packs the app, pushes it to the device's SD card (or internal storage), and reads the list back
([apps on the device](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-apps.md); the Hub side is `hub.apps`). `install` is also the update; `--version` picks a commit, `--target sd|internal` the storage
(default `sd`; without the card the internal storage is used and the answer says so), `--perm net=auto` (also `notify`, `control`; `auto`, `ask` or `deny`) chooses a permission now,
`--confirm net` leaves one at the default (the device asks on first use). An app that uses a permission class nobody has answered is not installed until it is chosen or confirmed.
`rollback` goes back to the version the device kept (`.prev`); `remove` takes the app and its data off; `on` lists what the device reports. They need `weave hub --production`
and a device that is connected. Not `weave deploy`: that runs the app on the Hub.

### `weave app run DIR`

See above: a Hub with that one app, in the foreground.

### `weave deploy`

Installs apps on the **Live** Hub and manages them there. The first word is an app name (install) or one of the verbs below. See
[deploy an app](../guides/deploy-an-app.md) for the whole procedure.

| Command | What it does |
| --- | --- |
| `weave deploy APP --to DEVICE [--to ...]` | Install the latest version (or `--version COMMIT`) on exactly these devices. Runs the simulated check first, installs, waits up to `--wait` seconds (default 15; `0` = do not wait) for the first picture and reads it back. |
| `weave deploy check APP [--to ...]` | Everything that would be checked, without installing. `--no-sim` skips the simulated check; `--recheck` repeats it. |
| `weave deploy status [APP] [--readback]` | What runs where. `--readback` reads the online screens back as evidence. |
| `weave deploy rollback APP [--version COMMIT]` | Go back to the previous (or a recently installed) version. |
| `weave deploy stop APP [--to DEVICE]`, `retry APP` | Stop an app, with `--to` only on those devices (the others keep running it; none left = stopped) (devices keep their last picture) / start the current version again after a fault or a stop. |
| `weave deploy remove APP [--to DEVICE ...] [--delete-data]` | Take an app off these devices (no `--to`: all of them). Without a device left its install record, kept versions and pictures go; the devices keep their last picture and are free for another app, or to be removed. `--delete-data` also deletes what the app stored. Refused while the app is a page of a screen schedule. |
| `weave deploy devices` | The devices the Live Hub knows: kind, online or not, which app uses them. |
| `weave deploy versions APP [--limit N]` | Installable versions and recently installed ones. |
| `weave deploy set APP KEY=VALUE ... [--reset KEY]` | Override an app's settings without a new version. |
| `weave deploy device-kind DEVICE KIND` | Register what kind of device it is (`fw-host`, `device`, `unknown`). |
| `weave deploy schedule DEVICE/CAPABILITY` | Change app by time of day on one screen: `--slot HH:MM-HH:MM=PAGE,PAGE` (repeatable; the slots must cover 24 hours; page `freeze` stops refreshing), `--prev-key`, `--next-key`, `--page-sound on\|off`; no `--slot` shows the schedule; `--clear [--keep APP]` goes back to one app. |

Other options: `--replace` (take over a screen another app uses), `--confirm CLASS` (agree to a permission class that needs your yes: a new one, or one whose
mode is `ask`: `read`, `control`, `network`, ...), `--set KEY=VALUE` (override a setting while installing), `--state-dir DIR`.

```
bin/weave deploy check photo-frame --to e1002-1
bin/weave deploy photo-frame --to e1002-1 --confirm control
bin/weave deploy rollback photo-frame
```

Exit `1` when a check fails or the Live Hub refuses (the reasons are printed); `1` also when no Live Hub is running.

### `weave launch`

Manages the apps of a **launcher** device: one that has its own launcher and offers it on the local network. The Live Hub talks to it (`hub.launcher`), so a Live Hub has to run. Every verb needs `--launcher URL`, the launcher's address.

| Verb | What it does |
| --- | --- |
| `list` | The apps on the launcher (`*` = the active one) and the free space |
| `install --file URL --size BYTES --sha256 HEX [--name N] [--version V] [--source S]` | Install an app; `--file` is an address the device itself can download from |
| `switch --id ID` | Start this app |
| `remove --id ID` | Take this app off the launcher |

```
bin/weave launch list --launcher http://192.0.2.10
```

Exit `1` when the launcher or the Hub refuses (the code and the reason are printed).

### `weave vibe`

For the coding agent that vibe mode runs inside the workbench (see [vibe mode](../guides/vibe-mode.md)); you rarely type these yourself.

| Verb | What it does |
| --- | --- |
| `check [--app NAME] [--no-restart] [--timeout S]` | Restart the app, read every screen back, list rejected scenes and errors. Exit `0` = passed. |
| `designs --option TITLE DESCRIPTION IMAGES [--question TEXT]` | Hand in two or three design drafts and wait for the user to choose. |
| `choice QUESTION --option TEXT ...` | Offer clickable options when a request is ambiguous. |
| `needs WHAT [--why TEXT]` | Record something the platform cannot do yet, as a to-do. |
| `status [--app NAME]` | Where this app's current round stands. |
| `title NAME` | Set the app's display name. |

## Devices

### `weave device`

Everything about physical devices: firmware work and "my devices". Its firmware verbs change with the firmware work, so run `weave device --help` and `weave device <verb> --help` for the
current options. What it offers today:

| Verb | What it does |
| --- | --- |
| `build` | Build the firmware (ESP-IDF) |
| `wake` | Wake a device over the cable and wait until it is online on the Hub |
| `ota` | Firmware over-the-air announcements and status |
| `log` | Read a device's remote log through the Hub (`sys.log`) |
| `debug DEVICE on\|off\|status` | Turn Debug Mode of a device on or off, or show it |
| `timeline` | Lay a device's comings and goings out as a timeline from the Hub's trace file |
| `health` | Stability over a period: reboots, reasons, the log before the latest abnormal reboot |
| `ops` | The operations record: what the command line and the workbench did to a device |
| `diagnose` | Collect everything known about a device into one folder, with a one-sentence conclusion |
| `fw` | Ask a device which firmware it runs (`sys.firmware.status`) |
| `usb ACTION` | Use a device through its USB cable: screenshots, keys, touches, log, apps, settings, restart, sleep (Debug Mode opened on the device) |
| `reboot` | Restart a device through the Hub and prove that it really rebooted |
| `rescue` | Tell a device to go back to the factory rescue image |
| `doctor` | Check the build environment (IDF version, toolchain, serial permissions, secrets file) |
| `ports` | List serial ports |
| `backup`, `flash`, `restore` | Back up the whole flash, flash firmware (needs a verified backup), restore from a backup |
| `list`, `show` | My devices: name, model, state, battery, firmware, installed apps / one device |
| `rename`, `remove`, `undo-remove` | Change the name people see / remove an offline device with no app (undoable for 30 days) / bring it back |
| `ble DEVICE [ADDRESS]` | Record the Bluetooth address the [BLE bridge](ble-bridge.md) reaches a device at (no address: the bridge stops serving it) |
| `add` | Add a device in three steps: choose a model, connect it (already connected, network pairing or USB), check that it answers. See [add a device](../guides/add-a-device.md). |

`weave device ota publish [--elf FILE]` keeps the build's ELF (symbol file) with the announcement when its sha256 matches the image (it looks next to the image by itself; `--from-github` takes a `.elf` asset of the release), and prints one line saying whether it did and why not; the announcement goes out either way.
`weave device ota status` adds, for a version the device rolled back from, one plain sentence about why it failed to boot and the keys of the crash records behind it (`--json`: the whole evidence, `nodes[].evidence`).
See [firmware](../design/deploy-and-ota.md#firmware) for how the ELF is kept, decoded and tied to the failure, and the `addr2line` setting in [configuration](configuration.md).

`weave device health DEVICE [--since TIME] [--json]` reads the Hub's trace file and the abnormal-reboot records in the state folder (nothing else, and it does not connect to the Hub or the device).
`--since` is a local time or an age (`3h`, `90m`, `2d`; default `24h`). It prints, in this order: how many check-ins the period holds, the power section (last battery reading, drain per hour on battery,
how the time was spent), the interaction latency, then reboots (counted from the boot number, with their reasons), uptime and the log before the latest abnormal reboot.

For the latest abnormal reboot it also prints a one-sentence conclusion (when the crash record is the evidence of a rolled-back update: "<version> failed to boot: ..."; otherwise "crash: ...") and, when the Hub could decode the crash, the function, file and line of each address (`last_abnormal.decoded` in `--json`); when it could not, the reason is printed instead.

The interaction latency section appears only when the firmware reported it (see [power record](sleep-cycle.md#power-record-and-interaction-latency)). It adds the `lat` of every check-in in the period and
shows one row for each kind of interaction: the count, then for each phase `p50/p90/max` in milliseconds. A percentile is the upper edge of the histogram bucket that holds it, never more than the
longest sample, so read it as "no more than"; the third number is the real maximum. A dash means the phase has no samples. Example:

```
metalio-1: 11-20 10:00:00 to 11-20 12:59:59, 2 check-ins
Interaction latency (ms; each cell is p50/p90/max; p50 and p90 are the upper edge of a histogram bucket, so read them as "no more than"):
  kind    count  input→drawn    drawn→refresh starts  refresh starts→ends
  tap        42  50/100/130     50/50/790             800/800/1100
  key         5  100/3600/3600  70/70/70              800/870/870
  swipe       2  40/40/40       50/400/400            800/850/850
  unlock      1  20/20/20       40/40/40              900/900/900
```

`--json` prints the same data under `lat`: a list of `{"kind", "count", "phases": {"draw"|"queue"|"epd": {"p50", "p90", "max"}}}`, kinds and phases in the contract's order.

`weave device debug DEVICE on|off|status [--minutes N] [--wait S]` switches **Debug Mode** (`sys.debug`): while it is on the device does not go into deep sleep, logs more, and keeps the log of its key moments for the Hub to
fetch (`weave device log DEVICE --session` prints what the Hub has stored). On battery it switches itself off after `--minutes` (default 30, at most 240) or when the battery is low; with external power the time does not run.
`--wait S` waits up to that many seconds for a sleeping device to appear.

`weave device reboot DEVICE [--wait S] [--json]` asks the device to restart (`sys.firmware.restart`), waits for it to come back (default 120 seconds) and compares its boot count and the identity of its log buffer with the ones from
before. Those are the evidence, not the new boot id, which every connection gets. Exit `0` = it rebooted (`proof` in `--json` says what shows it), `1` = it is not connected, cannot be restarted through the Hub, refused, did not
come back in time or is still the same boot, `2` = no such device. `--wait 0` only sends the request and claims nothing.

`weave device ops DEVICE [--limit N] [--json]` lists the latest calls (default 50) with which the command line or the workbench changed something on the device: time, tool, method, arguments, result. The Live Hub writes the record
(`<state>/nodes/<device>/ops.jsonl`); the command only reads the file, so it also works for an offline or removed device. Of the arguments it has the names and a few harmless values; a value that is not shown appears as `name=…`.
What apps do, and calls that only read, are not in it. Exit `2` = no such device.

`weave device diagnose DEVICE [--since TIME] [--out DIR] [--json]` writes a bundle to look at or hand on: `summary.md` (its first line is the conclusion), timeline, stability, errors, the last crash, stored trial and debug logs, the part of
the Hub's trace about the device, the end of the operations record, and, when the device is connected, its log and its screens. It goes to `<state>/nodes/<device>/diagnose/<time>-manual/`, or to `--out DIR`, which has to be new or empty.
It only reads: nothing on the device is changed, and Debug Mode is not turned on. For a device that is offline it uses what the Hub has stored, and says what is missing. It waits at most 45 seconds for the device.
Known secrets and anything that looks like one are replaced by `[redacted]`; **pictures of the screens are not checked**, so look at them before you pass the bundle on.
The conclusion comes from fixed rules, not from a model. Exit `0` = the bundle was written, whatever it says; `2` = no such device, or the folder is in use.

### `weave device usb`

`weave device usb [--port PORT] ACTION` uses a device **through its USB cable**, without a Hub or a network. A person opens Debug Mode **on the device** first (Metalio: Settings, `省電`, `打開除錯模式`; the mark at the top of the screen
then says that USB can control it); opened from the Hub it is the log only, and the cable does not answer. The device ends it by itself on battery, and `off` ends it at once. `--port` is needed only when several devices are connected.
What a device allows, and that passwords, keys and tokens are never readable, is in the SDK's [usb-debug.md](../../deps/edgeweave-sdk/docs/design/usb-debug.md).

| Action | What it does |
|---|---|
| `status` | which device, its firmware, the app in front, locked or not, how long Debug Mode lasts |
| `shot [-o FILE]` | the picture on the screen as PNG, checked against its hash |
| `key KEY [--how click\|long\|down\|up]`, `tap X Y`, `swipe X1 Y1 X2 Y2 [--ms N]` | press and touch; the answer says when the device is locked |
| `log [-f] [-n LINES]` | the last lines; `-f` keeps printing the console |
| `apps`, `launch APP`, `stop` | list, open, close. `launch` fails with the reason when the app ended at once |
| `install FOLDER [--target sd\|internal] [--permission CLASS=auto\|ask\|deny]`, `remove APP`, `rollback APP` | an app from its folder; what is installed is read back from the device |
| `settings [APP]`, `set KEY VALUE [--app APP]` | system settings or those of an app; a text setting reads `***` |
| `lock`, `unlock`, `sleep SECONDS` | `sleep` (10 to 3600) lets the device sleep as on battery; the cable does not answer until it is over |
| `reboot [--wait S]`, `off` | restart and wait until it is back (the evidence is the device's uptime); close Debug Mode |
| `call KIND METHOD [JSON]` | any other call on the device's list |

Exit `0` = done, `1` = refused, not answering or no port; every action takes `--json`. Flashing is `weave device flash` over the same cable; one program at a time can have the port.

### `weave ble-bridge [DEVICE]`

Host-side Bluetooth bridge: connects BorrowLink GATT devices to the Hub and forwards frames; it runs no session
itself. With a Bluetooth address (paired first) it serves that one device; without it, it serves every device of the Hub's list that has an address
(`weave device ble`) and keeps running. `--forever` reconnects when the link drops; `--scan-seconds N` bounds the wait for the advertisement; `--hub-addr HOST:PORT` selects the Hub's
LAN listener; `--write-mode request|command` chooses write-with-response (default) or write-without-response. See [BLE bridge](ble-bridge.md).

## Models

### `weave board`

The model library: built-in models (the simulated and host boards), board packs' models, plugin models and your own (in `boards_dir`). See [board profile](../../deps/edgeweave-sdk/docs/reference/board-profile.md).

| Verb | What it does |
| --- | --- |
| `list` | Every model with its origin, draft or verified, and fields still to confirm |
| `validate FILE` | What is wrong with a model file; exit `1` when it is not valid |
| `import SOURCE [--id ID] [--force] [--trust-status]` | Import a `.toml` file or an `http(s)` link as a **draft** |
| `verify ID` | Mark one of your models verified (nothing may be left to confirm) |
| `generate [ITEMS...] [--name N] [--file F] [--id ID] [--keep-work]` | Draft a model with AI from a board name, links and your own documents; saved as a draft |

```
bin/weave board validate my-board.toml
bin/weave board import https://example.org/boards/my-board.toml
```

## Assets

### `weave fetch URL -o <app>/assets/NAME`

Downloads a picture (SVG, PNG, JPEG, WebP; at most 2 MB, `http` or `https`, no internal addresses, redirects checked) into the app's `assets/` folder and
notes the source in `SOURCES.md`.

### `weave icon IMAGE [-o PREVIEW.png]`

Shrinks a picture from an app's `assets/` to 16x16, 1 bit, and prints the line an app can embed: `name = "<64 hex>",`. `-o` also saves an enlarged
before/after.

### `weave image FILE`

Turns a photo into an `image` element for a given screen: scale, crop, and dither with the panel's real colours. Choose the screen specification with one of:
`--node DEVICE` (from the running Hub), `--board MODEL` (a model id or file, no Hub needed) or `--palette white,black,...` with `--size WxH` (and
`--panel-rgb white=#f5f5f0,...` for measured colours). It writes a scene JSON (`-o`, default `out/image.json`) that `weave mock` takes as it is, and a
preview PNG (`--preview`).

| Option | Meaning |
| --- | --- |
| `--fit cover\|contain` | Fill and crop (default), or fit the whole picture on white |
| `--dither photo\|fs\|none` | Photo mode (default: more contrast, Atkinson diffusion, nearest colour in Lab), Floyd-Steinberg, or none |
| `--cap CAP` | Which screen, when a device or model has several |

```
bin/weave image holiday.jpg --board seeed-reterminal-e1002 -o out/frame.json --preview out/frame.png
bin/weave mock seeed-reterminal-e1002 out/frame.json -o out/check.png
```

## Setup and diagnostics

### `weave config`

Shows every setting, its value in effect and where the value comes from (settings file, environment variable, default).
`weave config set KEY VALUE...` writes one setting to `edgeweave.toml` and keeps the rest of the file; `weave config unset KEY` removes it. The keys
(`plugins`, `boards`, `workspace`, `boards_dir`, `secrets_dir`, `secrets`, `ha_secrets`, `permissions`, `clean_deny`) are described in [configuration](configuration.md).

```
bin/weave config set workspace ~/src/my-apps
bin/weave config set plugins ~/src/acme-edgeweave ~/src/other-plugin
```

An unknown key or an unreadable settings file exits `2`.

### `weave plugins`

Lists the loaded plugins (with their capability kinds and models), the plugins that were **refused** and why, and every app source (the workspace, `examples/`, and those plugins add) with its name and how many apps it has.
See [write a plugin](../guides/write-a-plugin.md).

### `weave doctor`

Checks the environment: which platform this is (as `weave --version`), Python version, Pillow, a C compiler, `make`, a CJK font, the vendored Lua and BorrowLink sources, the built libraries, whether the
generated contract files are current, and the optional Bluetooth packages. Each line says what to do about a gap; exit `1` when something required is
missing.

## See also

[Configuration](configuration.md), [deploy an app](../guides/deploy-an-app.md), [the workbench](../guides/workbench.md),
[the capability contract](../../deps/edgeweave-sdk/docs/capability-contract.md), [glossary](glossary.md).
