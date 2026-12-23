"""weave device reboot: the restart goes through the Hub and counts only with evidence of a new boot (boot count, log epoch); the plain answers when it cannot be done or did not happen."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import hubfile, main, reboot
from hub.client import Client
from hub.hub import Hub
from link import message as M
from tests.support_deploy import EPAPER
from tests.support_fw import FwNode
from tests.test_hub_devices import DevEnv

TOKEN = "reboot-test"
WOKE = 0x0100


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


class Board:
    """A device that really goes through connections and boots: `on_restart` says what the restart does to it."""

    def __init__(self, hub, on_restart="reboot", count=True, log=True, restart=True, answer=True):
        self.hub, self.on_restart, self.count, self.log, self.restart, self.answer = hub, on_restart, count, log, restart, answer
        self.boot, self.epoch, self.calls, self.client, self.tasks = 7, 0x1000, [], None, []

    def caps(self):
        out = [{"id": "firmware", "kind": "sys.firmware", "spec": {}, "data": {}, "methods": ["status"] + (["restart"] if self.restart else [])}]
        if self.count:
            out.append({"id": "sleep", "kind": "node.sleep", "spec": {"deep": False}, "data": {"woke": WOKE}, "methods": ["hold"]})
        if self.log:
            out.append({"id": "log", "kind": "sys.log", "spec": {}, "data": {}, "methods": ["tail"]})
        return out

    async def connect(self, reset="power_on"):
        self.client = Client("dev-1", "board-x", self.caps(), TOKEN)          # a new boot id for every connection, like the firmware
        self.client.rpc_handler = self.on_rpc
        await self.client.connect("127.0.0.1", self.hub.port)
        if self.count:
            from contract import cbor
            st = await self.client.publish(WOKE, cbor.dumps({"reason": "other", "missed": 0, "failures": 0, "offline": False, "reset": reset, "boot": self.boot}))
            assert st == M.ACK_ACCEPTED

    async def after_restart(self):
        await asyncio.sleep(0.05)                                             # reply first, then go down (as in node_core)
        await self.client.close()
        if self.on_restart == "gone":
            return
        await asyncio.sleep(0.1)
        if self.on_restart == "reboot":
            self.boot, self.epoch = self.boot + 1, self.epoch + 1
        await self.connect("software")

    async def on_rpc(self, source, req):
        self.calls.append(req["method"])
        if req["method"] == "tail":
            return {"lines": [], "epoch": self.epoch, "next": 0, "dropped": 0, "more": False, "reset": False}
        if req["method"] == "restart":
            if self.on_restart == "refuse":
                return {"ok": False}
            self.tasks.append(asyncio.ensure_future(self.after_restart()))
            return {"ok": True}
        raise AssertionError(req)


class RebootTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-reboot-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en", "EDGEWEAVE_STATE_DIR": str(self.dir)})
        p.start()
        self.addCleanup(p.stop)

    async def weave(self, *args):
        """The real command line, in a thread next to the Hub of the test: (exit code, the JSON)."""
        out = io.StringIO()

        def call():
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                return main.main(["--json", "device", "reboot", *args])
        code = await asyncio.to_thread(call)
        return code, json.loads(out.getvalue())

    def scenario(self, *args, **board):
        async def run():
            hub = Hub(TOKEN)
            await hub.start()
            hubfile.write({"host": "127.0.0.1", "port": hub.port, "token": TOKEN, "pid": os.getpid()}, self.dir / "hub.json")
            b = Board(hub, **board)
            try:
                await b.connect()
                code, data = await self.weave("dev-1", *args)
                await asyncio.gather(*b.tasks)
                return code, data, b
            finally:
                await b.client.close()
                await hub.stop()
        return go(run())

    def test_a_reboot_is_proven_by_the_boot_count_and_the_log_epoch(self):
        code, r, b = self.scenario("--wait", "20")
        self.assertEqual(code, 0, r)
        self.assertTrue(r["ok"] and r["rebooted"])
        self.assertEqual((r["before"]["boot"], r["after"]["boot"], r["after"]["reset"]), (7, 8, "software"))
        self.assertEqual((r["before"]["log_epoch"], r["after"]["log_epoch"]), (0x1000, 0x1001))
        self.assertEqual(r["proof"], ["boot", "log_epoch"])
        self.assertNotEqual(r["before"]["boot_id"], r["after"]["boot_id"])
        self.assertEqual(b.calls.count("restart"), 1)

    def test_a_new_boot_id_alone_is_not_taken_for_a_reboot(self):
        code, r, _ = self.scenario("--wait", "2", on_restart="reconnect")
        self.assertEqual(code, 1)
        self.assertNotEqual(r["before"]["boot_id"], r["after"]["boot_id"])       # it looks new, and is not
        self.assertIs(r["rebooted"], False)
        self.assertIn("still the same boot", r["error"])

    def test_the_log_epoch_is_enough_for_a_device_without_a_boot_count(self):
        code, r, _ = self.scenario("--wait", "20", count=False)
        self.assertEqual((code, r["proof"]), (0, ["log_epoch"]))

    def test_a_device_that_reports_neither_says_that_the_evidence_is_weak(self):
        code, r, _ = self.scenario("--wait", "20", count=False, log=False)
        self.assertEqual((code, r["proof"]), (0, ["boot_id"]))
        self.assertIn("only evidence", "\n".join(reboot.lines(r)))

    def test_a_device_that_does_not_come_back_is_a_failure_that_says_so(self):
        code, r, _ = self.scenario("--wait", "1", on_restart="gone")
        self.assertEqual(code, 1)
        self.assertIn("did not come back within 1 seconds", r["error"])

    def test_a_refusal_and_a_missing_method_are_told_apart(self):
        code, r, _ = self.scenario(on_restart="refuse")
        self.assertEqual((code, r["error"]), (1, "dev-1 refused to restart"))
        code, r, b = self.scenario(restart=False)
        self.assertEqual(code, 1)
        self.assertIn("does not declare sys.firmware.restart", r["error"])
        self.assertNotIn("restart", b.calls)

    def test_wait_zero_does_not_claim_a_reboot_and_a_negative_wait_is_bad_usage(self):
        code, r, _ = self.scenario("--wait", "0")
        self.assertEqual((code, r["rebooted"]), (0, None))
        code, r, b = self.scenario("--wait", "-1")
        self.assertEqual((code, b.calls), (2, []))

    def test_no_hub_is_exit_1(self):
        code, r = go(self.weave("dev-1"))
        self.assertEqual((code, r["ok"]), (1, False))

    def test_the_live_hub_tells_an_offline_device_from_an_unknown_one(self):
        async def run():
            async with DevEnv() as env:
                await env.add_node("e1", EPAPER)
                await env.dev("rename", node="e1", name="Kitchen")
                await env.nodes["e1"].close()
                await env.settle()
                hubfile.write({"host": "127.0.0.1", "port": env.hub.port, "token": env.hub.token, "pid": os.getpid()}, self.dir / "hub.json")
                return await self.weave("e1"), await self.weave("nobody")
        (c1, off), (c2, unknown) = go(run())
        self.assertEqual(c1, 1)
        self.assertIn("Kitchen is not connected (Offline", off["error"])
        self.assertEqual(c2, 2)
        self.assertIn("no device called nobody", unknown["error"])

    def test_the_real_node_program_reboots(self):
        """The device firmware built for Linux: it answers, ends its connection and restarts; the next process is the next boot."""
        async def run():
            hub = Hub(TOKEN)
            await hub.start()
            hubfile.write({"host": "127.0.0.1", "port": hub.port, "token": TOKEN, "pid": os.getpid()}, self.dir / "hub.json")
            n = await FwNode("fw-1", hub.port, token=TOKEN, deep=True, wait_ms=20000, boot=3, reset="power_on").start()
            n2 = FwNode("fw-1", hub.port, token=TOKEN, deep=True, wait_ms=20000, boot=4, reset="software")
            try:
                await n.wait_in_pool(hub)

                async def next_boot():
                    while json.loads(await n.proc.stdout.readline())["event"] != "restart":      # where a board restarts, the program only says so
                        pass
                    await n.close()
                    await n2.start()
                t = asyncio.ensure_future(next_boot())
                res = await self.weave("fw-1", "--wait", "20")
                t.cancel()
                return res
            finally:
                await n.close()
                await n2.close()
                await hub.stop()
        code, r = go(run())
        self.assertEqual(code, 0, r)
        self.assertEqual((r["before"]["boot"], r["after"]["boot"], r["after"]["reset"]), (3, 4, "software"))
        self.assertIn("log_epoch", r["proof"])


class HubFileTests(unittest.TestCase):
    def test_a_named_hub_is_never_replaced_by_another_one(self):
        import types
        d = Path(tempfile.mkdtemp(prefix="edgeweave-hf-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, d, True)
        ns = lambda **k: types.SimpleNamespace(**{"hub_file": None, "state_dir": None, **k})  # noqa: E731
        live = d / "live"
        live.mkdir()
        (live / "hub.json").write_text("{}")
        with mock.patch.dict(os.environ, {"EDGEWEAVE_STATE_DIR": str(live)}):
            self.assertEqual(hubfile.resolve(ns(hub_file="/x/hub.json")), "/x/hub.json")
        self.assertEqual(hubfile.resolve(ns(state_dir=str(d))), str(d / "hub.json"))          # not there: an error later, not the other Hub
        with mock.patch.dict(os.environ, {"EDGEWEAVE_STATE_DIR": str(live)}):
            self.assertEqual(hubfile.resolve(ns()), str(live / "hub.json"))
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("hub.deploystate.default_state_dir", return_value=d / "nostate"):
            self.assertEqual(hubfile.resolve(ns()), str(hubfile.DEFAULT))
        a = main.parser().parse_args(["--hub-file", "/x/hub.json", "device", "reboot", "dev-1"])
        self.assertEqual(hubfile.resolve(a), "/x/hub.json")


if __name__ == "__main__":
    unittest.main()
