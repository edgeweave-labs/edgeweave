"""會睡的慢面板（E1002）在連線還開著時刷新，刷新約 20 秒、期間節點不回任何請求：Hub 的 RPC 逾時不能被它拖到。

背景見 tests/test_early_present.py。節點端的刷新阻塞是真的（真機約 20 秒），所以 Hub 對這種節點的每個請求（不只 show）都要等得夠久；
一般節點（含不會睡的慢面板）的逾時照舊，壞掉的節點不會被拖慢發現。
Hub 到節點之間沒有別的逾時：BorrowLink 只有握手逾時（node_core 的 handshake_timeout_ms＝5 秒，只在連線建立時用）、沒有 keepalive／閒置逾時
（PROTOCOL.md：keepalive 是 Host profile adapter 的事），Hub 端只有第一則訊息的逾時（FIRST_MESSAGE_TIMEOUT，只管剛連上那一刻）。
"""
import asyncio
import unittest

from hub.hub import Hub, RPC_TIMEOUT, SLOW_PANEL_RPC_TIMEOUT
from hub.client import Client, RpcError
from tests.fake_device.node import DisplayScene, FakeDevice
from tests.support_env import TOKEN

E1002 = "seeed-reterminal-e1002"
SIM_SLOW = "sim-spectra6-800x480"                 # refresh＝slow 但 sleepy＝false
EMPTY = {"background": "white", "elements": []}


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 30))


class Slow:
    """把 DisplayScene.m_show 換成「先睡 delay 秒」（像節點被面板刷新擋住、回得慢）。"""

    def __init__(self, delay):
        self.delay = delay

    def __enter__(self):
        self.orig = DisplayScene.m_show
        delay, orig = self.delay, self.orig

        async def slow(me, args):
            await asyncio.sleep(delay)
            return orig(me, args)
        DisplayScene.m_show = slow

    def __exit__(self, *exc):
        DisplayScene.m_show = self.orig


async def call(board, hub_kw, delay):
    hub = Hub(TOKEN, **hub_kw)
    await hub.start()
    n = FakeDevice(board, "n1", TOKEN)
    tool = Client("tool", "cli", [], TOKEN)
    try:
        with Slow(delay):
            await n.connect("127.0.0.1", hub.port)
            await tool.connect("127.0.0.1", hub.port)
            await tool.watch_directory()
            return await tool.rpc(n.client.node_id, "screen", "show", {"scene": EMPTY}, timeout=20.0), hub
    finally:
        await tool.close()
        await n.close()
        await hub.stop()


class SlowSleepyPanel(unittest.TestCase):
    def test_the_floor_is_longer_than_a_real_refresh_and_an_ordinary_timeout(self):
        self.assertGreater(SLOW_PANEL_RPC_TIMEOUT, RPC_TIMEOUT)
        self.assertGreaterEqual(SLOW_PANEL_RPC_TIMEOUT, 40.0)           # Zephyr 驅動對一次刷新的上限（REFRESH_TIMEOUT）

    def test_a_request_that_waits_out_a_refresh_survives_on_a_sleepy_slow_panel(self):
        r, _ = run(call(E1002, {"rpc_timeout": 0.3}, delay=1.0))        # 一般逾時 0.3 秒、節點回得比它慢
        self.assertEqual(r, {"ok": True})

    def test_the_same_slow_reply_still_times_out_on_a_panel_that_is_not_sleepy(self):
        with self.assertRaises(RpcError) as cm:
            run(call(SIM_SLOW, {"rpc_timeout": 0.3}, delay=1.0))
        self.assertIn("timeout", str(cm.exception))

    def test_the_timeout_is_per_node_not_per_kind_so_other_requests_to_the_same_node_get_it_too(self):
        """緊跟在 show 之後的 sleep.hold 也可能碰上刷新：逾時看的是節點有沒有這種面板，不是請求的能力種類。"""
        async def go():
            hub = Hub(TOKEN, rpc_timeout=0.3)
            await hub.start()
            n = FakeDevice(E1002, "n1", TOKEN)
            try:
                await n.connect("127.0.0.1", hub.port)
                rec = hub.registry[n.client.node_id]
                self.assertEqual(hub.rpc_timeout_for(rec, "node.sleep"), SLOW_PANEL_RPC_TIMEOUT)
                self.assertEqual(hub.rpc_timeout_for(rec, "display.scene"), SLOW_PANEL_RPC_TIMEOUT)
                self.assertEqual(hub.rpc_timeout_for(rec, "sys.firmware"), 60.0)       # 比它長的種類照舊
            finally:
                await n.close()
                await hub.stop()
        run(go())
        async def other():
            hub = Hub(TOKEN, rpc_timeout=0.3)
            await hub.start()
            n = FakeDevice(SIM_SLOW, "n2", TOKEN)
            try:
                await n.connect("127.0.0.1", hub.port)
                self.assertEqual(hub.rpc_timeout_for(hub.registry[n.client.node_id], "display.scene"), 0.3)
            finally:
                await n.close()
                await hub.stop()
        run(other())

    def test_the_deploy_callers_own_wait_is_longer_than_the_hubs_for_such_a_node(self):
        """hub-deploy 換頁後送 hold 用自己的等待時間（預設 8 秒）：比 Hub 的逾時短就會在 Hub 回答之前先放棄（換頁的重畫就記成失敗）。"""
        from hub.deploy import _Caller

        async def go(board):
            hub = Hub(TOKEN, rpc_timeout=0.3)
            await hub.start()
            n = FakeDevice(board, "n1", TOKEN)
            try:
                with Slow(1.0):
                    await n.connect("127.0.0.1", hub.port)
                    caller = _Caller(hub)
                    hub.register_app(caller)
                    return await caller.call(n.client.node_id, "screen", "show", {"scene": EMPTY}, timeout=0.5)
            finally:
                await n.close()
                await hub.stop()
        self.assertEqual(run(go(E1002)), {"ok": True})                  # 呼叫端自己的 0.5 秒被拉長到 Hub 逾時加 2 秒
        with self.assertRaises(RuntimeError):
            run(go(SIM_SLOW))                                           # 一般節點照舊：0.5 秒到了就放棄


if __name__ == "__main__":
    unittest.main()
