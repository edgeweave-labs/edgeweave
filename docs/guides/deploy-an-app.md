# Deploy an app

An app is written and tried on **simulated devices**; when you are happy you **install** one version of it on one or more **physical devices**.
This guide shows both sides, the same in the workbench and on the command line. The reasons behind the rules are in
[../design/deploy-and-ota.md](../design/deploy-and-ota.md). Words follow [../reference/glossary.md](../reference/glossary.md).

Two different things can be put on a device, and they are updated in different ways:

| | App | Firmware |
| --- | --- | --- |
| What | The Lua and settings in an app folder (its own git repository) | The program on the board itself: connection, drivers, capabilities, scene renderer |
| How often | Whenever you change the app | Rarely: first time on a board, and when the platform itself is upgraded |
| How | **Install on device**: takes effect in seconds, no flashing, no reboot | First time over USB, afterwards over the network (OTA) with `weave device` |
| If it goes wrong | **Roll back** to the previous version; the firmware was not touched | The device returns to the previous firmware by itself; worst case rescue over USB |
| One per board? | No: one app can be installed on many devices | One build per model, **independent of the apps** |

## One Hub, installed versions and trials

There is one Hub: the live Hub (`weave hub --production`, or the one a standalone `weave ui` starts in its own state folder). It has the physical devices and
the **simulated devices**, which are kept in its state and come back after a restart.

| | Installed version | Trial (a draft) |
| --- | --- | --- |
| Runs on | Devices of the fleet: physical ones and the simulated ones made on the home page | The app's **trial devices**: simulated copies of a device or a model that belong to that app |
| Runs | A commit of the app, kept running without the workbench | The folder you are editing; restarts on save |
| Through | The install procedure below, with its checks and confirmations | `hub.devices.sim_add` with an owner (the app page's "Try on") |

A draft is never put on a device of the fleet and nothing is installed on a trial device, so a trial never takes a screen from an installed app, and nothing
you try can reach a physical device. See [../reference/production-hub.md](../reference/production-hub.md) for the state folder, the options (`--state-dir`,
`--workspace`, `--listen-lan`) and what a restart keeps. The **Install on device** button works in the workbench attached to this Hub
(`weave --hub-file <state-dir>/hub.json ui`).

## Install on a device

An app has to be saved as a **version** first: the version that is installed is a git commit of the app's repository (vibe mode makes one per round).
Changes you have not committed are not installed, and the tools say so.

### In the workbench

Open the app and press **Install on device**:

1. Pick the **version** (the newest by default) and the **devices**. Devices that do not fit are greyed out with the reason ("this one has no screen").
   Needs other than the screen (usage readers, Chinese text) are connected to host services automatically.
2. If a screen is already used by another app, the workbench says so and asks whether to replace it. If this version uses a kind of permission the app
   did not use before, it asks you to agree.
3. The Live Hub runs a **simulated check** of this version on a simulated device of the same model first (unless it already did for this version
   and screen). Then it installs, waits for the device to draw its first picture and reads it back so you can see it.
4. A device that sleeps shows "Updates when the device wakes (about 07:00)" and changes to running after the wake-up.

### On the command line

```
weave deploy check <app> --to <device>        # everything that would be checked, without installing
weave deploy <app> --to <device> [--to <device> ...]
```

| Option | Meaning |
| --- | --- |
| `--to DEVICE` | A device to install on; repeat it. It is the full list: devices not named are taken off. Without `--to`, an app that is already installed keeps its devices. |
| `--version COMMIT` | The version (a git commit). Default: the latest commit that touched the app. `weave deploy versions <app>` lists the installable and the recently installed versions (`--limit N`). |
| `--replace` | Allow replacing another app that uses the same screen (or other exclusive output). |
| `--confirm CLASS` | Agree to a permission class that needs your yes (a new one, or one whose mode is `ask`, see [configuration](../reference/configuration.md#permission-classes)): `read`, `control`, `network`, ... (repeat, or separate with commas). |
| `--set KEY=VALUE` | Override a setting of the app for this installation (repeatable); see "Settings". |
| `--recheck` | Run the simulated check again instead of reusing the result for the same version and screen (`check` and install). |
| `--no-sim` | `check` only: skip the simulated check. |
| `--wait SECONDS` | How long to wait for online devices to draw the first picture and read it back (default 15; `0` = do not wait). |

`weave deploy check` prints, for every device the Hub knows, whether it fits and why not, what the app would use, who is using it now, which
permission classes the app uses (and which are new), and the simulated check result. Every refusal comes with the reason and the option that
would allow it (`--replace`, `--confirm`). Add `--json` for scripts.

### What is checked before anything is installed

All of these must pass; nothing is installed "and then found out":

1. the version exists, its `app.toml` is valid and its `id` equals the folder name;
2. each chosen device fits: it has the screen the app requires, with the right spec (a need such as usage readers can be borrowed from a host service);
3. every required capability exists somewhere on the Live Hub (for example a host service);
4. no other app is using the same screen, unless you replace it;
5. no new permission class, and none whose mode is `ask`, is used without your confirmation;
6. the **simulated check**: this version runs on a simulated device of the same model (a sleeping one wakes once) with a virtual clock, with no app
   error and no rejected picture. It is a simulation, not a result from the physical device.

## See what is installed

```
weave deploy status [<app>]            # what runs where, last update per device, last error
weave deploy status --readback         # also read the picture back from the screens that are online right now
weave deploy devices                   # the devices the Live Hub knows: kind, online or asleep, what each offers and who uses it
weave device list                      # my devices: name, model, state, battery, firmware, installed apps
```

The proof that something is running on a physical device is a picture **read back from the device** (device id, boot id, pixel hash), not the
message "install succeeded". For a simulated device or the Linux build of the device program the read-back is marked as not coming from a physical
device.

## Update and roll back

- **Update** is installing a newer version of an app that is already installed: run `weave deploy <app>` again (or press **Install on device**). The same
  checks run again.
- **Roll back** goes back to the version that was installed before, in seconds. It does not run the simulated check again (that version was
  checked when it was installed). The Live Hub keeps the last five installed versions of every app.

  ```
  weave deploy rollback <app>                  # the previous version
  weave deploy rollback <app> --version <commit>   # one of the recent ones
  ```
- **Stop** (`weave deploy stop <app>`): the app stops and the screens keep the last picture. `--to <device>` stops it on that device only: the others keep running it (the app starts again on them), and with no device left it is stopped as a whole. **Retry** (`weave deploy retry <app>`) starts the current
  version again.
- An app that fails three times in a row (an error, a rejected picture; one good picture resets the count) is stopped by the Live Hub, marked red,
  and the screen keeps its last good picture. It is not restarted by itself; fix it, then `retry`. Other apps are not affected.

### Settings

`app.toml [settings]` holds the defaults. For an installed app you can change a setting without a new version:

```
weave deploy set <app> interval_minutes=30       # only keys the installed version has, with the same type
weave deploy set <app> --reset interval_minutes  # back to the default
```

The overrides stay when you install another version.

## A screen with a schedule

One screen can show different apps at different times of day, and a time slot with two or more pages lets the two buttons of the device turn pages.

```
weave deploy schedule <device>/<screen> \
    --slot 07:00-22:00=dashboard,clock \
    --slot 22:00-01:00=clock \
    --slot 01:00-07:00=freeze
weave deploy schedule <device>/<screen>          # without --slot: show the schedule now
weave deploy schedule <device>/<screen> --clear [--keep <app>]   # back to a single app
```

- Times are local; the end of a slot is not included; a slot may cross midnight; **the slots together must cover all 24 hours**, otherwise the whole
  schedule is refused. `freeze` as the page means nothing may draw in that slot: the screen keeps the last picture and a sleeping device sleeps until the
  slot ends.
- The pages are apps; the ones not installed yet are installed (their latest versions) with the schedule. `--replace` and `--confirm CLASS` work as in an
  install.
- Page turning uses two keys of the device: `--prev-key` and `--next-key` (an `input.button` capability id; the default is the LEFT and RIGHT keys the model
  declares). `--page-sound on|off` chooses the beep when a key turns a page (low for previous, high for next); not given means a beep when the device has a
  speaker.
- Pages in one schedule do not conflict with each other. Any other app that wants the screen has to replace the whole schedule (`--replace`).

## Devices and firmware

**Adding a device** (choose a model, connect it, check that it answers) is its own guide: [add-a-device.md](add-a-device.md), `weave device add`.

**Firmware updates** go through `weave device` and nowhere else; do not use `esptool` or `idf.py flash` yourself. Every command that writes to a board prints a
plan unless you add `--execute`.

| Task | Command |
| --- | --- |
| Check the build environment | `weave device doctor`, `weave device ports` |
| Build the firmware for a model | `weave device build <board> [--fw-version V]` |
| Back up the whole flash and verify it | `weave device backup <board> [--execute]` |
| Write the firmware over USB (needs a verified backup) | `weave device flash <board> --backup <file> [--execute]` |
| Put a backup back | `weave device restore <board> --backup <file> [--execute]` |
| Announce a build as the latest version | `weave device ota publish --board <board> [--image F \| --from-github OWNER/REPO [--tag TAG]]` |
| See the announced version and each device's progress | `weave device ota status` |
| Ask a device which firmware it runs (slot, version, pending, rolled back) | `weave device fw <device>` |
| Send a device back to its factory rescue image | `weave device rescue <device>` |
| Keep a sleeping board awake over the cable | `weave device wake <board>` |
| Why a device rebooted, and when it was online | `weave device health <device>`, `weave device timeline <device>`, `weave device log <device>` |

How a network update runs: you **announce** an image with `weave device ota publish`; each time a device of that model wakes and connects, the Hub compares the
versions and, only if the announced one is clearly newer, sends the image in chunks in that same connection. The device checks the image, writes the
other firmware slot and restarts into it. If the new firmware does not come back and report that it works, the next boot returns to the old one. A device
running a development build (a `git-<hash>` version) is never pushed to. For the same reason `weave device ota publish` only announces a numeric release version that matches the one built into the image: build it with `weave device build <board> --fw-version v0.2.8` first. A sleeping device receives the update at its next wake-up; a device that is connected right now is offered it within a few seconds of the announcement (the Hub watches the announcement files).
`weave device ota status` shows, for each device, the version it runs, the announced version and what that means (up to date, update pending, in progress, failed), so a device on an older version is never listed as up to date.

If a device ends up in a bad state, `weave device rescue` (over the network) switches it to the rescue image kept in its factory slot, on models that have one
(see [../metalio-ota-drill.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/metalio-ota-drill.md) for the drill on one model). The last resort is writing the firmware or a backup over USB
(`weave device flash` / `restore`).

## Command summary

| I want to | Command |
| --- | --- |
| Check an app against devices | `weave deploy check <app> --to <device>` |
| Install or update | `weave deploy <app> --to <device>` |
| See what runs | `weave deploy status [<app>] [--readback]` |
| List versions | `weave deploy versions <app>` |
| Roll back | `weave deploy rollback <app> [--version <commit>]` |
| Stop, start again | `weave deploy stop <app>`, `weave deploy retry <app>` |
| Take it off a device, or off all | `weave deploy remove <app> --to <device>`, `weave deploy remove <app>` |
| Change a setting | `weave deploy set <app> KEY=VALUE [--reset KEY]` |
| Schedule a screen | `weave deploy schedule <device>/<screen> --slot ...` |
| List devices the Live Hub knows | `weave deploy devices` |
| Record what kind a device is | `weave deploy device-kind <device> <fw-host\|device\|unknown>` |
