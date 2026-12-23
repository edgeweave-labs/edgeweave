"""The operations record (hub/opslog.py): what the owner's tools did to a device, written by the Hub, without secrets, bounded, following a device through removal and restore; `weave device ops`."""
import asyncio
import contextlib
import io
import json
import os
import stat
import unittest
from unittest import mock

import contract
from cli import main
from hub import appinstall, deploy, devices, opslog
from hub.client import Client, RpcError
from hub.nodehealth import node_dir
from hub.opslog import OpsLog
from tests.support_deploy import EPAPER, TOKEN
from tests.test_hub_devices import DevEnv

SECRET = "test-horse-battery-staple"


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


class OpsEnv(DevEnv):
    async def _boot(self):
        await super()._boot()
        self.ops = OpsLog(self.hub, self.state_path)

    def rows(self, name):
        self.hub.storage.drain()                 # the tool has its answer before the line is on the disk (hub/storage.py)
        return opslog.read(self.state_path, name)

    async def device_with(self, handler, name="dev-1", caps=None):
        c = Client(name, "board-x", caps or [{"id": "wifi", "kind": "net.wifi", "spec": {}, "data": {}, "methods": ["join", "scan"]},
                                             {"id": "fw", "kind": "sys.firmware", "spec": {}, "data": {}, "methods": ["status", "restart", "chunk"]}], TOKEN)
        c.rpc_handler = handler
        await c.connect("127.0.0.1", self.hub.port)
        self.extra_clients.append(c)
        await self.settle()
        return c


def text_of(env, name):
    env.hub.storage.drain()
    return opslog.path_of(env.state_path, name).read_text(encoding="utf-8")


class RecordTests(unittest.TestCase):
    def test_a_change_is_recorded_once_and_a_read_is_not(self):
        async def run():
            async with OpsEnv() as env:
                async def dev(source, req):
                    return {"ok": True} if req["method"] != "status" else {"version": "1", "running": "ota_0", "state": "valid"}
                d = await env.device_with(dev)
                with contextlib.suppress(RpcError):                                   # what it answers does not matter here
                    await env.tool.rpc(d.node_id, "fw", "status", {})
                await env.tool.rpc(d.node_id, "fw", "chunk", {"offset": 0, "data": b"x"})
                self.assertEqual(env.rows("dev-1"), [])
                await env.tool.rpc(d.node_id, "fw", "restart", {})
                (e,) = env.rows("dev-1")
                self.assertEqual((e["from"], e["client"], e["cap"], e["method"], e["ok"], e["error"]), ("cli", "prod-tool", "sys.firmware", "restart", True, None))
                self.assertGreater(e["at"], 1e9)
                self.assertEqual(stat.S_IMODE(opslog.path_of(env.state_path, "dev-1").stat().st_mode), 0o600)
        go(run())

    def test_the_last_operation_is_the_newest_one_that_worked_and_is_in_the_list_of_devices(self):
        async def run():
            async with OpsEnv() as env:
                ask = []

                async def dev(source, req):
                    if req["method"] in ask:
                        raise RuntimeError("no")
                    return {"ok": True}
                d = await env.device_with(dev, caps=[{"id": "fw", "kind": "sys.firmware", "spec": {}, "data": {}, "methods": ["status", "restart"]}, {"id": "sleep", "kind": "node.sleep", "spec": {"deep": False}, "data": {}, "methods": ["hold"]},
                                                     {"id": "inst", "kind": "sys.install", "spec": {}, "data": {}, "methods": ["remove"]}])
                self.assertIsNone(env.ops.last("dev-1"))
                await env.tool.rpc(d.node_id, "inst", "remove", {"id": "clock"})
                last = env.ops.last("dev-1")
                self.assertEqual({k: last[k] for k in ("cap", "method", "app")}, {"cap": "sys.install", "method": "remove", "app": "clock"})
                await env.tool.rpc(d.node_id, "sleep", "hold", {"seconds": 5})             # keeping it awake serves something else
                ask.append("restart")
                with contextlib.suppress(RpcError):
                    await env.tool.rpc(d.node_id, "fw", "restart", {})                      # did not work
                self.assertEqual(env.ops.last("dev-1"), last)
                ask.clear()
                await env.tool.rpc(d.node_id, "fw", "restart", {})
                self.assertEqual((env.ops.last("dev-1")["method"], env.ops.last("dev-1")["app"]), ("restart", None))
                row = next(x for x in (await env.tool.rpc(env.hub.hub_id, "devices", "list", {}))["devices"] if x["name"] == "dev-1")
                self.assertEqual(row["last_op"], env.ops.last("dev-1"))
        go(run())

    def test_secrets_never_reach_the_file_not_even_through_an_error(self):
        async def run():
            async with OpsEnv() as env:
                async def dev(source, req):
                    raise RpcError("cannot join HomeNet with " + SECRET)     # how a device says why (hub/client.py)
                d = await env.device_with(dev)
                with self.assertRaises(Exception):
                    await env.tool.rpc(d.node_id, "wifi", "join", {"ssid": "HomeNet", "password": SECRET, "hidden": False})
                (e,) = env.rows("dev-1")
                self.assertEqual((e["ok"], e["args"]["names"], e["args"]["shown"]), (False, ["hidden", "password", "ssid"], {}))
                self.assertIn("cannot join", e["error"])
                self.assertNotIn(SECRET, text_of(env, "dev-1"))
                self.assertNotIn("HomeNet", text_of(env, "dev-1"))
        go(run())

    def test_a_key_that_is_taken_back_leaves_nothing_of_a_device_that_never_was(self):
        async def run():
            async with OpsEnv() as env:
                async def devices(method):
                    return await env.tool.rpc(env.hub.hub_id, "devices", method, {"node": "ghost-1"})
                await devices("pair")
                self.assertEqual([e["method"] for e in env.rows("ghost-1")], ["pair"])
                self.assertTrue((await devices("unpair"))["ok"])
                self.assertFalse(node_dir(env.state_path, "ghost-1").exists())
        go(run())

    def test_calls_of_apps_and_of_other_clients_are_not_operations(self):
        async def run():
            async with OpsEnv() as env:
                async def dev(source, req):
                    return {"ok": True}
                d = await env.device_with(dev)
                other = Client("somebody", "board-y", [], TOKEN)
                await other.connect("127.0.0.1", env.hub.port)
                env.extra_clients.append(other)
                await other.rpc(d.node_id, "fw", "restart", {})
                await env.deployer.caller.call(d.node_id, "fw", "restart", {})
                self.assertEqual(env.rows("dev-1"), [])
        go(run())

    def test_operations_through_the_hub_land_at_the_device_they_name(self):
        async def run():
            async with OpsEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.dev("list")
                await env.dev("rename", node="e1", name="Kitchen")
                await env.dev("rename", node="nobody", name="x")
                (e,) = env.rows("e1")
                self.assertEqual((e["cap"], e["method"], e["args"]["shown"]), ("hub.devices", "rename", {"name": "Kitchen"}))
                self.assertFalse(node_dir(env.state_path, "nobody").exists())         # a mistyped name leaves nothing behind
        go(run())

    def test_a_refusal_in_the_answer_is_a_failure(self):
        async def run():
            async with OpsEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.dev("remove", node="e1")                                    # connected: refused
                (e,) = env.rows("e1")
                self.assertIs(e["ok"], False)
                self.assertIn("e1", e["error"])
        go(run())

    def test_a_call_that_names_only_the_app_belongs_to_the_devices_it_is_installed_on(self):
        async def run():
            async with OpsEnv() as env:
                env.deployer.data["deployments"]["tick"] = {"targets": ["e1", "e2"]}
                try:
                    kind, names = env.ops._target({"to": env.hub.hub_id, "cap": "deploy", "method": "stop", "args": {"app": "tick"}})
                    self.assertEqual((kind, names), ("hub.deploy", ["e1", "e2"]))
                    self.assertEqual(env.ops._target({"to": env.hub.hub_id, "cap": "deploy", "method": "stop", "args": {"app": "gone"}})[1], [])
                finally:
                    del env.deployer.data["deployments"]["tick"]
        go(run())

    def test_a_tool_that_leaves_before_the_answer_leaves_an_unknown_result(self):
        async def run():
            async with OpsEnv() as env:
                got = asyncio.Event()

                async def dev(source, req):
                    got.set()
                    await asyncio.sleep(30)
                d = await env.device_with(dev)
                t = asyncio.ensure_future(env.tool.rpc(d.node_id, "fw", "restart", {}))
                await got.wait()
                await env.tool.close()
                t.cancel()
                for _ in range(100):
                    if env.rows("dev-1"):
                        break
                    await asyncio.sleep(0.02)
                (e,) = env.rows("dev-1")
                self.assertIsNone(e["ok"])
                self.assertEqual(env.ops.open, {})
        go(run())

    def test_the_record_follows_a_device_through_removal_and_restore(self):
        async def run():
            async with OpsEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.nodes["e1"].close()
                await env.settle()
                self.assertTrue((await env.dev("remove", node="e1"))["ok"])
                self.assertFalse(node_dir(env.state_path, "e1").exists())             # else the restore would not bring the other records back
                self.assertEqual([e["method"] for e in env.rows("e1")], ["remove"])
                self.assertTrue((await env.dev("restore", node="e1"))["ok"])
                self.assertTrue(node_dir(env.state_path, "e1").is_dir())
                self.assertEqual([e["method"] for e in env.rows("e1")], ["remove", "restore"])
        go(run())

    def test_the_file_is_bounded_and_keeps_the_newest(self):
        async def run():
            async with OpsEnv() as env:
                await env.add_node("e1", EPAPER)
                env.ops.max_bytes = 3000
                for i in range(40):
                    await env.dev("rename", node="e1", name="n%d" % i)
                env.hub.storage.drain()
                self.assertLessEqual(opslog.path_of(env.state_path, "e1").stat().st_size, 3000)
                rows = [e["args"]["shown"]["name"] for e in env.rows("e1")]
                self.assertEqual(rows, ["n%d" % i for i in range(40 - len(rows), 40)])
                self.assertGreater(len(rows), 2)
        go(run())


class TableTests(unittest.TestCase):
    """The tables of the record name real methods and arguments, so a renamed one is noticed."""

    def test_every_entry_is_in_the_contract(self):
        caps = contract.load()["capabilities"]
        for kind, methods in {**opslog.READ_ONLY, "hub.deploy": deploy.READ_ONLY, "hub.devices": devices.READ_ONLY, "hub.apps": appinstall.READ_ONLY}.items():
            self.assertEqual(set(methods) - set(caps[kind]["methods"]), set(), kind)
        for kind, names in opslog.SHOWN.items():
            self.assertEqual(names - {a for m in caps[kind]["methods"].values() for a in m.get("args") or {}}, set(), kind)

    def test_no_shown_argument_can_hold_a_secret_or_bulk(self):
        never = {"password", "ssid", "key", "value", "values", "settings", "data", "scene", "text", "token", "files", "perms", "address", "opts"}
        for kind, names in opslog.SHOWN.items():
            self.assertEqual(names & never, set(), kind)

    def test_bytes_and_long_texts_are_not_shown(self):
        got = opslog.summarize("hub.deploy", {"app": "str", "version": "str"}, {"app": "a" * 500, "version": b"\x00" * 9, "surprise": SECRET})
        self.assertEqual((got["names"], list(got["shown"]), got["unknown"]), (["app", "version"], ["app"], 1))
        self.assertLessEqual(len(got["shown"]["app"]), opslog.TEXT_MAX)
        self.assertNotIn("surprise", json.dumps(got))


class CommandTests(unittest.TestCase):
    def weave(self, state, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en"}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main.main([*args[:-1], "device", "ops", args[-1], "--state-dir", str(state)] if args[0] == "--json" else ["device", "ops", *args, "--state-dir", str(state)])
        return code, out.getvalue() + err.getvalue()

    def test_the_command_lists_the_record_of_an_offline_device(self):
        async def run():
            async with OpsEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.add_node("e2", EPAPER)
                for n in ("One", "Two", "Three"):
                    await env.dev("rename", node="e1", name=n)
                env.deployer.save()
                code, text = self.weave(env.state_path, "e1", "--limit", "2")
                self.assertEqual(code, 0)
                self.assertIn("hub.devices.rename(name=Three, node=…)  done", text)
                self.assertIn("latest 2 of 3", text)
                self.assertNotIn("name=One", text)
                code, text = self.weave(env.state_path, "--json", "e1")
                self.assertEqual((code, json.loads(text)["total"]), (0, 3))
                code, text = self.weave(env.state_path, "e2")
                self.assertEqual(code, 0)
                self.assertIn("No operation on e2", text)
                self.assertEqual(self.weave(env.state_path, "nobody")[0], 2)
                self.assertEqual(self.weave(env.state_path, "e1", "--limit", "0")[0], 2)
        go(run())

    def test_the_live_hub_records_what_the_command_line_does(self):
        """The real `weave hub --production` process and the real command."""
        import shutil
        import tempfile
        from pathlib import Path
        from tests.fake_device.node import FakeDevice
        from tests.test_deploy_cli import Prod, weave
        tmp = Path(tempfile.mkdtemp(prefix="edgeweave-ops-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, tmp, True)

        async def run():
            prod = Prod(tmp / "state")
            node = None
            try:
                await prod.start()
                node = FakeDevice(EPAPER, "e1", prod.info["token"])
                await node.connect("127.0.0.1", prod.info["port"])
                code, out, err = await weave("device", "rename", "e1", "Kitchen", state=tmp / "state")
                self.assertEqual(code, 0, out + err)
                code, out, err = await weave("device", "ops", "e1", state=tmp / "state")
                self.assertEqual(code, 0, out + err)
                self.assertIn("rename(name=Kitchen, node=…)  done", out)
            finally:
                if node:
                    await node.close()
                await prod.stop()
        go(run())


if __name__ == "__main__":
    unittest.main()
