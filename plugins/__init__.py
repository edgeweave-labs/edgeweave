"""Plugins: extra capability kinds, providers and boards that live outside this repository.

A plugin is a directory with a `plugin.toml` (see docs/guides/write-a-plugin.md). The core never imports a plugin by name:
the list comes from `~/.config/edgeweave/edgeweave.toml` (`plugins = [...]`) or the `EDGEWEAVE_PLUGINS`
environment variable, and everything a plugin adds goes through the same registries the core uses itself.

    discover()        static checks only (plugin.toml, contract.toml, name clashes, contract version); no plugin code runs
    load_providers()  imports the provider modules of every discovered plugin into plugins.registry
"""
import sdk_path  # noqa: F401  (the SDK submodule on sys.path, EDGEWEAVE_BUILD)
from plugins.loader import (Discovery, Plugin, PluginError, config_path, configure, discover, ensure_workspace, loaded_ids, read_config, reset, secrets_dir, secrets_file,  # noqa: F401
                            workspace_dir, boards_dir, board_pack_paths, effective_settings, owner_apps, permission_modes, set_setting, setting_problems, unset_setting, SETTINGS)


# hub.serial（hub/serialdecode.py）：工作台把序列埠當機文字交給 Hub 解。平台自己的片段，不是外掛，也不動 SDK 的契約。
_SERIAL_FRAGMENT = {"types": {}, "enums": {}, "capabilities": {"hub.serial": {
    "summary": "序列埠當機文字：交給 Hub 轉呼既有的 IDF 當機解碼，結果原樣回來（Hub 不找 ELF 以外的東西、不寫紀錄）。",
    "label": "", "local": False, "permission": "read", "spec": {}, "data": {},
    "methods": {"decode": {
        "summary": "解一段 IDF 當機文字（Guru Meditation、abort()）：回 state、reason、app、elf、addrs、frames。",
        "args": {"text": "text"},
        "result": {"state": "text", "reason": "text?", "app": "text?", "elf": "text?", "addrs": "list<text>", "frames": "list<any>"}}}}}}


# sys.launcher（板子端宣告）＋hub.launcher（hub/launcher.py）：啟動器型裝置。
# 玩法和自家 app 共用同一套安裝／列出／切換，不為個別玩法寫特例；Hub 當用戶端呼叫啟動器的區網 JSON API。平台自己的片段，不動 SDK 的契約。
_LAUNCHER_FRAGMENT = {"types": {}, "enums": {}, "capabilities": {
    "sys.launcher": {
        "summary": "啟動器型裝置：這塊板子跑啟動器（選單＋安裝核心），玩法和自家 app 走同一套安裝／列出／切換，經啟動器的區網 JSON API 管理。",
        "label": "", "local": True, "permission": "read", "spec": {}, "data": {},
        "methods": {}},
    "hub.launcher": {
        "summary": "啟動器型裝置的 app 管理：Hub 當用戶端，對指定的啟動器區網位址列出、安裝、切換、刪除 app。",
        "label": "", "local": False, "permission": "control", "spec": {}, "data": {},
        "methods": {
            "list": {
                "summary": "列出該啟動器上的 app（id、名稱、版本、大小、sha256、作用中）。唯讀。",
                "args": {"launcher": "text"},
                "result": {"ok": "bool", "code": "text?", "message": "text?", "apps": "list<any>?", "active": "text?", "free": "int?"}},
            "install": {
                "summary": "請啟動器下載安裝一個 app（file 是玩具抓得到的下載網址，size＋sha256 完整性把關；name／version／source 只拿來顯示）。",
                "args": {"launcher": "text", "file": "text", "size": "int", "sha256": "text", "name": "text?", "version": "text?", "source": "text?"},
                "result": {"ok": "bool", "code": "text?", "message": "text?", "id": "text?"}},
            "switch": {
                "summary": "切換到指定的 app（重寫分區表＋重啟）。",
                "args": {"launcher": "text", "id": "text"},
                "result": {"ok": "bool", "code": "text?", "message": "text?"}},
            "remove": {
                "summary": "刪除指定的 app 並回收空間。",
                "args": {"launcher": "text", "id": "text"},
                "result": {"ok": "bool", "code": "text?", "message": "text?", "free": "int?"}}}}}}


def _contract_fragments():
    from hub import serialdecode  # noqa: F401  (the handler that serves this fragment)
    from hub import launcher  # noqa: F401  (the handler that serves this fragment)
    return [plugin.fragment for plugin in discover().loaded] + [_SERIAL_FRAGMENT, _LAUNCHER_FRAGMENT]


# The contract (SDK) knows nothing about plugins: the platform hands it the plugins' fragments. Importing this package is
# what makes `contract.load()` include them, so every platform entry point imports `plugins` (hub, cli, sim, ... __init__).
import contract  # noqa: E402
contract.set_extras(_contract_fragments)
