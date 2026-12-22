"""The permission classes' modes (`permissions` in edgeweave.toml): auto, ask, deny. One function decides (hub/perms.py `Policy.decide`, asked through Hub.permission_error), and who is
asking comes from how the endpoint came to be, never from what it says: the owner's tool (the Hub's token, no capabilities), an app (its install's approvals), a device."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path

import plugins
from contract import cbor
from hub import perms
from hub.client import Client, RpcError
from hub.devbind import app_permission_error
from hub.hub import Hub
from hub.perms import APP, DEVICE, DEVICE_APP, HUB, OWNER, Policy, Subject
from link import message as M
from tests.support_async import TOKEN, HubEnv, asynctest, screen_decl, temp_decl
from tests.support_deploy import SHOW_LUA, SHOW_TOML, ProdEnv
from tests.test_one_planner import run

SCENE = {"scene": {"background": "white", "elements": []}}
KEY = bytes(range(32))


class Decide(unittest.TestCase):
    def allowed(self, mode, kind, **kw):
        return Policy(["read", "control"], {"control": mode}).decide("control", Subject(kind, "x", **kw))[0]

    def test_the_table(self):
        for kind in (OWNER, HUB, APP, DEVICE, DEVICE_APP):
            self.assertTrue(self.allowed("auto", kind), kind)
            self.assertFalse(self.allowed("deny", kind, approved=("control",), answered=True), kind)        # deny refuses always, the owner's tools too
        self.assertTrue(self.allowed("ask", OWNER))
        self.assertTrue(self.allowed("ask", HUB))
        self.assertFalse(self.allowed("ask", APP))
        self.assertFalse(self.allowed("ask", APP, approved=("read",)))
        self.assertTrue(self.allowed("ask", APP, approved=("control",)))
        self.assertFalse(self.allowed("ask", DEVICE, approved=("control",)))
        self.assertTrue(self.allowed("ask", DEVICE_APP, answered=True))
        self.assertFalse(self.allowed("ask", DEVICE_APP))
        self.assertFalse(self.allowed("ask", "something else"))

    def test_there_is_one_place_that_decides(self):
        root = Path(perms.__file__).parent
        for f in sorted(root.glob("*.py")):
            if f.name not in ("perms.py", "hub.py", "devbind.py"):
                self.assertNotIn("policy.decide", f.read_text(encoding="utf-8"), f.name)


class WhoAsks(unittest.TestCase):
    async def _show(self, c, dev):
        return await c.rpc(dev.node_id, "screen", "show", SCENE)

    @asynctest
    async def test_the_owners_tool_is_allowed_and_a_device_is_not(self, env):
        dev = await env.client("dev", [screen_decl()])
        dev.rpc_handler = lambda s, r: {"ok": True}
        tool, other = await env.client("tool"), await env.client("other", [temp_decl()])
        env.hub.policy.set("control", "ask")
        self.assertTrue((await self._show(tool, dev))["ok"])
        with self.assertRaises(RpcError) as cm:
            await self._show(other, dev)
        self.assertIn("ask", str(cm.exception))
        self.assertIn("weave config set permissions", str(cm.exception))
        env.hub.policy.set("control", "deny")
        with self.assertRaises(RpcError) as cm:
            await self._show(tool, dev)
        self.assertIn("permission_denied", str(cm.exception))

    @asynctest
    async def test_a_connection_that_declared_capabilities_never_becomes_a_tool(self, env):
        c = await env.client("dev", [temp_decl()])
        ep = env.hub.registry[c.node_id].ep
        self.assertEqual(ep.role, DEVICE)
        m = {"auth": "", "name": "dev", "node_id": c.node_id, "boot_id": c.boot_id, "board": "b", "caps": []}
        self.assertEqual(await c.publish(c.T["manifest"], cbor.dumps(m)), M.ACK_ACCEPTED)
        self.assertEqual(ep.role, DEVICE)
        bad = await env.client("bad", [temp_decl("t", topic=5)])                    # every capability refused: still something that says it is a device
        self.assertEqual(env.hub.registry[bad.node_id].ep.role, DEVICE)

    def test_a_device_with_a_key_that_declares_nothing_is_not_a_tool(self):
        async def go():
            async with HubEnv(self, keys={"tool": KEY}, lan_listen=("127.0.0.1", 0)) as env:
                c = Client("tool", "cli", [], "", key=KEY)                          # it even calls itself a tool
                await c.connect("127.0.0.1", env.hub.lan_port)
                env.clients.append(c)
                self.assertEqual(env.hub.registry[c.node_id].ep.role, DEVICE)
        run(go())


class DeviceApps(unittest.TestCase):
    def test_the_answer_on_the_device_is_the_yes_and_stays_on_top(self):
        from hub.devbind import lend_decision
        hub = Hub(TOKEN)
        ask = lambda cat, mode: lend_decision(hub, "app:x@pda", cat, "k", "m", mode, "x")
        hub.policy.set("control", "ask")
        self.assertIsNone(ask("control", "auto"))
        self.assertTrue(ask("control", "ask").startswith("ask:"))
        self.assertTrue(ask("control", "deny").startswith("denied:"))
        hub.policy.set("read", "ask")                      # nobody is asked about reading on a device; "ask:" would open a question page that cannot help
        self.assertTrue(ask("read", "auto").startswith("denied:"))
        hub.policy.set("control", "deny")
        self.assertTrue(ask("control", "auto").startswith("denied:"))
        self.assertIsNone(app_permission_error(hub.c, "auto", "x", "control"))

    @asynctest
    async def test_binding_still_works_when_reading_is_ask(self, env):
        from hub.control import HubControl
        control = HubControl(env.hub, Path(tempfile.gettempdir()) / "none")
        dev = await env.client("scr", [screen_decl()])
        dev.rpc_handler = lambda s, r: {"ok": True}
        c = await env.client("pda", [temp_decl()])
        for cls in ("read", "control"):
            env.hub.policy.set(cls, "ask")
        app = {"id": "x", "version": "1", "contract_version": 1}
        need = {"name": "s", "kind": "display.scene", "count": "one", "optional": False, "where": {}}
        for answer, ok in (("ask", False), ("auto", True)):
            r = await c.rpc(c.hub_id, "bind", "bind", {"app": app, "needs": [need, dict(need, name="t", kind="sense.temperature")], "own": [], "perms": {"control": answer}})
            self.assertTrue(r["ok"], r)
            req = {"id": 900 + ok, "to": dev.node_id, "cap": "screen", "method": "show", "args": SCENE, "app": app}
            await c.publish(c.T["rpc_request"], cbor.dumps(req))
            await asyncio.sleep(0.2)
            ev = [e for e in env.trace.find("rpc_request") if e.get("rpc") == 900 + ok][-1]
            self.assertEqual(ev["status"], "forwarded" if ok else "failed", ev)
        control.close()


class Installed(unittest.TestCase):
    def test_install_asks_records_and_the_run_is_allowed(self):
        async def go():
            async with ProdEnv() as env:
                env.hub.policy.set("control", "ask")
                await env.add_node("e1")
                env.repo.show_app("hello", "one")
                c = await env.call("check", app="hello", nodes=["e1"])
                self.assertEqual((c["ok"], c["needs_confirm"]), (False, ["control"]))          # on a first install too
                r = await env.deploy("hello", ["e1"])
                self.assertEqual((r["ok"], r["code"], r["needs_confirm"]), (False, "needs_confirm", ["control"]))
                self.assertNotIn("hello", env.deployer.data["deployments"])
                r = await env.deploy("hello", ["e1"], confirm=["control"])
                self.assertTrue(r["ok"], r)
                self.assertEqual(env.deployer.data["deployments"]["hello"]["approved_permissions"], ["control"])
                self.assertEqual((await env.status("hello"))["state"], "running")
                self.assertEqual((await env.call("check", app="hello"))["needs_confirm"], [])     # asked once
                await env.restart()
                env.hub.policy.set("control", "ask")
                self.assertEqual(env.deployer._make_host(env.deployer.data["deployments"]["hello"], env.deployer.runs["hello"]).ep.approved, frozenset({"control"}))
        run(go())

    def test_an_approval_belongs_to_the_installed_copy_not_to_the_name(self):
        async def go():
            async with ProdEnv() as env:
                await env.add_node("e1")
                env.repo.show_app("hello", "one")
                self.assertTrue((await env.deploy("hello", ["e1"]))["ok"])
                await env.call("stop", app="hello")
                env.hub.policy.set("control", "ask")
                from hub.apphost import AppHost
                host = AppHost(env.hub, env.repo.app_dir("hello"), virtual_clock=True)               # the same id, started from a working folder
                await host.start()
                await env.wait_for(lambda: [e for e in env.hub.trace.find("rpc_request") if e.get("status") == "failed" and e["caller"] == "app:hello"])
                err = [e for e in env.hub.trace.find("rpc_request") if e.get("status") == "failed"][-1]["error"]
                self.assertTrue(err.startswith("ask:"), err)
                self.assertIn("weave deploy hello --confirm control", err)
                await host.stop()
        run(go())

    def test_a_schedule_asks_too(self):
        async def go():
            async with ProdEnv() as env:
                env.hub.policy.set("control", "ask")
                await env.add_node("e1")
                env.repo.show_app("hello", "one")
                cap = env.deployer._cap_id("e1", "display.scene")
                a = {"node": "e1", "cap": cap, "slots": [{"start": "00:00", "end": "24:00", "pages": ["hello"]}]}
                r = await env.call("schedule_set", **a)
                self.assertEqual((r["ok"], r["needs_confirm"]), (False, ["control"]), r)
                self.assertTrue((await env.call("schedule_set", **a, confirm=["control"]))["ok"])
        run(go())


class Setting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="edgeweave-perm-")
        self.addCleanup(tmp.cleanup)
        self.cfg = Path(tmp.name) / "edgeweave.toml"
        old = os.environ.get("EDGEWEAVE_CONFIG")
        os.environ["EDGEWEAVE_CONFIG"] = str(self.cfg)
        self.addCleanup(lambda: os.environ.pop("EDGEWEAVE_CONFIG", None) if old is None else os.environ.__setitem__("EDGEWEAVE_CONFIG", old))

    def test_the_default_is_auto_for_every_class(self):
        import contract
        self.assertEqual(plugins.permission_modes(), {c: "auto" for c in contract.load()["permissions"]})

    def test_set_and_unset(self):
        self.cfg.write_text('# mine\nworkspace = "/w"\n', encoding="utf-8")
        plugins.set_setting("permissions", ["control=ask", "network=deny"])
        m = plugins.permission_modes()
        self.assertEqual((m["control"], m["network"], m["read"]), ("ask", "deny", "auto"))
        self.assertIn("# mine", self.cfg.read_text(encoding="utf-8"))
        row = next(r for r in plugins.effective_settings() if r["key"] == "permissions")
        self.assertEqual((row["value"], row["source"]), (["control=ask", "network=deny"], "edgeweave.toml"))
        self.assertTrue(plugins.unset_setting("permissions"))
        self.assertEqual(plugins.permission_modes()["control"], "auto")

    def test_mistakes_are_errors_not_auto(self):
        for bad in (["control"], ["control=maybe"], ["teleport=ask"], ["control=ask", "control=deny"]):
            with self.assertRaises(plugins.PluginError, msg=bad):
                plugins.set_setting("permissions", bad)
        self.assertFalse(self.cfg.exists())
        for text in ('permissions = "ask"\n', 'permissions = { control = "maybe" }\n', 'permissions = { contrl = "deny" }\n', "permissions = { control = true }\n"):
            self.cfg.write_text(text, encoding="utf-8")
            with self.assertRaises(plugins.PluginError, msg=text):
                plugins.permission_modes()

    def test_a_table_written_by_hand_is_read_and_never_broken(self):
        text = '[permissions]\ncontrol = "ask"\n'
        self.cfg.write_text(text, encoding="utf-8")
        self.assertEqual(plugins.permission_modes()["control"], "ask")
        for change in (lambda: plugins.set_setting("permissions", ["control=deny"]), lambda: plugins.unset_setting("permissions")):
            with self.assertRaises(plugins.PluginError) as cm:
                change()
            self.assertIn("[permissions]", str(cm.exception))
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), text)


if __name__ == "__main__":
    unittest.main()
