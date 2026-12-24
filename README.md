# EdgeWeave

> **No board, no picture.** The open-source release needs a physical device: flashing, the workbench and every command below talk to real hardware. Without a connected board you can still build the code and run the test suite, but you will not see any picture.

EdgeWeave turns different ESP32 boards into one platform. Every device registers what it can do as a **capability**, all capabilities
go into one pool, and an app is written against the pool instead of a board. The same app runs on different boards and on several devices
at once. Devices talk to the Hub over [BorrowLink](https://github.com/edgeweave-labs/borrowlink).

- **Capabilities, not boards.** Screens, buttons, sensors and host services are described once, in [one contract](deps/edgeweave-sdk/docs/capability-contract.md).
- **Proof from the device.** A picture is read back from the device that shows it, with its identity and a checksum; "sent" is never taken for "shown".
- **A screen is checked before it is drawn.** An app describes what to show; a description that does not fit the screen is refused as a whole instead of being cut off.
- **Say it, see it.** A [workbench](docs/guides/workbench.md) shows every device live, and [vibe mode](docs/guides/vibe-mode.md) lets an agent write an app from one sentence.
- **Updates that cannot brick a device.** Apps install in seconds without touching firmware; firmware updates go through [Molt](https://github.com/edgeweave-labs/molt) with a rescue path.

Status: pre-release. The platform runs real devices (e-paper and touch-LCD boards) today; interfaces may still change before a first release.

**You need a physical device.** Running and debugging an app takes at least one ESP32 board connected to the Hub; this repository does not offer a simulator for that.

## Quick start

You need Linux, `git`, `gcc`, `make`, Python 3.13 or newer with [Pillow](https://pypi.org/project/pillow/), and a CJK font if you want Chinese text in pictures.
A physical device with a screen is needed for anything you want to see (see the note at the top); building and testing work without one.

Debian 13 and Ubuntu 24.04 (the same steps on both; the system `python3` is never touched):

```sh
sudo apt install git
git clone --recurse-submodules https://github.com/edgeweave-labs/edgeweave.git
cd edgeweave
sudo tools/outsider-deps.sh   # system packages: compilers, fonts, nodejs, and Python 3.13 itself on Ubuntu
./tools/outsider-venv.sh       # the Python that make and bin/weave use (a virtualenv in the checkout, no activation)
make                              # builds the runtime (generated files, the renderer, the shared libraries)
bin/weave doctor                  # says what is missing on this computer; exit code 0 means ready
bin/weave hub --production        # starts the Hub (Ctrl-C stops it)
```

In a second terminal, open the workbench on that Hub:

```sh
bin/weave --hub-file ~/.local/state/edgeweave/hub.json ui
```

The "say one sentence" box of the workbench needs the `claude` command; without it the workbench opens without that box (`--no-vibe` turns it off even when `claude` is there).

Then [add your device](docs/guides/add-a-device.md). A board on your network can only connect when the Hub was started with `--listen-lan <address of this computer>:<port>`.
Your board needs a firmware built from its [board profile](deps/edgeweave-sdk/docs/reference/board-profile.md) with the SDK.

`--recurse-submodules` brings in the EdgeWeave SDK (`deps/edgeweave-sdk`), and with it BorrowLink and Molt.

`bin/weave doctor` checks the environment, `make test` runs the whole test suite. Everything you do goes through the one command `weave`; see the
[CLI reference](docs/reference/cli.md).

## How it fits together

```mermaid
flowchart TB
    people["People and agents:<br/>weave CLI, workbench, vibe mode"]

    subgraph platform["EdgeWeave platform (this repository)"]
        hub["Hub<br/>capability pool, bindings, permissions, RPC routing"]
        runner["App runner (Lua)"]
        deploy["Deploy<br/>install, roll back, firmware updates"]
    end

    subgraph sdk["EdgeWeave SDK"]
        contract["Capability contract"]
        devrt["Device runtime<br/>node core, scene renderer"]
    end

    workspace["App workspace<br/>one git repository per app"]
    plugins["Plugins<br/>extra capabilities, providers, boards"]
    borrowlink["BorrowLink<br/>transport protocol"]
    molt["Molt<br/>OTA and rescue"]
    devices["Devices<br/>e-paper, touch LCD, ..."]
    services["Host services<br/>text rendering, photos, ..."]

    people --> hub
    people --> workspace
    workspace --> runner --> hub
    plugins --> hub
    deploy --> hub
    hub --- services
    contract --> hub
    contract --> devrt
    hub <--> borrowlink <--> devices
    devrt --> devices
    molt --> devices
    deploy -. firmware .-> molt
```

| Piece | Where | What it is |
|---|---|---|
| EdgeWeave platform | this repository | Hub, workbench, deployment, vibe mode, the `weave` command |
| EdgeWeave SDK | [`deps/edgeweave-sdk`](https://github.com/edgeweave-labs/edgeweave-sdk) | The capability contract, the device-side runtime and the node core that devices and third parties build against (pinned as a submodule) |
| Board packs, device products | your own repositories | One repository per board or device (`board.toml` and its ESP-IDF layer); found through the `boards` setting. The platform never depends on them |
| BorrowLink | [`borrowlink`](https://github.com/edgeweave-labs/borrowlink), a submodule of the SDK | The transport protocol between devices and the Hub |
| Molt | [`molt`](https://github.com/edgeweave-labs/molt), a submodule of the SDK | OTA update and rescue library for devices |
| Plugins | your own repositories | Extra capability kinds, providers and boards ([guide](docs/guides/write-a-plugin.md)) |
| App workspace | a folder of yours | Your apps, each a git repository of its own ([configuration](docs/reference/configuration.md)) |

## Documentation

Start with [docs/README.md](docs/README.md). The short list:

- [Architecture](docs/architecture.md): the ideas and the layers
- [Capability contract](deps/edgeweave-sdk/docs/capability-contract.md): the single definition of what a device can do
- Guides: [write an app](docs/guides/write-an-app.md) (device) and [for the Hub](docs/guides/write-a-hub-app.md), [deploy an app](docs/guides/deploy-an-app.md), [the workbench](docs/guides/workbench.md),
  [vibe mode](docs/guides/vibe-mode.md), [add a device](docs/guides/add-a-device.md), [write a plugin](docs/guides/write-a-plugin.md)
- Reference: [CLI](docs/reference/cli.md), [configuration](docs/reference/configuration.md), [glossary](docs/reference/glossary.md), [board profiles](deps/edgeweave-sdk/docs/reference/board-profile.md)
- Design notes: [firmware layering](deps/edgeweave-sdk/docs/design/firmware-layers.md), [deploy and OTA](docs/design/deploy-and-ota.md), [agent workflow](docs/design/agent-workflow.md)
- [Examples](examples/README.md): maintained example apps

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in [SECURITY.md](SECURITY.md). AI agents working in this repository start with [AGENTS.md](AGENTS.md).

## Languages

The documentation is in English. A Traditional Chinese README is in [README.zh-TW.md](README.zh-TW.md). The workbench and the `weave` command speak English by default and
Traditional Chinese when `EDGEWEAVE_LANG=zh-TW` (or the system locale) says so.

## License

**The source is public, commercial use is not allowed.** EdgeWeave is source-available under the [PolyForm Noncommercial License 1.0.0](LICENSE): you may use, change and share it for any
noncommercial purpose, such as personal projects, study and research. For commercial use, ask for a separate license by opening an issue in this repository.

- The [EdgeWeave SDK](deps/edgeweave-sdk) (`deps/edgeweave-sdk`) is a separate work under the Apache License 2.0; that license stays as it is.
- Material of other authors keeps its own license, see [THIRD-PARTY-NOTICES.txt](THIRD-PARTY-NOTICES.txt). The copyright notice to pass on is in [NOTICE](NOTICE).
