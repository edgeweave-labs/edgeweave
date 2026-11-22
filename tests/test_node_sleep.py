"""通用的「下次什麼時候再來」：display.scene.show 的 next_wake_seconds 與 node.sleep。"""
import asyncio
import unittest

from hub.client import RpcError
from sim.node import MAX_NEXT_WAKE, SimNode
from tests.support_aiq import EPAPER, FakeClock
from tests.support_async import TOKEN, asynctest

GOOD = {"background": "white", "elements": [{"kind": "text", "x": 4, "y": 4, "text": "HI", "tier": "small", "color": "black"}]}
BAD = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 999, "h": 5, "color": "black"}]}


async def setup(env, board=EPAPER):
    clock = FakeClock()
    n = SimNode(board, "d", TOKEN, clock=clock)
    await n.connect("127.0.0.1", env.hub.port)
    env.clients.append(n.client)
    tool = await env.client("tool")
    return n, tool, clock


class WakeHintTests(unittest.TestCase):
    @asynctest
    async def test_show_with_hint_is_recorded_and_counts_down(self, env):
        n, tool, clock = await setup(env)
        nid = n.client.node_id
        self.assertEqual(await tool.rpc(nid, "sleep", "status", {}), {})                 # 還沒提示過：全部省略
        r = await tool.rpc(nid, "screen", "show", {"scene": GOOD, "next_wake_seconds": 900})
        self.assertTrue(r["ok"])
        self.assertEqual(await tool.rpc(nid, "sleep", "status", {}),
                         {"next_wake_seconds": 900, "hint_age_seconds": 0, "remaining_seconds": 900})
        clock.advance(300)
        st = await tool.rpc(nid, "sleep", "status", {})
        self.assertEqual((st["hint_age_seconds"], st["remaining_seconds"]), (300, 600))
        clock.advance(5000)
        st = await tool.rpc(nid, "sleep", "status", {})
        self.assertEqual((st["next_wake_seconds"], st["remaining_seconds"]), (900, 0))   # 醒來時間已過

    @asynctest
    async def test_hint_is_visible_in_the_hub_trace(self, env):
        n, tool, _ = await setup(env)
        await tool.rpc(n.client.node_id, "screen", "show", {"scene": GOOD, "next_wake_seconds": 1800})
        req = [e for e in env.trace.find("rpc_request", method="show") if e["status"] == "forwarded"][0]
        self.assertEqual(req["args"]["next_wake_seconds"], 1800)

    @asynctest
    async def test_show_without_hint_is_unchanged_and_does_not_touch_the_record(self, env):
        n, tool, clock = await setup(env)
        nid = n.client.node_id
        await tool.rpc(nid, "screen", "show", {"scene": GOOD, "next_wake_seconds": 600})
        clock.advance(100)
        self.assertTrue((await tool.rpc(nid, "screen", "show", {"scene": GOOD}))["ok"])  # 舊的呼叫方式照常可用
        st = await tool.rpc(nid, "sleep", "status", {})
        self.assertEqual((st["next_wake_seconds"], st["hint_age_seconds"]), (600, 100))

    @asynctest
    async def test_rejected_scene_does_not_record_the_hint(self, env):
        n, tool, _ = await setup(env)
        nid = n.client.node_id
        await tool.rpc(nid, "screen", "show", {"scene": GOOD, "next_wake_seconds": 600})
        r = await tool.rpc(nid, "screen", "show", {"scene": BAD, "next_wake_seconds": 30})
        self.assertFalse(r["ok"])
        self.assertEqual((await tool.rpc(nid, "sleep", "status", {}))["next_wake_seconds"], 600)

    @asynctest
    async def test_out_of_range_hint_rejects_the_whole_call(self, env):
        n, tool, _ = await setup(env)
        nid = n.client.node_id
        for bad in (0, -5, MAX_NEXT_WAKE + 1):
            with self.assertRaises(RpcError) as cm:
                await tool.rpc(nid, "screen", "show", {"scene": GOOD, "next_wake_seconds": bad})
            self.assertIn("bad_next_wake", str(cm.exception))
        s = await tool.rpc(nid, "screen", "snapshot", {})
        self.assertEqual(set(s["pixels"]), {0})                                           # 場景也沒有被畫出來
        with self.assertRaises(RpcError):
            await tool.rpc(nid, "screen", "show", {"scene": GOOD, "next_wake_seconds": "soon"})

    @asynctest
    async def test_hint_method_for_when_there_is_nothing_to_draw(self, env):
        n, tool, clock = await setup(env)
        nid = n.client.node_id
        self.assertEqual(await tool.rpc(nid, "sleep", "hint", {"next_wake_seconds": 1800}), {"ok": True})
        clock.advance(60)
        st = await tool.rpc(nid, "sleep", "status", {})
        self.assertEqual((st["next_wake_seconds"], st["remaining_seconds"]), (1800, 1740))
        r = await tool.rpc(nid, "sleep", "hint", {"next_wake_seconds": 0})
        self.assertFalse(r["ok"])
        self.assertEqual((await tool.rpc(nid, "sleep", "status", {}))["next_wake_seconds"], 1800)

    @asynctest
    async def test_node_without_node_sleep_still_accepts_the_argument(self, env):
        n, tool, _ = await setup(env, "sim-mono-128x64")
        r = await tool.rpc(n.client.node_id, "screen", "show", {"scene": {"background": "white", "elements": []},
                                                                  "next_wake_seconds": 60})
        self.assertTrue(r["ok"])

    @asynctest
    async def test_mechanism_is_not_specific_to_display(self, env):
        """任何能力的方法只要在契約的 args 裡宣告了 next_wake_seconds，節點端不用再改：這裡直接走節點的 RPC 入口。"""
        n, tool, _ = await setup(env)
        await asyncio.wait_for(n._on_rpc(0, {"id": 1, "to": 0, "cap": "sim", "method": "inject",
                                              "args": {"cap": "temp", "value": 1.0}}), 5)
        self.assertIsNone(n.sleep_provider().hint)                    # 沒帶提示就不記
        await asyncio.wait_for(n._on_rpc(0, {"id": 2, "to": 0, "cap": "sim", "method": "inject",
                                              "args": {"cap": "temp", "value": 1.0, "next_wake_seconds": 45}}), 5)
        self.assertEqual(n.sleep_provider().hint[0], 45)             # 非同步的方法也一樣：成功之後才記


class ContractTests(unittest.TestCase):
    def test_contract_declares_the_new_pieces(self):
        import contract
        c = contract.load()["capabilities"]
        self.assertEqual(c["display.scene"]["methods"]["show"]["args"], {"scene": "Scene", "next_wake_seconds": "int?", "refresh": "RefreshMode?"})
        self.assertEqual(sorted(c["node.sleep"]["methods"]), ["hint", "hold", "status"])
        self.assertEqual(list(c["usage.ai"]["methods"]), ["snapshot"])
        self.assertIn("UsageItem", contract.load()["types"])


if __name__ == "__main__":
    unittest.main()
