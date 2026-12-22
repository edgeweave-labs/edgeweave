"""`app` in an RpcRequest travels caller -> Hub only; the request the Hub forwards to the target node never carries it.

RpcRequest gained an optional `app` (AppIdentity) without a contract_version bump, and the Hub's contract checker is strict about unknown fields. The question: does a node that was shipped
before the field existed (E1002 firmware v0.1.3, epd154g, lcd349) refuse a forwarded request? It would not even see the field, because hub/hub.py builds the forwarded request from five
fields. These tests prove that with a real Hub and the real nodes, and add the worst case: if `app` did reach a C node, node_core's decoder skips keys it does not know.

Nodes used: the fake device of each of the three legacy profiles (the E1002 one with the old `partial_max` declaration) records what it is delivered; the C node (firmware/host, the
node_core that runs on the boards) of the same profile answers the same call. The binary of v0.1.3 itself is not built: `parse_rpc` in node_core is byte for byte the function of the first
commit of node_core (e74a7f1, 2026-11-15), before any of these firmware versions, so the current host node runs the same decoder (see Decoder).
"""
import asyncio
import copy
import shutil
import tempfile
import unittest

import contract
from contract import cbor
from hub import ids
from hub.client import Client
from hub.control import HubControl
from hub.devbind import Bound
from hub.hub import Hub
from hub.trace import Trace
from tests.fake_device.node import FakeDevice
from tests.support import build, e1002_legacy_board
from tests.support_env import EPAPER, TOKEN
from tests.support_fw import FwNode, host_binary

E1002 = "seeed-reterminal-e1002"
TOUCH349 = "waveshare-esp32-s3-touch-lcd-3.49"
APP = {"id": "t_app", "version": "1.2", "contract_version": 0}
FORWARDED_KEYS = {"id", "to", "cap", "method", "args"}
SCENE = {"background": "white", "elements": [{"kind": "rect", "x": 20, "y": 100, "w": 30, "h": 30, "color": "black", "filled": True}]}

# (profile, board of the fake device, binary of the C node)
PROFILES = (
    ("e1002 (v0.1.3, partial_max declaration)", lambda: str(e1002_legacy_board()), "build/fw/edgeweave-node-host-e1002"),
    ("epd154g (epaper)", lambda: EPAPER, None),
    ("lcd349 (touchbar)", lambda: TOUCH349, "build/fw/edgeweave-node-host-349"),
)


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


class Rig:
    """A Hub with the per-app permission point (hub/devbind.py) installed, a caller that has bound an app, and the target node of one profile."""

    def __init__(self, board=None, c_binary=None, bound=True):
        self.board, self.c_binary, self.bound = board, c_binary, bound
        self.sent = []                                       # every RpcRequest the Hub received from the caller, as the Hub decoded it

    async def __aenter__(self):
        self.tmp = tempfile.mkdtemp(prefix="edgeweave-appcompat-", dir="/var/tmp")
        self.hub = Hub(TOKEN, trace=Trace())
        HubControl(self.hub, self.tmp)                       # installs hub.devbind, the same way the production Hub does
        await self.hub.start()
        real = self.hub._rpc_request

        def spy(ep, payload):
            if ep.name == "caller":
                self.sent.append(cbor.loads(payload))
            return real(ep, payload)
        self.hub._rpc_request = spy
        self.delivered = []                                  # every request the target node is delivered, exactly as it came off the wire
        if self.c_binary is None:
            self.node = FakeDevice(self.board, "n1", TOKEN)
            await self.node.connect("127.0.0.1", self.hub.port)
            handler = self.node.client.rpc_handler

            def record(source_id, req):
                self.delivered.append(copy.deepcopy(req))
                return handler(source_id, req)
            self.node.client.rpc_handler = record
        else:
            self.node = FwNode("n1", self.hub.port, binary=str(build(self.c_binary)) if self.c_binary != "default" else host_binary())
            await self.node.start()
            await self.node.wait_in_pool(self.hub)
        self.nid = ids.node_id_for("n1")
        self.caller = Client("caller", "cli", [], TOKEN)
        await self.caller.connect("127.0.0.1", self.hub.port)
        await self.caller.watch_directory()
        if self.bound:
            self.hub.devbind.bound[ids.node_id_for("caller")] = Bound(APP, {"control": "auto", "net": "auto"}, "caller")
        return self

    async def __aexit__(self, *exc):
        await self.caller.close()
        await self.node.close()
        await self.hub.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def inject_app_on_the_wire(self, first=False):
        """Worst case, not what the Hub does: put `app` into the request on its last step to the node (the Hub's send_deliver), at the end of the map or at the front of it."""
        ep = self.hub.registry[self.nid].ep
        real = ep.send_deliver
        self.injected = 0

        def send_deliver(msg_id, source, topic, payload, *a, **kw):
            if topic == self.hub.T["rpc_request"]:
                d = cbor.loads(payload)
                payload = cbor.dumps(dict({"app": APP}, **d) if first else dict(d, app=APP))
                self.injected += 1
            return real(msg_id, source, topic, payload, *a, **kw)
        ep.send_deliver = send_deliver

    async def call(self, cap, method, args, app=APP):
        """The request of a device's app: the same envelope Client.rpc builds, plus `app`."""
        c = self.caller
        rid = c._next()
        fut = asyncio.get_running_loop().create_future()
        c._rpcs[rid] = fut
        req = {"id": rid, "to": self.nid, "cap": cap, "method": method, "args": args}
        if app is not None:
            req["app"] = app
        st = await c.publish(c.T["rpc_request"], cbor.dumps(req))
        self.assert_accepted = st
        return await asyncio.wait_for(fut, 30)

    async def show(self, app=APP):
        return await self.call("screen", "show", {"scene": SCENE}, app)


class WhatTheNodeIsDelivered(unittest.TestCase):
    def test_the_forwarded_request_has_exactly_five_keys_and_no_app(self):
        """A caller's request with `app` is checked against that app, then forwarded freshly built: the node is delivered {id, to, cap, method, args}."""
        async def go():
            async with Rig(board=EPAPER) as r:
                rep = await r.show()
                self.assertTrue(rep["ok"], rep)
                self.assertEqual(len(r.sent), 1)
                self.assertEqual(r.sent[0]["app"], APP)                          # the caller really sent it
                perm = [e for e in r.hub.trace.events if e["ev"] == "perm" and e.get("subject") == "app:t_app@caller"]
                self.assertEqual(len(perm), 1)                                   # and the Hub really used it: the per-app check ran on it
                self.assertEqual(len(r.delivered), 1)
                self.assertEqual(set(r.delivered[0]), FORWARDED_KEYS)
                self.assertNotIn("app", r.delivered[0])
                d = r.delivered[0]
                self.assertEqual((d["to"], d["cap"], d["method"]), (r.nid, "screen", "show"))
                self.assertNotEqual(d["id"], r.sent[0]["id"])                    # the Hub's id, not the caller's: the same fresh envelope
        run(go())

    def test_the_forwarded_request_is_the_same_with_and_without_app(self):
        async def go():
            async with Rig(board=EPAPER) as r:
                await r.show()
                await r.show(app=None)
                self.assertEqual([set(d) for d in r.delivered], [FORWARDED_KEYS, FORWARDED_KEYS])
                self.assertEqual([d["args"] for d in r.delivered][0], [d["args"] for d in r.delivered][1])
        run(go())

    def test_an_app_that_did_not_bind_is_refused_and_the_node_is_delivered_nothing(self):
        async def go():
            async with Rig(board=EPAPER, bound=False) as r:
                rep = await r.show()
                self.assertFalse(rep["ok"])
                self.assertTrue(rep["error"].startswith("not_bound:"), rep)
                self.assertEqual(r.delivered, [])
        run(go())

    def test_the_hub_keeps_checking_the_contract_strictly_for_the_caller(self):
        """The strictness is the Hub's, on the caller -> Hub step: an unknown field is rejected there (and so would `app` be by a Hub that predates it)."""
        ck = contract.checker()
        base = {"id": 1, "to": 2, "cap": "screen", "method": "show", "args": {}}
        self.assertEqual(ck.check("RpcRequest", dict(base, app=APP))["app"], APP)
        with self.assertRaises(ValueError):
            ck.check("RpcRequest", dict(base, bogus=1))
        old = copy.deepcopy(contract.load())
        del old["types"]["RpcRequest"]["app"]
        from contract.types import Checker
        with self.assertRaisesRegex(ValueError, "多出未定義的欄位 app"):
            Checker(old).check("RpcRequest", dict(base, app=APP))


class LegacyProfiles(unittest.TestCase):
    """For each of the three profiles that are on devices: a forwarded call through the new Hub is handled normally, by the fake device and by the C node."""

    def test_the_simulated_node_of_each_legacy_profile_is_delivered_five_keys_and_answers_ok(self):
        async def go():
            for label, board, _ in PROFILES:
                with self.subTest(label):
                    async with Rig(board=board()) as r:
                        spec = next(c["spec"] for c in r.hub.directory.nodes[r.nid]["caps"] if c["kind"] == "display.scene")
                        if label.startswith("e1002"):
                            self.assertEqual((spec.get("partial_max"), spec.get("ghost_hard")), (1, None))        # really the old declaration
                        rep = await r.show()
                        self.assertTrue(rep["ok"], rep)
                        self.assertEqual([set(d) for d in r.delivered], [FORWARDED_KEYS])
                        self.assertEqual(r.sent[0]["app"], APP)
        run(go())

    def test_the_c_node_of_each_profile_handles_the_forwarded_call(self):
        async def go():
            for label, _, binary in PROFILES:
                with self.subTest(label):
                    async with Rig(c_binary=binary or "default") as r:
                        rep = await r.show()
                        self.assertTrue(rep["ok"], rep)
                        self.assertEqual(r.sent[0]["app"], APP)
                        snap = await r.call("screen", "snapshot", {})              # the picture is really there: the call was handled, not just acknowledged
                        self.assertTrue(snap["ok"], snap)
                        self.assertIn("pixels", snap["result"])
        run(go())


class Decoder(unittest.TestCase):
    """Not what the Hub does. If `app` did reach the node (a future Hub that forwards it, or a hand-made frame), what does node_core's `parse_rpc` do?
    It reads the keys it knows and skips the rest (`ncbor_r_skip`), the function being the same since node_core's first commit (e74a7f1), before v0.1.3 of the E1002 and the
    other two boards. So the current host node is the decoder of the old ones; the call is handled either way."""

    def test_the_c_node_skips_an_app_key_wherever_it_stands_in_the_map(self):
        async def go():
            for first in (False, True):
                for label, _, binary in PROFILES:
                    with self.subTest(label, app_first=first):
                        async with Rig(c_binary=binary or "default") as r:
                            r.inject_app_on_the_wire(first)
                            rep = await r.show()
                            self.assertTrue(rep["ok"], rep)
                            self.assertEqual(r.injected, 1)
        run(go())

    def test_the_simulated_node_also_ignores_an_app_key_it_is_delivered(self):
        async def go():
            for label, board, _ in PROFILES:
                with self.subTest(label):
                    async with Rig(board=board()) as r:
                        r.inject_app_on_the_wire()
                        rep = await r.show()
                        self.assertTrue(rep["ok"], rep)
                        self.assertEqual(r.injected, 1)
                        self.assertEqual(set(r.delivered[0]), FORWARDED_KEYS | {"app"})   # the node was really delivered it (the injection works) and still answered ok
        run(go())


if __name__ == "__main__":
    unittest.main()
