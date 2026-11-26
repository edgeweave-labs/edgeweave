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

### Simulated and live are two Hubs

The **simulated** Hub is where an app is written, tried and changed freely (workbench, [vibe mode](../guides/vibe-mode.md)). The **Live** Hub is a separate
long-running process that physical devices connect to; it runs **only installed versions**. Because they are independent, nothing tried in simulation can
affect a physical device. The Live Hub keeps its state outside the repository, so it survives restarts, and it does not run apps from a development folder.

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

1. **Version and manifest**: the commit exists, `app.toml` is valid and its `id` matches the folder name.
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

There are four permission classes: read data, control outputs, microphone and camera, borrow network. Every capability in the contract is tagged with
one class. An app does not write a second list of permissions: **the classes are derived from its `needs`**, which cannot drift from what the app
really uses. The Live Hub lists them at the first install and records them; if a later version uses a class the earlier ones did not, it asks for
confirmation again. At run time every RPC and every subscription passes the Hub's permission checkpoint by the capability's class, and an app only
gets the capabilities its `needs` bound. Each class has a mode (automatic, ask, deny); at the moment every class is automatic and "ask" counts as not
granted, because there is no approval interface yet.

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

### Device ownership

- A device's exclusive capability belongs to one app (or one schedule) at a time, as above. The workbench says who is using it before it asks about
  replacing.
- A device is removed only when it is offline, no app is installed on it and it has no screen schedule; the removal can be undone for 30 days.
- Firmware writes to a device go through one command path (`weave device`) so that two tools cannot write the same board at once without noticing. Before a
  new board is first flashed, the factory firmware is read twice, compared and saved, and flashing refuses to run without that verified backup.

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
- **Contract version in the app.** The install gate does not yet compare a contract version declared by the app with the Hub's `contract_version`; it
  binds needs against the capabilities actually present.
- **Refusing a device with an incompatible contract version.** The intent is that the Hub names "this device needs a firmware update" instead of speaking a
  wrong format; there is no such check yet.
- **Per-class "ask me" at install time.** The modes exist in the permission checkpoint; the install step asks for confirmation only when a new class
  appears.
- **Apps that run on the device itself** are specified for the Metalio PDA in [metalio-apps.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-apps.md): the package (`app.cbor` and the app's files),
  the SD card and internal storage, and how the Hub pushes, updates, rolls back and removes them (`hub.apps`, `sys.install`). They are a third kind of install, next to
  the Hub-run install above and the firmware OTA: the Hub keeps the one record of which version is on which device, from what the device reports. Other boards have no
  such runtime yet.
- **Running the Live Hub as a service**, and upgrading the platform under it (switching to a pinned copy and falling back when it fails to start).
