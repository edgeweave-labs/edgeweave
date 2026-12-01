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


# hub.serial（hub/serialdecode.py）：工作台把序列埠當機文字交給 Hub 解。平台自己的片段，不是外掛，也不動 SDK 的契約。
_SERIAL_FRAGMENT = {"types": {}, "enums": {}, "capabilities": {"hub.serial": {
    "summary": "序列埠當機文字：交給 Hub 轉呼既有的 IDF 當機解碼，結果原樣回來（Hub 不找 ELF 以外的東西、不寫紀錄）。",
    "label": "", "local": False, "permission": "read", "spec": {}, "data": {},
    "methods": {"decode": {
        "summary": "解一段 IDF 當機文字（Guru Meditation、abort()）：回 state、reason、app、elf、addrs、frames。",
        "args": {"text": "text"},
        "result": {"state": "text", "reason": "text?", "app": "text?", "elf": "text?", "addrs": "list<text>", "frames": "list<any>"}}}}}}


def _contract_fragments():
    from hub import serialdecode  # noqa: F401  (the handler that serves this fragment)
    return [plugin.fragment for plugin in discover().loaded] + [_SERIAL_FRAGMENT]


# The contract (SDK) knows nothing about plugins: the platform hands it the plugins' fragments. Importing this package is
# what makes `contract.load()` include them, so every platform entry point imports `plugins` (hub, cli, sim, ... __init__).
import contract  # noqa: E402
contract.set_extras(_contract_fragments)
