# examples: example apps

Apps that ship with the platform to show how an app is written. They are maintained on purpose and every one of
them sets `example = true` in its `app.toml`; `make check-clean` fails when `examples/` holds anything else.

**Your own apps do not live here.** They go to the workspace (`weave config` shows it; default `~/.local/share/edgeweave/apps/`):
a plain folder in which every app is a git repository of its own (`app.toml` at the repository's root). `bin/weave app new <name>`
creates one there (folder, `git init`, template, first commit), vibe commits its changes there, `bin/weave app test <name>` runs
its `tests/`, and the workbench and the Hub list examples and workspace apps side by side, each marked with where it comes from.
The version of an app that goes live is a commit of its own repository; an example's version is a commit of this repository.

```
<app>/
  app.toml     id, one-line summary, tags, the capabilities it needs
  main.lua     logic (only the capabilities from weave.need(); no board names or pixel sizes)
  design/      scene drafts for `weave mock` (optional)
  fixtures/    fake data for tests (optional)
  tests/       unittest of the app (optional; `weave app test <app>`); it does not go live with the app
```

Rules for an app (examples and your own):

- One folder per app; apps do not `require` each other (the sandbox only reads `.lua` files of its own folder). One app can be split into several files (`require "ui.keys"`).
- A new data source is a capability provider defined in a contract (the core's `contract/capabilities.toml`, or a plugin's `contract.toml`); an app never runs commands or opens connections itself.
- `app.toml` has `summary` and `tags`, and optionally `version` (the app's own version for people, for example `version = "1.3"`; the workbench shows it as "v1.3" with the update date, the commit stays on the detail page); an app that refreshes periodically sets `interval_minutes`; its own settings go under `[settings]`.
- Time-dependent logic (polling, back-off, forced redraw) must be testable with a virtual clock; never wait for real.

| example | what it shows |
| --- | --- |
| `comfort` | temperature and humidity of one node on every screen, any button changes the page |
| `layout-demo` | `weave.layout` page layouts drawn from fake data, for design review |
| `metalio/brief` | An app for the Metalio PDA (`examples/metalio/` holds device apps): system status bar, soft keys, list, `net.http`, store, settings, a notification, the minute event, a widget, an icon. Runs on the simulated device; `bin/weave app test examples/metalio/brief` |
| `photo-example` | `photo.library` on a slow six-colour panel: palette conversion, a slow refresh, and no redraw when nothing changed |
