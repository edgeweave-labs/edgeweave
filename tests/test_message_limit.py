"""One message has a limit (link/session.py DEFAULT_MAX_MESSAGE). What does not fit fails alone: the call says so, and the connection with everything else on it stays."""
import unittest

from contract import cbor
from hub.client import RpcError
from hub.control import HubControl
from link import message as M
from link import session
from tests.support_async import asynctest

LIMIT = session.DEFAULT_MAX_MESSAGE
RASTER = {"id": "raster", "kind": "raster.text", "spec": {}, "data": {}, "methods": ["render"]}
SIM = {"id": "sim", "kind": "sim.control", "spec": {}, "data": {"frame": 0x200}, "methods": []}


class MessageLimitTests(unittest.TestCase):
    async def _pair(self, env, answer=None):
        got = []

        async def serve(source, req):
            got.append(req["args"])
            return {"w": 1, "h": 1, "bits": answer(req["args"]) if answer else b"\x80"}
        node = await env.client("renderer", [RASTER])
        node.rpc_handler = serve
        tool = await env.client("tool")
        await tool.watch_directory()
        return node, tool, got

    async def _too_large(self, call):
        with self.assertRaises(RpcError) as cm:
            await call
        self.assertTrue(str(cm.exception).startswith("too_large: "), str(cm.exception))

    def _render(self, tool, node, text, **kw):
        return tool.rpc(node.node_id, "raster", "render", {"text": text, "px": 10, "max_width": 100}, **kw)

    async def _all_well(self, env, tool, node):
        self.assertEqual((await self._render(tool, node, "ok"))["w"], 1)
        self.assertEqual([e["ev"] for e in env.trace.events if e["ev"] in ("link_down", "node_down", "node_replaced")], [])

    @asynctest
    async def test_a_request_that_is_too_large_is_refused_where_it_is_made(self, env):
        node, tool, got = await self._pair(env)
        await self._too_large(self._render(tool, node, "x" * LIMIT))
        self.assertEqual((got, tool._rpcs, tool._acks), ([], {}, {}))
        await self._all_well(env, tool, node)

    @asynctest
    async def test_an_answer_of_a_device_that_is_too_large_is_an_error_answer(self, env):
        node, tool, _ = await self._pair(env, lambda a: bytes(LIMIT) if a["text"] == "big" else b"\x80")
        await self._too_large(self._render(tool, node, "big"))
        await self._all_well(env, tool, node)

    @asynctest
    async def test_an_answer_of_the_hub_that_is_too_large_is_an_error_answer(self, env):
        node, tool, _ = await self._pair(env)
        control = HubControl(env.hub, [])

        async def apps_list(a):
            return {"apps": [{"text": "x" * LIMIT}]}
        control.m_apps_list = apps_list
        await self._too_large(tool.rpc(tool.hub_id, "hub", "apps_list"))
        self.assertIn("rev", await tool.rpc(tool.hub_id, "hub", "info"))
        await self._all_well(env, tool, node)

    @asynctest
    async def test_a_request_that_grew_in_the_hub_does_not_reach_the_device(self, env):
        """The Hub may put more into a request than the caller sent (the bytes behind a blob handle, a rendered picture)."""
        node, tool, got = await self._pair(env)
        env.hub.rpc_gates.append(lambda ep, rec, decl, method, args: {"forward": ("raster", "render", dict(args, text="y" * LIMIT))} if args["text"] == "grow" else None)
        await self._too_large(self._render(tool, node, "grow"))
        self.assertEqual((got, env.hub.pending), ([], {}))
        await self._all_well(env, tool, node)

    @asynctest
    async def test_a_value_that_fits_on_the_way_in_and_not_on_the_way_out_is_refused(self, env):
        """What the Hub passes on is a few bytes longer than what it got; the publisher hears it, the subscribers keep their connection."""
        node, tool, _ = await self._pair(env)
        device = await env.client("device", [SIM])
        await tool.subscribe(device.node_id, SIM["data"]["frame"], lambda v: None)
        head = len(cbor.dumps("x" * 100_000)) - 100_000
        payload = cbor.dumps("x" * (LIMIT - 5 - head))
        self.assertEqual(len(M.encode_publish(1, 0x200, payload)), LIMIT)
        self.assertEqual(await device.publish(SIM["data"]["frame"], payload), M.ACK_NO_CAPACITY)
        await self._all_well(env, tool, node)


if __name__ == "__main__":
    unittest.main()
