# Deploying apps and updating firmware

This page explains why the platform installs apps and updates firmware the way it does, and the rules that follow. For how to do it, see
[../guides/deploy-an-app.md](../guides/deploy-an-app.md). For the Live Hub itself (state folder, restart behaviour) see
[../reference/production-hub.md](../reference/production-hub.md).

## Two update paths, kept apart

Two things can be put on a device. They look similar to a user ("update the device") but they have different writers, different failure
consequences and different proof of success. Describing an app install as "flashing" or a firmware update as "installing an app" is how designs go wrong,
so the platform keeps two separate paths.

| | Firmware update (OTA) | App install / update |
| --- | --- | --- |
| What changes | The device firmware: connection, drivers, capability providers, scene renderer | An app folder: `app.toml` and `main.lua` (by default it runs on the Hub) |
| Who writes | Only the preserve-and-rescue mechanism ([Molt](../../deps/edgeweave-sdk/deps/molt/README.md) and the factory partition), always through `weave device`. Never `esptool` or `idf.py flash` by hand, never guessed flash addresses | The Live Hub installs and starts the new version. Takes effect in seconds, no reboot, no write to the board's flash |
| A bad write | Can leave a device that does not boot, so a rescue path exists first. A failure must end on the old firmware or on the factory/rescue image, never half-written | An app is not firmware: it cannot break the board. The app is stopped or rolled back; other apps and devices continue |
| Evidence | Live device id, **new boot id**, capability announcement and expected behaviour (for example the picture read back from the device). "Upload succeeded" or "reconnected" is not evidence | A read-back from the target device (or simulated device): picture, events, trace, plus the version and its commit. "Sent" or "the agent says it is done" is not evidence |
| Frequency | Rare: the first time on a board and when the platform is upgraded | Whenever the app changes |
| Per board? | One build per model, independent of any app | One app can be installed on many devices |

Consequences:

- Changing an app never needs a firmware build, so the fast loop (edit, simulate, install) stays fast, and a firmware mistake cannot be caused by an app.
- An app can never write the preserved firmware or the factory partition, and installing an app never asks for a change of the partition table.
- Firmware and the capability contract have versions of their own, independent of the apps' versions.

## Apps

### One Hub: installed versions on the fleet, drafts on trial devices

There is one Hub, the live Hub (a long-running process with a state folder that survives restarts). Physical devices and **simulated devices** both belong to it: a
simulated device is a device without hardware, kept in the Hub's state and started again with it. The fleet (physical devices and the simulated ones made on the home
page) runs **only installed versions**. An app that is being written is tried on its own **trial devices** (see [one-sim-fleet.md](one-sim-fleet.md)): simulated copies that belong
to that app and run only its draft, from the working folder. Because the two never share a device, nothing tried in a draft can reach a physical device or take the screen
of an installed app. The Hub never runs an app from a development folder on the fleet.

### A version is a commit

- **What is installed is a version, not a working folder.** A version is a git commit of the app's own repository (one repository per app, in the
  user's workspace). The Live Hub extracts that commit into its state folder and runs it from there. Later edits in the workspace do not change what is
  live; installing again does.
- By default the latest commit that touched the app is installed; any commit can be chosen. Uncommitted changes are reported ("they will not be installed").
- `app.toml` may carry a human-readable `version` ("1.3"). It is for display (the device list shows it next to the install date); the commit stays the
  identity that is installed, compared and rolled back. There is deliberately one version identity inside the Hub, not two.
- What an installed version contains: the app files. Not installed: `.git`, `.vibe` (the vibe-mode conversation), `design`, `shots`, `fixtures`, `tests`.
  Keys and local state never belong in the app; needs are declared in `app.toml`, not described in prose.
- The state folder keeps the last five installed versions of each app, which is what **roll back** can reach. Rolling back is installing an older version
  again; it is recorded as a new event and does not rewrite history.

### What is checked before install

The checks are a gate: if one fails nothing is installed, and the reason is stated in plain words with the option that would allow it, when there is one.

1. **Version and manifest**: the commit exists, `app.toml` is valid and its `id` matches the folder name. An app may say `requires_contract = N`, the lowest `contract_version` it works with. The
   rule is one function (`contract_gap` in `hub/deployplan.py`) and it is asked before anything else about the app, so a Hub that is too old answers with that sentence and both numbers, not with
   "unknown capability". It holds wherever an app is read: the check and the install, the app host, the catalogue for devices, the packager. For an app that lives **on a device** the version the device
   declared counts too, because the app's code runs there: a device that declared nothing is version 0 (firmware of version 0 omits the field, see
   [the evolution rule](../../deps/edgeweave-sdk/docs/capability-contract.md#evolution-rule)). For an app that runs on the Hub only the Hub's version counts; what it uses of a device is judged by capability fit.
   One limit: `hub.bind` does not carry `requires_contract`, so an app that somebody copied onto the card by hand is not judged by version at launch, only by its needs.
2. **Capability fit**: every required need can be bound in the current capability pool, including its spec conditions (screen size, palette). A device
   that lacks what the app requires of that device (for example a screen) is refused with the reason; needs of a different kind (usage data,
   Chinese text rendering) are borrowed from other providers such as host services. A required need nobody provides stops the install.
3. **Exclusive outputs**: a device's control outputs (screen, LED, speaker, sleep control) belong to one app at a time. Installing over another app
   requires an explicit replace. Read-only capabilities are shared. The one exception is a screen **schedule**, which lets one screen change apps by time
   of day and turn pages with two keys: the pages of a schedule do not conflict with each other, and any other app has to replace the whole schedule.
4. **Permissions** (below).
5. **Simulated check**: the exact version is run on a simulated device of the same model and screen spec, with a virtual clock (a sleeping model wakes
   once). An app error, an abnormal exit or a rejected picture blocks the install. The result is reused for the same version, screen and settings.
   It is evidence about the simulation, never about a physical device, and is labelled that way.

### Permissions follow from needs

The permission classes are the contract's (`[permissions]`): read data, control outputs, borrow network, microphone, camera and so on. Every capability in the contract is tagged with
one class. An app does not write a second list of permissions: **the classes are derived from its `needs`**, which cannot drift from what the app
really uses. The Live Hub lists them at the first install and records them; if a later version uses a class the earlier ones did not, it asks for
confirmation again. At run time every RPC and every subscription passes the Hub's permission checkpoint by the capability's class, and an app only
gets the capabilities its `needs` bound.

Each class has a mode, set by the owner ([`permissions`](../reference/configuration.md#permission-classes)): automatic (the default), ask, or deny. With "ask" the install stops for the owner's yes, on the
first install too, and the yes is recorded with the install; at run time the checkpoint lets an app through when its install has it. The owner's own tools are the owner acting, so "ask" does not stop
them; "deny" stops everybody. Who is asking follows from how a connection came to be, not from what it says, so an app or a device cannot pose as the owner's tool
([who is who](../reference/production-hub.md#the-permission-checkpoint)). An app on a device keeps its own answer, given on the device, on top.

### Failure, settings, schedules

- Every installed app runs on its own process. After three consecutive errors (an execution error or a rejected picture; one good picture resets the
  count), or when it cannot load or its process is killed, the Hub stops it, marks it faulted and leaves the last good picture on the screens. It is
  **never restarted automatically**: a loop of restarts would hide the fault; a person decides (`retry` or roll back).
- The defaults are in `app.toml [settings]`. An installed app can override a setting (for example an update interval) without a new version; the
  override survives installing another version.
- Devices that sleep: if the device is asleep at install time the state is "updates when the device wakes" with the expected time; it becomes running
  after the first picture is drawn at the next wake. A device that does not wake within the expected time is shown as overdue, and as lost after twice
  that.
- If the host or the Live Hub is down, devices keep their last picture and retry with back-off; reconnecting needs no action.

### Evidence rules

A result is only reported as achieved with a **live read-back**: for an install, the picture read from the device with its device id, boot id and pixel
hash, matched against the identity in the capability pool and saved as an image. A sleeping device is asked to stay awake a few seconds at its first wake so
it can be read; when that is impossible the state says "no read-back" with the reason instead of claiming success. Results from simulated devices and
from the Linux build of the device program are marked as not physical.

### A device whose declaration does not fit

The check of what a device declares is strict (the [evolution rule](../../deps/edgeweave-sdk/docs/capability-contract.md#evolution-rule)) and stays so: the Hub never speaks a format it does not know.
But the device is **named**, not silently dropped: the device list, `weave device list|show` and the Devices page say which device was refused, both contract versions, the reason and which side has to
change. Declared lower than the Hub's: the device needs a firmware update. Higher: this Hub needs an update. Equal: a mistake in the firmware. The same holds for a single refused capability of a device
that is otherwise connected, with one more case: when the versions are equal and this Hub does not know the **kind** of the capability, that is not called a mistake, because a new kind does not raise the
contract version. The note names the kind and says what helps: a newer Hub, or loading the plugin that defines the kind. Only an authenticated peer can leave such a note. Fields and limits: [production-hub.md](../reference/production-hub.md).

### Device ownership

- A device's exclusive capability belongs to one app (or one schedule) at a time, as above. The workbench says who is using it before it asks about
  replacing.
- A device is removed only when it is offline, no app is installed on it and it has no screen schedule; the removal can be undone for 30 days.
- Firmware writes to a device go through one command path (`weave device`) so that two tools cannot write the same board at once without noticing. Before a
  new board is first flashed, the factory firmware is read, checked against the device's own MD5 and saved, and flashing refuses to run without that verified backup.

## Firmware

- **One owner.** Writing and recovery are Molt's job: the update is a push over the BorrowLink session in chunks, written through Molt's `ota::Session`
  (the image header is checked first and the slot is erased only after it passed; the factory partition is never written by an update), and the
  rollback guard follows Molt's procedure: the device must announce itself and display successfully before the new image is marked valid; otherwise it sleeps and
  the bootloader returns to the old image. There is no second format.
- **Two slots take turns, plus a factory slot as a last resort.** Where a model has a rescue image, `weave device rescue` takes a device back to it
  and the Hub then offers the announced version again.
- **The Hub announces and pushes; it hosts no manifest.** `weave device ota publish` announces one image per model (from a local build or from a GitHub release;
  the version is just the release tag). When a device of that model connects, the Hub compares versions and pushes only if the announced one is
  clearly newer. The comparison is the same dotted-number rule Molt uses on the device (leading `v` tolerated, only the first three parts count, a
  missing part is 0, a version that cannot be parsed is never "newer"), so a device running a development build is never overwritten and nothing is flashed in a loop.
  Because of that, `weave device ota publish` refuses a `--version` that differs from the version baked into the image (rebuild with `weave device build <board> --fw-version <X>`) and refuses a non-release version such as `git-<hash>`: a device that runs one could never be updated over the network again.
- **A new announcement also reaches devices that are already connected.** The CLI only writes files, so the Hub watches the announcement files (every few
  seconds) and, when one changes, runs the same check for each connected device of that model: same busy rule, same version rule, same checksum check.
  A device that stays awake for hours (someone is using it) would otherwise never see the update. An announcement that has not changed is not offered again,
  so a failed push is not retried every few seconds, and a device already on the announced version is only asked for its version.
- **A failed push is recorded, not repeated in the same wake-up.** The device keeps the old version; the next wake-up compares again. After a lost
  connection the result is unknown until the device has been asked for its identity and firmware state again (`weave device fw`).
- **A version the device rolled back from is not pushed again.** When a push reached `rebooting` and the device later connects on some other version (it failed to boot and the bootloader rolled back; its `sys.firmware.status`
  also says `rejected`), the Hub records `rejected` (`from` = what it runs, `to` = the pushed version) in `ota-status-<node>.json`, and the automatic push skips that version. Another announced version is judged on its own;
  "update now" still pushes it. This is the one rule (`FirmwareManager._blocked`) for cancelled versions, rejected versions and drill versions (a drill image is bad on purpose, so for a drill a failed push counts too).
  `weave device ota status` says it in plain words ("<version> was rejected by the device (it failed to boot), it will not be pushed again by itself", in the CLI's language).
- **A failed update leaves its evidence on the Hub, already decoded.** Three pieces, each kept once:
  - **The symbols of every announced version.** `weave device ota publish` also keeps the ELF of the build (`firmware/symbols/<sha256 of the ELF>.elf`, with a small `.json` note: board, version, when). It finds the ELF next to the image (the build folder holds `<project>.bin` and `<project>.elf`)
    or takes `--elf FILE`; `--from-github` also downloads a `.elf` asset of the release when there is one. The ELF is kept only when its sha256 equals the `app_elf_sha256` recorded in the image's app descriptor: the build folder's ELF is overwritten by the next build,
    and a file that merely looks right would decode the wrong lines. Without an ELF (or with a different one) publishing only warns and goes on. An ELF is about seven times the size of the image (Metalio: 17 MB against 2.4 MB), so only the newest five per board are kept
    (the images are not pruned); a crash is decoded when the Hub stores it, so an older ELF is not needed afterwards.
  - **The decoding.** The device's crash summary names the image by `app=` (the first eight hex characters of the same sha256). When the Hub stores a crash record (`nodes/<node>/resets.jsonl`, see `hub/nodehealth.py`), after the device has been told to clear its dump, it looks up the ELF by that prefix, checks the file's sha256 again,
    and runs `xtensa-esp32s3-elf-addr2line` in a background thread (the event loop is never blocked) on the crash address and the backtrace. The result is the `decoded` field of the same record: function, file and line for each address, inlined functions first. The tool is the `addr2line` setting or `EDGEWEAVE_ADDR2LINE`, else `PATH`,
    else the newest one in the ESP-IDF tools folder. When the ELF or the tool is missing, or the tool fails, `decoded.state` and `decoded.reason` say which and the raw addresses stay in `panic`; nothing is lost because decoding failed.
  - **The link from the rejection.** The `rejected` record of `ota-status-<node>.json` carries `pushed_at` (when the push finished) and `crash_keys`: the keys of the node's abnormal-reboot records stored from then until ten minutes after the rejection was recorded (a crash of the image that is now running, `crash_same_image`, does not count).
    These are references; the record and its decoding exist only in `resets.jsonl`. Which of the two events comes first is not fixed (the device reconnects on the old version while the crash is still being read), so a record stored later is added through `hub.crash_hooks`.
    An empty `crash_keys` means there is no crash record (no connection to the Hub, a watchdog or a power loss leave none).
  - **A failure without a panic: the log of the trial boot.** A watchdog reset, a power loss, a Wi-Fi or Hub that never came up and a verification timeout leave no core dump, and the device's remote log is a 4 KB ring buffer in RTC memory that the old image's boot pushes out within a few dozen lines
    (2026-11-26, metalio-1: 5765 lines gone). So while an image is on trial (not yet marked valid, a restart goes back to the old one), the device keeps this boot's log in its own flash (`sys.firmware.trial_log`, kept by the SDK's `ew_triallog`:
    the first 4 KB and the last 16 KB or more of the boot, written in whole pages with a token bucket so that the flash is not worn; marking the image valid invalidates it and stops all writing). The evidence belongs to the device: the Hub reads it
    (page by page, nothing is cleared by a read) when a node connects (only a node that declares the method is asked) and on an abnormal boot, stores it, and only then calls `ack_trial_log`. It is kept in `nodes/<node>/trials.jsonl` (one summary per trial: key, version, image, how it ended, line count, last lines)
    and `nodes/<node>/trials/<key>.log` (the whole log; the only copy). `<key>` is `trial-<id>-<image sha prefix>`, so the same evidence read twice is one record. The links are references: the abnormal-boot record in `resets.jsonl` has `trial_key`, and the `rejected` record of
    `ota-status-<node>.json` has `trial_keys` (the logs of the rejected version stored after the push; a log stored later is added through `hub.trial_hooks`, like `crash_keys`). With no crash record but a trial log, the one-sentence conclusion is made from the log
    (its last lines and the reason the trial ended: the reset reason of the boot that came next), for example "v0.2.31 failed to boot: no crash record; the trial boot's log (12 lines) ends with ... and then it restarted because of power loss and went back to the old version".
    `weave device ota status` and `weave device health` say it in one sentence (Traditional Chinese, like the rest of the firmware output of `weave device`), for example "v0.2.31 failed to boot: nimble_host aborted (abort or assert failure), bt_osi_mem.c:40 ← ble_gatts.c:1723 ← ble_hs.c:706" (the abort handler's own frames are skipped), or "no crash record (possibly no connection to the Hub, a watchdog or a power loss)"; `--json` returns the whole evidence.
- **The owner's say on the device (update screens).** A device with a screen shows the update to its owner: a settings page (is there a newer version, how big, since when, "update now"), a page while it downloads
  (version change, progress, the three steps, cancel until the image is complete) and, after the reboot, "updated" once or "did not update, still on X" with "try again". The ownership is split on purpose and nothing is kept twice:
  - **Whether there is a newer version, whether the owner pressed "update now", and whether he cancelled** are the Hub's, in `FirmwareManager` (`hub.firmware`: `offer`, `update`; the Hub lends it to the device's own apps like `hub.apps`).
    The cancel itself is the device's act (`sys.update.cancel`): while the image comes in, node_core does not send the calls a device app queues for the Hub (a lesson of the BLE link), so the Hub hears it from the device's answer to the next chunk
    (`ota_cancelled:`). A cancelled version is not pushed again by itself, but stays on offer; "update now" pushes it whatever the update mode and whatever was cancelled.
  - **Progress and failure** are the device's (node_core knows how far it has written and whether it verified; `sys.update.state`). The Hub's `ota-status-<node>.json` stays its own record of the push for `weave device ota status`.
  - **The update mode** ("automatic", the default, or "ask me") is a system setting of the device. The Hub never reads it: with "ask me" the device answers a `begin` that does not carry `confirmed` with `ota_deferred`
    and `defer = "ask"`, posts one notification ("a new version is out") and starts nothing; the Hub records `waiting_user` and tries again at the next sync. "Update now" makes the Hub send `begin` with `confirmed`.
  - **Whether the battery is enough** stays the device's gate (`ota_gate`, `ew_power_ota_allowed`): the settings page asks the same function to draw the button dashed ("after plugging in").
- **First time on a board is USB.** A board without the platform's firmware has no OTA writer yet. `weave device add --usb` builds the firmware with a
  per-device key, backs up and verifies the factory flash, and only then writes. Without `--execute` every writing command only prints its plan.

## Not decided or not built yet

- **Distributing apps to other people.** An app folder is already a self-contained unit, but there is no signing and no source trust model, so the
  platform does not offer a public catalogue. That needs a decision on trust and signatures first.
- **Apps that run on the device itself** are specified for the Metalio PDA in [metalio-apps.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-apps.md): the package (`app.cbor` and the app's files),
  the SD card and internal storage, and how the Hub pushes, updates, rolls back and removes them (`hub.apps`, `sys.install`). They are a third kind of install, next to
  the Hub-run install above and the firmware OTA: the Hub keeps the one record of which version is on which device, from what the device reports. Other boards have no
  such runtime yet.
- **Running the Live Hub as a service**, and upgrading the platform under it (switching to a pinned copy and falling back when it fails to start).
