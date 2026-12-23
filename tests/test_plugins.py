"""Plugins (plugins/, docs/guides/write-a-plugin.md): loading, namespaces, conflict refusal, contract version, permissions, apps and boards from
plugins, and the core running with no plugin at all. The demonstration plugin lives in tests/plugin_demo/."""
import asyncio
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import contract
import plugins
import sys
from hostnode.node import HostNode
from hub.client import Client, RpcError
from hub.control import HubControl
from hub.hub import Hub
from plugins import registry
from plugins import sources as plugin_sources
from plugins.provider import Provider
from tests.fake_device.node import FakeDevice, board_path
from tests.support import ROOT
from tests.support_env import EPAPER, TOKEN, Env
from tests.paths import TEST_BOARDS  # noqa: E402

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
        self.assertEqual(caps.keys(), contract.base()["capabilities"].keys() | {"hub.serial", "sys.launcher", "hub.launcher"})  # platform fragments are always included
        registry.load_providers()
        self.assertIn("display.scene", caps)
        for kind in ("raster.text", "photo.library", "host.actions", "host.status", "ha.entity", "ha.control"):
            self.assertIn(kind, caps)
            self.assertEqual(registry.origin(kind), "core", kind)                     # the core registers through the same table
        self.assertEqual(sorted(k for k in registry.kinds() if k.startswith("demo.")), [])

    def test_the_capabilities_of_a_device_belong_to_its_class_of_node_and_not_to_the_table(self):
        """What a stand-in for a device does (its screen, buttons, sleep) is the business of that class. In the table of the platform it would be refused as soon as
        a plugin brings simulated devices of its own: two classes, the same kinds, one process."""
        class OtherScreen(Provider):
            pass

        class OtherDevice(HostNode):
            def provider_class(self, kind):
                return super().provider_class(kind) or OtherScreen

        for kind in ("display.scene", "display.backlight", "input.button", "input.touch", "sense.temperature", "node.sleep"):
            self.assertIsNone(registry.get(kind), kind)
        one, other = FakeDevice(EPAPER, "one", "t"), OtherDevice(EPAPER, "other", "t")
        self.assertEqual({type(p) for p in other.providers.values() if p.kind == "display.scene"}, {OtherScreen})
        self.assertIsNotNone(one.display_provider())
        self.assertNotIsInstance(one.display_provider(), OtherScreen)
        for node in (one, other):                                                       # the platform's own kinds: the table, for every class
            self.assertIs(node.provider_class("sys.log"), registry.get("sys.log"))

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
        self.assertEqual(registry.origin("raster.text"), registry.CORE)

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

    def test_board_of_the_plugin_is_found_next_to_the_core_ones(self):
        self.assertEqual(board_path("demo-node"), DEMO / "boards" / "demo-node.toml")
        self.assertEqual(board_path(EPAPER).resolve(), (TEST_BOARDS / (EPAPER + ".toml")).resolve())          # a fixture

    def test_a_plugin_without_app_sources_adds_none_so_apps_come_from_examples_and_the_workspace(self):
        plugins.configure(plugins=[DEMO], workspace=self.tmp / "ws")
        (self.tmp / "ws").mkdir()
        self.assertEqual([s.kind for s in plugin_sources.app_sources()], ["workspace", "example"])
        self.assertEqual([s.label for s in plugin_sources.app_sources()], ["Mine", "Example"])
        src, d = plugin_sources.find_app("comfort")
        self.assertEqual((src.kind, src.label), ("example", "Example"))
        self.assertIsNone(plugin_sources.find_app("demo-counter")[0])               # the plugin carries no apps

    def test_a_plugin_that_still_carries_apps_is_refused_with_the_way_out(self):
        d = self.make("old", PLUGIN_TOML % ("old", 0, ""), files={"apps/x/app.toml": 'id = "x"\n'})
        reason = self.rejected_reason(d)
        self.assertIn("does not carry apps", reason)
        self.assertIn("own git repository", reason)

    def test_a_node_serves_the_plugin_capability_over_the_hub_and_permissions_apply(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            node = FakeDevice("demo-node", "demo", TOKEN, sandbox=True)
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
            node = FakeDevice("demo-node", "demo", TOKEN, sources={"demo.counter": fake})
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
            node = FakeDevice("demo-node", "demo", TOKEN, sandbox=True)
            try:
                self.assertEqual(node.providers["counter"].status_builtins()["demo.count"].__name__, "count")
                self.assertEqual(await node.providers["counter"].status_builtins()["demo.count"](), "0")
            finally:
                await node.close()
        run(go())

    def test_an_app_runs_on_a_plugin_node_and_a_core_screen(self):
        from hub.quiet import settle
        from hub.apphost import AppHost

        async def go():
            async with Env(boards=[EPAPER]) as env:
                n = FakeDevice("demo-node", "demo", TOKEN, clock=env.clock)
                await n.connect("127.0.0.1", env.hub.port)
                env.nodes["demo"] = n
                app = AppHost(env.hub, ROOT / "tests" / "apps" / "demo-counter", virtual_clock=True)
                try:
                    await app.start()
                    await settle(env.hub, quiet=0.3)
                    self.assertEqual([e for e in env.app_errors() if e.get("app") == "demo-counter"], [])
                    self.assertEqual(n.source("demo.counter")["count"], 1)
                    snap = await env.shot("screen0")
                    self.assertEqual(snap["width"], 200)
                finally:
                    await app.stop()
        run(go())

    def test_hub_control_lists_apps_with_their_source(self):
        ws = self.tmp / "ws"
        shutil.copytree(ROOT / "tests" / "apps" / "demo-counter", ws / "demo-counter")
        plugins.configure(workspace=ws)

        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            try:
                ctl = HubControl(hub, plugin_sources.app_sources())
                items = {a["id"]: a for a in (await ctl.m_apps_list({}))["apps"]}
                self.assertEqual(items["comfort"]["source"], {"kind": "example", "label": "Example", "tag": "example"})
                self.assertEqual(items["demo-counter"]["source"], {"kind": "workspace", "label": "Mine", "tag": "mine"})
                await ctl.shutdown()
            finally:
                await hub.stop()
        run(go())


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
        self.assertIn("needs core contract version 7 or newer", reason)
        self.assertNotIn("mine.x", contract.load()["capabilities"])                       # nothing of it is half-loaded

    def test_requires_contract_is_a_minimum_not_an_exact_match(self):
        """a plugin names the lowest contract version it works with: a core with a higher version keeps loading it, a core with a lower one refuses it"""
        from unittest import mock
        real = contract.base()
        newer = dict(real, version=real["version"] + 3)
        ok = self.make("old", PLUGIN_TOML % ("mine", real["version"], ""), '[capability."mine.x"]\npermission = "read"\n')
        same = self.make("same", PLUGIN_TOML % ("same", real["version"] + 3, ""), '[capability."same.x"]\npermission = "read"\n')
        newer_need = self.make("future", PLUGIN_TOML % ("future", real["version"] + 4, ""), '[capability."future.x"]\npermission = "read"\n')
        with mock.patch.object(contract, "base", lambda: newer):
            d = plugins.loader._discover([str(ok), str(same), str(newer_need)])
        self.assertEqual([p.id for p in d.loaded], ["mine", "same"])
        self.assertEqual(len(d.rejected), 1)
        self.assertIn("needs core contract version %d or newer but this core provides %d" % (real["version"] + 4, real["version"] + 3), d.rejected[0]["reason"])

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
        files = {"badmod/__init__.py": "", "badmod/p.py": "from plugins.provider import Provider\nclass P(Provider):\n    pass\n"
                 "def register(reg):\n    reg.add('mine.ok', P)\n    reg.add('display.scene', P)\n"}
        d = self.make("bad", PLUGIN_TOML % ("mine", 0, 'providers = ["badmod.p"]\n'), '[capability."mine.ok"]\npermission = "read"\n', files)
        plugins.configure(plugins=[d])
        with self.assertRaises(plugins.PluginError) as cm:
            registry.load_providers()
        self.assertIn("may only register kinds starting with 'mine.'", str(cm.exception))
        self.assertIsNone(registry.get("mine.ok"))                                      # all or nothing

        files2 = {"worse/__init__.py": "", "worse/p.py": "from plugins.provider import Provider\nclass P(Provider):\n    pass\n"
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

    def _provider_module(self, mod, kinds):
        body = "".join("    reg.add(%r, P)\n" % k for k in kinds)
        return {"%s/__init__.py" % mod: "",
                "%s/p.py" % mod: "from plugins.provider import Provider\nclass P(Provider):\n    pass\ndef register(reg):\n" + body}

    def test_a_plugin_updated_after_discovery_loads_with_its_new_contract(self):
        """A long-running Hub snapshots contract.toml at discover() time; when the plugin's files are
        replaced before load_providers() runs, its providers must be checked against the new contract,
        not rejected for kinds the old snapshot did not define (seen on a long-running host)."""
        contract_v1 = '[capability."mine.ok"]\npermission = "read"\n'
        contract_v2 = contract_v1 + '[capability."mine.extra"]\npermission = "read"\n'
        files = self._provider_module("skewmod", ["mine.ok"])
        d = self.make("skew", PLUGIN_TOML % ("mine", 0, 'providers = ["skewmod.p"]\n'), contract_v1, files)
        plugins.configure(plugins=[d])
        self.assertEqual([p.id for p in plugins.discover().loaded], ["mine"])
        (d / "contract.toml").write_text(contract_v2, encoding="utf-8")
        files2 = self._provider_module("skewmod", ["mine.ok", "mine.extra"])
        (d / "skewmod" / "p.py").write_text(files2["skewmod/p.py"], encoding="utf-8")
        registry.load_providers()
        self.assertEqual(registry.origin("mine.extra"), "mine")
        self.assertIn("mine.extra", contract.load()["capabilities"])

    def test_a_provider_for_a_kind_the_current_contract_does_not_define_is_still_refused(self):
        files = self._provider_module("skewmod2", ["mine.ok", "mine.undefined"])
        d = self.make("skew2", PLUGIN_TOML % ("mine", 0, 'providers = ["skewmod2.p"]\n'),
                      '[capability."mine.ok"]\npermission = "read"\n', files)
        plugins.configure(plugins=[d])
        self.assertEqual([p.id for p in plugins.discover().loaded], ["mine"])
        with self.assertRaises(plugins.PluginError) as cm:
            registry.load_providers()
        self.assertIn("does not define that kind", str(cm.exception))
        self.assertIsNone(registry.get("mine.ok"))                                      # all or nothing

    def test_the_registry_refuses_a_second_provider_for_the_same_kind(self):
        with self.assertRaises(registry.RegistryError):
            registry.register("raster.text", object)

    def test_rejected_plugins_do_not_stop_the_good_ones(self):
        bad = self.make("bad", PLUGIN_TOML % ("mine", 9, ""))
        plugins.configure(plugins=[bad, DEMO])
        d = plugins.discover()
        self.assertEqual([p.id for p in d.loaded], ["demo"])
        self.assertEqual(len(d.rejected), 1)


class WorkspaceTests(PluginCase):
    def test_default_workspace_is_the_platforms_only_default(self):
        plugins.configure()
        self.addCleanup(lambda: os.environ.__setitem__("EDGEWEAVE_WORKSPACE", "/nonexistent/edgeweave-test-workspace"))
        os.environ.pop("EDGEWEAVE_WORKSPACE")
        self.assertEqual(plugins.workspace_dir(), Path.home() / ".local" / "share" / "edgeweave" / "apps")
        os.environ["EDGEWEAVE_WORKSPACE"] = str(self.tmp / "any-name")                 # any folder will do: it is a plain folder
        self.assertEqual(plugins.workspace_dir(), self.tmp / "any-name")

    def test_ensure_workspace_makes_a_plain_folder_not_a_repository(self):
        plugins.configure(workspace=self.tmp / "ws")
        root = plugins.ensure_workspace()
        self.assertEqual(root, self.tmp / "ws")
        self.assertFalse((root / ".git").exists())
        self.assertTrue((root / "bin").is_symlink())                                   # the vibe agent's view of the platform tools

    def test_a_new_app_is_its_own_repository_with_a_first_commit(self):
        from cli import scaffold
        plugins.configure(workspace=self.tmp / "ws")
        d, files = scaffold.create("hello")
        self.assertEqual(d, self.tmp / "ws" / "hello")
        self.assertTrue((d / "main.lua").is_file())
        self.assertTrue((d / ".git").is_dir())
        self.assertFalse((self.tmp / "ws" / ".git").exists())                          # the workspace is not a repository
        self.assertIn(".vibe/", (d / ".gitignore").read_text())
        log = subprocess.run(["git", "-C", str(d), "log", "--format=%an <%ae>|%s"], capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(len(log), 1)
        self.assertEqual(log[0].split("|")[0], "%s <%s>" % (os.environ["GIT_AUTHOR_NAME"], os.environ["GIT_AUTHOR_EMAIL"]))   # the user's own git identity
        self.assertEqual(subprocess.run(["git", "-C", str(d), "status", "--porcelain"], capture_output=True, text=True).stdout, "")
        self.assertFalse((ROOT / "apps").exists())                                      # nothing is written into the platform repository
        with self.assertRaises(ValueError):
            scaffold.create("hello")
        for bad in ("bin", "out", "Hello", "x y"):
            with self.assertRaises(ValueError):
                scaffold.create(bad)

    def test_without_a_git_identity_nothing_is_created(self):
        from cli import scaffold
        plugins.configure(workspace=self.tmp / "ws")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(HOME=str(self.tmp), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null", GIT_CONFIG_NOSYSTEM="1", EMAIL="")
        old = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        try:
            with mock.patch("cli.scaffold._git", side_effect=lambda cwd, *a: subprocess.CompletedProcess(a, 128, "", "fatal: unable to auto-detect email address")):
                with self.assertRaises(ValueError) as cm:
                    scaffold.create("hello")
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertIn("git config --global user.email", str(cm.exception))
        self.assertFalse((self.tmp / "ws" / "hello").exists())


class ConfigTests(PluginCase):
    """edgeweave.toml: `weave config` shows the value in effect and where it came from; `config set` keeps the rest of the file."""

    def setUp(self):
        super().setUp()
        self.cfg = self.tmp / "edgeweave.toml"
        self.saved = {k: os.environ.get(k) for k in ("EDGEWEAVE_CONFIG", "EDGEWEAVE_PLUGINS", "EDGEWEAVE_WORKSPACE", "EDGEWEAVE_BOARDS_DIR", "EDGEWEAVE_BOARDS", "EDGEWEAVE_HA_ENV", "EDGEWEAVE_CLEAN_DENY")}
        os.environ["EDGEWEAVE_CONFIG"] = str(self.cfg)
        for k in ("EDGEWEAVE_PLUGINS", "EDGEWEAVE_WORKSPACE", "EDGEWEAVE_BOARDS_DIR", "EDGEWEAVE_BOARDS", "EDGEWEAVE_HA_ENV", "EDGEWEAVE_CLEAN_DENY"):
            os.environ.pop(k, None)
        plugins.configure()

        def restore():
            for k, v in self.saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    def row(self, key):
        return next(r for r in plugins.effective_settings() if r["key"] == key)

    def test_every_key_has_a_value_and_a_source(self):
        keys = [r["key"] for r in plugins.effective_settings()]
        self.assertEqual(keys, ["plugins", "boards", "workspace", "boards_dir", "secrets_dir", "secrets", "ha_secrets", "addr2line", "permissions", "owner_apps", "clean_deny"])
        for r in plugins.effective_settings():
            self.assertEqual(r["source"], "default", r)
        self.assertEqual(self.row("workspace")["value"], str(Path.home() / ".local/share/edgeweave/apps"))
        self.assertEqual(self.row("boards_dir")["value"], str(Path.home() / ".local/share/edgeweave/boards"))
        self.assertEqual(self.row("secrets")["value"], str(Path.home() / ".config/edgeweave/secrets.env"))

    def test_the_source_is_the_file_the_environment_or_the_default(self):
        self.cfg.write_text('workspace = "~/ws-from-file"\nsecrets_dir = "/s"\n', encoding="utf-8")
        self.assertEqual((self.row("workspace")["value"], self.row("workspace")["source"]), (str(Path.home() / "ws-from-file"), "edgeweave.toml"))
        self.assertEqual(self.row("secrets")["value"], "/s/secrets.env")                # derived from secrets_dir
        os.environ["EDGEWEAVE_WORKSPACE"] = "/from/env"
        self.assertEqual((self.row("workspace")["value"], self.row("workspace")["source"]), ("/from/env", "environment variable EDGEWEAVE_WORKSPACE"))
        os.environ["EDGEWEAVE_HA_ENV"] = "/ha.env"
        self.assertEqual(self.row("ha_secrets")["value"], "/ha.env")
        os.environ["EDGEWEAVE_PLUGINS"] = "/p1:/p2"
        self.assertEqual(self.row("plugins")["value"], ["/p1", "/p2"])
        os.environ["EDGEWEAVE_PLUGINS"] = ""
        self.assertEqual((self.row("plugins")["value"], self.row("plugins")["source"]), ([], "environment variable EDGEWEAVE_PLUGINS"))

    def test_set_keeps_everything_else_in_the_file(self):
        self.cfg.write_text('# my own note\nplugins = [\n  "/a",\n  "/b",\n]\nsecrets_dir = "/s"   # where the keys are\n\n[extra]\nx = 1\n', encoding="utf-8")
        plugins.set_setting("workspace", ["/w"])
        plugins.set_setting("plugins", ["/c"])                                             # replaces a value that spans lines
        text = self.cfg.read_text(encoding="utf-8")
        self.assertIn("# my own note", text)
        self.assertIn('secrets_dir = "/s"   # where the keys are', text)
        self.assertIn("[extra]\nx = 1", text)
        import tomllib
        self.assertEqual(tomllib.loads(text), {"plugins": ["/c"], "secrets_dir": "/s", "workspace": "/w", "extra": {"x": 1}})
        self.assertEqual(self.row("workspace")["source"], "edgeweave.toml")
        self.assertTrue(plugins.unset_setting("workspace"))
        self.assertFalse(plugins.unset_setting("workspace"))
        self.assertNotIn("workspace", tomllib.loads(self.cfg.read_text(encoding="utf-8")))
        self.assertEqual(self.row("workspace")["source"], "default")

    def test_set_creates_the_file_and_refuses_bad_input(self):
        plugins.set_setting("workspace", ["/w"])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), 'workspace = "/w"\n')
        for key, vals in (("nope", ["x"]), ("workspace", []), ("workspace", ["a", "b"]), ("workspace", [" "])):
            with self.assertRaises(plugins.PluginError, msg=(key, vals)):
                plugins.set_setting(key, vals)
        self.cfg.write_text("this is = = not toml", encoding="utf-8")
        with self.assertRaises(plugins.PluginError):
            plugins.set_setting("workspace", ["/w"])
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), "this is = = not toml")      # a broken file is left alone

    def test_weave_config_cli(self):
        env = dict(os.environ, EDGEWEAVE_CONFIG=str(self.cfg))
        py = sys.executable
        r = subprocess.run([py, str(ROOT / "bin/weave"), "config", "set", "workspace", str(self.tmp / "w")], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = subprocess.run([py, str(ROOT / "bin/weave"), "config", "--json"], capture_output=True, text=True, env=env)
        import json
        rows = {x["key"]: x for x in json.loads(r.stdout)["settings"]}
        self.assertEqual((rows["workspace"]["value"], rows["workspace"]["source"]), (str(self.tmp / "w"), "edgeweave.toml"))
        r = subprocess.run([py, str(ROOT / "bin/weave"), "config", "set", "bogus", "x"], capture_output=True, text=True, env=env)
        self.assertNotEqual(r.returncode, 0)

    def test_the_example_file_lists_every_key_and_is_valid(self):
        import tomllib
        text = (ROOT / "config" / "edgeweave.example.toml").read_text(encoding="utf-8")
        for key in plugins.SETTINGS:
            self.assertIn(key, text, key)
        tomllib.loads(text)                                                            # the file parses as it is (every setting is commented out)


if __name__ == "__main__":
    unittest.main()
