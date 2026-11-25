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
| `weave ui` with no Hub running | It starts a **simulated** Hub of its own with two simulated boards (an e-paper and a color touch screen), a host-services device and the demo app `comfort`. This is the place to try things; nothing here touches a physical device. |
| `weave ui` while a Hub is running | It attaches to it. Attached to the **Live** Hub (`weave hub --production`) it also shows physical devices and can install apps on them. |
| `weave --hub-file <state-dir>/hub.json ui` | Attaches to the Live Hub whose state folder is `<state-dir>` ([../reference/production-hub.md](../reference/production-hub.md)). |

Options (`weave ui --help`):

| Option | Meaning |
| --- | --- |
| `--host ADDRESS`, `--port N` | Where to listen. Default `127.0.0.1` and a free port. **There is no login**, so do not listen on a public network. Use a private network (for example a VPN) when you want to open it from a phone. |
| `--allow-host NAME` | Besides IP addresses, accept this host name in the address bar (the workbench checks the `Host` header). |
| `--state-dir DIR` | Where the Hub the workbench starts itself keeps its state (default: `ui-state` next to the connection file). With a Hub already running it attaches to that one and starts nothing. |
| `--no-vibe` | Leave out "say one sentence to build an app" ([vibe-mode.md](vibe-mode.md)). |

The language of the interface follows the browser's choice in the switch at the bottom of the sidebar; the command line follows `EDGEWEAVE_LANG`
(English by default, `zh-TW` for Traditional Chinese). Words follow [../reference/glossary.md](../reference/glossary.md).

## The pages

The sidebar (a tab bar at the bottom on a phone) has six entries. At the bottom of the sidebar a dot shows whether the workbench is connected to
the Hub.

### Home

The box "What do you want to make?" ([vibe mode](vibe-mode.md)), your recent apps, and below them the devices. The home page tells which Hub you are
looking at. The simulated devices on it are the live Hub's too; a trial device that an app made for itself is not here but on that app's page.

### Devices

Devices are grouped: physical devices, simulated devices, devices not added yet (the Live Hub sees them, nobody added them) and host services (no
screen, for example text rendering or the photo folder). A card shows:

- the screen as it is now, enlarged by whole numbers so pixels stay sharp (e-paper and LCD look different), read back from the device
  (`display.scene.snapshot`), never drawn a second time in the browser, so a physical device shows its real picture on the same page;
- the name, simulated or physical, online, asleep (with the next wake) or offline, and how long ago the picture changed. The words are the same as in
  `weave device list`: a device that sleeps between wake-ups is **Asleep** until its expected wake time has passed by too much; only then is it
  **Offline**;
- on a simulated device you can press: tap the screen for touch, press the button row, move a slider for a sensor value. A physical device can only be
  watched.

"Add a simulated device" starts another simulated board from the model list and a trash button removes it. "Add a device" is the three-step guide of
[add-a-device.md](add-a-device.md) (choose a model, connect, check).

Click a card to open the device page: a large picture, the **picture history** (every picture the screen showed; drag the slider or step to look at an
earlier update), what the device offers, its controls and the events about it. On the Live Hub the list also supports rename, remove and restore
(removed devices can be restored for 30 days).

When the Hub restarts, the workbench shows "Hub disconnected" and connects again by itself (it reads the Hub file again, because a restarted Hub has a
new token), waiting longer between tries up to 30 seconds; the state is fetched again and the devices appear as they reconnect. There is no need to
restart `weave ui`.

### Apps

Every app of your workspace and of `examples/`: name, one line of description (`summary` in `app.toml`), running or stopped, which devices it is bound to,
and the last error. You can start, stop and restart an app. Apps you can install on a device (Live Hub) have an **Install on device** button; see
[deploy-an-app.md](deploy-an-app.md).

**Restart on save** is on by default on the Hub that `weave ui` starts: when `main.lua` or `app.toml` changes, the app restarts and the picture
follows. It is what makes vibe mode feel live: the agent or you change a file and the other side shows the result at once.

The app page shows its log, what it needs and which device each need is bound to (optional needs that are not bound are marked), every picture it sent
(and whether the screen accepted it) and the button "Change it with a sentence".

#### Where it runs

On the app's page (vibe mode: right of the conversation) the block "Where it runs" has two groups:

- **Install on:** the devices of the fleet (physical devices and the simulated devices made on the home page), each with the Hub's check. The tick is the Hub's install
  state, not a setting of the workbench: ticking opens the usual install dialog (check, simulation check, confirmation) with that device selected; unticking stops the app
  on that device only (`hub.deploy.stop` with `nodes`; the others keep it).
- **Try on:** the app's **trial devices**: simulated copies, made for this app only, of any device (a physical one too: a simulated twin of the same model) or of any model
  of the library, with a button to remove each. A copy takes the model and the last sensor values the Hub knows (and nothing that identifies or controls the source, which is
  not called). The draft of the app, the folder as it is now, runs on its trial devices and runs again when a file is saved; a new app starts on copies of your
  registered devices. Trial devices are not on the home page and are removed with the app (at most four per app).

A row says whether the app fits (`hub.deployplan.verdict`, the one rule; a draft reads real services and acts on nothing real) and shows the shortest missing part when
it does not. Under the lists are the cards of what is shown: the live picture, buttons and sensor values of the trial devices, the picture read back from the installed ones.
`tools/migrate_sim_fleet.py` moves the old per-app choice (`target`, or `sims` of an intermediate version) to trial devices once.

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

### Design check

Paste or load a scene (JSON), choose one or more models and see at once how it is drawn on each, or why it is rejected: the same as `weave mock`. Use it
when the picture is not decided yet, before any app exists.

## Interface principles

- Simple, graphic, plain words. Titles name the function ("Devices", "Apps", "Debug"), not a slogan.
- No internal ids and no UTC: times are local ("3 minutes ago"); raw data appears only when you expand it.
- A near-black neutral background with a single accent color; warm colors are kept for data (errors, the reds and yellows inside a device picture).
- It must work at phone width.
- No framework, no bundler, no outside network: the server is the Python standard library, the page is plain JavaScript, live updates use
  server-sent events and the icons are inlined.
- A simulated and a physical device are the same kind of thing in the interface; only simulated ones have injection controls.
