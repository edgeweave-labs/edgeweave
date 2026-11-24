# Agent skills

Each skill is a folder with a `SKILL.md` that an AI coding agent reads only when it does that kind of work in this repository.
The skills do not depend on each other. Every command in them is a command that exists in `bin/weave`
(check with `bin/weave <command> --help`); a feature that does not exist yet is not described.

| Skill | Read it when you |
| --- | --- |
| [`weave-app`](weave-app/SKILL.md) | write, change or verify an EdgeWeave app (an `app.toml` plus `main.lua`), including inside the workbench's vibe mode |
| [`weave-device`](weave-device/SKILL.md) | build, flash or verify device firmware (`firmware/`, `bin/weave device`) |
| [`board-bringup`](board-bringup/SKILL.md) | connect a new board or a new board revision, or a driver reports success and the hardware does nothing (black screen, only a backlight, I2C NACK). Read it before you touch any pin |

Where the rules come from: [`docs/architecture.md`](../../docs/architecture.md), [`docs/capability-contract.md`](../../deps/edgeweave-sdk/docs/capability-contract.md),
[`docs/design/firmware-layers.md`](../../deps/edgeweave-sdk/docs/design/firmware-layers.md), [`docs/design/agent-workflow.md`](../../docs/design/agent-workflow.md)
and the guides in [`docs/guides/`](../../docs/guides/).
