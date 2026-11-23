"""Plugins (plugins/, docs/plugins.md): loading, namespaces, conflict refusal, contract version, permissions, apps and boards from
plugins, and the core running with no plugin at all. The demonstration plugin lives in tests/plugin_demo/."""
import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path

import contract
import plugins
from hub.client import Client, RpcError
from hub.control import HubControl
from hub.hub import Hub
from plugins import registry
from plugins import sources as plugin_sources
from sim.node import SimNode, board_path
from tests.support import ROOT
from tests.support_env import EPAPER, TOKEN, Env

DEMO = ROOT / "tests" / "plugin_demo"


def run(coro, t=30):
    return asyncio.run(asyncio.wait_for(coro, t))


PLUGIN_TOML = 'id = "%s"\nrequires_contract = %d\n%s'


class PluginCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-plugins-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(plugins.configure)          # back to "no plugins" (the test environment sets EDGEWEAVE_PLUGINS empty)

    def make(self, name, plugin_toml, contract_toml=None, files=None):
        d = self.tmp / name
        d.mkdir(parents=True)
        (d / "plugin.toml").write_text(plugin_toml, encoding="utf-8")
        if contract_toml is not None:
            (d / "contract.toml").write_text(contract_toml, encoding="utf-8")
        for rel, text in (files or {}).items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8")
        return d

    def rejected_reason(self, *paths):
        plugins.configure(plugins=paths)
        d = plugins.discover()
        self.assertEqual(d.loaded, [], [r["reason"] for r in d.rejected])
        self.assertEqual(len(d.rejected), len(paths))
        return d.rejected[0]["reason"]


class NoPluginTests(PluginCase):
    def test_nothing_configured_means_nothing_loaded_and_the_core_is_complete(self):
        plugins.configure()
        d = plugins.discover()
        self.assertEqual((d.loaded, d.rejected), ([], []))
        caps = contract.load()["capabilities"]
        self.assertEqual(caps.keys(), contract.base()["capabilities"].keys())
        registry.load_providers()
        for kind in ("display.scene", "raster.text", "photo.library", "host.actions", "host.status", "ha.entity", "ha.control"):
            self.assertIn(kind, caps)
            self.assertEqual(registry.origin(kind), "core", kind)                     # the core registers through the same table
        self.assertEqual(sorted(k for k in registry.kinds() if k.startswith("demo.")), [])

    def test_every_core_capability_kind_with_a_simulated_provider_is_registered_through_the_registry(self):
        for kind in ("display.scene", "display.backlight", "input.button", "input.touch", "sense.temperature", "node.sleep", "sys.log"):
            self.assertIsNotNone(registry.get(kind), kind)
            self.assertEqual(registry.origin(kind), registry.CORE)

    def test_hub_and_simulated_nodes_run_without_plugins(self):
        async def go():
            async with Env(boards=[EPAPER]) as env:
                self.assertEqual(sorted(env.nodes), ["host", "screen0"])
                snap = await env.shot("screen0")
                self.assertEqual(snap["width"], 200)
        run(go())

    def test_cli_says_there_are_no_plugins(self):
        import subprocess
        import sys
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), "--json", "plugins"], capture_output=True, text=True,
                           env={**os.environ, "EDGEWEAVE_PLUGINS": ""})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('"loaded": []', r.stdout)


class DemoPluginTests(PluginCase):
    def setUp(self):
        super().setUp()
        plugins.configure(plugins=[DEMO])

    def test_the_demo_plugin_loads_and_extends_the_contract(self):
        d = plugins.discover()
        self.assertEqual([p.id for p in d.loaded], ["demo"])
        self.assertEqual(d.rejected, [])
        c = contract.load()
        self.assertIn("demo.counter", c["capabilities"])
        self.assertEqual(c["capabilities"]["demo.counter"]["permission"], "control")
        self.assertIn("DemoReading", c["types"])
        self.assertIn("DemoMode", c["enums"])
        self.assertNotIn("demo.counter", contract.base()["capabilities"])                # the core's own contract is untouched
        self.assertEqual(c["capabilities"]["demo.counter"]["label"], "Demo counter")

    def test_the_provider_is_registered_with_the_plugin_as_origin(self):
        registry.load_providers()
        self.assertEqual(registry.origin("demo.counter"), "demo")
        self.assertEqual(registry.origin("display.scene"), registry.CORE)

    def test_env_variable_and_config_file_both_name_plugins(self):
        plugins.configure()
        self.addCleanup(lambda: os.environ.update(EDGEWEAVE_PLUGINS=""))
        os.environ["EDGEWEAVE_PLUGINS"] = str(DEMO)
        plugins.reset()
        self.assertEqual([p.id for p in plugins.discover().loaded], ["demo"])
        os.environ["EDGEWEAVE_PLUGINS"] = ""
        cfg = self.tmp / "edgeweave.toml"
        cfg.write_text('plugins = ["%s"]\n' % DEMO, encoding="utf-8")
        old = os.environ.pop("EDGEWEAVE_PLUGINS")
        self.addCleanup(lambda: os.environ.__setitem__("EDGEWEAVE_PLUGINS", old))
        os.environ["EDGEWEAVE_CONFIG"] = str(cfg)
        self.addCleanup(lambda: os.environ.__setitem__("EDGEWEAVE_CONFIG", "/nonexistent/edgeweave-test.toml"))
        plugins.reset()
        self.assertEqual([p.id for p in plugins.discover().loaded], ["demo"])

    def test_board_and_app_of_the_plugin_are_found_next_to_the_core_ones(self):
        self.assertEqual(board_path("demo-node"), DEMO / "boards" / "demo-node.toml")
        self.assertEqual(board_path(EPAPER), ROOT / "boards" / (EPAPER + ".toml"))
        kinds = {(s.kind, s.plugin) for s in plugin_sources.app_sources()}
        self.assertIn((plugin_sources.PLUGIN, "demo"), kinds)
        self.assertIn((plugin_sources.EXAMPLE, None), kinds)
        src, d = plugin_sources.find_app("demo-counter")
        self.assertEqual((src.kind, src.plugin, src.label), ("plugin", "demo", "外掛 demo"))
        src, d = plugin_sources.find_app("comfort")
        self.assertEqual((src.kind, src.label), ("example", "範例"))

    def test_a_node_serves_the_plugin_capability_over_the_hub_and_permissions_apply(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = SimNode("demo-node", "demo", TOKEN, sandbox=True)
            tool = Client("tool", "cli", [], TOKEN)
            try:
                await node.connect("127.0.0.1", hub.port)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                nid = node.client.node_id
                decl = next(c for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "demo.counter")
                self.assertEqual(decl["spec"], {"start": 5})
                r = await tool.rpc(nid, "counter", "bump", {"by": 2})
                self.assertEqual(r["reading"], {"count": 2, "mode": "up"})
                self.assertTrue(node.source("demo.counter")["sandbox"])                  # sandbox reaches make_source
                with self.assertRaises(RpcError):
                    await tool.rpc(nid, "counter", "bump", {"by": -1})                  # the provider's own error comes through
                with self.assertRaises(RpcError):
                    await tool.rpc(nid, "counter", "bump", {"nope": 1})                  # arguments are checked against the plugin's contract
                hub.policy.set("control", "deny")                                         # the plugin cannot bypass the four permission classes
                with self.assertRaises(RpcError) as cm:
                    await tool.rpc(nid, "counter", "bump", {})
                self.assertIn("permission_denied", str(cm.exception))
                hub.policy.set("control", "auto")
                self.assertEqual((await tool.rpc(nid, "counter", "read", {}))["reading"]["count"], 2)
            finally:
                await tool.close()
                await node.close()
                await hub.stop()
        run(go())

    def test_an_injected_source_replaces_the_one_the_provider_makes(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            fake = {"count": 41, "mode": "up", "sandbox": None}
            node = SimNode("demo-node", "demo", TOKEN, sources={"demo.counter": fake})
            tool = Client("tool", "cli", [], TOKEN)
            try:
                await node.connect("127.0.0.1", hub.port)
                await tool.connect("127.0.0.1", hub.port)
                r = await tool.rpc(node.client.node_id, "counter", "bump", {})
                self.assertEqual(r["reading"]["count"], 42)
            finally:
                await tool.close()
                await node.close()
                await hub.stop()
        run(go())

    def test_a_provider_can_offer_a_named_status_source_to_host_actions(self):
        async def go():
            node = SimNode("demo-node", "demo", TOKEN, sandbox=True)
            try:
                self.assertEqual(node.providers["counter"].status_builtins()["demo.count"].__name__, "count")
                self.assertEqual(await node.providers["counter"].status_builtins()["demo.count"](), "0")
            finally:
                await node.close()
        run(go())

    def test_the_plugin_app_runs_on_a_screen_and_a_core_sim_node(self):
        from cli import demo
        from hub.apphost import AppHost

        async def go():
            async with Env(boards=[EPAPER]) as env:
                n = SimNode("demo-node", "demo", TOKEN, clock=env.clock)
                await n.connect("127.0.0.1", env.hub.port)
                env.nodes["demo"] = n
                app = AppHost(env.hub, DEMO / "apps" / "demo-counter", virtual_clock=True)
                try:
                    await app.start()
                    await demo.settle(env.hub, quiet=0.3)
                    self.assertEqual([e for e in env.app_errors() if e.get("app") == "demo-counter"], [])
                    self.assertEqual(n.source("demo.counter")["count"], 1)
                    snap = await env.shot("screen0")
                    self.assertEqual(snap["width"], 200)
                finally:
                    await app.stop()
        run(go())

    def test_hub_control_lists_apps_with_their_source(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            try:
                ctl = HubControl(hub, plugin_sources.app_sources())
                items = {a["id"]: a for a in (await ctl.m_apps_list({}))["apps"]}
                self.assertEqual(items["comfort"]["source"]["kind"], "example")
                self.assertEqual(items["demo-counter"]["source"], {"kind": "plugin", "label": "外掛 demo", "plugin": "demo"})
                await ctl.shutdown()
            finally:
                await hub.stop()
        run(go())

    def test_workspace_that_is_also_a_plugin_apps_folder_is_listed_once_as_workspace(self):
        plugins.configure(plugins=[DEMO], workspace=DEMO / "apps")
        srcs = plugin_sources.app_sources()
        self.assertEqual([s.kind for s in srcs if s.dir == DEMO / "apps"], ["workspace"])


class RefusalTests(PluginCase):
    def test_plugin_kinds_must_carry_the_namespace(self):
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, ""),
                      '[capability."thing.read"]\npermission = "read"\n  [capability."thing.read".methods.get]\n  args = {}\n  result = {}\n')
        self.assertIn("must start with the plugin namespace 'mine.'", self.rejected_reason(d))

    def test_a_plugin_cannot_override_a_core_capability(self):
        d = self.make("bad", PLUGIN_TOML % ("display", 0, ""), '[capability."display.scene"]\npermission = "read"\n')
        reason = self.rejected_reason(d)
        self.assertIn("reserved by the core", reason)               # the namespace `display` is the core's
        d2 = self.make("bad2", PLUGIN_TOML % ("mine", 0, ""), '[capability."display.scene"]\npermission = "read"\n')
        self.assertIn("must start with the plugin namespace", self.rejected_reason(d2))

    def test_a_plugin_cannot_use_a_core_namespace_as_its_id(self):
        d = self.make("bad", PLUGIN_TOML % ("photo", 0, ""))
        self.assertIn("reserved", self.rejected_reason(d))

    def test_types_and_enums_must_carry_the_namespace_and_not_override(self):
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, ""), '[types.Scene]\nx = "int"\n')
        reason = self.rejected_reason(d)
        self.assertIn("'Scene' must start with the plugin namespace 'Mine'", reason)
        d = self.make("bad2", PLUGIN_TOML % ("mine", 0, ""), '[enums]\nColor = ["a"]\n')
        self.assertIn("must start with the plugin namespace", self.rejected_reason(d))

    def test_a_plugin_cannot_touch_topics_permissions_or_colors(self):
        for table in ("topics", "permissions", "colors"):
            d = self.make("bad-" + table, PLUGIN_TOML % ("mine", 0, ""), "[%s]\nx = 1\n" % table)
            self.assertIn("must not define", self.rejected_reason(d))

    def test_a_plugin_must_use_one_of_the_four_permission_classes(self):
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, ""), '[capability."mine.x"]\npermission = "root"\n')
        self.assertIn("not one of the four", self.rejected_reason(d))
        d = self.make("bad2", PLUGIN_TOML % ("mine", 0, ""), '[capability."mine.x"]\nsummary = "no permission"\n')
        self.assertIn("must declare `permission`", self.rejected_reason(d))

    def test_a_contract_version_mismatch_rejects_the_whole_plugin(self):
        d = self.make("bad", PLUGIN_TOML % ("mine", 7, ""), '[capability."mine.x"]\npermission = "read"\n')
        reason = self.rejected_reason(d)
        self.assertIn("needs core contract version 7", reason)
        self.assertNotIn("mine.x", contract.load()["capabilities"])                       # nothing of it is half-loaded

    def test_missing_contract_version_or_plugin_toml(self):
        d = self.make("bad", 'id = "mine"\n')
        self.assertIn("requires_contract", self.rejected_reason(d))
        plugins.configure(plugins=[self.tmp / "nowhere"])
        self.assertIn("no plugin.toml", plugins.discover().rejected[0]["reason"])

    def test_unknown_keys_and_bad_ids_are_refused(self):
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, "weird = 1\n"))
        self.assertIn("unknown keys", self.rejected_reason(d))
        d = self.make("bad2", PLUGIN_TOML % ("Mine!", 0, ""))
        self.assertIn("needs `id`", self.rejected_reason(d))

    def test_two_plugins_with_the_same_id_conflict_and_the_second_is_refused(self):
        a = self.make("a", PLUGIN_TOML % ("mine", 0, ""), '[capability."mine.x"]\npermission = "read"\n')
        b = self.make("b", PLUGIN_TOML % ("mine", 0, ""), '[capability."mine.y"]\npermission = "read"\n')
        plugins.configure(plugins=[a, b])
        d = plugins.discover()
        self.assertEqual([p.id for p in d.loaded], ["mine"])
        self.assertIn("already loaded", d.rejected[0]["reason"])
        self.assertIn("mine.x", contract.load()["capabilities"])
        self.assertNotIn("mine.y", contract.load()["capabilities"])

    def test_a_board_that_reuses_a_core_board_id_is_refused(self):
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, ""), files={"boards/%s.toml" % EPAPER: 'id = "x"\n'})
        self.assertIn("board id", self.rejected_reason(d))

    def test_a_provider_outside_the_namespace_or_for_an_undefined_kind_is_refused_and_leaves_nothing_behind(self):
        files = {"badmod/__init__.py": "", "badmod/p.py": "from sim.node import Provider\nclass P(Provider):\n    pass\n"
                 "def register(reg):\n    reg.add('mine.ok', P)\n    reg.add('display.scene', P)\n"}
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, 'providers = ["badmod.p"]\n'), '[capability."mine.ok"]\npermission = "read"\n', files)
        plugins.configure(plugins=[d])
        with self.assertRaises(plugins.PluginError) as cm:
            registry.load_providers()
        self.assertIn("may only register kinds starting with 'mine.'", str(cm.exception))
        self.assertIsNone(registry.get("mine.ok"))                                      # all or nothing

        files2 = {"worse/__init__.py": "", "worse/p.py": "from sim.node import Provider\nclass P(Provider):\n    pass\n"
                  "def register(reg):\n    reg.add('mine.undefined', P)\n"}
        d2 = self.make("bad2", PLUGIN_TOML % ("mine2", 0, 'providers = ["worse.p"]\n'), None, files2)
        plugins.configure(plugins=[d2])
        with self.assertRaises(plugins.PluginError) as cm:
            registry.load_providers()
        self.assertIn("may only register kinds starting with 'mine2.'", str(cm.exception))

    def test_a_provider_module_that_fails_to_import_rejects_the_plugin(self):
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, 'providers = ["no_such_module_xyz"]\n'))
        plugins.configure(plugins=[d])
        with self.assertRaises(plugins.PluginError) as cm:
            registry.load_providers()
        self.assertIn("rejected", str(cm.exception))

    def test_the_registry_refuses_a_second_provider_for_the_same_kind(self):
        with self.assertRaises(registry.RegistryError):
            registry.register("display.scene", object)

    def test_rejected_plugins_do_not_stop_the_good_ones(self):
        bad = self.make("bad", PLUGIN_TOML % ("mine", 9, ""))
        plugins.configure(plugins=[bad, DEMO])
        d = plugins.discover()
        self.assertEqual([p.id for p in d.loaded], ["demo"])
        self.assertEqual(len(d.rejected), 1)


class WorkspaceTests(PluginCase):
    def test_default_workspace_and_its_rules(self):
        plugins.configure()
        self.addCleanup(lambda: os.environ.__setitem__("EDGEWEAVE_WORKSPACE", "/nonexistent/edgeweave-test-workspace/apps"))
        os.environ.pop("EDGEWEAVE_WORKSPACE")
        self.assertEqual(plugins.workspace_apps_dir(), Path.home() / ".local" / "share" / "edgeweave" / "apps")
        os.environ["EDGEWEAVE_WORKSPACE"] = str(self.tmp / "notapps")
        with self.assertRaises(plugins.PluginError):
            plugins.workspace_apps_dir()

    def test_ensure_workspace_makes_a_git_repository_and_new_apps_go_there(self):
        from cli import scaffold
        plugins.configure(workspace=self.tmp / "ws" / "apps")
        d, files = scaffold.create("hello")
        self.assertEqual(d, self.tmp / "ws" / "apps" / "hello")
        self.assertTrue((d / "main.lua").is_file())
        self.assertTrue((self.tmp / "ws" / ".git").exists())
        self.assertFalse((ROOT / "apps").exists())                                      # nothing is written into the platform repository
        with self.assertRaises(ValueError):
            scaffold.create("hello")


if __name__ == "__main__":
    unittest.main()
