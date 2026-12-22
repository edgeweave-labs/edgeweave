# Add a device

A device becomes one of **my devices** in three steps: choose its model, connect it, and check that it really answers. The workbench has a guide
for it (Devices, "Add a device"; a device the Hub already sees has an **Add** button of its own), and `weave device add` does the same from the command
line. Words follow [glossary](../reference/glossary.md).

## 1. Choose a model

The model tells the platform what the device has: screen, buttons, sensors. Pick it from the model library (built-in models and
your own). Your board is not in the list? Generate it with AI from the maker's documentation (`weave board generate <link>`,
see [../reference/board-profile.md](../../deps/edgeweave-sdk/docs/reference/board-profile.md)) or import a model file (`weave board import`). A **draft** model works at once on
simulated devices; it is marked yellow while fields are still to confirm. A device that the Hub already sees has declared its board, so its model is fixed.

## 2. Connect

| way | what happens | command |
| --- | --- | --- |
| **Already connected** | The Hub sees the device but nobody added it ("not added yet"). Nothing is written to it. | `weave device add --model <id> --existing <device>` |
| **Network pairing** | For a device that already runs the platform's firmware. The Hub makes the device's key (`hub.devices.pair`), you put the id, key and Hub address into the device's settings, the device connects. | `weave device add --model <id> --pair --id <id>` |
| **USB cable** | Writes the platform's firmware with a key made for this device. Only for models that have firmware in the platform. | `weave device add --model <id> --usb --id <id> --wifi-ssid <name> --wifi-password-env <VAR> [--execute]` |
| **Simulated device** | A device that exists only inside the workbench. Nothing is written anywhere. | workbench only (`weave sim` for the command line) |

The USB way never writes before it is safe:

1. the key is made and put into the device's secrets file (`<secrets folder>/edgeweave-<id>.env`, mode 0600; it holds the Wi-Fi password, keep it private);
2. the firmware is built with that key (`weave device build`);
3. the **factory firmware is read, checked against the device and saved** (`weave device backup`); if this fails, nothing is written;
4. only then the platform's firmware is written (`weave device flash --backup <that backup>`).

Without `--execute` the command only prints this plan and changes nothing (no key, no file). `weave device restore` puts the backup back.
The guide and the command run the existing `weave device ...` commands; they never call `esptool` themselves.

The network ways need a Hub that listens on your network (`weave hub --production --listen-lan <address>:<port>`). The key is also kept in the Hub's
state folder (`pairing.json`, mode 0600), so it is still known after a restart. In the workbench, leaving the guide (Cancel, another page, a reload,
closing the tab) before the device has connected withdraws the key; a device that has connected keeps it.

## 3. Check

The Hub waits for the device to connect, shows a **test screen** on it, reads the screen back (it must come from this device, this boot, match its own hash and
equal what the renderer draws for that screen), then waits for you to press a button on the device. A device that sleeps between wake-ups needs a
press (or its next wake) first. A press from before this step is ignored. A model without a screen or a button skips that part. A screen that
draws only images gets the test screen by **host rendering**; a screen that cannot be read back (no `snapshot`) is not read back, and the press is the
proof that a person sees it (the saved picture is then the Hub's drawing, and says so). A device that runs apps itself (it declares `sys.install`, for example the
Metalio) keeps its screen for the app in front: it accepts the test screen and draws it when you open it, so the check asks you to open the remote screen (`遠端畫面`) on its
App page and to tap the test screen there. Debug Mode may stay on: the device leaves its mark out of what it reads back for this check. Only after
this the device is registered and appears in **my devices**; give it a friendlier name in the same step.

## When something does not work

Every step says in plain words what happened and what to do next, in the language of the workbench or of `LANG`. The most common ones:

- *The device did not connect within N seconds*: check its power, its Wi-Fi and the Hub address, then check again (the key stays).
- *The device refused the test screen*: the model's screen fields are probably wrong; open the model and check them.
- *The test screen was not on the device within N seconds*: this device uses its screen for its own apps; press its home key, open the remote screen on its App page, and check again.
- *Debug Mode is on, and the firmware is too old...*: this firmware reads the mark of Debug Mode back with the picture; turn Debug Mode off on the device or update its firmware, then check again.
- *The device shows something other than the test screen*: an app is drawing on this screen; stop it first.
- *No button press arrived*: press a button right after it wakes, then check again.
- *The factory firmware could not be backed up*: nothing was written; check the cable and that it is the right device.
- *Writing the firmware failed*: the backup is kept at the path shown; `weave device restore` puts it back.
