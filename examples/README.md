# examples: example apps

Apps that ship with the platform to show how an app is written. They are maintained on purpose and every one of
them sets `example = true` in its `app.toml`; `make check-clean` fails when `examples/` holds anything else.

**Your own apps do not live here.** They go to the workspace (a folder you choose in `~/.config/edgeweave/edgeweave.toml`,
default `~/.local/share/edgeweave/apps/`): `bin/weave app new <name>` creates them there, vibe writes there, and the workbench
and the Hub list examples, workspace apps and plugin apps side by side, each marked with where it comes from.

```
<app>/
  app.toml     id, one-line summary, tags, the capabilities it needs
  main.lua     logic (only the capabilities from weave.need(); no board names or pixel sizes)
  design/      scene drafts for `weave mock` (optional)
  fixtures/    fake data for tests (optional)
```

Rules for an app (examples and your own):

- One folder per app; apps do not `require` each other (the sandbox only reads `.lua` files of its own folder). One app can be split into several files (`require "ui.keys"`).
- A new data source is a capability provider defined in a contract (the core's `contract/capabilities.toml`, or a plugin's `contract.toml`); an app never runs commands or opens connections itself.
- `app.toml` has `summary` and `tags`; an app that refreshes periodically sets `interval_minutes`; its own settings go under `[settings]`.
- Time-dependent logic (polling, back-off, forced redraw) must be testable with a virtual clock; never wait for real.

| example | what it shows |
| --- | --- |
| `comfort` | temperature and humidity of one node on every screen, any button changes the page |
| `layout-demo` | `weave.layout` page layouts drawn from fake data, for design review |
| `photo-example` | `photo.library` on a slow six-colour panel: palette conversion, a slow refresh, and no redraw when nothing changed |
