# The live Hub (`weave hub --production`)

The live Hub is the Hub that real devices use. It is separate from a Hub for trying things out (`weave hub` without `--production`):

- it runs **only apps that were installed on devices**, as one git commit each, never the files you are editing;
- it keeps its state **outside the repository**, in a state folder, and picks everything up again after a restart;
- there is no "restart on save".

The words follow the [glossary](glossary.md): a *live* Hub, apps *installed on devices*. The RPC and capability names
(`hub.deploy`, `weave deploy`) keep the older word.

Before a real device is involved, the **Linux build of the device firmware**
(`build/fw/edgeweave-node-host`) can stand in for it. It is not a physical device: wherever the platform shows a result, it says which kind of
device it came from, and a result from a host-built device never counts as a result from hardware.

## Start it

```
weave hub --production [--state-dir DIR] [--workspace DIR] [--port N] [--listen-lan ADDRESS:PORT] [--secrets FILE]
weave deploy <app> --to <device>                                         # install an app (see below)
```

| option | meaning |
| --- | --- |
| `--state-dir DIR` | State folder. Default: `$EDGEWEAVE_STATE_DIR`, else `~/.local/state/edgeweave`. One state folder can have only one live Hub (lock file). |
| `--workspace DIR` | Use another workspace of apps this time. Default: `workspace` in `edgeweave.toml` (see [configuration](configuration.md)). Plugins do not carry apps. |
| `--port N` | Local port. Default `0`: the Hub picks one and writes it to `hub.json`. |
| `--listen-lan ADDRESS:PORT` | Also accept devices on your network. Off by default, see below. |
| `--secrets FILE` | Secrets file for the network keys. Default `~/.config/edgeweave/secrets.env`. |

`weave deploy`, `weave device ...` and the other commands find the live Hub through `<state folder>/hub.json`; pass `--state-dir` (or set
`EDGEWEAVE_STATE_DIR`) when you do not use the default. To look at the Live Hub with the workbench, start the Live Hub first and run plain `weave ui` (it attaches by itself), or name the Live file: `weave --hub-file <state folder>/hub.json ui`. Attached to a
Hub for trying things out instead, the workbench disables "install on device" and says why.

### Where apps come from

Apps come from **app sources**. Two are built in:

1. **Your workspace** (`workspace` in `edgeweave.toml`): every app is its own git repository inside it, `app.toml` at the repository root.
2. **`examples/`** of this repository (the sample apps, which move with the platform's version).

A [plugin](../guides/write-a-plugin.md#app-sources) can add more sources after these. When several sources have an app with the same name, the first one
wins (workspace, examples, then the plugins'). The lists and `weave deploy status` show where each app comes from, and `weave plugins` lists the sources.
The **version of an app** is whatever its source calls one: a commit of its own repository for the workspace and `examples/`.

### Listening rules

- The Hub always listens on `127.0.0.1` (the port is in `hub.json`). Tools and the workbench use it with a random token.
- `--listen-lan` opens a **second** listener for physical devices. Only devices that pass the HMAC challenge-response of [auth](auth.md) are accepted. The same listener lends the Hub's network to a device that asks for it with BorrowLink's HTTP profile, with the device's own key as proof ([borrow-http](borrow-http.md)).
  The address must be a specific address of this computer: `0.0.0.0`, `::` and an empty string are refused. Without any device key the listener is
  not opened. Keys come from the secrets file and from `pairing.json` in the state folder (written when a device is added by network pairing).
- The Hub has no login of its own. Do not expose the local port, and keep the LAN address on a network you trust.

## The state folder

```
<state>/state.json            the only state file (atomic writes): deployments, nodes, schedules
<state>/hub.lock              single-instance lock (holds the process id)
<state>/hub.json              connection info of the running Hub: host, port, token, pid, mode, state_dir,
                              platform (which commit, SDK and contract version it runs, as they were when it started: `weave --version`)
                              (+ lan_host, lan_port when --listen-lan is on); mode 0600; removed on exit; only the Hub of this folder writes it (see "Who writes hub.json")
<state>/pairing.json          keys made by network pairing (mode 0600)
<state>/versions/<app>/<sha>/ installed versions: the app taken out of its git commit
                              (shots, design, fixtures, tests and .vibe are left out)
<state>/evidence/<app>/       pictures read back from devices (<short sha>-<device>.png)
<state>/checks/<key>.json     results of trying a version before its install (same version, same screen, same settings: not run again)
<state>/logs/trace-*.jsonl    trace of each run (kept for 7 days)
<state>/nodes/<device>/       per-device records (abnormal reboots: resets.jsonl, read by `weave device health`; one record per boot, keyed by the boot number plus the epoch of the device's log buffer, because the boot number restarts at 1 after a power loss;
                              logs of trial boots that never became valid: trials.jsonl and trials/<key>.log, referenced from resets.jsonl and from the firmware's `rejected` record)
                              the operations record: ops.jsonl, read by `weave device ops`: every call with which the command line or the workbench changed something on the device (time, tool, method,
                              names of the arguments and a few harmless values, result; never a key, a password or the content that was sent); over 256 KB the older half is dropped
                              diagnosis bundles: diagnose/<time>-manual/, one folder per `weave device diagnose`; they are not deleted by themselves (they go with the device when it is removed)
<state>/nodes-removed/        devices removed in the last 30 days, restorable
<state>/firmware/latest.json  the firmware announcement for OTA
<state>/nightwash.json        which screen had its nightly full refresh on which day
<state>/appdata/              the apps' own data
```

`state.json` contains:

- `deployments.<app>`: `version` (full sha), `targets` (device names), `state` (`active`, `stopped`, `faulted`), `fault`, `settings`
  (overrides), `approved_permissions`, `permissions` (the classes this version uses), `history` (the last installs, roll-backs and replacements, newest
  first), `evidence` (the last read-back per device), `last_update`, `sim_check`.
- `sims`: devices of a plugin that brings devices to try apps on; empty without one.
- `nodes.<device>`: `kind` (`fw-host` or `device`, once registered), `board`, `caps` (the last announcement, which lets the Hub judge a sleeping device),
  `contract_version` (what the device declared), `boot_id`, `last_seen`, `next_wake_at`, `hint_at`, `hint_seconds` (when a sleeping device is expected next).
- `schedules.<device>/<screen>`: screen schedules (`weave deploy schedule`).
- `device_apps.<device>`: the apps that live on the device itself (SD card or internal storage), written only from what the device reports (see below).

The Hub never waits for the disk while it serves devices ([`hub/storage.py`](../../hub/storage.py)): every file above that it writes while it runs is handed over to one thread that writes in the
order in which things happened (the trace has a thread of its own). A file is replaced as a whole and synced, so after a crash it is the old or the new version; several changes that wait
together become one write of the newest. What that means for a caller:

- An answer to a tool that changes something (install, rename, pair, schedule ...) is given when the change is on the disk. When the disk is slow only that answer is late; questions, devices and
  other tools are served meanwhile. When the change cannot be stored the answer is an error that says so.
- Evidence that a device keeps until the Hub has it (a crash, the log of a trial boot) is acknowledged only when it is on the disk.
- A failed write is the trace event `storage_error` (also in the workbench) and a line in the log of the service. The state file and the settings of apps are tried again with the next write.
- The settings of an app (`weave.store`), the operations record and the trace may lack the last moments after a power loss or a kill; nothing was promised for them. A Hub that is stopped writes everything first.

A damaged state file is **not** silently rebuilt, because that would make everything that is live disappear: the Hub stops with an error.
Back the file up, then fix it.

## Trace retention

Sizes were measured on a real device trace, not synthetic data.

- One check-in is about 2.5 KB per check-in.
- A device that checks in every 15 minutes makes 288 check-ins in 72 hours.
  For one device that is about 0.7 MB per 72 hours.
- The whole Hub measured about 7.2 MB per 27 hours, so the whole Hub is about 19 MB per 72 hours.
- Over the retention period that is about 45 MB per 7 days.

Traces are kept for 7 days (`TRACE_KEEP_S` in `hub/deploystate.py`), judged by file age (mtime).
Checking 72 hours back fits well inside that.

The old rule, `LOG_KEEP = 7`, came with the first production Hub backend (`hub.deploy`) as
"keep the last few" traces. The Hub writes one file per Hub start, so it counted Hub starts,
not time. No reason was recorded for 7. A Hub restarted every few hours kept only about a day
of traces, which broke checking 72 hours back. `TRACE_KEEP_S` replaced it.

## Versions

- A version is a git commit. By default the latest commit that touched the app is installed (for a workspace app that is its own repository's
  latest commit; for an example only commits touching `examples/<app>/` count). `--version` picks any commit.
- The Hub extracts it with `git archive`; your working tree and index are not touched. Uncommitted changes in the working tree are reported as
  "they will not be installed".
- The last 5 installed versions of each app are kept. Going back to the previous version does not try it again.
- If a version folder in the state folder disappears, the Hub extracts it from git again at start. If the commit is gone too, the app is marked faulted with
  the reason.

## Checks before an install

`weave deploy check <app> --to <device>` (`weave deploy <app> ...` runs the same checks first):

1. The version exists, `app.toml` is valid, its `id` equals the folder name, and the Hub's contract version is not lower than the app's `requires_contract` (when it is, that is the reason given, with both numbers).
2. **Does the device fit.** Each device reports `fits` and `reasons`. Every required `count = "all"` need (a screen, for example) must be provided by the
   device itself, and at least one need must be something it can supply. A `count = "one"` need (usage, a thermometer) prefers this device and borrows from
   another device in the capability pool when it has none.
3. **Required capabilities exist.** A required `count = "one"` need that nothing in the live Hub provides blocks the install.
   A need for the system of the device itself (`ui.chrome`, `sys.app`: kinds the contract marks `local`) is met only by a target that has a system layer (it declares `sys.install` or `sys.app`). Such an app
   runs on the device, not as a process of the Hub, so this kind of install ends with `on_device` and names the command for it: `weave app install <app> --device <device>`.
4. **Exclusive use.** The "control output" capabilities of a device (screen, LED, speaker, sleep control) belong to one app at a time. If another app uses
   one, the answer lists `conflicts` (who is using it); `--replace` takes it over (the other app loses this device, and is stopped when it has no
   devices left). Reading capabilities are shared, and so is every capability of a service of this computer, whatever its permission class is. A faulted app still holds its capabilities (its picture is still on the screen); a stopped app does not.
5. **Permission classes** (`read`, `control`, `capture`, `network`, ...). The first install lists and records the classes used; a later version that uses one more
   gets `needs_confirm` and needs `--confirm <class>`. A class whose mode is `ask` (the `permissions` setting, see [configuration](configuration.md#permission-classes)) is in `needs_confirm` on the first install too,
   until it is in the app's `approved_permissions`.
6. **Trying it first.** With a plugin that brings devices to try apps on, the version runs there before the install; an `app_error`, an abnormal exit or a rejected picture blocks
   it, and the same version, spec and settings reuse the old result (`--recheck` forces a new run). Without one, `sim_check.state` is `skipped` with the reason.

## After an install

- Each app runs as its own process. After **3 errors in a row** (a runtime error, or a rejected picture; one good picture resets the count), an error
  while loading, or a killed process, the Hub stops it, marks it `faulted` and leaves the last good picture on the device. It **never restarts
  itself**; a person runs `weave deploy retry`.
- **Sleeping devices.** If the device is asleep at install time the app is `waiting_wake` (the status shows the expected wake time from the last sleep
  hint, or "wake time not known yet"). When the device wakes (`woke`) and the app draws its first picture, the app is `running` and the expected next
  wake follows `next_wake_seconds`. The link is shown as `sleeping`, `overdue` (past the expected time) or `lost` (more than twice the expected
  time). A target that appears later (for example one that just woke) is bound again. See [sleep cycle](sleep-cycle.md).
- **Evidence.** After the first picture the Hub reads the screen back from the device (`display.scene.snapshot`): device id, `boot_id`, the pixel
  sha256 (checked against the capability pool), saved as a PNG. For a sleeping device the Hub asks it to stay awake a few seconds on its first wake
  (`node.sleep.hold`, 30 s) so it can read back; when that is not possible the status says `readback: unavailable` and why.
  `weave deploy status --readback` reads back the screens that are online right now. A screen whose declaration does not list `snapshot` is never asked
  for it: its evidence is `readback: unavailable` with `reason_code` `no_snapshot`.
  A device that sleeps is also read back on **every later wake-up** in which its app sent a picture the device accepted: right after the
  picture is accepted, while the device is still awake, the Hub reads the screen once and replaces the evidence (same PNG name, new time; the status
  shows "screen read back (N ago)"). This read does not hold the device (it sleeps on its own time), is tried once and within a few seconds, and is
  skipped without an error when it cannot be done. With a screen schedule only the app whose page is on the screen is credited; an app whose show was
  held back by the schedule writes no new picture.
- **Settings.** `weave deploy set <app> key=value` overrides a setting that exists in this version, with the same type. It creates no new version, and
  the override survives a version change. In the workbench the same is the Settings section of the app's installed-state panel. `status` describes each
  app's `settings`: `defaults`, `overrides`, `effective` and `decls` (the declarations). A text setting whose name ends in a word such as `token` or
  `password` is masked in the trace and in everything the workbench sends to a browser.

## The RPC interface

The Hub's `hub.deploy` capability (in [`contract/capabilities.toml`](../../deps/edgeweave-sdk/contract/capabilities.toml)): the RPC target `to` is the Hub, `cap` is `deploy`.

| method | does |
| --- | --- |
| `nodes` | every device the live Hub knows (asleep or offline too), their kind, wake times and who uses which capability |
| `versions` | installable versions of an app; each has `same_content` (the content to install equals what is live, e.g. a new commit made by "go back to this version") |
| `check` | the checks above, installs nothing |
| `deploy`, `rollback`, `stop`, `retry`, `set_settings` | install, go back, stop (`nodes`: only on those devices), restart, override settings |
| `remove` | take an app off some or all of its devices; with none left the install record, the kept versions and the read-back pictures are deleted, the app's stored data only with `delete_data = true`. A stopped app still counts as installed: its device can be removed from "my devices" only after this |
| `register_node` | mark a device as `fw-host`, `device` or `unknown` ; a label only, so screens and evidence tell a physical device from a stand-in |
| `status`, `evidence` | live state; the last read-back picture of an app on a device (PNG, base64) |
| `schedule_get`, `schedule_set`, `schedule_clear` | screen schedules: time slots, each with one or more app pages and keys to change page |

`weave deploy` and the workbench's "install on device" call the same methods. A refusal is not an RPC error: it is `ok = false` with a `code`
(`no_such_app`, `scheduled`, `data_in_use`, `bad_version`, `blocked`, `conflict`, `needs_confirm`, `sim_failed`, `no_previous`, `not_deployed`, `bad_settings`, `bad_node`),
a `message` and `reasons`. Permissions: everything except `nodes`, `versions`, `check`, `status`, `evidence` and `schedule_get` passes the "control output"
check point.

## The permission checkpoint

Every RPC and every subscription passes one function (`Hub.permission_error`; the decision is `Policy.decide` in `hub/perms.py`), by the permission class of the capability and the class's mode
([setting](configuration.md#permission-classes)). In mode `auto` everybody passes, in mode `deny` nobody. In mode `ask` it depends on who asks, and that is decided by how the connection came to be, never
by the name or anything else a peer says about itself:

| Who | How the Hub knows | In mode `ask` |
| --- | --- | --- |
| The owner's tool (command line, workbench) | it connected on the local listener with the Hub's token and has never declared a capability on that connection | allowed: the owner is the one acting |
| The Hub itself (reading a picture back, screen schedules, firmware) | an endpoint inside the Hub | allowed |
| An app that runs on the Hub | an endpoint inside the Hub; its approvals are attached to the installed copy the Hub started, not to the app's id | allowed when its install approved the class, else `ask: ...` with the command |
| An app on a device | the request names the app the device has bound (`hub.bind`) | the owner's answer on the device is the yes, for the classes a device asks about (`control`, `network`, `overlay`, `mic`); the other classes are refused |
| A device, a provider or a simulated device for itself | anything else, also a device that declares nothing but came in with its key | refused: nobody can approve a device, so set the class to `auto` |

A method that is the owner's own decision (`owner_decision` in the contract) is a second question at the same point, whatever the mode: only the first row passes, and an app on a device when
`owner_apps` names it and the device proved its key on this connection ([setting](configuration.md#apps-that-may-decide-for-you)). The refusal is `denied: ...`; its `perm` event has the mode `owner_only`.
The device is known by its key, not by its name: `<state>/owner_devices.json` (`hub/ownerdevices.py`, mode 0600) holds an id of the key that the first device proved under each named name. Another key under that
name is refused with the mode `other_key`, and `owner_device_other` is in the trace when it connects. A record that cannot be read opens nothing.

An app that `owner_apps` names is known by its device and id, so what stands under that id is guarded too: a call to that device which would replace the app (`sys.install` `begin`, `remove`, `rollback`
with its id) or the firmware under it (`sys.firmware` `begin`, `rescue`) passes only for the first two rows, whatever the mode. The refusal is `denied: ...`, the mode of its `perm` event `named_app`.
Apps the owner did not name, and other devices, are installed and updated as before; the Hub's own installer (`hub.apps`, the store on a device) goes on updating the named app from the owner's sources.

The per-app answer of a device app is checked on top in every mode. `hub.bind` itself works in mode `ask`, because it is how those answers reach the Hub; everything the app then uses is checked by itself.
Why a device or an app cannot pose as the owner's tool: a physical device comes in through the network listener, which takes a device key and never the token; an app has no connection of its own, its
process only has a pipe to the Hub. The token is new at every start and stands in `hub.json` (mode 0600). A program that runs under your account and reads that file **is** you for the Hub; the modes do not
protect against it.

A device app never gets `ask: ...` because of the Hub's mode: the device would open its question page, and the answer there could not change it. It gets `denied: ...`.

## Apps on devices (`hub.apps`)

`hub.apps` (`hub/appinstall.py`; the live Hub mounts it) is the Hub's side of the apps that live on a device that runs apps itself. The command line is `weave app install|remove|rollback|on`.

- `catalog`: the apps of all the Hub's app sources (workspace, `examples/`, a plugin's source) that this device can take, each with its name, version,
  the permission classes it uses and `state` (`none`, `installed`, `update`). Apps whose needs no one can provide for this device are left out, and so are
  apps whose `requires_contract` is above the Hub's contract version or the one this device declared (none declared: 0; `nodes.<device>.contract_version` keeps the last one); `install` says which of the two is too old;
  the device's built-in apps are not offered. Sorted with `update` first, then by name; each row also has `at` (when that version was made) and `bytes` (the package size).
  Whether a device can take an app is the one rule of `hub/deployplan.py` (`verdict`), the same answer the workbench's check and the launch (`hub.bind`) give: `where` conditions are honoured, and the
  system layer's kinds count as provided only when asked for without a condition. When the device has reported its free room (`sys.status.storage`, if it declares `sys.status` to the Hub), each row has
  `room` (`sd` and `internal`: `ok` and `free_kb`) and an app that only lacks room is listed with `fits = false` and the reason; without a report nobody is refused for room and the device's check in
  `sys.install.begin` stays the last word.
  `offset` and `limit` return one page, `total` is the length of the whole list, so a small device asks page by page.
- `install` (also the update), `remove`, `rollback`: push through the device's `sys.install` and read the list back; they succeed only when the device
  reports the new state. The device must be online. A device that sleeps is not woken for an install.
- `installed`: ask the device what it has and record it.
- `progress`, `cancel`: while an `install` is waiting for its answer, `progress` says which app is on which step (`prepare`, `download` with the bytes sent of the total, `check`, `swap`) and `cancel`
  stops it before the commit (the device keeps what it had). One install runs at a time on a device: a second one answers `busy`. The record of a running push is in memory only, for the length of the push.
- The record, `device_apps.<device>`: `apps.<id>` with `version`, `rev` (the version id that was pushed), `store` (`sd` or `internal`), `prev` (a previous
  version can be rolled back to), `source` (`hub` when the Hub pushed that revision, `device` for anything else, such as an app copied to the card by hand), `at`;
  `builtin` (the ids of the device's own apps); `approved` (the permission classes the owner has answered for each app); `sd` (the card was there at the last read).
  It is rewritten from every read-back; an app that is gone from the device is gone from the record. For an offline device the replies say `stale`.

## Apps on devices that use the Hub (`hub.bind`)

`hub.bind` (`hub/devbind.py`; every Hub that has the control interface mounts it) is for the system layer of a device: `bind` binds the needs of the app that starts on the device with the rule of
`hub/binding.py` (the node's own providers first), refuses the launch (`unbound`) when the one rule of `hub/deployplan.py` (`verdict`) says the app does not fit this device, and records the app and the permissions the device reported; `release` forgets it. The Hub lends `hub.apps` to such apps (an extension marked `bindable`).
The per-app permission check is `DeviceBinder.check`; the trace has `app_bound`, `app_released` and a `perm` event with the subject `app:<id>@<device>`.

## My devices (`hub.devices`)

`hub.devices` (`hub/devices.py`; the live Hub mounts it) has the methods `list`, `rename`, `remove`, `restore`, `pair` and `unpair`. The workbench's
Devices page and `weave device list|show|rename|remove|undo-remove|add` call them. It has no registry of its own; it uses the per-device
records of `state.json`.

- `list`: every device the Hub knows (asleep and offline too): id, the renamed label, model, kind, online / asleep (next wake) / offline, last battery,
  firmware version (asked from `sys.firmware.status` while online, then remembered), apps installed on it (`app_version` is the `version` of
  `app.toml`, or null; `deployed_at` is when it was installed), whether it can be removed and why not; plus the recently removed devices that can still be
  restored.
  `refused` is null, or what the Hub refused of the device's declaration (`hub/refusals.py`): `what` (`device`: the whole declaration; `caps`: single capabilities, listed in `caps` with `id`, `kind`,
  `reason` and their own `update`), `declared` (its contract version, 0 when it declared none, null when it cannot be read), `sdk_version`, `hub` (the Hub's contract version), `reason`, `at`, and `update`, the side that has
  to be updated: `device` (declared < Hub's: a firmware update), `hub` (declared > Hub's: update this Hub), `mistake` (equal: a mistake in the firmware),
  `kind` (equal, but the kind of the capability is not in this Hub's contract: it needs a newer Hub, or the plugin that defines the kind is not loaded; for the whole record only when every refused
  capability is such a one). The Hub accepts nothing more because of it. A
  device that was never accepted has a row too (`added = false`, not removable, `why_not = ["refused"]`). Only a peer that has authenticated leaves a record (the name its key proves, or a declaration
  with the Hub's token); it is kept in memory for at most 64 devices and goes when the device next connects properly or is removed. `weave device list|show` and the Devices page show it.
- `rename`: changes only the name people see (1 to 40 characters, not equal to another device's name or id; empty = restore). The device's own
  id never changes, because bindings, schedules and install records use it.
- `remove`: moves the device's records (announcement, last seen, sleep hint, stability records in `<state>/nodes/<id>/`) to `removed_nodes` in
  the state file and to `<state>/nodes-removed/<id>/`, **kept for 30 days**. `restore` puts everything back (if the device reconnects meanwhile,
  the two are merged and what the device says now wins). After 30 days it is really deleted (checked at start, in `list` and on each removal). A
  device that is online, is an install target of an app, or has a screen schedule cannot be removed (`ok = false`, `code` = `online`, `in_use`
  or `scheduled`).
- `pair` / `unpair`: make (and withdraw, before the device has connected) the HMAC key of a device that will connect over the network; the key
  is shown once and kept in `pairing.json`. See [add a device](../guides/add-a-device.md).
- Replies carry a stable `code` (`no_such_device`, `bad_name`, `name_taken`, `not_removed`, ...) and an English `message`; the workbench and the command line
  translate the `code` into plain words in the current language.
- Permissions: `list` is read-only, the others pass the "control output" check point. `pair`, `unpair`, `remove` and `restore` say which devices there are, so they are for the owner's own tools only
  (command line, workbench), whatever the mode: a device or an app gets `denied: ...`, and its `perm` event has the mode `owners_tool`.

## Launcher devices (`hub.launcher`)

`hub.launcher` (`hub/launcher.py`; declared in `plugins/__init__.py`, mounted by the live Hub) manages the apps of a device that keeps several and starts
one of them (its board declares `sys.launcher`). The Hub is only a client of the launcher's JSON API on your network: every call names the launcher's address
(`launcher`, an `http://` or `https://` URL), and the Hub stores neither the address nor the list. `weave launch` and the workbench's "Launcher devices"
page call the same methods.

- `list`: `apps` (`id`, `name`, `version`, `size`, `source`), `active` (the id of the app in use) and `free` (bytes).
- `install`: `file` (a URL the **device** can reach; it downloads the file itself), `size` (bytes) and `sha256`, optionally `name`, `version`, `source`. The answer
  `ok` with an `id` means that the launcher accepted it, not that the download is done: the app is there when `list` shows it.
- `switch` (`id`): the device restarts into that app. `remove` (`id`): deletes it and answers the new `free`.
- A refusal is `ok = false` with a `code`: `unreachable`, `bad_args`, `no_space`, `busy`, `not_found` or `refused`; the workbench words it (`launch.err.*`).
- Permissions: `list` is read-only, the others pass the "control output" check point.

## Serial crash decoding (`hub.serial`)

`hub.serial` decodes firmware crash output captured from a device's USB serial port:

- `decode`: takes raw ESP-IDF panic text and resolves the program counter and backtrace addresses against the firmware ELF symbols stored in `<state>/firmware/symbols/`, returning the decoded frames or why decoding could not run while keeping the raw addresses.
- Permissions: `decode` is read-only.

## Running it as a service

[`weave-hub.service.example`](weave-hub.service.example) is a systemd **user** unit for the live Hub. Copy it, replace the placeholders and enable it:

```
mkdir -p ~/.config/systemd/user
cp docs/reference/weave-hub.service.example ~/.config/systemd/user/weave-hub.service
$EDITOR ~/.config/systemd/user/weave-hub.service        # replace every <...>
systemctl --user daemon-reload
systemctl --user enable --now weave-hub.service
loginctl enable-linger "$USER"                           # only if it must run without a login session
systemctl --user status weave-hub.service
journalctl --user -u weave-hub.service -f
```

Notes:

- Run it from a checkout that changes only when you update it on purpose, not from the working copy you develop in. Update by stopping the unit, pulling the
  new version, starting the unit again: installed apps come back from the state folder.
- `systemctl --user stop` returns when the Hub has written what still waited for the disk: normally in less than a second, on a busy disk after as long as that takes. There is no limit to
  choose for it: see [How a stop ends](#how-a-stop-ends). Do not kill it earlier from an update script.
- `Restart=on-failure` restarts the Hub after a crash. It does not restart an app that was marked `faulted`; that stays a human decision.
- Back up the state folder (`state.json`, `pairing.json`, `versions/`, `nodes/`). Keep the secrets file out of backups that others can read.
- The unit does not open the LAN listener unless you add `--listen-lan <address>:<port>` to `ExecStart` (see "Listening rules").
- A second Hub on the same state folder fails at start with a message naming the process that holds the lock.

### How a stop ends

| What the Hub waits for | How long |
|---|---|
| files that are on their way to the disk | as long as the disk takes. The Hub tells systemd again and again that it is still writing, and `systemctl --user status` shows what |
| apps that do not end by themselves | about 4 seconds, all of them together; then they are killed |
| connections that take nothing any more (a device that fell asleep in the middle of a picture) | 2 seconds, then they are cut |
| work for a question that nobody asks any more (git, an address that does not answer) | not at all |

- `NotifyAccess=main` in the unit makes systemd listen to the Hub. Without it the Hub is killed after the usual limit of systemd (`systemctl --user show -p DefaultTimeoutStopUSec`), also while
  it writes.
- `TimeoutStopSec=120` is not how long a stop may take. It is how long there may be no word of progress: the Hub moves the limit on as long as files wait for the disk, and one that says nothing for two
  minutes counts as hanging and is killed. An app or a connection that does not end is not such a case, the Hub ends those itself (the table above).
- `systemctl --user show -p Result weave-hub.service` answers `success` after a stop that finished. `timeout` means that the Hub hung and was killed: look into the journal before the next start.
  Look there after a `success` too when the disk was full or failed: what could not be written stands there as `could not store ...`, and the files are as they were before.
  On Fedora such a kill leaves a core dump (a drop-in of the distribution sets `TimeoutStopFailureMode=abort`, and it wins over a line in the unit); the dump holds the keys of your devices.
- A Hub that is killed at any moment leaves every file as it was before a change or as it is after it, never a part. What it had reported as done is there. What was still in line, and nobody was told
  "done" about, is lost. When the computer shuts down, systemd gives everything of a user one limit (`systemctl show -p TimeoutStopUSec user@$(id -u).service`), which the Hub cannot extend.
- A disk that never answers again keeps the stop waiting. `systemctl --user kill -s KILL weave-hub.service` ends it then; the files are whole.
- A Hub that systemd does not listen to says so at its start, in the journal.

A Hub from before this does not say that it is still writing. It needs the line `TimeoutStopSec=120`, which every unit keeps. To update from such a version:

1. `systemctl --user show -p TimeoutStopUSec weave-hub.service` must answer `2min` before the last stop of the old Hub. If it does not, change the line in the unit and run `daemon-reload` first; the
   running Hub does not have to be restarted for that.
2. Note what runs, for the way back: `tools/running_version.py weave-hub.service` (not `git rev-parse`: the checkout may have been changed since the Hub was started).
3. `systemctl --user stop weave-hub.service`. Update the checkout, add `NotifyAccess=main` to the unit, `systemctl --user daemon-reload`, start.
4. `systemctl --user show -p NotifyAccess -p TimeoutStopUSec weave-hub.service` answers `main` and `2min`.

To go back, stop the Hub, put back the version that was noted, start. The unit may stay as it is: an older Hub has its two minutes under it, as before.

### Who writes `hub.json`

`hub.json` in the state folder belongs to the Live Hub of that folder: while it runs, while it starts, and also while it is stopped and the file is not there (`hub.lock` marks the folder). A workbench that
finds no running Hub starts one of its own and writes the connection file it was given (that file plus `.ui` when the Live file is claimed). Start the
Live Hub first all the same: a workbench started before it keeps its own Hub and does not switch to it (restart the workbench). `weave hub` in the foreground with `--hub-file` on that place is refused, and so is
`weave ui --state-dir` pointing at the Live Hub's state folder. Which file the commands use is in [cli.md](cli.md) ("Which Hub"):
the Live file wins whenever it is really running; the workbench file is only ever used when it is named (`--hub-file`).

When the file is changed all the same (an older workbench, somebody deletes it), the Live Hub notices it within about 2 seconds, writes it again and says so in the journal. A program that read the
wrong file in between is connected to another Hub: restart it.

Start the Live Hub first all the same when you update, and check it before the rest follows: `tools/running_version.py weave-hub.service --wait 60` prints the version when the Hub is up and the file is
its own.

### Services that belong to the Hub

A service that only makes sense with the Hub (the Bluetooth bridge, a node with host services) needs two lines that name the Hub's unit, because each works in one direction only:

| Line | What it does |
|---|---|
| `[Unit] PartOf=weave-hub.service` | when the Hub is stopped or restarted, so is the service |
| `[Install] WantedBy=weave-hub.service` | when the Hub is started, the enabled services start with it |

With `PartOf` alone, `systemctl stop` followed by `systemctl start` of the Hub leaves the service down. After a change of the `[Install]` section run `systemctl --user reenable <unit>`:
the links that `enable` made are not updated by `daemon-reload`.

When you update the platform, let [`tools/service_check.py`](../../tools/service_check.py) compare what runs before and after; it fails when a service did not come back, came back and
keeps ending, or was missing already:

```
tools/service_check.py before /var/tmp/services.json     # what runs now; warns about enabled services that do not
systemctl --user stop weave-hub.service
... update ...
systemctl --user start weave-hub.service
tools/service_check.py after /var/tmp/services.json      # exit code 1 and the names of what is missing
```

It looks at the user units `weave-*` and `edgeweave-*`; name other patterns with `--units`.

## The workbench "install on device"

A workbench attached to the live Hub (start the Hub first, then plain `weave ui`, or name its file) only calls `hub.deploy` for this. It offers:

- on the app page and the vibe page: "install on device" (choose a version, choose devices, why a device does not fit or is in use, replace and permission
  confirmation, progress, the read-back picture);
- the live state: whether it equals the vibe's current version, last update and read-back per device, faulted apps in red with retry, go back to the previous
  version, stop, remove from one device or from all (optionally with the app's data); the app's settings (value, default, changed or not; save, reset to default);
- on the home page: for every device the app and version it runs and the next wake time;
- a shortcut on every version card in vibe.

A check that failed was refused by the Hub; the workbench can only "check again", not override it. The UI tests are in
`tests/test_workbench_deploy.py` (acceptance pictures: `tests/accept_deploy_ui.py`).

## Not covered yet

- Results from the Linux build of the firmware are not hardware results: it does not really deep sleep. For what only hardware can show, see [sleep cycle](sleep-cycle.md).
- Upgrading the platform itself (switching to a pinned copy and falling back when it does not start) is left to whatever runs the service.
