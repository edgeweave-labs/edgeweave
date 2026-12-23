# EdgeWeave documentation

Start with the [architecture](architecture.md), then read what you need. Words follow the [glossary](reference/glossary.md).

## Understand

| Document | About |
|---|---|
| [architecture.md](architecture.md) | The ideas, the layers and the names (platform, SDK, BorrowLink, Molt, plugins, workspace) |
| [capability-contract.md](../deps/edgeweave-sdk/docs/capability-contract.md) | The single definition of what a device can do, and how to read and extend it |

## Guides: how to do something

| Guide | For |
|---|---|
| [write-an-app.md](guides/write-an-app.md) | Writing an app for a device: status bar, soft keys, network, store, widgets; one complete example |
| [write-a-hub-app.md](guides/write-a-hub-app.md) | Writing and testing an app that runs on the Hub and uses any device |
| [deploy-an-app.md](guides/deploy-an-app.md) | Installing an app on devices, updating, rolling back, screen schedules |
| [workbench.md](guides/workbench.md) | The browser workbench |
| [vibe-mode.md](guides/vibe-mode.md) | One sentence, one app: how the agent loop works and how it is configured |
| [add-a-device.md](guides/add-a-device.md) | Adding a device |
| [write-a-plugin.md](guides/write-a-plugin.md) | Adding capabilities, providers and boards from your own repository |

## Reference: what exactly is

| Reference | About |
|---|---|
| [app-api.md](reference/app-api.md) | Every app-facing capability, event, error and `app.toml` field of the device, and the UI kit |
| [cli.md](reference/cli.md) | The `weave` command |
| [configuration.md](reference/configuration.md) | `edgeweave.toml`, the workspace, secrets |
| [board-profile.md](../deps/edgeweave-sdk/docs/reference/board-profile.md) | The format of `boards/*.toml` |
| [glossary.md](reference/glossary.md) | The words of the UI and the CLI, in English and Traditional Chinese |
| [production-hub.md](reference/production-hub.md) | The always-on Live Hub, its state folder and its RPC |
| [host-actions.md](reference/host-actions.md) | The `host.actions` capability and its provider configuration |
| [sleep-cycle.md](reference/sleep-cycle.md) | How a device that sleeps wakes, reports and is read back |
| [battery.md](reference/battery.md) | Battery reporting and calibration |
| [auth.md](reference/auth.md) | LAN authentication and its threat model |
| [rpc-request.md](reference/rpc-request.md) | The RPC envelope and which way its optional `app` field travels |
| [stream-binding.md](reference/stream-binding.md) | The TCP stream binding of BorrowLink |
| [ble-bridge.md](reference/ble-bridge.md) | Bluetooth LE devices through the host-side bridge |
| [borrow-http.md](reference/borrow-http.md) | A device borrows the Hub's network (BorrowLink HTTP profile) |
| [weave-hub.service.example](reference/weave-hub.service.example) | A systemd user unit for the Live Hub |
| [weave-ui.service.example](reference/weave-ui.service.example) | A systemd user unit for the workbench with vibe mode (sets the agent's PATH) |

## Design notes: why it is this way

| Note | About |
|---|---|
| [firmware-layers.md](../deps/edgeweave-sdk/docs/design/firmware-layers.md) | The firmware layers and the rules for BorrowLink and Molt |
| [deploy-and-ota.md](design/deploy-and-ota.md) | The two update paths and the install rules |
| [agent-workflow.md](design/agent-workflow.md) | The working principles for AI-assisted development |
| [app-portability.md](design/app-portability.md) | Proposal, not implemented: one app on different devices (declared requirements, the store's verdict, adapting the picture and the input) |
