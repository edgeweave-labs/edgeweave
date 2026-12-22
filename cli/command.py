"""Commands a plugin adds to `weave`: the `cli_command` extension point (plugins/extensions.py; docs/guides/write-a-plugin.md).

plugin.toml names the command, so that `weave --help` lists it and every other command runs without importing the plugin's code:

    [extensions.cli_command."acme.hello"]
    command = "hello"                        # weave hello; a command of the platform cannot be replaced
    label = "say hello"                      # its line in `weave --help`; the plugin's catalog may translate it as cli.help.hello
    module = "acme_edgeweave.commands"       # register_extensions(reg) adds a Command
"""
import sys

from i18n import cli_lang, t


class Command:
    kind = ""
    label = ""
    origin = ""
    command = ""

    def add_arguments(self, parser):
        """The arguments of the command (an argparse parser that has --json and --hub-file already)."""

    def run(self, args):
        """Do it; returns the exit code. cli/report.py and cli/tool.py have what the platform's own commands use."""
        raise NotImplementedError


def _help(command, label):
    key = "cli.help." + command
    text = t(key, cli_lang())
    return label if text == key else text


def add_parsers(sub, argv):
    """Add the plugins' commands to the subparsers `sub`. Only the one that `argv` asks for is loaded. Returns {command: Command}."""
    import plugins
    from plugins import extensions
    try:
        loaded = plugins.discover().loaded
    except plugins.PluginError:              # a broken list of plugins must not stop `weave config` and `weave plugins`, which say so
        return {}
    declared = {}
    for plugin in loaded:
        for ext_id, decl in plugin.extensions.get("cli_command", {}).items():
            if decl["command"] in sub.choices or decl["command"] in declared:
                print("plugin %r: there is already a command %r" % (plugin.id, decl["command"]), file=sys.stderr, flush=True)
            else:
                declared[decl["command"]] = (ext_id, decl)
    if not declared:
        return {}
    words = iter(argv)
    wanted = None
    for w in words:
        if w == "--hub-file":
            next(words, None)
        elif not w.startswith("-"):
            wanted = w if w in declared else None
            break
    objects = {}
    if wanted:
        extensions.load()
        objects = {o.kind: o for o in extensions.get("cli_command")}
    out = {}
    for command, (ext_id, decl) in declared.items():
        p = sub.add_parser(command, help=_help(command, decl["label"]))
        if command == wanted and ext_id in objects:
            out[command] = objects[ext_id]
            out[command].add_arguments(p)
    return out
