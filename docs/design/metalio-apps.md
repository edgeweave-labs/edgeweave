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
