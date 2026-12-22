"""Every call the Hub passed on ends with an event, also when the caller leaves before the answer. hub/quiet.py counts by it: an app that is restarted while it
waits for a photo is an ordinary thing, and it must not look as if that photo were still being converted for the rest of the Hub's life."""
import asyncio
import tempfile
import unittest

import contract
from contract import cbor
from hub import perms
from hub.hub import Endpoint
from hub.quiet import photo_pending, settle
from tests.support_async import asynctest, screen_decl

PHOTOS = {"id": "photos", "kind": "photo.library", "spec": {}, "data": {}, "methods": ["next"]}
NEXT = {"width": 20, "height": 20, "palette": ["white", "black"]}


class App(Endpoint):
    """An app the Hub runs: an endpoint without a connection of its own."""
    kind = "app"
    role = perms.HUB

    def __init__(self, hub):
        super().__init__(0xA991, "app:frame")
        self.hub, self.got = hub, []

    def send_deliver(self, did, source_id, topic, payload):
        self.hub.ack(self, did)
        self.got.append((topic, cbor.loads(payload)))

    def ask(self, target, rid):
        return self.hub.publish(self, contract.load()["topics"]["rpc_request"], cbor.dumps({"id": rid, "to": target, "cap": "photos", "method": "next", "args": NEXT}))


class CallerLeaves(unittest.TestCase):
    async def library(self, env):
        """A device that lends photos and answers when `go` is set; `asked` counts the calls that reached it."""
        go, asked = asyncio.Event(), asyncio.Semaphore(0)

        async def convert(src, req):
            asked.release()
            await go.wait()
            return {"ok": False, "error": "no_photos"}
        dev = await env.client("host", [PHOTOS, screen_decl()])
        dev.rpc_handler = convert
        return dev, go, asked

    def closed(self, env):
        """The calls that were passed on, and how each of them ended: {hub rpc: [event]}."""
        ends = {e["hub_rpc"]: [] for e in env.trace.find("rpc_request", status="forwarded")}
        for e in env.trace.events:
            if e["ev"] in ("rpc_reply", "rpc_dropped"):
                ends[e["hub_rpc"]].append(e["ev"])
        return ends

    @asynctest
    async def test_an_app_that_is_stopped_while_it_waits_for_a_photo_leaves_nothing_pending(self, env):
        dev, go, asked = await self.library(env)
        app = App(env.hub)
        env.hub.register_app(app)
        app.ask(dev.node_id, 7)
        await asked.acquire()
        self.assertEqual(photo_pending(env.hub), 1)                       # it really is being converted
        env.hub.unregister_app(app)
        self.assertEqual((photo_pending(env.hub), env.hub.pending), (0, {}))
        gone = env.trace.find("rpc_dropped")
        self.assertEqual([(e["caller"], e["target"], e["cap"], e["method"], e["rpc"]) for e in gone], [("app:frame", "host", "photos", "next", 7)])
        self.assertLess(gone[0]["n"], env.trace.find("app_down")[0]["n"])

        again = App(env.hub)                                              # started again: its own call is counted for itself, and the late answer to the old one changes nothing
        env.hub.register_app(again)
        again.ask(dev.node_id, 1)
        await asked.acquire()
        self.assertEqual(photo_pending(env.hub), 1)
        go.set()
        await settle(env.hub, timeout=5.0)
        self.assertEqual(photo_pending(env.hub), 0)
        self.assertEqual(list(self.closed(env).values()), [["rpc_dropped"], ["rpc_reply"]])

    @asynctest
    async def test_a_tool_that_disconnects_while_it_waits_leaves_nothing_pending(self, env):
        dev, go, asked = await self.library(env)
        tool = await env.client("tool")
        call = asyncio.ensure_future(tool.rpc(dev.node_id, "photos", "next", NEXT))
        await asked.acquire()
        await tool.close()
        await asyncio.gather(call, return_exceptions=True)
        await settle(env.hub, timeout=5.0)                                # the device has still not answered
        self.assertEqual((photo_pending(env.hub), env.hub.pending), (0, {}))
        self.assertEqual(list(self.closed(env).values()), [["rpc_dropped"]])
        go.set()

    @asynctest
    async def test_a_device_that_leaves_is_an_answer_and_not_a_dropped_call(self, env):
        dev, _, asked = await self.library(env)
        app = App(env.hub)
        env.hub.register_app(app)
        app.ask(dev.node_id, 7)
        await asked.acquire()
        await dev.close()
        await settle(env.hub, timeout=5.0)
        self.assertEqual(list(self.closed(env).values()), [["rpc_reply"]])
        self.assertIn("offline", env.trace.find("rpc_reply")[0]["error"])


class WhoGetsTheAnswer(CallerLeaves):
    """An answer belongs to the connection that asked. A tool that connects again has the same name and starts its call ids over."""
    test_an_app_that_is_stopped_while_it_waits_for_a_photo_leaves_nothing_pending = None
    test_a_tool_that_disconnects_while_it_waits_leaves_nothing_pending = None
    test_a_device_that_leaves_is_an_answer_and_not_a_dropped_call = None

    @asynctest
    async def test_an_answer_of_the_hub_itself_does_not_settle_a_call_of_the_next_connection(self, env):
        from hub.control import HubControl
        apps = tempfile.TemporaryDirectory(dir="/var/tmp")
        self.addCleanup(apps.cleanup)
        env.hub.control = HubControl(env.hub, apps.name)
        started, finish, real = asyncio.Event(), asyncio.Event(), env.hub.control.m_info

        async def slow(args):
            started.set()
            await finish.wait()
            return await real(args)
        env.hub.control.m_info = slow
        dev, go, asked = await self.library(env)
        first = await env.client("workbench")
        old = asyncio.ensure_future(first.rpc(env.hub.hub_id, "hub", "info", {}))
        await started.wait()
        (number,) = first._rpcs
        await first.close()
        await asyncio.gather(old, return_exceptions=True)
        second = await env.client("workbench")
        second._ids = number - 1                                          # its next call gets the number of the old one
        call = asyncio.ensure_future(second.rpc(dev.node_id, "photos", "next", NEXT))
        await asked.acquire()
        finish.set()
        await asyncio.sleep(0.2)
        self.assertFalse(call.done(), call)
        self.assertEqual(len(env.hub.pending), 1)
        go.set()
        self.assertEqual((await call)["error"], "no_photos")

    @asynctest
    async def test_the_late_answer_to_a_dropped_call_is_not_a_fault_of_the_device(self, env):
        from cli.diagnose import error_of
        from workbench import narrate
        dev, go, asked = await self.library(env)
        app = App(env.hub)
        env.hub.register_app(app)
        app.ask(dev.node_id, 7)
        await asked.acquire()
        env.hub.unregister_app(app)
        go.set()
        for _ in range(100):
            if env.trace.find("rpc_late"):
                break
            await asyncio.sleep(0.02)
        late = env.trace.find("rpc_late")
        self.assertEqual([(e["caller"], e["target"], e["method"], e["rpc"]) for e in late], [("app:frame", "host", "next", 7)])
        self.assertEqual(env.trace.find("rpc_rejected"), [])
        self.assertIsNone(error_of(late[0]))
        env.hub._rpc_reply(env.hub.registry[dev.node_id].ep, cbor.dumps({"id": late[0]["hub_rpc"], "ok": False, "error": "again"}))
        self.assertEqual(len(env.trace.find("rpc_rejected")), 1)          # once is late; the same number a second time is a mistake

    @asynctest
    async def test_a_device_may_answer_for_a_capability_it_has_taken_back(self, env):
        dev, go, asked = await self.library(env)
        app = App(env.hub)
        env.hub.register_app(app)
        app.ask(dev.node_id, 7)
        await asked.acquire()
        rec = env.hub.registry[dev.node_id]
        rec.caps = [c for c in rec.caps if c["id"] != "photos"]
        env.hub._rpc_reply(rec.ep, cbor.dumps({"id": max(env.hub.pending), "ok": True, "result": {"ok": False, "error": "no_photos"}}))
        self.assertEqual(env.hub.pending, {})
        self.assertEqual(len(env.trace.find("rpc_reply")), 1)
        self.assertTrue(rec.ep.online)
        go.set()


if __name__ == "__main__":
    unittest.main()
