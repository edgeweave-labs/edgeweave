"""Every call the Hub passed on ends with an event, also when the caller leaves before the answer. hub/quiet.py counts by it: an app that is restarted while it
waits for a photo is an ordinary thing, and it must not look as if that photo were still being converted for the rest of the Hub's life."""
import asyncio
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


if __name__ == "__main__":
    unittest.main()
