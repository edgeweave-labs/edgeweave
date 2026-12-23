# Configuration: `edgeweave.toml`

The platform reads one settings file, `~/.config/edgeweave/edgeweave.toml` (another path: the environment variable `EDGEWEAVE_CONFIG`).
The file is optional; every setting has a default. `config/edgeweave.example.toml` lists them all, commented out.

```
bin/weave config                                # every setting: the value in effect and where it comes from
bin/weave config set workspace ~/src/my-apps    # write one setting; the rest of the file (comments, other keys, tables) is kept
bin/weave config set plugins ~/src/a ~/src/b    # a list takes several values
bin/weave config unset workspace                # remove it from the file; the default applies again
```

The source of a value is one of: `edgeweave.toml`, `environment variable <NAME>`, `default`. Precedence: environment variable (where one exists) >
file > default. `weave config set` edits the file only; an environment variable still wins when it is set.

| key | meaning | environment variable | default |
| --- | --- | --- | --- |
| `plugins` | list of plugin folders (each has a `plugin.toml`, see [plugins.md](../guides/write-a-plugin.md)) | `EDGEWEAVE_PLUGINS` (paths separated by `:`; replaces the list; empty means no plugin) | none |
| `workspace` | the workspace: a plain folder with your own apps, each a git repository of its own | `EDGEWEAVE_WORKSPACE` | `~/.local/share/edgeweave/apps` |
| `boards` | board packs: folders (repositories) with a `board.toml` and, for a board with firmware, an `idf/` project; `weave device build\|flash` and the model library read them (the platform does not depend on any of them); a build uses the pack's own SDK (`deps/edgeweave-sdk`) and writes into the pack's `build/` (`EDGEWEAVE_DEVICE_BUILD=<folder>` moves it to `<folder>/<board>/`); the board's flashing facts are the `[device]` table of its `board.toml`; the model library lists these models as "Board pack: <folder name>" | `EDGEWEAVE_BOARDS` (paths separated by `:`) | none |
| `boards_dir` | my models: a plain folder with your own board profiles, one `.toml` per model (see [reference/board-profile.md](../../deps/edgeweave-sdk/docs/reference/board-profile.md)) | `EDGEWEAVE_BOARDS_DIR` | `~/.local/share/edgeweave/boards` |
| `secrets_dir` | folder of secret env files (device builds read the board's env file from here) | | `~/.config/edgeweave` |
| `secrets` | LAN node keys of the Hub (`weave hub --listen-lan`, see [auth.md](auth.md)) | | `<secrets_dir>/secrets.env` |
| `ha_secrets` | Home Assistant credentials (`HA_URL`, `HA_TOKEN`) | `EDGEWEAVE_HA_ENV` | `<secrets_dir>/ha.env` |
| `addr2line` | the Xtensa `xtensa-esp32s3-elf-addr2line` the Hub uses to decode a device crash against the saved ELF of that firmware version (see [firmware](../design/deploy-and-ota.md#firmware)) | `EDGEWEAVE_ADDR2LINE` | searched on `PATH`, then in the ESP-IDF tools folder (`$IDF_TOOLS_PATH` or `~/.espressif/tools/xtensa-esp-elf`) |
| `permissions` | how the Live Hub treats each permission class: `auto`, `ask` or `deny`, see [Permission classes](#permission-classes) | | `auto` for every class |
| `owner_apps` | the apps that may decide in your name, each `<device>/<app id>`, see [Apps that may decide for you](#apps-that-may-decide-for-you) | | none |
| `clean_deny` | list of deny list files for `make check-clean` (see [Deny lists](#deny-lists-for-make-check-clean)) | `EDGEWEAVE_CLEAN_DENY` (files separated by `:`) | none |

The platform's code contains no other location of the workspace or of my models: the defaults above are the only ones. `~` in a value is expanded when it is read.

## Permission classes

Every capability belongs to one permission class of the contract (`read`, `control`, `capture`, `network`, `overlay`, `mic`, `speaker`, `camera`). `permissions` gives a class a mode; a class that is not named is `auto`.

```
bin/weave config set permissions control=ask network=deny      # writes: permissions = { control = "ask", network = "deny" }
bin/weave config unset permissions                             # every class is auto again
```

| mode | what the Live Hub does |
| --- | --- |
| `auto` | Allows it. The default. |
| `ask` | An app needs your yes for the class. Installing one, the first time too, stops until you agree (`weave deploy <app> --to <device> --confirm control`, or the question in the workbench); the yes is recorded with the install and holds for its later versions. Without it the call is refused with `ask: ...` and the command that approves it. |
| `deny` | Refuses it, whoever asks. That includes your own tools: with `control=deny` the workbench and `weave deploy` cannot change (or list) anything on the Live Hub until you change the setting and restart it. |

- `weave config set permissions` replaces the whole list. The value may also be written by hand as a `[permissions]` table; `weave config` then shows it but leaves changing it to you.
- The setting is read when the Live Hub starts (`weave hub --production`): restart it after a change. An unknown class or mode stops the start with the reason; it never counts as `auto`.
- A Hub for trying things out (`weave hub` without `--production`) does not use it: apps are tried there from the working folder, without an install that could hold a yes.
- An app that was installed while the class was `auto` had its classes listed and recorded at install, so it counts as approved when you change the class to `ask`. `deny` stops it.
- Who counts as you, as an app and as a device: [the permission checkpoint](production-hub.md#the-permission-checkpoint).

## Apps that may decide for you

Some methods are your own decision: to answer a question that was put to you, to approve what a program wants to do, to send words in your name. A contract marks them (`owner_decision = true`,
[write a plugin](../guides/write-a-plugin.md#methods-that-are-the-owners-decision)). The Live Hub refuses such a call to everybody except your own tools (command line, workbench) and the apps you name here,
one entry for each device and app:

```
bin/weave config set owner_apps desk-1/notes desk-1/helper     # writes: owner_apps = ["desk-1/notes", "desk-1/helper"]
bin/weave config unset owner_apps                              # nobody but your own tools again
```

- `<device>` is a physical device that connects with its key ([auth.md](auth.md)). A simulated device, or anything else that comes in with the Hub's token under that name, does not count.
- The Hub remembers which device you meant: the key of the first device that connects under the name after you named it. If another device gets that name later (you removed the first one and paired
  a new one), or the device gets a new key, it may not decide for you until you name it again: run `config set owner_apps` with the whole list and restart the Live Hub. Every `config set` or `config unset` of this key
  starts anew for all the names. The record is `owner_devices.json` in the default state folder of the Live Hub (it holds no key). For a Hub with another `--state-dir`, delete that file there yourself.
- The list does not depend on `permissions`: `control = "auto"` does not open these methods. It does not replace them either: `deny` still refuses, and the device still asks for the app's permission.
- Apps that run on the Hub, and devices that call for themselves, cannot be named.
- Only your own tools and the Hub's installer can replace or remove an app that is named here, or change the firmware of its device: another app or device could otherwise put its own package under that name.
- The whole list is replaced by `config set`. It is read when the Live Hub starts: restart it after a change.
- `config set` refuses an entry that is not `<device>/<app id>`. A mistake written into the file by hand names nobody and does not stop the Hub: an entry in another form, a key with a typing error, a line
  below a `[table]` line (it then belongs to that table). `weave config` and the start of the Live Hub say what is wrong.

## Deny lists for `make check-clean`

`make check-clean` (`tools/check_clean.py`) carries generic rules only: private network addresses, common secret formats, what identifies the devices and pages of one person
(the hardware address of a device, also one that is cut short; a smart-home entity id with a serial number in it; a link to a private page), author addresses that are
not no-reply addresses, submodule urls that are not on the public list, and the layout rules of the repository root and `examples/`. Words that
must never appear in the repository (a maintainer's own names, host names, product names that are not open source) are not written down in the
repository, because a list of forbidden words inside the repository would itself be the leak. They live in **deny lists**: TOML files outside the
repository, named by `clean_deny` (or `EDGEWEAVE_CLEAN_DENY`).

```
bin/weave config set clean_deny ~/private/clean-deny.toml          # one or more files
EDGEWEAVE_CLEAN_DENY=a.toml:b.toml make check-clean                # for one run
python3 tools/check_clean.py --deny extra.toml --require-private   # one more list for one run; fail when no list is loaded at all
```

A deny list is a TOML file with one `[[deny]]` table per rule:

```toml
[[deny]]
name = "private project name"            # shown in the finding
pattern = '(?<![A-Za-z0-9_])secretproj'  # a Python regular expression; case is ignored unless the table has case_sensitive = true
hint = "describe it generically"         # what to write instead (optional)
```

A rule is checked against the text of every file, every file name, and (for new commits, or every commit with `--history all`) author names,
addresses and commit messages. Without a deny list the tool prints a warning, "only generic rules ran", and still exits 0, so that a run on a machine
that does not have the lists (CI, a contributor's checkout) passes; with a list it reports "checked with N private rules from M lists". A configured file that is missing or
invalid is an error. `--require-private` fails when no list was loaded; use it on a maintainer's machine.

The public settings of the check itself are in `tools/check_clean.toml`: `allowed_emails` (author and committer addresses accepted besides
no-reply addresses), `public_submodule_urls` (the only repositories `.gitmodules` may point at), and `[[allowed_address]]`.
Content has no allow-list; the only exception is a registered third-party protocol fixed address (the exact address, the files, and the reason).
That entry silences only the "private network address" rule for that one address in those files. A path made only of wildcards (`*`, `**`, `**/*`)
is rejected, an entry that matches nothing is a problem, and nothing else can be registered.

A test that needs a device address or an entity id invents one that shows it: `AA:BB:CC:DD:EE:01`, `02:00:5e:00:00:01`, or the maker's prefix followed by
`00:00:01`; `light.desk`. A value that merely looks real cannot be told from a real one, so it is refused. What a rule cannot recognize by its form (an entity
with a plain name, a room, an address written without separators) belongs in a deny list.

## My models

`boards_dir` is where your own board profiles live, one model per `.toml` file. The folder does not have to exist: `weave board import` (or the
workbench's model library) creates it on the first import, and the file is saved as a **draft**. Every place that looks for a board
(host services, the workbench) reads the platform's `boards/` first, then the board packs of the `boards` setting, then the plugins' folders, then
this one; when the same model id exists in more than one, the first wins and `weave board list` shows the other one as hidden.

```
bin/weave board list                    # every model with its origin (built-in, plugin, mine), draft or verified, and fields still to confirm
bin/weave board validate my.toml        # what is wrong with a file (exit code 1 when it is not valid)
bin/weave board import my.toml          # or an http(s) link; saved as a draft in boards_dir
bin/weave board verify my-board         # draft -> verified, only when nothing is left to confirm
```

## The workspace

- A plain folder, not a git repository. Every sub-folder that has an `app.toml` is an app, and that sub-folder is the app's own git
  repository (`app.toml` at its root). Other entries (`out/`, `bin`, `.agents`, `AGENTS.md`) belong to the workbench's vibe mode and are not apps;
  `bin` and `out` cannot be app names.
- `bin/weave app new <name>` creates `<workspace>/<name>/`, runs `git init`, writes the template and a `.gitignore` (`.vibe/`: the workbench's
  own records are not versioned) and makes the first commit. The commit uses your own git settings (`user.name`, `user.email`); the platform
  has no identity of its own, and `app new` says so before it creates anything when git has none.
- Vibe commits to the app's repository after every round. It may write inside that app's folder only (never `.git/`).
- What goes live is a commit of the app's repository (rollback and version history are per app). `tests/` is not shipped with a version.
- `bin/weave app test <app>` runs the app's `tests/` (unittest, working directory = the app's repository). The tests are loaded as the package
  `app_tests` (a mirror of `tests/`), so `tests.…` is always the platform's own test support (`from tests.support import build`) and
  relative imports (`from .support import X`) reach the app's own files. The platform sets the environment:

  | variable | value |
  | --- | --- |
  | `PYTHONPATH` | the platform repository, the mirror, and the `python_path` of every loaded plugin (a plugin can ship a test harness) |
  | `EDGEWEAVE_ROOT` | the platform repository |
  | `EDGEWEAVE_APP_DIR` | the app's folder (its repository's root) |
  | `EDGEWEAVE_PLUGINS`, `EDGEWEAVE_WORKSPACE` | the plugins and the workspace in effect (the platform's own `tests` package otherwise resets them) |

  Arguments after the app name go to unittest: `weave app test photo-frame -k web -v`. The exit code is the suite's.
