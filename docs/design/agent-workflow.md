# Working with AI agents: the principles

EdgeWeave is built to be developed with AI coding agents, both by contributors who work on the platform and by users who describe an app in
the workbench ([vibe mode](../guides/vibe-mode.md)). An agent does not get tired, but it guesses: flash addresses, pin numbers, whether a
picture "probably" looks right. The rules below do not rely on the agent being careful. Each one removes a place where an agent (or a hurried
person) goes wrong, by making the safe path the only path the tools offer. Each states why it exists and what the repository does today; anything
that is intent only is marked **not built yet**.

## 1. One entry point: `weave`

Everything goes through `bin/weave` ([CLI reference](../reference/cli.md)): rendering, installing, building and flashing firmware.
Agents are told not to call `esptool` or `idf.py flash`, and not to guess flash addresses.

*Why:* a tool that owns the whole path can check what a loose command cannot: that the device is the one you think, that a verified backup exists,
that the image is not a test build. `weave device flash` only prints a plan unless you add `--execute`, and refuses without a verified backup.

## 2. Three feedback loops, in a fixed order

1. **Design confirmation.** For a new look, agree with a person on the layout before any logic is written. Small, clear changes (a color, a text) skip this step.
2. **Tests.** Run the real app against stand-in devices on a virtual clock (`weave app test`, `tests/support_env.py`): the same capability contract and the same scene
   renderer (one C source, built for the device and for the computer). A plugin can add devices to try apps on by hand
   ([write-a-plugin.md](../guides/write-a-plugin.md#devices-to-try-apps-on)).
3. **Device.** The picture, real input, e-paper ghosting and refresh time, power use and the connection are looked at on a physical device.

*Why:* cheap mistakes are caught in the cheap place, and a person is only asked about what only a person can judge (what it should look like).

## 3. The evidence rule

A change is accepted on **live evidence**: the device's node id, the **boot id** of this boot (it changes on every boot), and a **picture read back
from the device** (`weave shot` prints the node id, boot id and pixel hash; `--json` gives them to a script). "Upload succeeded", "install
succeeded", "reconnected" and "the agent says it is done" are not acceptance. A result from a test or from the Linux build of the device
program is never reported as a hardware result: the Hub marks which kind of device a read-back came from.

*Why:* it stops reports that look like success. In vibe mode the workbench itself checks the app after each round;
it does not take the agent's word.

## 4. Device ownership and operation records

Today: a screen is used by **one app at a time**. `weave deploy check` shows who uses what, and taking a screen over needs `--replace`. The Hub keeps
a record of every installed app (versions, devices, when, last error) and a trace of events; `weave deploy status` and `weave device timeline`
read them. An agent in vibe mode has no connection to a device at all.

**Not built yet:** a claim of a physical device by one working session (others must take it over explicitly), and an operation id on every
write with "uncertain" recorded, never retried automatically, when the connection drops mid-write.

*Why:* several agents on one board would overwrite each other, and a retried write whose result is unknown can do the same thing twice.

## 5. Scaffolding that refuses to overwrite

`weave app new <name>` creates the app from a template with the right structure (an `app.toml` that declares needs, a `main.lua` that
reads sizes from `.spec`), makes it a git repository and a first commit. It stops if the folder exists, and `--dry-run` lists what it would
create. Each app is its own repository, so a version is a commit and going back never rewrites history.

*Why:* the agent starts from the intended structure instead of inventing one, and nothing it generates can destroy existing work.

## 6. Skills loaded per task

Rules for agents are in `.agents/skills/` ([index](../../.agents/skills/README.md)): `weave-app` for apps, `weave-device` for firmware and
`board-bringup` for new boards. Each is read only when that kind of work starts, and they do not depend on each other. `AGENTS.md` at the
root holds the rules that apply to every task. Every command named in a skill exists in `weave` (check with `bin/weave <command> --help`).
When an agent keeps making the same mistake, the skill is fixed, not the prompt of one session.

*Why:* only the rules needed for the task are in the agent's context, and a fix is made once for every later session.

## 7. Low-noise output

A `weave` command prints a few lines of summary; the full output goes to a file under `out/logs/` and the last line says which. Add `--json` for
machine-readable output. Agents read long logs and traces by keyword (`grep '"app_error"' out/trace.jsonl`), not whole. Pictures are made when
they are needed.

*Why:* thousands of lines of output cost money and bury the one line that matters.

## 8. Pinned versions and `weave doctor`

The toolchain is pinned: Lua 5.4 is vendored in `deps/lua`, BorrowLink and Molt are git submodules at fixed commits, and the firmware builds against a
fixed ESP-IDF release (the version is a constant in `cli/device.py`). `weave doctor` lists what the machine has and what is missing (Python, Pillow, a
C compiler, a Chinese font, the built runtime, generated files); `weave device doctor` does the same for the firmware toolchain.

*Why:* an environment problem and a code problem must be told apart before anyone changes code.

## 9. Reserved firmware: apps never write firmware

An app is a Lua program that runs on the Hub through the capability contract. It cannot write flash. Firmware updates
have a single writer, the preserve-and-rescue mechanism ([Molt](../../deps/edgeweave-sdk/deps/molt/README.md) with a factory partition), and only through
`weave device`. A failed update ends on the old firmware or on the rescue image. So a wrong app is stopped or rolled back and the board is never
at risk. See [deploy-and-ota.md](deploy-and-ota.md) and [firmware-layers.md](../../deps/edgeweave-sdk/docs/design/firmware-layers.md).

*Why:* an agent can write a thousand wrong apps and still not brick a device.

## Rules that hold for every contribution

- **One owner for each fact.** Capabilities, methods and data points are defined only in `contract/capabilities.toml`; board data only in
  `boards/*.toml` with its source; the wire format only in BorrowLink. Everything else reads the generated files and copies no numbers.
- **A scene that fails validation is rejected whole**, never cropped. Renderer and validator are pure functions.
- **Fix the class, not the case.** No hard-coded device ids or app names in platform code. What only one person needs becomes a plugin.
- **A fix includes a test that fails without it**, and a change to a screen comes with a picture you have looked at.
- **Say what was not verified.** If only the tests ran, the report says so.
