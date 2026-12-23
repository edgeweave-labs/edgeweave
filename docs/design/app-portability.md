# App portability: one app on different devices

**Status: proposal. Nothing on this page is implemented.** It describes a target design and the order to reach it. What exists today is described in
[../architecture.md](../architecture.md), [../reference/app-api.md](../reference/app-api.md) and the
[capability contract](../../deps/edgeweave-sdk/docs/capability-contract.md); this page does not replace them and they are not changed by it. The words it introduces
(shape, trait, verdict, intent) go into the [glossary](../reference/glossary.md) when the stage that uses them ships. What has been decided so far is under
[Decided](#decided); the rest is under [Open decisions](#open-decisions). "The simulator" and "the simulated check" on this page mean devices to try apps on that a
plugin brings ([write-a-plugin.md](../guides/write-a-plugin.md#devices-to-try-apps-on)); the platform itself has none.

The store showed that an app is not tied to one board: it asks for capabilities and gets them. This page takes that one step further. An app declares what it
requires, the platform decides for every device whether the app can be installed and what will be missing, and the UI kit adapts one app to different screens and
different ways of operating them: an app written for a lit colour screen runs on e-paper, and an app written for touch runs on a device that has only keys.

## Summary

1. **Most of the skeleton exists.** `[needs]` in `app.toml`, the capability declarations of a board, the `where` conditions (`min`, `max`, `has`), a pure planner
   with a check on devices to try apps on (a plugin's) for the apps whose Lua runs on the Hub, and the device store's `fits` are there. Three things are missing: the two ways an app reaches a device do not
   share one planner (the device store's own decision is the weaker one), the UI kit does not adapt to a screen, and there is no general rule for operating an app
   with keys.
2. **Three descriptions, one rule.** What the app requires, what the device has, what the capability pool can lend. One pure function gives the answer; the store,
   the install and the launch all ask that function.
3. **Screens are described by traits, not by technology.** Size, colour, speed and input, at most four steps each. An app never names a technology or a board.
4. **Three UI levels.** Made of the kit's parts (the system guarantees it works everywhere), laid out by the app but adapting to traits, or drawn for one screen.
   All three are legitimate; the store judges each by its level. "Every app on every device" is not a goal.
5. **Three verdicts.** Works, works with something missing, cannot be installed. What is missing is derived from the declarations, never written by the author.
6. **A declaration is a promise; it needs evidence.** Every version of an app is run in the simulator against every model, and the measured result travels with the
   catalogue.
7. **Every firmware is the SDK plus an app.** The SDK stays and the app is exchanged without touching it. Boards differ only in who can choose the app: the board
   itself (it has a store), or only someone outside it. One catalogue and one rule serve both ([the model](#every-firmware-is-the-sdk-plus-an-app)).
8. **An app has two parts, and the host has an SDK too.** A device part and an optional host part, in one package and one version. At install the platform splits
   the package: the host (the computer that runs the Hub) gets the host part, the board gets the device part. The host part brings the host data the device part
   needs and registers what it requires and what it provides, like any capability ([the host part](#the-host-part-of-an-app-and-the-host-sdk)).
9. **Clean first.** [What is not clean today](#what-is-not-clean-today) is the first stage: it makes today's answers correct and it is the ground for every later
   stage.

## What exists today

| Exists | Where | Note |
|---|---|---|
| The capability contract | [`contract/capabilities.toml`](../../deps/edgeweave-sdk/contract/capabilities.toml) | Kinds, methods and `spec` fields are defined only here |
| A device declares capabilities | `[[capability]]` in a board profile | Width, height, palette, refresh, `emissive`, touch, buttons |
| An app declares needs | `[needs.<name>]` in `app.toml` | `kind`, `count`, `optional`, `where` |
| Matching a condition | `match_where` in [`hub/directory.py`](../../hub/directory.py), `ew_where_match` in the system layer | Equal, `min`, `max`, `has`; the Hub and the device follow the same rule |
| The rule of binding | [`hub/binding.py`](../../hub/binding.py) | The device's own providers first, then the pool; one definition |
| Planning an install of an app whose Lua runs on the Hub | [`hub/deployplan.py`](../../hub/deployplan.py) | Pure functions: which capability each need binds to (with `where`), which devices fit and why not, what is borrowed, which outputs the app takes over, which permission classes it uses |
| Trying the version before that install | [`plugins/tryout.py`](../../plugins/tryout.py) | An extension point: a plugin that has devices to try apps on runs the version there first, and a refused picture or an error stops the install; without one the step is skipped and the install says so |
| Several apps on one screen | `weave deploy schedule` | Time slots with pages; the pages are apps and two keys turn them |
| The device store's decision | `fit` in [`hub/appinstall.py`](../../hub/appinstall.py) | A dry run of `deployplan.verdict` (stage 0): answers `fits`, `reasons` and `room` for an app that is put on the device |
| Permissions | `[permissions]` in the contract, confirmed at install | Derived from the needs; an app does not list them twice |
| Layout from the screen's facts | `weave.layout`, `weave.ui`, `weave.layout.theme(spec)` | Colours and text sizes come from `spec`; a part of the kit reports the height it used |
| Chrome drawn by the system | `ui.chrome`, `sys.softkeys` | An app gets the rectangle it may draw in |
| The simulator | `weave app test`, simulated boards | The system layer's own C runs on the computer; simulated boards of different sizes and palettes exist |

The design has to hold for devices that differ in every dimension this page cares about. Four kinds are enough to test it; none of them is a particular product:

| Kind of device | Size | Colour | Speed | Input | Who chooses its app |
|---|---|---|---|---|---|
| A hand-held device with a reflective screen | regular | two colours | partial refresh, can be operated | touch and a few keys | the device itself (it has a store), or from outside |
| A wide, low, lit strip on a desk | strip | many colours | immediate | touch | only from outside |
| A wall panel that sleeps between updates | regular | a few colours | many seconds a refresh | a few keys | only from outside |
| A small tag | small | a few colours | full refresh only | one key | only from outside |

### Two ways an app reaches a device today

Both use the same `app.toml`, the same `weave` module and the same kit. They grew apart and each has parts the other lacks. The left column is what the platform's
guides call "an app that runs on the Hub": its Lua runs in a process the Hub starts and the device receives scenes.

| | The Lua runs on the Hub ("Install on device") | The app is put on the device (the store) |
|---|---|---|
| For | Any board with a screen | A device with the system layer |
| Where the choice is made | The workbench, `weave deploy` | The store app on the device, `weave app` |
| Does it fit | `deployplan.verdict`: binds every need with `where`, says what is missing and what is borrowed | The same `deployplan.verdict` (`appinstall.fit` is a dry run of it; it used to ask only whether the kind exists) |
| Evidence | A simulated check before the install | None |
| Permission classes | The four of the contract | Three of its own |
| Several apps on a screen | A schedule of pages | The home page and its launcher |
| Offline | No: the Lua runs on the Hub | Yes |
| System services (chrome, soft keys, widgets, notifications, the app's own settings page) | No | Yes |

## What is not clean today

Each row was checked against the code. Two faults repeat: one thing has two owners, or a fact of one device sits in a generic layer. These are fixed first
([stage 0](#stages)).

| # | Problem | Evidence | Fix |
|---|---|---|---|
| 1 | Two planners | `deployplan` plans an install of an app whose Lua runs on the Hub and honours `where`; `appinstall.fit`, written later for apps on the device, only asks whether a kind exists. The device's `bind` checks `where` at launch, so the store can say "fits" for an app that is stopped at launch | One planner for both ways; `fit` is a dry run of it. **Done (stage 0):** `deployplan.verdict` is the rule; `appinstall.fit` and the launch in `hub/devbind.py` ask it, the workbench's check asks the two functions it is made of (`node_fit`, `missing_needs`) (`tests/test_one_planner.py`) |
| 2 | The system layer's capabilities are assumed on every device | `local = true` in the contract is documented as "the Hub does not look at the device's declaration". `haptic.pulse` is local, so a board without a motor fits an app that requires it | The device declares what its system layer provides. `local` keeps one meaning: not routed through the pool |
| 3 | Key numbers of one device in the contract | `sys.softkeys` is defined by two numbered keys of one device: its fields are named after them and its text gives their positions | Soft key *slots*; how many and where is the device's fact. The old fields stay for compatibility |
| 4 | Pixels of one device in the contract | `ui.widget` defines its sizes `small` and `wide` in the pixels of one screen | The size names stay in the contract; the device reports the pixels |
| 5 | Two vocabularies for permissions | An install of an app whose Lua runs on the Hub confirms the four classes of the contract (`read`, `control`, `capture`, `network`); an app on the device has three of its own (`net`, `notify`, `control`), mapped by kind name in `permissions_used` | One list, in the contract, each class with the label an owner sees; the mapping is read from the contract |
| 6 | Requirements written as comments and enforced at run time | The photo example says "every screen that accepts images; others are skipped" in a comment and skips in `main.lua`. The condition syntax exists and is not used | Write them as `where`; then the store can see them |
| 7 | Two owners for what a key means | A board profile says `label = "NEXT"` to state a use; the system layer has a second table of roles that the Hub cannot see. Apps find a key by its label | Roles are declared once, in the device description, visible to the Hub. Apps receive intents, not key names ([operating](#adapting-how-the-app-is-operated)) |
| 8 | A generic reference written as one device's | [app-api.md](../reference/app-api.md) states the screen size, the colour depth and the key numbers of one device as conventions of every app | Generic rules stay in the platform; one device's facts move to that device's repository |
| 9 | Two systems for text size | A scene's `text` uses `small`, `medium`, `large`; `raster.text` uses pixels (16, 20, 28, 96) | The kit speaks of roles (title, body, note, large number); the device maps them to sizes |
| 10 | "Can it be installed" is decided in three places | Capabilities by the Hub's `fit`; free space by the store app from `sys.status.storage`; the device decides again in `sys.install.begin` | All of it in the one rule; the store shows the answer. **Done on the Hub (stage 0):** the rule takes the device's reported storage and the package size (`storage_room`, `room` in the catalogue row); a device product's own store app still has its own copy of the check and is to show `room` and `reasons` instead; `sys.install.begin` stays as the last guard |
| 11 | The simulated check covers one way only | An app the Hub runs is checked on a simulated device before the install; an app that is put on a device is not | The same check for both ([evidence](#evidence)) |
| 12 | The host assumes Linux in many places | The Lua runtime's platform layer is POSIX only; the Hub's state lock uses a POSIX file lock; host status reads `/proc`, `hwmon` and a service manager; text rendering looks for fonts at Linux paths; serial ports are found by Linux device names; configuration and state paths follow one desktop convention; the always-on Hub is a Linux service unit; the build needs `gcc` and `make` | One platform layer on the host, the only owner of every difference between systems ([below](#linux-macos-and-windows)); everything else calls it; the test suite runs on all three systems |

## Goals

**To reach**

- An author writes an app once and declares it clearly; the store gives a definite answer for every device.
- An app made of the kit's parts needs no change for another screen or another way of operating it.
- A new kind of hardware (a speaker, a microphone, pins) follows a fixed recipe and does not change the architecture.
- The decision works without the device: asleep, offline, or on a web catalogue.
- An app that needs data only the host can reach brings its own host part; it does not wait for someone to install a plugin.

**Not goals**

- Every app on every device. An app designed for one screen (a control strip, a reader, a game) stays legitimate; the store says where it cannot be installed.
- Making a device that works well today worse in order to be general.
- An app that knows a board name or a technology name.
- A permission question for every kind of hardware. Permission classes stay at five or fewer.
- Background apps and anything about selling apps or accounts (closed services attach as plugins, see [architecture.md](../architecture.md)).

**Failures, even if it works**

- Every app looks the same: a list.
- The store says an app can be installed and it cannot be used.
- An author has to fill in a large form to publish.

## The model: three descriptions, one rule

```
 the app (what it requires)     the device (what it has)        the pool (what can be lent)
   shapes: app, widget, page      screen traits, input            another device's sensor or speaker
   UI level and range             what the system layer provides  host services
   needs                          memory, storage, contract version
          \                              |                              /
           \_____________________________|_____________________________/
                                         v
                         one rule (one planner, a pure function)
                                         |
               +-------------------------+--------------------------+
               v                         v                          v
        the store shows            the install checks         the launch binds
        the verdict                (the same answer)          (the same answer)
```

- The rule is today's planner (`deployplan`), made the only one and moved to where both ways can call it: a pure function (no network, no files) with one set of
  shared test vectors. The device's C only does the launch part and is checked against
  the same vectors, the way `match_where` and the settings declarations already work.
- The Hub, the command line, the workbench and any catalogue a plugin adds call it. A plugin only receives the verdict; the platform does not
  need to know the plugin.

**The verdict** (for programs; a screen shows a few of these)

| Field | Meaning |
|---|---|
| Verdict | works, works with something missing, cannot be installed |
| Per shape | whether the app, the widget and the page each work |
| Chosen by | the device itself, or only from outside ([the model](#every-firmware-is-the-sdk-plus-an-app)) |
| Works without the Hub | whether the app's Lua runs on the device |
| Source of each need | this device, its system layer, lent, none |
| Missing | optional needs nobody provides (a speaker, say) |
| Needs the Hub | needs that are only met by lending; gone when the Hub is unreachable |
| Blocked by | fixed codes with data, not sentences |
| Verified | whether this version ran against this model in the simulator ([evidence](#evidence)) |

## What an app declares

`app.toml` stays; only what is needed is added. An app without the new fields behaves as it does today.

```toml
id = "countdown"
name = "Countdown"
version = "1.2"
requires_contract = 2         # exists: the lowest contract version (the same word as in plugin.toml)

[shapes]                      # new: the shapes this app offers
app    = true                 # interactive: the foreground of one device
widget = ["small", "wide"]    # a card on the home page (replaces [widget] sizes)
page   = true                 # a page that only shows; nobody operates it

[ui]
chrome = "full"               # exists
level  = "kit"                # new: kit, adaptive or fixed
# only for adaptive and fixed; a kit app does not write these
# size  = ["regular", "small"]       # the sizes it supports
# input = ["pointer", "keys"]        # the ways of operating it handles itself
# speed = "paper"                    # the slowest screen it accepts: still, paper or live
# color = "two"                      # the fewest colours it accepts: two, few or many
# [ui.where]                         # for fixed: conditions on the screen's spec, the syntax of needs.where

[needs.http]                  # exists: a capability the app uses
kind = "net.http"

[needs.speaker]
kind     = "audio.out"
optional = true               # works without it; the store shows "missing: speaker"

[needs.temp]
kind = "sense.temperature"
own  = true                   # new: must be this device's own, a lent one is not accepted
```

Three ideas are new.

- **Shapes.** Three kinds of app already exist without names: the interactive app, the widget on a home page, and the page that only shows (the pages of a
  screen's schedule are this). **One app can offer several shapes at once**, from one package: a countdown is a page on a wall panel, a widget on a home page and an
  interactive app where it can be operated. The store judges each shape by itself and installs the ones that fit the device: a panel that needs many seconds
  for a refresh cannot serve the interactive shape and serves the page shape well.
- **A surface is one thing.** An interactive app requires *a surface*: a screen, the inputs of that screen and its chrome. It no longer asks for the screen, the text
  renderer, touch and each key one by one (half of the needs of a typical device app today are there only for the screen). `[needs]` keeps the real resources: network,
  sensors, sound, the Hub's services. This also removes a binding that makes no sense: touch lent by another device.
- **The author does not fill in resources.** Peak memory and package size are measured when the app is packed and written into the catalogue (the device already
  records `lua_peak_kb`).

## Every firmware is the SDK plus an app

The firmware of every board is two layers: the SDK, which stays, and an app, which is exchanged without touching the SDK. This is the model the rest of the page
follows. Boards differ in one thing only: who can choose the app.

| Who chooses the app | How |
|---|---|
| The device itself, and anyone outside it | Its own home page and store; also the workbench and the command line |
| Only someone outside the board | The workbench, the command line, a schedule; later the store of another device |

- **Exchanging an app is never a firmware update.** This already holds on every board: an install takes effect without flashing, and a firmware is built once per
  model, independent of the apps. Anything that would tie an app to a firmware image breaks the model. Only the system's own apps (the home page, the settings,
  the store) are part of an image.
- **A board that cannot choose by itself lacks a store on it, not an app.** The catalogue and the verdict cover it like any other device; its store is wherever the
  choice is made.
- **The SDK is the layer every app has in common**, on every board. That makes it the layer that carries portability: an app is written against the SDK, never
  against a board.

**Where the Lua of an app executes is not part of the model.** Today it differs (read from the firmware, not a goal): on a device with the system layer the Lua runs on
the device; on a board without it the board draws scenes, decides the refresh, handles touch, keys, the backlight, sleep and wake, and the Lua that decides what is on the
picture runs in a process the Hub starts. In both cases the app is exchanged and the SDK stays. The verdict still states it, because it decides whether the app works
when the Hub is unreachable.

## The host part of an app and the host SDK

Many features need data that only the host can reach: a web service with a key, a large download that has to be cut down, a file on the computer, a service on the
local network. Today the only way to bring such data is a plugin: trusted Python that the owner installs separately, and "a plugin carries no apps". An app cannot
bring its own host data, the Lua that runs on the Hub has no network, and when the plugin is missing the verdict can only say "cannot be installed".

### One package, two parts

| Part | Runs on | Written against | Does |
|---|---|---|---|
| Device part | The board (or, on a board whose app is chosen from outside, wherever its Lua runs today) | The device SDK: `weave`, the kit, the device's capabilities | The picture and the input |
| Host part (optional) | The host: the computer that runs the Hub | The host SDK | Fetches, keeps and prepares data; provides it to the device part as capabilities |

- **The platform splits the package at install.** The host gets the host part, the board gets the device part. Both have the same version and are installed,
  updated, rolled back and removed together; a failure on either side leaves both on the version they had.
- **An app with only a host part** is what the platform calls today "an app that runs on the Hub": its Lua drives screens from the pool. The model does not need a
  third kind of app.
- **An app with only a device part** is what is put on a device today.

### What is registered

Everything is declared in `app.toml`, so the one rule sees it and an author writes nothing twice:

```toml
[needs.screen]                # the device part's needs, as today
kind = "display.scene"

[host.needs.web]              # new: what the host part requires from the host
kind = "host.http"

[host.provides.feed]          # new: what the host part provides to the device part
kind = "app.feed"             # in the app's own namespace; no other app can bind to it
  [host.provides.feed.methods.latest]
  args   = { limit = "int?" }
  result = { items = "list<any>" }
  [host.provides.feed.data.changed]
  type = "int"

[needs.feed]                  # the device part binds to its own host part like to any capability
kind = "app.feed"
```

- A kind the host part provides uses the contract's syntax and lives in the app's own namespace; it binds only to the device part of the same app. The two parts
  have one version, so they never disagree about it and the contract version is not involved.
- The verdict gains one source, "this app's host part", with the condition "needs the Hub": when the host is unreachable the device part sees the capability
  offline (`on_link` exists) and keeps working with what it has.
- Shared host data that many apps use (text rendering, a photo library, a home automation service) stays where it is: a capability of the platform or of a plugin.
  The host part is for what belongs to one app.

### The host SDK

The host part runs in the Lua runtime that already runs apps on the Hub: the same language, the same `weave` module, the same sandbox (it reads only its own folder).
On top it gets host capabilities, each declared under `[host.needs]` and checked like any other:

| Capability | For | Permission class |
|---|---|---|
| `host.http` | Requests without the device's size limits; responses cached on the host | network |
| `host.files` | A folder of its own on the host; nothing outside it | read / control |
| `host.secret` | A setting the owner types once on the host (an API key); it is never sent to a device | none (the owner enters it) |
| `host.timer` | Runs while the device sleeps; prepares data before the device wakes | none |
| Capabilities of the pool | Host services and plugins, as today | as declared |

- **Background work happens here.** A device sleeps; the host part keeps the data fresh, and the device reads it when it wakes. This covers most of what a background
  app model on the device would otherwise be needed for.
- **The host part does not draw.** It provides data; the device part decides the picture. An app that wants the host to draw (a picture converted for a screen) uses
  a capability for that, as `photo.library` does today.
- **Plugins stay** for what a sandbox cannot do: a driver, a library in another language, a new kind every app can use. A plugin is trusted and installed by the owner;
  a host part is sandboxed and installed with its app.

### Easy to install, easy to package

The host is somebody's own computer, so both the host part and the host itself have to install on the computers most people have, without a compiler or a
language environment to set up.

**The host part is files, nothing else.** It is Lua in the app's package, next to the device part, listed in the same manifest with sizes and hashes. It has no
dependencies of its own, no build step and no per-app environment: installing it is copying files, removing it is deleting them. Every library a host part may use
is in the host SDK, so two apps can never need two versions of the same library.

| Language of the host part | Install on most computers | Package with the app | Safe to install from someone else | Verdict |
|---|---|---|---|---|
| **Lua in the existing runtime** | Nothing to install: the runtime is part of the host | Files in the app package | Sandbox, declared needs | **Proposed** |
| Python, like plugins | A Python environment; every app brings its own libraries, which conflict | Per-app environments, large | Full trust on the owner's computer | Stays for plugins only |
| JavaScript with a runtime | A large runtime on every host | Package plus its dependencies | Depends on the runtime | No |
| WebAssembly | A runtime inside the host | One binary file | Sandbox | A later option for heavy work (any language compiles to it); not now |

**The host itself is one download.** Today a host needs `git`, `gcc`, `make`, Python with Pillow and a CJK font, and has only been run on Linux. For most people the
host has to come as one self-contained bundle per system (Linux, macOS, Windows) with the Lua runtime already built, its own Python, a font and the Hub, and a
container image for a machine that is always on (a small server or a NAS). The developer path (`git` and `make`) stays as it is.

**The host SDK hides the system.** A host part never sees a system path, a shell or a system service. Files are its own folder, wherever the system keeps
application data; a secret is kept where the system keeps secrets when it has such a place; timers belong to the Hub, not to the system scheduler. The same host
part therefore runs unchanged on every system the host runs on, and in the simulator.

### Linux, macOS and Windows

The host runs on Linux, macOS and Windows, with the same behaviour and the same app packages. That is a requirement, not a later port.

- **One owner for every difference between systems.** A platform layer on the host is the only code that knows which system it runs on: where application data,
  configuration and state live, how a file is locked, how a secret is kept, how serial ports and Bluetooth are found, where fonts are, what the machine's status
  is (processor, memory, temperature), and how the always-on Hub is started (a service on Linux, a login item on macOS, a service or a task on Windows). The Hub,
  the command line, the providers and the host SDK call it; none of them tests the system themselves. This is the host's counterpart of the board layer.
- **The Lua runtime gets one platform file per system family** (POSIX for Linux and macOS, one for Windows) behind the interface it already has; the rest of the
  runtime is portable C and stays one copy.
- **What cannot be the same says so.** A capability a system cannot provide (a reading that one system does not expose, say) is left out of that host's
  declaration, the way a device leaves out what it does not have; the verdict then says what is missing. A field is never made up.
- **Proof.** The test suite, the simulated check and building the bundle run on all three systems on every change; a source guard keeps system-specific calls
  out of everything except the platform layer, the way the firmware guards keep board code out of the SDK.

### What the host must offer

| | |
|---|---|
| A host | The verdict needs to know whether the owner has one. Without a host, an app with a host part is "cannot be installed" (or "works with something missing" when its device part declares the host part optional) |
| Limits | Memory, disk and request rate per host part, declared by the host like a device declares its limits |
| Simulation | The host part runs in the simulator with fixture data (`sandbox`, as providers do), so the simulated check covers both parts |
| Trust | A host part from someone else runs on the owner's computer: the sandbox, the declared needs and the permission classes are what make that acceptable |

## What a device declares, and the traits of a screen

**The device description** is one document per device, declared by the device (its firmware). The Hub keeps a static copy per model so that it can decide without
the device.

| Content | Today | To add |
|---|---|---|
| Capabilities and their `spec` | Declared to the Hub | A few facts (below) |
| What the system layer provides | Not declared; the Hub assumes it | The list (row 2 above) |
| Key roles, the number of soft key slots | Only in the system layer's C | Declared (rows 3 and 7) |
| Whether apps run on the device, memory limit, package limit, free space | Constants or run-time queries | Declared (row 10) |
| Contract version | Exists (`Manifest.contract_version`) | Nothing |
| Power: battery or mains, whether it sleeps | `sleepy` exists; the power source does not | The power source |

A new optional field that a device sends raises `contract_version`, as the contract's evolution rule says.

**A screen declares facts; the rule derives the steps**, in the spirit of `emissive` today ("a fact; the app chooses the colours"). Optional facts to add to
`display.scene.spec`: the physical size (diagonal in millimetres), how long a partial and a full refresh take, and whether the picture stays without power.

| Trait | Steps | Decides |
|---|---|---|
| Size | tiny (a few lines of text), small (one value and its label), regular (a page of rows), strip (very wide and low, or very tall and narrow) | Layout. A touch target is sized from the physical size, never from pixels alone |
| Colour | two, few (three to seven named colours), many | Colours, how a picture is converted |
| Speed | live (a lit screen), paper (a partial refresh within a second), still (seconds) | Whether it can be interactive, whether anything moves, how often it may update |
| Input | pointer (touch), keys (how many, with or without a confirm key), none | [Operating](#adapting-how-the-app-is-operated) |

Why not "LCD" and "e-paper": a reflective LCD is not lit and is fast; colour e-paper is too slow to operate; two-colour e-paper with partial refresh can be used
like a phone. No technology name fits all three, the four traits do. Three more traits that are easy to forget: whether the screen is lit (`emissive`, exists),
whether the picture stays without power (a lock screen and a page rely on it), and the orientation.

## Adapting the picture

### Three ways

| Way | What | Gain | Cost |
|---|---|---|---|
| A. Facts only | As today: the app reads `spec` and decides | Nothing to build; all freedom | Every app solves it again; most authors serve only their own device; the store can only trust the declaration |
| B. Everything semantic | An app only says "a list and three buttons"; the system decides the picture | Every app runs everywhere | Every app looks the same; a control strip, a reader or a lock screen cannot be expressed; the kit and every system app are rewritten |
| **C. Three levels (proposed)** | The table below | Builds on the kit that exists, step by step; honest about apps that cannot be general | Each level has to state exactly what the system guarantees |

Why C: the parts of `weave.ui` already report the height they used, `ui.paginate` exists, and every part registers a hotspot for what can be activated. What is
missing for "no coordinates" is one stack container (the parts placed one under the other, split into pages when they do not fit), not a new toolkit. B produces the failures listed under [Goals](#goals). A is today, and portability does not
happen by itself.

A layout system is not a UI toolkit, so this stays inside "the platform does not invent a UI toolkit" of the architecture. Two rules follow from "do not make the
wheel again": the container uses the model everybody knows (rows and columns with a gap and a part that grows, the small subset of the web's flexible box), not a
new one; and if more than layout is ever needed, an existing toolkit is put on top instead of writing one.

| Level | How the app is written | The system guarantees | How the store decides |
|---|---|---|---|
| `kit` | Only the kit's parts, in a stack container, no coordinates | It works for every size, colour, speed and input | By the needs only |
| `adaptive` | Its own layout, branching on traits | Facts and parts | By the range the app declares |
| `fixed` | Drawn for one screen | Nothing | The screen has to match `[ui.where]` |

### Who handles what when an app for a lit colour screen meets e-paper (`kit` level)

| Difference | Fast colour screen | E-paper | Handled by |
|---|---|---|---|
| Colour | Semantic colours (accent, warning, good) | Two colours and a style: inverted, a thick frame, a dashed frame | The theme (`weave.layout.theme` exists; semantic colours are added). Rule: a meaning is never carried by colour alone |
| Long content | Scrolls | Pages | The stack container |
| Continuous input | A slider, dragging | Plus and minus | The part picks its style from the speed |
| Movement, pressed state | Yes | No | The kit |
| Update rate | Any time | Merged and limited by the system (a progress bar, say) | The system; the app calls as before |
| Afterimage | None | The debt and the cleaning refresh | The system (exists) |
| Background | Dark | White | The theme (exists) |
| Pictures | As they are | Dithered to the panel's colours | Conversion on the host (`photo.library` does it; made general) |
| Icons | Colour | 1 bit | A package carries 1 bit as the baseline and may add colour |

The other direction has its own trap: an app that assumes the picture stays is dark on a lit screen once the screen is off, and keeping it on costs power. That is
why "the picture stays without power" is a trait.

## Adapting how the app is operated

**An app receives intents, not key names and not coordinates.** A `kit` app already gives every part that can be activated a function (a hotspot), so operation by
keys can be added by the system without changing the app.

There are six intents: activate, previous, next, back, adjust (plus and minus), home. Home always belongs to the system.

| The device has | Move | Activate | Back |
|---|---|---|---|
| Touch | Not needed | A tap | The title row's back mark |
| Touch and page keys | The keys stay page keys | A tap | The back mark |
| One key | A short press is next (wraps around) | A long press | A "back" item is added at the end of the page |
| Two keys (previous, next) | A short press | A long press on next | A long press on previous |
| Three or more with a confirm key, or a rotary knob | Previous and next, or turning | Confirm, or pressing | A long press on confirm, or a back key |
| Nothing | | | Only the page shape |

- One rule, in the key routing of the system layer, driven by the roles of the device description. The role table gains "confirm" and "back".
- Without touch the system moves a focus between the hotspots and draws the focus mark; past the end of a page it turns the page. On e-paper every move is a partial
  refresh, so **the interactive shape needs at least the speed "paper"**. A "still" panel gets the page shape with "one key, one action" (a key that acknowledges
  what the page shows). The focus mark is small (a mark at the side, not an inverted row), so it adds little afterimage.
- Soft keys become slots instead of numbered keys. A page with "one key, one action" uses them too.
- Text: an on-screen keyboard needs touch. On a device without touch, text is entered on the host or a phone (the settings page is already drawn by the system and
  the workbench can edit the same settings). An app that requires text input is "works with something missing" or "cannot be installed" on such a device.
- A gesture (swipe, long press, drag) always has an equivalent part that can be activated. A check enforces it.
- An `adaptive` or `fixed` app that handles keys itself subscribes to the intents; it no longer finds a key with `where.label`.

## Hardware: network, sound, microphone, Bluetooth, pins

**An app declares what it wants to do, not a chip.** The contract already works this way: an app requires `net.http` and never controls the radio.

| Hardware | Not like this | Like this | Today | Mind |
|---|---|---|---|---|
| Wi-Fi | "needs Wi-Fi" | `net.http`: it wants the network. Wi-Fi, cellular or a borrowed link is not the app's business | Exists | A lasting connection (push) is a different capability and conflicts with the power policy; decided apart |
| Speaker | "needs a speaker" | `audio.tone` (a beep), `audio.out` (play sound) | `audio.tone` exists | Exclusive; a board may share its amplifier with something else |
| Microphone | "needs a microphone" | `audio.in`, with the permission class `capture` that the contract already has | None | The system shows a visible sign while recording; a lot of data |
| Bluetooth | "needs Bluetooth" | By use: scanning, being a peripheral, a Bluetooth speaker (which is one source of `audio.out`) | None | Bluetooth already carries the link; coexistence with Wi-Fi and memory are tight. Only the most needed use first |
| Pins | "needs GPIO 5" | A board lists its *external ports* by name, never by pin number; better, a driver turns what is plugged in into a capability such as `sense.*` | None | The most dangerous one, below |

- **Pins are the only capability that can damage hardware.** A board can have a pin that, driven the wrong way, makes it impossible to flash again. Only the ports a
  board lists are reachable, nothing else, and they get a permission class of their own.
- **Exclusive resources** (a speaker, a microphone, a pin) are marked exclusive in the contract and arbitrated by the rule of binding: the foreground app gets them
  and gives them back when it leaves the foreground.
- **Lending cuts both ways.** The pool lets a device without a speaker use another device's speaker; that is what EdgeWeave is for. A lent capability is gone when the
  Hub is unreachable and is slower. The verdict separates "this device's own" from "needs the Hub", and an app can refuse lending with `own = true`.
- **Background apps come first.** Playing music, recording for a while and keeping a Bluetooth connection need an app that runs when it is not in the foreground;
  there is no such model today. Sound output and the microphone come after it.
- Each new kind follows the six steps of "Adding a capability to the platform" in the capability contract. No new mechanism.

## The store

**What it shows** (data and actions only, no explaining sentences)

| Verdict | In the list | Extra data rows on the detail page |
|---|---|---|
| Works | `Install` | None |
| Works with something missing | `Install` | `Missing: speaker`, `Needs the Hub: temperature` (the names are the `label` of each kind in the contract) |
| Cannot be installed | Not listed by default; with a dashed frame when everything is shown | `Requires: touch`, `Requires: a colour screen` |

- A device without the system layer has no store app; its store is the workbench. Both show the same verdict.
- The verdict is computed again when the app has a new version, the firmware was updated, a card was inserted or removed, or the pool changed (a lender is gone).
  An installed app that stops working is only marked; it is never removed automatically.
- An update that requires a new capability or permission: permissions have `needs_confirm` already; with a capability missing the update is not offered and the
  installed version stays.

### Evidence

A declaration is the author's promise and can be wrong. The simulated check that exists for an app whose Lua runs on the Hub (one model, right before the install) is widened:
it covers apps that are put on a device, it runs against every model when an app is packed, and its result is kept:

| Check | How it is known |
|---|---|
| It starts and draws | A scene that fails validation is rejected as a whole: an objective signal |
| Every action can be reached | The focus is walked with that model's input |
| No text leaves its box, touch targets are large enough | The scene is checked |
| Memory and package size are within the limits | Measured by the simulator |
| What it looks like | A picture |

The result is stored with the version in the catalogue. The store can show the picture of the app *on this device*. For a model that was not run the verdict follows
the declaration and is marked as not verified.

## Requirements and permissions are two things

| | Requirement | Permission |
|---|---|---|
| The question | Can this device provide it | Does the owner allow it |
| Decided by | The rule | A person |
| When | Publishing, install, launch | Install or first use |
| Granularity | Fine: every capability, every condition | Coarse: five classes or fewer (network, notifications, controlling other devices, recording, pins) |

Both are derived from `[needs]`, so an app writes nothing twice (the rule of today, kept). A declaration is also a boundary: a capability that an app did not declare
cannot be reached at run time (the behaviour of today, kept).

## What else shapes the design

1. **Who chooses the app.** Every firmware is the SDK plus an app, and the app is exchanged without touching the SDK
   ([above](#every-firmware-is-the-sdk-plus-an-app)). Anything whose Lua runs on the Hub stops when the Hub is unreachable; the verdict says so.
2. **A slow panel cannot be interactive.** That is what shapes are for; the page shape is the right use of such a panel.
3. **Lent capabilities** are gone offline, and some cannot be lent at all (touch belongs to the screen it covers).
4. **A declaration is not proof.** Hence the simulator run.
5. **Resources.** Memory, storage, the element limit of a scene, the image size limit: more often the true reason an app cannot be installed than "has no screen".
6. **Versions.** An app that uses a new method gets `not_supported` from old firmware only at run time; it has to be able to declare the lowest contract version.
7. **Power.** An app written for a mains-powered lit screen (always on, redrawing all the time) empties a battery device. The system limits by panel; it does not rely
   on the app.
8. **Text input** without touch has no good answer on the device; it goes through the host or a phone.
9. **Fonts.** Whether the device has the font itself or asks the host for every string; the latter means no text offline.
10. **Capabilities change**: a card is removed, the Hub is unreachable, a module is plugged in. The decision is not made once at install.
11. **The lowest common denominator.** Everything general means everything mediocre; the `fixed` level stays for that reason.
12. **Trust.** Once a microphone and pins are open, where an app comes from and its signature have to follow. Later, while apps are only one's own.
13. **Proof on hardware.** The claim to prove is one app on two different physical devices, one that chooses its own apps and one whose app is chosen from
    outside. Until then all of this is reasoning.

## Decided

| Question | Decision |
|---|---|
| How the picture adapts | Three levels (C). A layout system is not a UI toolkit; reuse a known layout model, and put an existing toolkit on top if one is ever needed |
| What is the firmware of a board | The SDK plus an app. The SDK stays; the app is exchanged without changing the SDK. It is not always the board itself that can decide the exchange: a board without a store on it has its app chosen from outside |
| Can one app have several shapes | Yes, at the same time, from one package |
| The order | Clean and decide first (stages 0 and 1), then operating, then the picture, hardware kinds last |
| Which systems the host runs on | Linux, macOS and Windows, with the same behaviour and the same app packages |
| On a board whose app is chosen from outside, where the app's Lua runs | As today, on the Hub; on the board once a board has room for the runtime and has to work without the Hub. Either way the app is exchanged without touching the SDK, never built into the image |

## Open decisions

| # | Decision | Options (the first is proposed) | Decides |
|---|---|---|---|
| 1 | How far pins are opened | **Only the external ports a board lists, through drivers**; not at all; everything | Safety, the permission class, what a board profile gains |
| 2 | The language of the host part | **Lua in the existing runtime, with the host SDK**: nothing to install, packaged as files, sandboxed ([why](#easy-to-install-easy-to-package)); Python like plugins; WebAssembly later for heavy work | What an app from someone else may run on the host, and what every host has to carry |
| 3 | How the host is distributed | **One self-contained bundle per system (Linux, macOS, Windows) plus a container image**; the developer path only, on all three systems | Whether people without development tools can have a host at all |

## Stages

Each stage can ship and be accepted by itself.

| Stage | What | Done when |
|---|---|---|
| 0 Clean | The rows of [What is not clean today](#what-is-not-clean-today), the one planner first. No new feature | For every existing app and every model the answer is the same from the workbench, the device store and the launch; the SDK boundary test keeps one device's numbers out of the contract |
| 1 Decide | One catalogue for both ways, the device description, screen traits, the three verdicts with where the app runs, shapes, `requires_contract` (exists), a command line that lists the verdict for any app on every model | The command line lists the verdict and the codes for any app on every model; the store and the workbench show the same list and what is missing |
| 2 Operate | Intents, focus, the table of keys, soft key slots | With touch switched off in the simulator, every system app can be used to the end with keys only |
| 3 Picture | The stack container, sizes, semantic colours, scrolling becomes paging, limited updates | Two existing apps draw a valid picture on two other simulated boards without a change to the apps |
| 4 Evidence | The simulated check for both ways and against every model, pictures in the catalogue | Packing produces the result for every model; the store shows the picture for its own device |
| 5 Proof on hardware | One `kit` app, unchanged, on a device that chooses its own apps and on a board whose app is chosen from outside | Pictures read back from both physical devices |
| 5b The host part | Splitting the package at install, `[host.needs]` and `[host.provides]`, the host SDK (`host.http`, `host.files`, `host.secret`, `host.timer`), both parts in the simulated check | One app with a host part, installed once: the host has the host part, the device has the device part, the device shows data that only the host can reach, and both roll back together |
| 5c The host for everyone | The self-contained bundle per system and the container image; the host SDK on the platform layer of each system | On a fresh computer of each system, with no development tools: install the host, add a device, install an app with a host part |
| 6 Hardware kinds | Sound output, the microphone, external ports, Bluetooth, each by itself; background apps before them | Each accepted by itself |

## One thing, one owner

| Thing | Owner | Where |
|---|---|---|
| The words: kinds, trait fields, permission classes, intents | The contract | `contract/capabilities.toml` (SDK) |
| What a device has | The device (declared by its firmware); the static copy of a model comes from its board profile | The board profile, the system layer's shell, the manifest |
| What an app requires and what its host part provides | The app | `app.toml`, compiled to `app.cbor` by the one loader |
| Splitting a package: host part to the host, device part to the device | The installer | One install for both parts, one version |
| Host data that belongs to one app | That app's host part | The host SDK |
| Host data every app can use | The platform or a plugin | Providers |
| Every difference between Linux, macOS and Windows | The host's platform layer | One module on the host, one platform file per system family in the Lua runtime |
| Whether it can be installed, what is missing, where it runs | The rule (one planner, a pure function) | Called by the workbench, the device store, the command line and catalogues |
| Binding at launch | The Hub's rule of binding; the device's system layer for its own providers | `hub/binding.py`, the system layer |
| How the picture adapts | The kit and the system layer | `weave.ui`, the system layer |
| One device's numbers (keys, soft key positions, widget pixels) | That device | Its own repository |
| The evidence | Packing | The catalogue |
| The store's screens | They only show the Hub's verdict | The store app, the workbench |
