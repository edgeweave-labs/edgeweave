# Architecture

EdgeWeave turns different ESP32 boards into one platform. Every device registers what it can do as **capabilities**, and all
capabilities go into one **capability pool**. An app is written against the pool, never against a board, so the same app runs on
different boards, and on several devices at once.

This page explains the pieces and how they fit. Words follow the [glossary](reference/glossary.md).

## Names

Each name stands for one thing.

| Name | What it is |
|---|---|
| **EdgeWeave** | The brand and the whole project. |
| **EdgeWeave platform** | This repository (`edgeweave`): the Hub, the workbench, deployment and vibe mode. Its command line is `weave`. |
| **EdgeWeave SDK** | The part that devices and third parties build against: the [capability contract](../deps/edgeweave-sdk/docs/capability-contract.md) (`contract/`) and the device-side runtime (`runtime/`, `firmware/node_core`). It lives in its own repository, `edgeweave-sdk`, which this one pins as the submodule `deps/edgeweave-sdk`. |
| **Board pack** | One board, one repository (`edgeweave-board-<id>`): its profile `board.toml` and its ESP-IDF board layer `idf/`. It depends on a pinned SDK; the platform finds it through the `boards` setting and never imports it. `weave device build` runs the build **on the pack's pinned SDK** and writes the image into the pack's own `build/`; the facts `weave device` needs about the board (short name, MAC prefix, secrets file, reset mode) are the `[device]` table of `board.toml`, not a table in the platform. |
| **Device product** | A device with its own system layer, system apps and design (`edgeweave-metalio`), downstream of the SDK like a board pack. Day-to-day device work happens there, not in the platform. |
| **BorrowLink** | The transport protocol between a device and the Hub (`deps/edgeweave-sdk/deps/borrowlink`, a submodule of the SDK). |
| **Molt** | The OTA update and rescue library for devices (`deps/edgeweave-sdk/deps/molt`, a submodule of the SDK). |
| **Plugin** | Extra capability kinds, providers, boards and app sources that live in their own repository and are loaded from a list ([guide](guides/write-a-plugin.md)). |
| **App workspace** | A plain folder where a user's own apps live, each app a git repository of its own ([configuration](reference/configuration.md)). |
| **App source** | A place apps come from: the workspace, `examples/`, or a source a plugin adds. Each lists its apps, knows their versions and hands out the files of a version. |

## The idea in one picture

```mermaid
flowchart TB
    subgraph user["People and agents"]
        cli["weave CLI"]
        ui["Workbench (browser)"]
        vibe["Vibe mode: one sentence, one app"]
    end

    subgraph platform["EdgeWeave platform (this repository)"]
        hub["Hub: capability pool, bindings, permissions, RPC routing, evidence"]
        rt["App runner (Lua)"]
        dep["Deploy: install, roll back, OTA"]
    end

    subgraph sdk["EdgeWeave SDK"]
        contract["Capability contract (contract/capabilities.toml)"]
        devrt["Device runtime: node_core, scene renderer, Lua runner"]
    end

    ws["App workspace (one git repository per app)"]
    plug["Plugins (extra capabilities, providers, boards)"]
    bl["BorrowLink (transport)"]
    molt["Molt (OTA and rescue)"]

    dev1["Device: e-paper board"]
    dev2["Device: touch LCD board"]
    svc["Host services: text rendering, photos, usage readers"]

    cli --> hub
    ui --> hub
    vibe --> ws
    ws --> rt
    rt --> hub
    plug --> hub
    contract --> hub
    contract --> devrt
    hub <--> bl
    bl <--> dev1
    bl <--> dev2
    hub --- svc
    dep --> hub
    devrt --> dev1
    devrt --> dev2
    molt --> dev1
    molt --> dev2
    dep -. firmware updates .-> molt
```

## Principles

- **A device registers capabilities; an app asks the pool.** The pool merges what every device declares. An app that needs "all screens"
  and "one temperature sensor" gets whatever matches, from any board.
- **The contract is the generic layer.** `contract/capabilities.toml` is the single definition of capability kinds, methods, data points and
  topics. Boards differ only in which capabilities they provide and with what specification.
- **One renderer.** The renderer is the same C code in the firmware and on the computer, so a test compares the picture that the panel shows.
- **Smart things happen on the computer.** Devices are thin capability providers. Apps and agents run on the Hub's computer by default; devices do not call language
  models.
- **One thing, one owner.** The wire format lives in BorrowLink, capability definitions in `contract/`, board data in `boards/`, updates in Molt.

## The layers

### Transport: BorrowLink

[BorrowLink](https://github.com/edgeweave-labs/borrowlink) is a small C protocol (sessions, frames, a message profile, and a stream binding for TCP;
GATT for Bluetooth LE). The platform needs two things on top of the base protocol, both described in
[stream-binding.md](reference/stream-binding.md): a **stream binding** (TCP, one frame per message) and a **reserved topic range**
(`0x0001`-`0x00FF`) for the aggregation layer. Authentication of devices on a LAN is described in [auth.md](reference/auth.md); Bluetooth LE devices
reach the Hub through the [BLE bridge](reference/ble-bridge.md) (one bridge process for all of them). A device without a network of its own can borrow the Hub's with
BorrowLink's HTTP profile ([borrow-http.md](reference/borrow-http.md)).

Three kinds of sharing map onto three profiles:

| What is shared | Profile | Example |
|---|---|---|
| Data | Message (publish/subscribe; a `LATEST` mailbox for devices that sleep) | temperature, button events, battery |
| Interfaces | Request/reply on Message (RPC) | ask an e-paper screen to show a scene |
| Network | HTTP | a device without Wi-Fi borrows the computer's network |

The Hub forwards RPC requests and fills in the verified source of each message, so permissions can be enforced in one place.

### Aggregation: the capability pool

- **Directory.** The Hub merges the capability declarations of every connected device and answers queries by kind and specification.
- **Binding.** An app declares what it needs (`needs` in `app.toml`); on install the Hub binds those needs to real capabilities. A single match binds
  automatically; several matches ask once. When a device goes offline the Hub rebinds in the declared order. The rule lives in one place (`hub/binding.py`) and also binds the apps that run on a
  device: the node's own providers come first ([design](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-remote.md)).
- **Derived capabilities.** An app can provide a capability itself (for example, "comfort" computed from several devices' temperature and humidity) and publish it back
  to the pool, so higher-level features stack up.
- **Permissions.** Classes, each automatic, ask or deny ([setting](reference/configuration.md#permission-classes)): read data, control outputs (lights, screens), borrow the network, microphone, camera and so on.
  The category of each capability kind is declared in the contract, and an app's permissions are derived from its `needs` instead of being written twice.
- **Sleeping devices.** A device that sleeps cannot be called while it sleeps. It wakes, connects, declares itself and announces that it woke; the app then answers with a new scene or a
  "nothing changed, wake me again in N seconds" hint. See [sleep-cycle.md](reference/sleep-cycle.md) for the wake-up sequence.
- **Payloads** are CBOR; the codecs are generated from the contract.

### The capability contract

`contract/capabilities.toml` generates the Lua API reference for app authors, the C headers and CBOR codecs for firmware, and the topic table. See [capability-contract.md](../deps/edgeweave-sdk/docs/capability-contract.md). The kinds that exist today include the screen (`display.scene`), input
(`input.button`, `input.touch`), sensors (`sense.temperature`, `sense.humidity`, `sense.battery`), simple outputs (`actuator.led`, `audio.tone`), host-provided
services (`raster.text`, `photo.library`, `host.status`, `host.actions`, `ai.llm`, `net.http`) and `node.sleep` and `sys` for sleep, time and logs.

Text for scripts that a device font cannot hold (Chinese, for example) comes from the `raster.text` capability: the provider can be the host or a device. A device's fallback font is compiled into the firmware image, so the device can still show text offline, and the font is updated and rolled back together with the firmware.

The screen capability takes a declarative **scene**: text, rectangles, polylines, one-bit masks and indexed-pixel images, validated against the screen's specification
(size, palette, font tiers, element limits, refresh behaviour). A scene that fails validation is rejected as a whole, never trimmed or clamped. The renderer and the
validator are pure C functions shared by the computer and the firmware.

### Apps

An app is an `app.toml` (what it needs, where it runs) plus a `main.lua`. The language is Lua 5.4 because the VM is small enough for chips without PSRAM,
coroutines make "wait a second, then continue" natural, and it is easy to sandbox. By default an app runs on the Hub; because a local call and a remote call have the
same API, the same Lua can later run on a device with enough memory.

```lua
local weave = require "weave"
local screens = weave.need("screen")      -- declared in app.toml: all display.scene
local temp = weave.need("temp")           -- any sense.temperature

temp:on("value", function(c)
  for _, s in ipairs(screens) do
    s:show(weave.layout.big_number(s.spec, { title = "Temp", value = c, unit = "C" }))
  end
end)
```

Apps live in the [workspace](reference/configuration.md), each as a git repository of its own; `examples/` holds a few maintained examples. See
[write-an-app.md](guides/write-an-app.md).

### Two update paths

Firmware and apps are updated by different mechanisms with different failure modes. Keep them apart.

| | Firmware OTA | App install |
|---|---|---|
| What changes | Device firmware: connection, drivers, capability providers, the scene renderer | An app's `app.toml` and `main.lua` |
| Who writes | Only the reserved update and rescue mechanism (Molt with a factory partition), always through `weave` | The Hub installs and starts the new version; takes effect in seconds, no reboot |
| A bad update | The device might not boot, so rescue comes first: stop on the old version or fall back to factory | The app is stopped and rolled back; the board is untouched |
| Evidence | Live node id, a new boot id, the capability declaration, an expected behaviour read back | A read-back from the target device or a simulated device, plus the version and commit |

Details are in [design/deploy-and-ota.md](design/deploy-and-ota.md) and [guides/deploy-an-app.md](guides/deploy-an-app.md).

A device that runs apps itself (the Metalio PDA) keeps them on its SD card or internal storage; the Hub packs and pushes them, and keeps the one record of what is where, from what the device reports: [design/metalio-apps.md](https://github.com/edgeweave-labs/edgeweave-metalio/blob/main/docs/design/metalio-apps.md). That is neither of the two paths above: not a firmware write, and not an app that runs on the Hub.

### Firmware layering and external libraries

The device firmware is split into a board layer, a thin glue layer, a portable core (`node_core`) and two external libraries (BorrowLink, Molt) that do not know
the platform. Dependencies only point downward. The rules for each layer are in [design/firmware-layers.md](../deps/edgeweave-sdk/docs/design/firmware-layers.md).

### Workbench and vibe mode

- The **workbench** (`weave ui`) is a browser client of the Hub: devices and their live pictures, apps, a debugging timeline and the model library
  ([guide](guides/workbench.md)).
- **Vibe mode** lets a person say what they want and watch the result; an agent writes the app in the workspace and the workbench checks it
  ([guide](guides/vibe-mode.md)). The principles behind it are in [design/agent-workflow.md](design/agent-workflow.md).

### Plugins and host services

Plugins add capability kinds, providers, boards and app sources from outside the platform repository; the platform never refers to a plugin by name
([guide](guides/write-a-plugin.md)). Host services (text rendering, photo folders, usage readers, host actions) are devices in the protocol that run on the computer
itself; they have no screen and are listed apart from screens.

### Open core: how closed services attach

The repository is open and stays complete without any plugin. A service that is not open source (anything that runs on someone's servers) joins as a
plugin from a private repository, through the same registries the platform's own parts use: capability kinds and providers, boards, and
**extension points** (`plugins/extensions.py`: one declaration in `plugin.toml`, one registrar for every point). The first point is the
[app source](guides/write-a-plugin.md#app-sources), the interface through which apps reach the Hub from somewhere other than the workspace or `examples/`; three others
add a whole feature: parts of the [workbench's pages](guides/write-a-plugin.md#a-part-of-the-workbench), [commands](guides/write-a-plugin.md#a-command) and
[devices to try apps on](guides/write-a-plugin.md#devices-to-try-apps-on). This repository
carries no code or address of such a service, and `make check-clean` keeps it that way.

### What the SDK may know

The device- and wire-facing parts that third parties build against (the SDK repository: `contract/`, `link/`, `runtime/`, `scene/`, `firmware/`) never import the
platform's own modules (`hub`, `cli`, `plugins`, `i18n`, `hostnode`, `workbench`, `vibe`, `boardai`) or any board pack or product; the SDK's `tests/test_sdk_boundary.py` checks it. The dependency runs one way: product and board packs → SDK ← platform; the platform never depends on a board pack or a product. What they need from
the platform comes in as arguments: the contract merges the extra fragments the platform hands it (`contract.load(extra=...)`), the model library
(`contract/boardlib.py`) takes the folders to look in, and it and the profile validator report problems as a code with parameters that the platform
turns into sentences (`i18n/boardtext.py`). `link/ble_bridge.py` and `link/ble_bridges.py` belong to the platform (they need the Hub's connection file) and are not part of the SDK.

## Repository layout

```
deps/edgeweave-sdk  the SDK (submodule): contract, link/, runtime/, scene/, firmware/node_core, shared ESP-IDF components, BorrowLink and Molt
link/            only ble_bridge.py and ble_bridges.py: the BLE bridge needs the Hub's connection file (the package `link` itself is the SDK's)
hub/             broker, directory, RPC routing, bindings, permissions, app host, deploy, evidence, the one way files are written (storage.py), the Hub's network lent to devices (borrowhttp.py)
hostnode/        the host services: a program on this computer that offers capabilities to the Hub (text pictures, photos, Home Assistant, the computer's state)
boards/          the boards of the tests and the host's services; the real boards come from board packs (the `boards` setting)
workbench/       the browser workbench
vibe/            vibe mode: agent runner, guard, versions
plugins/         the plugin loader, and where apps and boards come from (app sources, model folders)
cli/, bin/weave  the command line, the single entry point for people and agents
examples/        maintained example apps
i18n/            message catalogs (English, Traditional Chinese)
docs/            documentation
tests/           the tests; tests/fake_device is the fake device they use, made from a board profile. Nothing that ships uses it
```

## What the platform does not do

- It does not put an agent on a board or let a device call a language model.
- It does not invent a language, a VM, a mesh network or a UI toolkit.
- Sensor-only or switch-only nodes without a screen are better served by ESPHome and Home Assistant; a Home Assistant bridge brings their data into the pool.
- It has no simulated devices to use an app on: an app is looked at on a physical device. A plugin can bring devices to try apps on ([guide](guides/write-a-plugin.md#devices-to-try-apps-on)).

## Open points

- The Bluetooth LE side of BorrowLink has only been exercised in tests and short bench runs; connection parameters, power use and phone background limits need
  measuring on hardware.
- Running Lua on a device (the memory budget, offline updates and rollback) is not specified until it has been measured.
- A device that sleeps between wake-ups cannot serve an interactive app in real time: it only reacts when it wakes (a button wake or a timer).
