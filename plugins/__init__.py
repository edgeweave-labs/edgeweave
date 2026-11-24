"""Plugins: extra capability kinds, providers and boards that live outside this repository.

A plugin is a directory with a `plugin.toml` (see docs/guides/write-a-plugin.md). The core never imports a plugin by name:
the list comes from `~/.config/edgeweave/edgeweave.toml` (`plugins = [...]`) or the `EDGEWEAVE_PLUGINS`
environment variable, and everything a plugin adds goes through the same registries the core uses itself.

    discover()        static checks only (plugin.toml, contract.toml, name clashes, contract version); no plugin code runs
    load_providers()  imports the provider modules of every discovered plugin into sim.registry
"""
import sdk_path  # noqa: F401  (the SDK submodule on sys.path, EDGEWEAVE_BUILD)
from plugins.loader import (Discovery, Plugin, PluginError, config_path, configure, discover, ensure_workspace, read_config, reset, secrets_dir, secrets_file,  # noqa: F401
                            workspace_dir, boards_dir, board_pack_paths, effective_settings, set_setting, unset_setting, SETTINGS)


def _contract_fragments():
    return [plugin.fragment for plugin in discover().loaded]


# The contract (SDK) knows nothing about plugins: the platform hands it the plugins' fragments. Importing this package is
# what makes `contract.load()` include them, so every platform entry point imports `plugins` (hub, cli, sim, ... __init__).
import contract  # noqa: E402
contract.set_extras(_contract_fragments)
