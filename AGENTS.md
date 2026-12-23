# Rules for AI agents working in this repository

Read [docs/architecture.md](docs/architecture.md) first. For the task in hand load the matching skill from [`.agents/skills/`](.agents/skills/README.md) (writing an
app, working on device firmware, bringing up a board). Humans should read [CONTRIBUTING.md](CONTRIBUTING.md); the rules below are the same ones in the short form agents need.

## Rules

- **One thing, one owner.**
  - The wire format (frames, sessions, profile bytes) is changed only in the upstream repository of `deps/borrowlink`; this repository never carries a second definition.
    The Python implementation is tested with the golden vectors of BorrowLink's `docs/PROTOCOL.md`.
  - The firmware layering and the rules for the two external libraries (Molt and BorrowLink) are in [docs/design/firmware-layers.md](deps/edgeweave-sdk/docs/design/firmware-layers.md) (read "firmware layering" before touching
    anything below `firmware/`). Generic parts go into the matching library (changed in its own repository, with its tests); EdgeWeave-specific semantics stay here; board layers never touch OTA.
  - Capability kinds, methods, data points and topics are defined only in `contract/capabilities.toml`. Everywhere else reads the generated files; do not copy numbers.
  - Board data lives only in `boards/*.toml`, and every entry names its source (file and revision). Before changing a pin or bringing up a board, read
    `.agents/skills/board-bringup/SKILL.md`: confirm the board revision first, then take data in this order: the official documents of that revision, repositories verified on hardware
    (the `edgeweave-labs` organisation), independently cross-checked data. Never mix revisions, never infer from a third-party fork, never guess. A driver that reports success does not prove
    that the hardware works; first make a control run with the official firmware on a board that is known to be powered.
- **A scene that fails validation is rejected as a whole.** No trimming, no clamping. When you add an element kind, add its validation rule and its rendering together.
- **The renderer and the validator are pure functions** with no global state; a device and the computer compile the same C.
- An app never touches a particular board. It uses only the capabilities it gets from `weave.need()`.
- Fixes are generic: no hard-coded device id or app-specific case.
- **The platform holds only what is generic.** Whatever only one person or one home needs (a capability, a provider, a board) is a plugin in another repository
  ([docs/guides/write-a-plugin.md](docs/guides/write-a-plugin.md)); the platform never refers to a plugin and a plugin never ships apps.
  `make check-clean` (also part of `make test`) rejects private network addresses, secret formats, hardware addresses and smart-home ids of real devices, links to private pages, words on the deny lists kept outside the repository (`clean_deny`, see
  [docs/reference/configuration.md](docs/reference/configuration.md#deny-lists-for-make-check-clean)), non-no-reply commit addresses, submodule urls that are not public, and anything in `examples/`
  that is not an example. Content has no allow-list; the only exception is a registered third-party protocol fixed address (the exact address, the files, and the reason). Rewrite other text in a general way. Never write a private word anywhere in the repository, not even split into pieces.
- **No accounts here.** The workbench of this repository has no login, and nothing of one (code, settings, words, tests) belongs in it; `make check-clean` refuses it. A program that needs one
  embeds the workbench and passes `front` (`workbench/httpd.py`), which stays neutral.
- **A new route of the workbench goes into `workbench/routes.py`** with what kind it is, and an AI agent starts only through `vibe/agent.py` `start()`: that is how a program that embeds the
  workbench for other people holds things back (`plugins/offers.py`). What such a program holds back is its own business and is not written here.
- **Where apps live.** `examples/` holds deliberately maintained examples only (`example = true` in `app.toml`). A user's apps live in the workspace (`workspace` in `edgeweave.toml`, see `weave config`;
  the default is `~/.local/share/edgeweave/apps/`; never hard-code another location). The workspace is a plain folder in which every app is a git repository of its own (`app.toml` at the repository's root).
  `weave app new` creates the folder, runs `git init` and makes the first commit; vibe mode commits after every round; app tests live in the app's own `tests/` and run with `weave app test <app>`.
  None of this is written into this repository.
- **Documentation.** The root of the repository holds only the files listed in [CONTRIBUTING.md](CONTRIBUTING.md); plans, phase notes and status diaries do not belong here (`make check-clean` fails on any other `.md` in the root).
  Write new documents and new comments in English. Words that a user sees follow [docs/reference/glossary.md](docs/reference/glossary.md); a new word goes into the glossary first.

## Vibe mode inside the workbench

The agent that the workbench starts for "say a sentence, get a feature" follows the "vibe mode" section of `.agents/skills/weave-app/SKILL.md`: it may write only inside `<name>/` of the workspace (that
app's own repository, never `.git/`, never this repository) and may run only `bin/weave` (`mock`, `shot`, `press`, `set`, `pool`, `doctor`, `vibe`, `icon`). It turns real pictures from assets into
16x16 bitmaps with `weave icon` instead of drawing by hand, reads the screen back with `bin/weave vibe check` and fixes until it is right, and says what the platform cannot do with
`bin/weave vibe needs` instead of changing the platform.

## Order of work (three feedback loops)

1. **Confirm the design.** When it is not settled what the screen looks like, describe the layout for the target size (or put a scene on a device with `weave show`) and let a person confirm before writing the app. A plain request such as a different color or spacing can go straight to work.
2. **Verify in tests.** Run the real app in the test environment (`tests/support_env.py`: a Hub, stand-in devices, a virtual clock) and check what it draws, page changes and timers.
3. **Verify on hardware.** What tests cannot cover (real input, how the display looks, power use, the connection) goes to a real device, and you write down what was not verified.

- Everything goes through `bin/weave`. On hardware do not use `esptool` or `idf.py flash` directly and do not guess flash addresses.
- Acceptance needs live evidence: a node id, a boot id, a picture read back from the device. A cached state, "sent successfully" or "reconnected" is not acceptance.
- Command output is a summary; the full log is in a file, read by keyword or range, not whole.
  See [docs/design/agent-workflow.md](docs/design/agent-workflow.md) for the reasons.

## Environment

- Python 3 with Pillow; only the standard library and Pillow are used. Tests run with `python3 -m unittest` (no pytest). The Makefile uses `PY ?= /usr/bin/python3`; override it when your Python lives elsewhere.
- C with `gcc` and `make`. Lua 5.4 is vendored in `deps/lua`.
- Put temporary files in a temporary directory that has room, and let tests remove what they create.
- Commit with your own identity and never add generated attribution lines to commit messages. Do not push unless you were asked to.

## Definition of done

- `make test` passes, and a new test fails without your change.
- A change that touches a picture comes with the PNG that `weave shot` read back, and you have looked at it.
- Say what you did not do or are not sure about. Do not pass off a test result as a hardware result.
