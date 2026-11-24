# Working principles for AI-assisted development

EdgeWeave is built to be driven by people and by coding agents. Agents are fast and easily wrong in the same few ways: they guess addresses, trust "success" messages, skip steps and drown in output.
The repository therefore turns each of those mistakes into a rule or a tool. This page lists the principles and the reason for each; [AGENTS.md](../../AGENTS.md) is the short form that agents read, and the
skills in [`.agents/skills/`](../../.agents/skills/README.md) carry the task-specific details.

## One entry point

Everything goes through `weave` ([CLI reference](../reference/cli.md)). On hardware, `esptool` and `idf.py flash` are not used directly and flash addresses are never guessed.
*Why:* an agent that picks its own flash address or skips a compatibility check can destroy a device; one entry point can refuse, back up first and leave an operation record.

## Three feedback loops, in a fixed order

1. **Confirm the design.** Before an app exists, render the target screen with `weave mock` at the real size and colors and let a person confirm it. Small, explicit changes (a color, a margin) skip this step.
2. **Verify in simulation.** Run the real app on a simulated device that uses the same renderer as the firmware; read the picture and the trace; fix layout, wrapping, paging and timers.
3. **Verify on a device.** Only what simulation cannot show (real input, how the panel looks, power use, the connection) goes to hardware, and what was not verified is written down.

*Why:* cheap mistakes are caught in cheap places, and people are asked only about what the result looks like.

## Evidence, not claims

Acceptance needs live evidence: the device's node id, a boot id that changes on every boot, and a picture read back from the device (`weave shot --json` returns the identity, the boot id and a pixel hash).
A cached state, "upload succeeded", "reconnected" or "the agent says it is done" is not acceptance. A simulation result is never reported as a hardware result; a read-back from a simulated device is marked as such.
*Why:* it removes the most common false report, "it looks like it worked".

## Devices have one owner at a time

An output capability (a screen, a buzzer) belongs to one app at a time; installing another app on it says who uses it and asks to replace it. A firmware push that fails or is interrupted is recorded and is not repeated automatically in the same wake-up; the next step is to ask the device who it is. See [deploy-and-ota.md](deploy-and-ota.md) for what the platform does today and what is intent only.
*Why:* several agents may work at once, and they must not step on the same board.

## Scaffolding instead of invention

`weave app new` makes the folder, the template, a git repository and a first commit, refuses to overwrite and has `--dry-run`. *Why:* an agent starts from a correct structure instead of inventing one.

## Skills are loaded per task

`.agents/skills/` holds one skill per kind of work (writing an app, working on device firmware, bringing up a board). A skill is read only when the work needs it, and skills do not depend on each other.
*Why:* rules enter the context when they matter and not before. A skill only lists commands that were run; something that does not exist yet is not written down.

## Low-noise output

Commands print a summary; the full output goes to `out/logs/`; `--json` is for agents. Logs are read by keyword or range, screenshots are taken when needed.
*Why:* it saves tokens, and an agent that is not buried under thousands of lines notices the one that matters.

## Pinned versions and a doctor

`weave doctor` checks the environment (Python, Pillow, compiler, font, Lua, built libraries); Lua, BorrowLink and Molt are pinned as vendored sources or submodules; the ESP-IDF version is fixed.
*Why:* environment problems and program problems must be told apart.

## Apps are not firmware

An app never writes the reserved firmware or the factory partition, and installing an app never asks for a partition change. Firmware updates go only through the reserved update and rescue path (Molt).
*Why:* however badly an app is written, the board can still be recovered; this is what makes it safe to let an agent write apps quickly.

## The agent of vibe mode is fenced in

The agent that the workbench starts for "say a sentence, get an app" may write only inside the one app's folder, may run only `weave` commands and cannot change the platform. When it needs something the platform does not
have it says so (`weave vibe needs`) instead of editing the platform. The fence is built from tool restrictions and a guard hook, not from the prompt alone ([vibe-mode.md](../guides/vibe-mode.md)).
*Why:* a prompt is advice; a restriction is a guarantee.
