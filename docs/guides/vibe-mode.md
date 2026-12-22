# Vibe mode: say one sentence, get an app

Vibe mode is part of the [workbench](workbench.md). You say what you want in one sentence, look at the result and change it with more sentences.
Writing the code, running it on simulated devices, looking at the picture and fixing mistakes is done by an **agent** in the background. You do not
need a terminal and you do not edit files.

Vibe mode only makes **apps** in your workspace and runs them on **simulated devices**. It never changes the platform, and it never writes to a
physical device. Putting a version on a device is a separate step: see [deploy-an-app.md](deploy-an-app.md). Words follow
[../reference/glossary.md](../reference/glossary.md).

## The loop

1. **Say it.** The top of the workbench home page has the box "What do you want to make?". Pick the target devices (all screens, or only one
   kind of screen) and type, for example: *a screen that shows today's calendar, on the e-paper*. For an app that already exists, open it in
   **Apps** and use "Change it with a sentence": the same conversation continues.
2. **Look at designs first.** For something new, the agent first hands in two or three designs, drawn at the real size and colors of the target
   screens (the same renderer as `weave mock`). Click one, or type "the second one, but bigger numbers". A small change (a color, a text, a font size)
   skips this step. Whenever the agent needs a decision from you, it shows options you can click.
3. **Watch it run.** The agent writes the app, runs it on simulated devices of its own and reads the screens back, and fixes what is rejected.
   You see the simulated devices come alive next to the conversation and a line of plain progress per step ("drawing the screen", "the e-paper
   rejected it: the text is out of bounds, fixing", "done"). Code and raw output are hidden; expand a step to see them.
4. **Change it with a sentence.** "Make the title Chinese", "flash when above 90 percent". Every round that ends is a **version**.
5. **Go back.** Every version has a thumbnail of the picture it produced. "Go back to this version" restores that content as a **new** version;
   history is never rewritten. The conversation and the versions are stored with the app, so you can continue next time.
6. **Put it on a device** when you are happy: [deploy-an-app.md](deploy-an-app.md).

If you ask for something the platform cannot do yet (for example sound, when no device has a speaker), the agent stops and says so. The workbench
shows it as a to-do "This needs platform support first: ..."; the agent does not touch the platform.

## Evidence, not claims

The agent saying "done" is not accepted. At the end of every round the **workbench itself** runs the app again, reads the picture back from
every simulated screen (`display.scene.snapshot`, with the device identity and hash) and judges it. The round counts as successful only if
the app is running, no error was reported, no picture was rejected by a screen and every screen the app is bound to drew at least once. If not, the
problems (with an outline drawing of the rejected scene) go back to the agent for another try, at most `max_fix_attempts` times (2 by default);
after that the round stops and tells you what it is stuck on. The thumbnail of a version is that read-back picture.

## Versions and where things are stored

- Every app is a git repository of its own in your workspace (`weave config` shows where; see [../reference/configuration.md](../reference/configuration.md)).
  **A version is a git commit**: one per round, with your sentence as the commit message and your own git identity. Going back creates a new
  commit with the old content.
- The conversation, the version list, the thumbnails, designs and the raw output of each agent call are in `<workspace>/<app>/.vibe/`. This folder is
  not versioned (`.gitignore` has `.vibe/`).
- An app that existed before gets the version "original" (version 0) the first time you change it, so you can always get back.
- Each app has **its own simulated environment**: a separate Hub with simulated boards and the host services, so what you try in one app never
  overwrites the pictures of another. It is closed after `field_idle_seconds` without use.
- **Add a model** (next to "Simulated environment") puts another model of the library into this app's environment and restarts the app, so you see it on a
  screen you do not own. The models you add stay until the environment closes (`field_idle_seconds` after you leave the page).
- One round runs at a time per app; a new sentence while one is running waits in line (and there is a **Stop** button). The number of rounds
  running at once on the whole workbench is limited (`max_concurrent_rounds`).

## How the agent is configured: `config/vibe.toml`

The agent is an **external command** named in `config/vibe.toml`. Changing the agent, model or account route means editing this file, not the
code. Paths are relative to the platform repository; the apps themselves live in the workspace.

| Section | Keys | Meaning |
| --- | --- | --- |
| `[agent]` | `argv`, `tools`, `model`, `effort`, `new_session_argv`, `resume_argv`, `prompt_via`, `env_drop_prefixes` | The command line and its placeholders `{tools}` `{model}` `{effort}` `{settings}` `{system}` `{max_budget}` `{session}`. The default runs Claude Code in headless mode with model `sonnet` and effort `medium`; later sentences of the same app resume the same session. The workbench reads the agent's output as Claude Code's `stream-json` events, so another agent has to produce the same stream (a small wrapper is enough). `env_drop_prefixes` keeps the environment of an outer session out of the agent. |
| `[limits]` | `timeout_seconds`, `max_turns`, `max_budget_usd`, `check_timeout_seconds`, `max_fix_attempts`, `max_concurrent_rounds`, `max_fields`, `field_idle_seconds` | Limits of one agent call and of the whole workbench (defaults: 600 s, 60 turns, 2.0 USD, 12 s, 2 fixes, 2 rounds, 4 simulated environments, 900 s). |
| `[naming]` | `enabled`, `argv`, `model`, `timeout_seconds` | A cheap call that gives a new app a short folder name; when it fails the name is `app-<random>`. |
| `[field]` | `boards` | The simulated boards of the per-app environment. |
| `[network]` | `enabled`, `tools` | The internet switch (below). |
| `[board_research]` | many | The engine of "Generate with AI" in the model library (`weave board generate`); it reuses `[agent]` when `argv` is empty. Not part of vibe mode itself. |

A file with an unknown key or a value of the wrong type is rejected with a plain message; a missing file means the defaults.

The prompt the agent gets is short: which app, what you said, the target devices. The how-to is in the repository's agent skill
(`.agents/skills/weave-app/SKILL.md`) and `AGENTS.md`, which the agent reads itself. If the agent keeps going wrong on something, the skill is fixed,
not the prompt.

## What the agent may do: the guard

The agent is confined by tools, **not by its prompt**. Three layers are in force on every call:

1. the allowed tools are an allow-list (`--tools`, and in the default setup `--restricted`);
2. a permission rule set denies the rest (`dontAsk`: anything not explicitly allowed is refused, nobody is asked);
3. a `PreToolUse` hook (`vibe/guard.py`) checks every single tool call before it runs. If the hook fails or does not run, the answer is "deny".

What passes the guard:

| Action | Allowed |
| --- | --- |
| Write or edit a file | Only inside `<workspace>/<app>/`, and not in its `.git/` or `.vibe/` |
| Read a file | Inside the workspace, plus the platform's `AGENTS.md`, agent skills, `examples/`, `boards/` and the generated API reference, read-only. Not `hub.json` (it has the connection key), not `.git`, not another app's `.vibe/` |
| Run a command | Exactly one `bin/weave` command, no shell: no pipes, redirects, variables or command substitution. Sub-commands: `mock`, `shot`, `press`, `set`, `pool`, `doctor`, `icon` and `vibe` (`check`, `designs`, `choice`, `needs`, `title`). No `--hub-file`, no `pool --demo`. Output files (`-o`) only in `out/vibe/<app>/` or in the app's folder |
| Anything else | Refused: other tools, sub-agents, the internet (unless switched on) |

The agent cannot change the platform (`hub/`, `contract/`, `workbench/` ...), cannot touch other apps or repositories and cannot write to a device.
As a second line of defense, after each call the workbench compares the workspace with what it was before: anything outside the app that changed
is **reverted and the round is marked failed**.

## The internet switch: `[network]`

By default the agent has no internet. Setting `enabled = true` under `[network]` in `config/vibe.toml` adds exactly this, and nothing else:

- `WebSearch`;
- `WebFetch`, but never to a private network;
- `bin/weave fetch <url> -o <app>/assets/<file>`, which downloads one image into the app's own `assets/` folder and writes where it came from into
  `SOURCES.md`.

The agent is also told to search first, fetch the official artwork with `weave fetch` and shrink it with `weave icon`, instead of drawing a logo from
memory. Still refused when the switch is on: addresses on a private network or that are not http(s) (a name that does not resolve is refused too),
anything that is not an image or is larger than 2 MB, an output path outside the app's `assets/`, sub-agents. The switch is read when a round starts; the
hook receives `--network` from the workbench, so the agent cannot turn it on itself. With the switch off, `WebSearch`, `WebFetch` and `weave fetch`
are all refused.

## Start it

Vibe mode is mounted by `weave ui` (see [workbench.md](workbench.md)); `weave ui --no-vibe` leaves it out. It needs a workspace folder and the agent
command of `config/vibe.toml` (by default the `claude` command) on the machine. Without a usable workspace the workbench still runs and only "say
one sentence" is off. Every agent call costs tokens or money of the account the agent runs on; the result of a round shows how long it took and how
many output tokens it used. When the workbench runs as a service, the agent command must be on the service's `PATH`: systemd's default `PATH` usually lacks its folder (often `~/.local/bin`) and a round then fails with "agent command not found"; [weave-ui.service.example](../reference/weave-ui.service.example) is a user unit that sets `Environment=PATH=` for it. `weave vibe status --app <name>` prints the same state (round, queue, result of the last round) on the command line.

## Not part of vibe mode

Voice input, entry from a phone assistant or chat bot, several people on one app and an online code editor.
