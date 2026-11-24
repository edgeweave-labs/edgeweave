# Apps on the device: where they live, how they load, how they arrive

This page is the design of apps that are not part of the firmware image: the apps on the SD card and in the internal storage, and (APP-3, below) how the Hub puts them there.
The decisions are in [SPEC-METALIO.md](../../SPEC-METALIO.md) §4.1 (3, 7, 8) and §11-12. The API of an app is in [../reference/app-api.md](../reference/app-api.md).
Screen strings are in `code`.

## One app, one manifest, one loader

An app on the device is a folder of its files and one compiled manifest, `app.cbor`. The platform reads `app.toml` once (`hub/apphost.py` `load_app`, the one loader
that validates), turns the icon into 288 bytes and writes the manifest (`runtime/app_manifest.py`, called by `hub/apppack.py`). The device never reads `app.toml` and never decodes a PNG.

The manifest has three sources and one reader. `firmware/ew_system/appcat.c` turns manifest bytes into an `ew_app_def`, whether they come from the firmware image (the system apps,
embedded by `runtime/embed_apps.py` as manifest plus `.lua` files), from `<SD>/apps/<id>/app.cbor` or from `<internal>/apps/<id>/app.cbor`. After that, launch, binding, permissions,
settings, widgets and the App panel do not know where the app came from (`ew_app_def.src`: `EW_SRC_BUILTIN`, `EW_SRC_SD`, `EW_SRC_INTERNAL`). There is no second loader and no API that only a
card app has. Built-in `.lua` files are read from the image; the files of a card app are read when the app asks for them (`require`, `main.lua`) and freed right after they are compiled.

| Storage | Root on the device | Notes |
|---|---|---|
| SD card | `/sdcard` | FAT. Mounted once at boot (the board has no card-detect pin). A missing or unreadable card is not an error: the device boots with the other apps. |
| Internal storage | `/sys` (the `sys` partition) | FAT with long file names. Always there when the partition mounts. |

The system layer sees both through `ew_fs` (`ew_system.h`) with paths relative to the root (`apps/<id>/app.cbor`); the platform decides what the root is. The host simulation (`tests/c/sys_host.c`)
backs them with folders, so the same C runs in tests and on the device.

## The package

`<root>/apps/<id>/` holds `app.cbor`, `app.toml`, the icon and every `.lua` file of the app (at most 16 files, 1 MB). The manifest lists the files with size and sha256, so an install can verify each one.
Nothing else ships (no `.git`, `tests`, `design`, `shots`). `weave app pack <app> --to <root>` writes it for a card you fill on a computer; the Hub's push (below) writes the same bytes.
The ids are 1 to 27 characters, `A-Z a-z 0-9 - _`, starting with a letter or digit (the folder name is the id). Folders with a dot in the name (`<id>.new`, `<id>.prev`) are never apps.

## Which copy wins

The same id can exist in the firmware image and in either storage. One wins, by the `version` of `app.toml` (dotted numbers, compared part by part: `1.10` is newer than `1.9`; no version counts as 0):

- an installed copy replaces a built-in app only when its version is newer. A firmware update that brings a newer built-in app is not covered by an old copy on the card, and a card copy with
  no version never covers a built-in app;
- between the SD card and the internal storage the newer one wins, and on a tie the SD card wins.

An app that does not come from the firmware image is never a system app, whatever its manifest says: files on a card or in the storage are not part of the firmware and do not get the
system's rights (it starts with `先問我` for the network, notifications and control, and `sys.settings` answers `denied` for what is system-only). A replacement of a system app therefore runs as an ordinary app.

## When the catalogue changes

The catalogue is built at boot and rebuilt in the ui task when `ew_system_storage_changed` is called or an install finishes. The running app is kept when its entry is unchanged (same source, version, revision);
if it changed or is gone the app is stopped and the device goes home. Only the ui task changes the catalogue; other tasks ask `ew_app_exists`, which takes the lock.

## How an app arrives (APP-3)

Three words, kept apart: a **Hub install** runs the app on the Hub and drives a device from there (`weave deploy`, [deploy-and-ota.md](deploy-and-ota.md)); an **app on the device** is the package described above,
which runs on the device without the Hub; **firmware OTA** replaces the program of the board (Molt). Putting an app on the device never touches an app partition or the OTA slots.

### Who owns what

| Thing | Owner | Where |
|---|---|---|
| The catalogue: which apps exist, which version is the newest, which fit this device | The Hub | `hub/appinstall.py` `catalog`, from the Hub's app sources |
| Which version of which app is on which device | The Hub, **from the device's report** | `device_apps.<device>` in the state file, rewritten from `sys.install.list` after every action |
| The files, the verification, the swap, `.prev` | The device | `firmware/ew_system/install.c` |
| The request (install, update, remove, roll back) | Whoever asks: `weave app …`, the store app, the personal assistant | `hub.apps` (one set of methods) |

There is no second record and no second install path: a hand-copied app is recorded (source `device`) the first time a read-back shows it; the record of what the Hub pushed is only trusted when the revision the
device reports is the revision that was pushed.

### The push

`install` (also the update): resolve the version in the app source, take the files out of git into the state folder (the cache of Hub installs), pack them (`hub/apppack.py`), check that the device can take it, then
`begin` (id, revision, target, the file list with sizes and sha256, the chosen permissions), `chunk` (4 KB; all files as one stream), `commit`, wait for `status` to say `done`, read the list back and check the revision.

On the device: `begin` chooses the storage (`sd` by default; **without the card it falls back to the internal storage and says so**; asking for `internal` never uses the card), clears any leftover staging folder and makes `apps/<id>.new/`.
Every file is hashed as it arrives and must match; one bad hash drops the staging folder and the app that was installed is untouched. `commit` accepts only when every byte arrived, the manifest parses, its id is the requested id,
its revision is the requested revision and its file list equals what was sent (sizes and hashes). The swap itself is done by the ui task, between two turns of the foreground app:

1. `apps/<id>.prev` is deleted, `apps/<id>` is renamed to `apps/<id>.prev`, `apps/<id>.new` is renamed to `apps/<id>`;
2. a copy of the same id in the other storage is deleted (an app lives in one place);
3. the catalogue is rebuilt (the app is stopped when it was the foreground app and the device goes home), the chosen permissions are applied, a notification says what happened (`已安裝`, `已更新`, `已退回`, `已移除` and the name).

`rollback` swaps `<id>` and `<id>.prev` (a second rollback goes forward again); `remove` deletes both and the app's data (`weave.store`, settings, permissions, widget, notifications; `ew_system_app_removed`).
A built-in app cannot be removed; removing an installed replacement of a built-in app brings the built-in one back.

The device keeps one previous version. The Hub can install any older version again (it keeps the last five of each app), which is the way back further than one step.

### After a power cut

At the next boot `ew_install_recover` finishes or undoes what was cut short: `<id>.swap` goes back to `<id>` (or to `<id>.prev`), a complete `<id>.new` without `<id>` is moved in, otherwise `<id>.prev` comes back,
and the rest of the staging folders are deleted. Removal deletes `.prev` first, so a cut in the middle leaves an app that is still installed rather than a half-undone one.

### Permissions

An app uses the permission classes derived from its needs (`net` for `net.http`, `notify` for `sys.notify`, `control` for what it borrows). Installing needs an answer for every class the app uses: `permissions` chooses
`auto`, `ask` or `deny` for it now (the device applies it at the swap), `confirm` leaves it at the default (`先問我`: the device asks on first use). Without an answer the Hub does not install and returns `needs_confirm`
with the classes. The answers are remembered per app and device, so an update does not ask again. The store app puts these choices on its detail page; the command line uses `--perm` and `--confirm`.

### What an installed app can use

An app that was put on the device uses the device's own capabilities and, when the Hub is reachable, the Hub's: [apps that use the Hub](metalio-remote.md). The permission classes above are checked
there for the capabilities the app borrows (`control`), per app.

### What the device tells apps

`sys.app.get` returns `version`, `rev` and `store`, so an app knows what it is and where it lives. An installed app finds its own data where it always did (`weave.store`); an update keeps it, a removal deletes it.

### What apps take (SYS-RES)

An app's footprint is its program (`apps/<id>/`, plus `apps/<id>.prev/` when there is a previous version) and its `weave.store` record (key `store.<id>` in the internal storage), and while it runs its Lua heap. Apps can read these numbers
([Resources](../reference/app-api.md#resources)); `firmware/ew_system/resources.c` is the only owner. Choices:

- **Measured, not counted.** Every install, update, rollback, removal, card change and store write marks the cache dirty; the numbers are measured again the next time an app asks, one storage or one app per round of the ui task, never on the lock screen and never inside the app's call. A measurement walks at most 24 entries per folder, three levels deep, and reads one `weave.store` record (a 16 KB buffer in PSRAM that is freed afterwards). The card's size and free space come from the platform (`ew_fs.space`; on the device `esp_vfs_fat_info`, which FatFS answers from the free-cluster count it keeps).
- **Lua peak.** When the foreground app stops the system records the highest Lua memory of that run next to the app's id (a table of up to 40 ids, in PSRAM, pruned when an app is removed); it is "since boot", not stored.
- **What is not there.** Wake-ups per app: nothing records them (an app cannot wake the device; the power record has no owner), so nothing is offered.
