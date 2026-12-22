# Host actions (`host.actions`)

`host.actions` is a capability that lets an app, typically a touch-key strip or a button bar, offer keys that **do something on the host
machine** and show a **live status** on the key (the length of a queue, "muted", a volume). The keys are not part of the app: they come from an
*action catalogue* that the owner of the host writes in one configuration file.

The capability is provided by the **host services** device (`boards/host-services.toml`, capability id `actions`). An app gets it with
`weave.need()` like any other capability. The kind, methods and types are defined only in `contract/capabilities.toml`
(see [../capability-contract.md](../../deps/edgeweave-sdk/docs/capability-contract.md)).

## Safety model

- **The caller can only send an action id.** Commands, arguments and environment are fixed in the host's configuration file. An app that borrows
  `host.actions` cannot run anything else on the host. With no configuration file there are no actions at all.
- **The permission class is `control`** (it does things on the host). When the class is `deny`, the whole capability is blocked
  by the permission check, like any other control capability; when it is `ask`, only apps you approved for `control` and your own tools can use it.
- **Commands never go through a shell.** Each command is an argv list; `;`, `$()`, `*` and `~` are ordinary characters. Use absolute paths
  (a service started by systemd has a short `PATH`).
- **Output stays on the host.** The stdout and stderr of a command are not logged, not put into error messages and not sent to the app.
  The only text that leaves is the short status (`sub`, at most 8 ASCII characters) that the configuration extracts from a status command, and a
  plain one-line `message` for `run`.
- **Untrusted apps never see the real catalogue.** Simulated devices in the workbench, the vibe mode, the simulated check before an install
  (`hub/simcheck.py`) and `weave demo` run the provider in a sandbox: a fixed demo catalogue (`queue`, `mute`) with fake commands. Only a host
  services device started on purpose by the operator (`weave service host-services`) reads the real configuration file.

## The capability

| | |
| --- | --- |
| Kind | `host.actions` |
| Permission | `control` |
| Spec | `refresh_seconds` (int): how often an app should ask `list` again; also the default lifetime of a cached status |

| Method | Arguments | Result |
| --- | --- | --- |
| `list` | none | `{ actions: list<HostAction>, now }` (`now` is the host's epoch seconds). The order is the order of the configuration file; apps lay out their keys in that order. |
| `run` | `id` (text) | `{ ok, message, sub?, error? }` |

`HostAction`:

| Field | Meaning |
| --- | --- |
| `id` | `[a-z0-9-]{1,24}` |
| `label` | The big text on the key: ASCII capitals, 1-8 characters |
| `zh` | Optional title in Chinese, for apps that have `raster.text` |
| `sub` | Live status, at most 8 ASCII characters (`Q31`, `MUTED`, `35%`). Omitted when it cannot be read. |
| `ok` | Could `sub` be read this time? Always `true` for an action without a status source; `false` when a status source exists but failed (an app draws `?`). |
| `runnable` | Whether the action has a command. `false` is a display-only key; `run` on it returns `not_runnable`. |
| `confirm` | Optional flag: the key should need a long press or a second tap. It is only a hint; an app may ignore it. |

`run` errors: `ok = false`, a plain `message`, and a machine-readable `error`:

| `error` | When |
| --- | --- |
| `unknown_action` | No action with that id |
| `not_runnable` | The action is display-only |
| `busy` | The same action is still running (one `run` per id at a time) |
| `timeout` | The command did not finish in time |
| `exit_code` | The command ended with a non-zero exit code |
| `spawn_failed` | The command was not found or cannot be executed |
| `bad_config` | The configuration file is broken |

When `run` succeeds it also re-reads the action's status and returns the new `sub` if the read started after the command finished and
completed within the budget; otherwise the next `list` has it.

## The configuration file

The file is `~/.config/edgeweave/host-actions.toml`; the environment variable `EDGEWEAVE_HOST_ACTIONS_CONFIG` points to another path.
Start from `config/host-actions.example.toml` (every field is commented). A plugin may ship its own example in `config/`.

Top level:

| Key | Default | Meaning |
| --- | --- | --- |
| `refresh_seconds` | 30 | How often an app should ask again; the default lifetime of each action's cached status |
| `wait_seconds` | 3 | How long `list` waits for slow status commands before it answers from the cache |

Every `[[action]]` is one key; the order of the table is the order of the keys:

| Key | Meaning |
| --- | --- |
| `id`, `label`, `zh` | As in the capability. `zh` is at most 16 characters. |
| `run` | argv list to run when the key is pressed. Without it the key is display-only. |
| `status` | argv list whose stdout is the status source. |
| `status_builtin` | A named status source supplied by a plugin provider (see below). Either `status` or `status_builtin`, not both. |
| `status_map` | `[[action.status_map]]` entries `match` (regular expression) and `text` (a fixed label of 1-8 ASCII capitals). The first entry that matches wins. Fixed labels get no prefix or suffix. |
| `status_regex` | Takes the first group of the match from stdout (the whole match when there is no group). |
| `status_scale` | The captured number is multiplied by this and rounded to an integer (`0.45` x 100 gives `45`). |
| `sub_prefix`, `sub_suffix` | Up to 4 characters put before and after the value (`Q` + `31`, `45` + `%`). |
| `timeout_seconds` | Time limit of one command. Default 6, maximum 8. |
| `refresh_seconds` | Status cache lifetime of this action; defaults to the top-level value. Raise it for heavy commands. |
| `confirm` | Passed to the app unchanged (a hint). |

**How a status becomes `sub`.** `status_map`, then `status_regex`, then the first non-empty line of stdout; then `status_scale`, prefix and suffix;
finally the text is cleaned to ASCII (capitals, only `A-Z 0-9 space . _ % + : / ? -`, white space squeezed, cut to 8 characters). An empty result, a
non-zero exit code, a timeout or a missing command all mean "cannot be read" (`ok = false`).

Example: a mute key whose status shows `MUTED` or the volume.

```toml
[[action]]
id    = "mute"
label = "MUTE"
run   = ["/usr/bin/wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]
status       = ["/usr/bin/wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]   # "Volume: 0.45" or "Volume: 0.45 [MUTED]"
status_regex = "Volume: ([0-9.]+)"
status_scale = 100                    # 0.45 -> 45
sub_suffix   = "%"                    # the key shows 45%
[[action.status_map]]
match = "\\[MUTED\\]"                 # wins over the regex when the output contains [MUTED]
text  = "MUTED"
```

**The whole file is validated; if anything is wrong the whole file is rejected** (nothing is loaded partially). Rejected: a bad or duplicate `id`, a bad
`label`, a command that is not a non-empty list of strings, an unknown key (to catch typos), an invalid regular expression, a timeout above
the maximum, parse rules without a `status` command, and `status` together with `status_builtin`.

If the file is missing, `list` returns an empty list and nothing is guessed. If it is broken, the provider still comes online (it must not take the
other capabilities of the host services device down with it), prints the reason once to its stderr, `list` fails with the RPC error
`bad_config: ...`, and `run` returns `ok = false, error = bad_config`.

## How the provider runs commands

The provider is `hostnode/hostactions.py` (standard library only).

- Commands are started with `asyncio.create_subprocess_exec` in a new session, stdin from `/dev/null`, stderr discarded. A `run` command's stdout is
  discarded; a `status` command's stdout is read (at most 64 KB) in memory only.
- A plugin's provider that runs commands uses the same runner, `subprocess_runner(argv, timeout, capture)`. With `capture=True` it gets the text, and an
  output over 64 KB raises `OutputTooLong` (with the first 64 KB in `text`) instead of coming back cut. For a command whose output can grow, pass a
  function as `capture`: it is called with the bytes as they arrive and keeps only what it needs.
- On timeout the whole process group is killed. `message` is one of a few plain sentences ("executed", "timed out after N seconds",
  "exit code N", "still running", "command not found or cannot be run").
- The Hub's RPC time limit is 10 seconds, so a `run` has an 8-second budget in total (the command plus the status re-read).
- Statuses are cached per action. `list` starts the stale ones in the background and waits at most `wait_seconds`, then answers from the cache; an
  action that has never been read is `ok = false` until the first read finishes.
- The provider warms the cache once when it comes online. After that **it only works when someone asks** (`list` or `run`); with no app looking,
  nothing is polled, because status commands can be slow and heavy.

## Named status sources from plugins

An action can take its status from a plugin instead of a command: `status_builtin = "vendor.source"` (a lower-case name). A provider of a plugin on
the same device implements `status_builtins()`, which returns `{name: async callable}`; in the sandbox it can also offer demo actions and fake command
output through `sandbox_host_actions()`. A name that no provider claims reads as "cannot be read". See
[../guides/write-a-plugin.md](../guides/write-a-plugin.md).

## Where it is mounted

- `boards/host-services.toml` declares `[[capability]] id = "actions" kind = "host.actions"`.
- `hostnode/node.py` has the `HostActions` provider (`list`, `run`, the spec). `HostNode(host_actions=Catalog)` injects a fake catalogue and fake command
  runner for tests.
- The workbench and the simulated check show the capability under a plain name ("host actions") through `workbench/labels.py`,
  `hub/deployplan.py` and `cli/describe.py`.
