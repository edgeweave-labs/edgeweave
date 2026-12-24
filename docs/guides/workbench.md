# The workbench

The workbench is the EdgeWeave platform's web interface. Open it and you see the screen of every device as it is right now, you can press its
buttons, see what each app is doing and, when something goes wrong, see where. It is a client of the Hub, like the `weave` command line; it adds no
back door.

```
bin/weave ui
```

It prints an address such as `http://127.0.0.1:41873/`; open it in a browser. Press Ctrl-C to stop: only what this run started is shut down.

## Start it

| You run | What happens |
| --- | --- |
| `weave ui` with no Hub running | It starts a Hub of its own. Devices can connect to it, and its state is kept in its own folder. |
| `weave ui` while a Hub is running | It attaches to it. Attached to the **Live** Hub (`weave hub --production`) it also shows physical devices and can install apps on them. |
| `weave ui --state-dir <state-dir>` | Its own Hub keeps its state in `<state-dir>` (default: `ui-state` next to the connection file). Pointing it at the Live Hub's state folder is refused (see below). |

Options (`weave ui --help`):

| Option | Meaning |
| --- | --- |
| `--host ADDRESS`, `--port N` | Where to listen. Default `127.0.0.1` and a free port. **There is no login**, so do not listen on a public network. Use a private network (for example a VPN) when you want to open it from a phone. |
| `--allow-host NAME` | Besides IP addresses, accept this host name in the address bar (the workbench checks the `Host` header). |
| `--state-dir DIR` | Where the Hub the workbench starts itself keeps its state (default: `ui-state` next to the connection file). With a Hub already running it attaches to that one and starts nothing. `--state-dir` pointing at the Live Hub's state folder is refused: to look at the Live Hub, start it first and run the workbench without `--state-dir`, or name its file with `--hub-file`. |
| `--no-vibe` | Leave out "say one sentence to build an app" ([vibe-mode.md](vibe-mode.md)). |

Starting the Live Hub first is still the supported order: the workbench then attaches to it right away. A workbench that is already running on its own Hub when the Live Hub comes up drops its own Hub and follows it; no restart is needed. To tie a workbench to one particular Hub, name its file: `weave --hub-file <state folder>/hub.json ui`; it runs its own Hub there until the Live Hub is up, then follows it.

Known limitations of following the public design: if the Live Hub writes its file while the workbench's own Hub is still starting, the workbench's file briefly overwrites it; the Live Hub writes it back and the workbench follows, so it converges instead of looping, but the file flaps once. A signal that arrives before the workbench is up, or a second signal while it is shutting down, kills the process outright (the Live Hub keeps its own signal handling and is not affected); start the workbench again afterwards.

The language of the interface follows the browser's choice in the switch at the bottom of the sidebar; the command line follows `EDGEWEAVE_LANG`
(English by default, `zh-TW` for Traditional Chinese). Words follow [../reference/glossary.md](../reference/glossary.md).

### Inside another program

A program that embeds the workbench can put one object in front of it: `workbench.session.run(..., front=front)`. `async front(req, answer)` gets every
request of the port (pages, API, event streams) after the checks of the `Host` and `Origin` headers, and returns the answer; `await answer(req)` is the
workbench's own. `weave ui` uses none.

When the people who open the pages are not the person who runs the program, the program also calls `plugins.offers.only(kinds, folder)` before anything
else. Only what it names is then offered:

| Kind | What it is |
|---|---|
| `agent` | starts an AI agent on this computer: "say one sentence", and "Generate with AI" in the model library |
| `machine` | builds firmware on this computer or writes to a device on its USB port |
| `lan` | calls an address inside this network that somebody types in (devices with a launcher) |

The pages then also leave out where files are on this computer, the port of the Hub and which commits run, and the host services read their settings and photos from `folder`.

- A route whose kind is not offered is an address that does not exist, and so is a route that nobody has put into the table in `workbench/routes.py`.
- An agent, a build or a flasher also refuses where it starts, whichever way it was asked for.
- `folder` stands in for the folders and settings of the person who runs the program (`edgeweave.toml`, plugins, apps, models, state folder).
- A Hub that is already running is attached to only when it runs without plugins of its own (`plugins` in its `hub.json`). One from before that entry
  existed is refused too.

Without that call, on your own computer, nothing is held back and none of this applies.

## The pages

The sidebar (a tab bar at the bottom on a phone) has six entries. At the bottom of the sidebar a dot shows whether the workbench is connected to
the Hub.

### Home

The top is the box "What do you want to make?" ([vibe mode](vibe-mode.md)). Below it is what you did lately, newest first: every app and every device once,
with the last thing that was done and when. An app you changed (with a sentence or by a commit), installed, went back to an older version of or tried on a
device opens its page, where you go on; a device you last used from the workbench or with `weave` opens its own page. All of it comes from records the platform keeps
anyway: the app's repository and conversation, the install history and the operations record of the device. When there is nothing yet, the page says how to start.

Devices are not listed here. One line appears when a device you added needs attention: a sleeping device the Hub lost, another one that has been
offline for more than a day, or a battery at 15% or less. It opens the device, or the Devices page when there are several.

A plugin can offer **widgets** for this page ([write-a-plugin.md](write-a-plugin.md#a-widget-for-the-home-page)). None is there by itself: **Add a widget** lists what is
offered, the X takes one off again, and the browser remembers your choice. Without such a plugin the button is not there.

### Devices

The page lists your devices. **Screens** (`#/devices/screens`) shows them as cards with their picture and controls, and tells which Hub you are looking
at: **Live** (the Hub that physical devices use) or one for trying things out. There, devices are grouped: physical devices, devices not added yet (the Live Hub sees them, nobody added them) and host services (no
screen, for example text rendering or the photo folder). A card shows:

- the screen as it is now, enlarged by whole numbers so pixels stay sharp (e-paper and LCD look different), read back from the device
  (`display.scene.snapshot`), never drawn a second time in the browser, so a physical device shows its real picture on the same page. A screen that does not declare `snapshot` (an image-only screen) is never asked: the
  card says "This screen cannot be read back" instead;
- the name, online, asleep (with the next wake) or offline, and how long ago the picture changed. The words are the same as in
  `weave device list`: a device that sleeps between wake-ups is **Asleep** until its expected wake time has passed by too much; only then is it
  **Offline**;

"Add a device" is the three-step guide of
[add-a-device.md](add-a-device.md) (choose a model, connect, check). When you cancel or leave the guide before a device with a new pairing key has
connected, the key is withdrawn.

Click a card to open the device page: a large picture, the **picture history** (every picture the screen showed; drag the slider or step to look at an
earlier update), what the device offers, its controls and the events about it. On the Live Hub the list also supports rename, remove and restore
(removed devices can be restored for 30 days).

**Launcher devices** (a button on the Devices page, and "Apps on its launcher" on the page of a device that declares `sys.launcher`) is for a device that
keeps several apps and starts one of them. Type the launcher's address on your network; it is remembered in this browser only, the workbench and the Hub
keep none. The page lists the apps (name, version, size, which one is in use) and the free room, installs one (download address, size in bytes, SHA-256,
optional name, version and source; the device downloads the file itself), switches to one (the device restarts into it) and removes one. Switching and
removing ask first, in the page. It needs the Live Hub; `weave launch` does the same.

For a physical device, the device page also provides a **USB connection** panel (read-only at 115200 baud): it streams live serial output from the
board without writing commands, and rebooting the device does not enter download mode. If a crash trace appears in the output, it can be decoded
against the Hub's stored firmware symbols.

When the Hub restarts, the workbench shows "Hub disconnected" and connects again by itself (it reads the Hub file again, because a restarted Hub has a
new token), waiting longer between tries up to 30 seconds; the state is fetched again and the devices appear as they reconnect. There is no need to
restart `weave ui`.

### Apps

Every app of your workspace and of `examples/` is a card: its **title** and one sentence of **description** (`name` and `summary` in `app.toml`, in your
language when the app has `[i18n.<language>]`; an app without a title is shown with its id), its state, and which devices it is on. The cards come in three
groups: installed, in development, not installed yet. In a group the apps that need attention come first, with the reason on the card, and the heading says
how many there are. An app in development can be started, stopped and restarted here; one that is not installed yet has an **Install on device** button (Live
Hub); see [deploy-an-app.md](deploy-an-app.md). The page follows the light or dark setting of your system, like the whole workbench.

The **installed state** panel of an app (its page, and the page where you change it with a sentence) has a **Settings** section: every setting of the
installed version with its value now, its default and whether it was changed, a field that fits it (choice, switch, number, text; `[settings]` in
`app.toml`), **Save settings** and **Reset to default**. It is `weave deploy set`: the Hub checks the values, restarts the app and makes no new version.
A text setting whose name ends in a word such as `token`, `password` or `secret` can be replaced, but its value is never sent to the browser.

**Remove app** takes the app off one device or off all of them after a question in the page: the device keeps its last picture, and the app's data stays
unless you tick "Also delete the app's data" (only possible when no device is left).

**Restart on save** is on by default on the Hub that `weave ui` starts: when `main.lua` or `app.toml` changes, the app restarts and the picture
follows. It is what makes vibe mode feel live: the agent or you change a file and the other side shows the result at once.

The app page shows its log, what it needs and which device each need is bound to (optional needs that are not bound are marked), every picture it sent
(and whether the screen accepted it) and the button "Change it with a sentence".

#### Where it runs

On the app's page (vibe mode: right of the conversation) the block "Where it runs" lists where the app is installed:

- **Install on:** your devices, each with the Hub's check. The tick is the Hub's install
  state, not a setting of the workbench: ticking opens the usual install dialog (check, confirmation) with that device selected; unticking stops the app
  on that device only (`hub.deploy.stop` with `nodes`; the others keep it).

A row says whether the app fits (`hub.deployplan.verdict`, the one rule) and shows the shortest missing part when
it does not. Under the lists are the cards of what is shown: the picture read back from the devices.

### Model library

All models (board profiles): built-in ones, the plugins' and **my models**, each as draft or verified with the number of fields still to confirm. You can import a
`.toml` model file, or **generate with AI** a draft from a board's documents. A model page shows the chip, memory, screen, what the board can do, its
pins and where every field came from. Details: [../reference/board-profile.md](../../deps/edgeweave-sdk/docs/reference/board-profile.md).

### Debug

Three tabs:

- **Events**: a timeline in plain sentences ("comfort asked the e-paper to show a new picture: ok", "the e-paper refused the picture: element 3 is outside
  the screen"). Filter by app, device or errors only; "show low-level detail" adds the protocol-level rows; click a row for the raw data. A **rejected
  picture is drawn as an outline** with the offending element marked, so you see at a glance what went out of bounds. A red badge on the sidebar counts
  recent errors.
- **Capability pool**: which devices are connected, which capabilities and specs they offer, and which app uses each.
- **Fast-forward time**: reserved for running a 15-minute app in minutes. It is switched off, and says so, until the Hub has a clock the workbench may
  control; the workbench does not change time behind your back.

## Interface principles

- Simple, graphic, plain words. Titles name the function ("Devices", "Apps", "Debug"), not a slogan.
- No internal ids and no UTC: times are local ("3 minutes ago"); raw data appears only when you expand it.
- A near-black neutral background with a single accent color; warm colors are kept for data (errors, the reds and yellows inside a device picture).
- It must work at phone width.
- No framework, no bundler, no outside network: the server is the Python standard library, the page is plain JavaScript, live updates use
  server-sent events and the icons are inlined.
- A device can only be watched here, not pressed: what a button does is done at the device. (A plugin can add parts to these pages: [write-a-plugin.md](write-a-plugin.md#a-part-of-the-workbench).)
