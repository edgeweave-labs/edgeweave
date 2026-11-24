"""會睡的電子紙：醒著而且確定還會繼續醒著（sleep.hold 生效中）時收到 show，立刻上屏，不等這一輪收尾。

背景（2026-11-23 真機，reTerminal E1002）：按鍵換頁，Hub 1 秒內就送出新頁的 show、節點回 ok，接著送 sleep.hold 40 秒；
但節點只有在收尾（睡前）才刷面板，hold 把收尾延後 40 秒，所以「最後一次按鍵 → 40 秒 → 才開始 20 秒的整頁刷新」，換頁要等將近一分鐘。
修正在 firmware/node_core/node_core.c 的 early_present_due：hold 生效中、有新畫面、請求停了 present_settle_ms 之後就先刷。

這裡跑的是 Linux 上的 C 節點（build/fw/edgeweave-node-host-e1002，編 boards/seeed-reterminal-e1002.toml），不是真機：
--present-events 讓節點每次交給面板就印一行（看「什麼時候上屏」）、--present-block-ms 模擬刷新阻塞主迴圈（真機約 20 秒，這裡縮短）。
面板、SPI、BUSY、按鍵取樣都沒有驗（見 tests/test_e1002_board.py 的原始碼結構檢查與真機待驗清單）。
"""
import asyncio
import json
import unittest

from hub import ids
from hub.client import Client
from hub.hub import Hub
from tests.support import build
from tests.support_env import TOKEN
from tests.support_fw import FwNode
from tests.test_epd_refresh import scene_k

HOST_E1002 = "build/fw/edgeweave-node-host-e1002"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


class Rig:
    """一個 Hub、一個 deep 的 E1002 C 節點（開機就醒一輪）、一個工具用戶端；背景把節點 stdout 的每一行 JSON 連同時間收起來。"""

    def __init__(self, block_ms=0, settle_ms=300, linger_ms=100, wait_ms=5000, extra=()):
        self.extra = ["--present-events", "--present-block-ms", str(block_ms), "--present-settle-ms", str(settle_ms)] + list(extra)
        self.linger_ms, self.wait_ms = linger_ms, wait_ms

    async def __aenter__(self):
        self.loop = asyncio.get_running_loop()
        self.hub = Hub(TOKEN)
        await self.hub.start()
        self.node = FwNode("e1002", self.hub.port, binary=str(build(HOST_E1002)), deep=True, wait_ms=self.wait_ms,
                           linger_ms=self.linger_ms, extra=self.extra)
        self.tool = Client("tool", "cli", [], TOKEN)
        self.events = []                                   # (時間, JSON)
        self._cond = asyncio.Condition()
        await self.node.start()
        self._reader = asyncio.ensure_future(self._read())
        await self.node.wait_in_pool(self.hub)
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()
        self.nid = ids.node_id_for("e1002")
        return self

    async def __aexit__(self, *exc):
        self._reader.cancel()
        await self.tool.close()
        await self.node.close()
        await self.hub.stop()

    async def _read(self):
        while True:
            line = await self.node.proc.stdout.readline()
            if not line:
                return
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            async with self._cond:
                self.events.append((self.loop.time(), ev))
                self._cond.notify_all()

    def of(self, kind):
        return [(t, e) for t, e in self.events if e.get("event") == kind]

    async def wait_for(self, kind, count, timeout):
        """等到 kind 這種事件累積到 count 個；回傳第 count 個的 (時間, JSON)，逾時回 None。"""
        async def go():
            async with self._cond:
                await self._cond.wait_for(lambda: len(self.of(kind)) >= count)
        try:
            await asyncio.wait_for(go(), timeout)
        except asyncio.TimeoutError:
            return None
        return self.of(kind)[count - 1]

    async def show(self, k, **extra):
        r = await self.tool.rpc(self.nid, "screen", "show", dict({"scene": scene_k(k)}, **extra))
        assert r["ok"], r
        return r

    async def hold(self, seconds):
        return await self.tool.rpc(self.nid, "sleep", "hold", {"seconds": seconds})


class HoldPresentsNow(unittest.TestCase):
    def test_a_show_during_a_hold_reaches_the_panel_at_once_not_at_the_end_of_the_round(self):
        """hold 5 秒、show：面板在 2 秒內就刷了（settle 0.3 秒），這一輪還沒收尾；之後收尾不會再刷第二次。"""
        async def go():
            async with Rig() as r:
                await r.hold(5)
                t0 = r.loop.time()
                await r.show(1)
                got = await r.wait_for("present", 1, 2.0)
                self.assertIsNotNone(got, "hold 中收到 show，面板要立刻刷，不是等收尾")
                self.assertLess(got[0] - t0, 2.0)
                self.assertEqual(r.of("cycle"), [], "上屏的時候這一輪還在醒著")
                cyc = await r.wait_for("cycle", 1, 15.0)
                self.assertIsNotNone(cyc)
                self.assertEqual(len(r.of("present")), 1, "收尾時不能再刷第二次")
                self.assertEqual((cyc[1]["presented"], cyc[1]["present"]), (1, "full"))
        run(go())

    def test_a_show_that_comes_before_the_hold_is_presented_as_soon_as_the_hold_arrives(self):
        """換頁的實際順序：先 show、再 hold（Hub 的 hold 在 show 回覆之後才送）。show 的當下還沒有 hold，不刷；hold 一到就刷。"""
        async def go():
            async with Rig(linger_ms=2500) as r:
                await r.show(1)
                self.assertEqual(r.of("present"), [], "還沒有 hold：照舊等收尾，不能搶先刷")
                t0 = r.loop.time()
                await r.hold(6)
                got = await r.wait_for("present", 1, 2.5)
                self.assertIsNotNone(got, "hold 到了、畫面又還沒上屏：馬上刷")
                self.assertLess(got[0] - t0, 2.5)
                self.assertEqual(r.of("cycle"), [])
                cyc = await r.wait_for("cycle", 1, 15.0)
                self.assertEqual(len(r.of("present")), 1)
                self.assertEqual(cyc[1]["present"], "full")
        run(go())

    def test_the_hold_that_follows_a_show_is_not_stuck_behind_the_refresh(self):
        """Hub 換頁時 show 一回覆就送 hold。面板刷新會把節點的主迴圈阻塞（真機約 20 秒、不回任何請求），所以上屏要等請求停一下（settle）：
        hold 的回覆不能被刷新擋住（Hub 的 RPC 逾時才不會被刷新拖到）。這裡刷新阻塞 2 秒，hold 要在 1 秒內回。"""
        async def go():
            async with Rig(block_ms=2000, settle_ms=500) as r:
                await r.hold(8)
                await r.show(1)
                t0 = r.loop.time()
                await r.hold(8)                                  # 緊跟在 show 之後的 hold（Hub 每次換頁都會再送一次）
                self.assertLess(r.loop.time() - t0, 1.0, "hold 的回覆被面板刷新擋住了")
                self.assertIsNotNone(await r.wait_for("present", 1, 3.0))
        run(go())


class NoHoldIsUnchanged(unittest.TestCase):
    def test_an_ordinary_wake_without_a_hold_still_presents_only_at_the_end_and_only_once(self):
        """沒有 hold：show 回覆之後 linger（這裡 1.5 秒）就收尾，面板在收尾時刷、刷一次；linger 結束前不能提早刷。"""
        async def go():
            async with Rig(linger_ms=1500) as r:
                t0 = r.loop.time()
                await r.show(1)
                self.assertIsNone(await r.wait_for("present", 1, 1.0), "沒有 hold 不能提早刷")
                cyc = await r.wait_for("cycle", 1, 10.0)
                self.assertIsNotNone(cyc)
                p = r.of("present")
                self.assertEqual(len(p), 1)
                self.assertGreaterEqual(p[0][0] - t0, 1.3, "要等 linger 結束（收尾）才刷")
                self.assertLess(p[0][0], cyc[0])
                self.assertEqual((cyc[1]["presented"], cyc[1]["present"]), (1, "full"))
        run(go())

    def test_a_cycle_without_any_show_never_touches_the_panel(self):
        async def go():
            async with Rig(wait_ms=800) as r:
                cyc = await r.wait_for("cycle", 1, 10.0)
                self.assertEqual((cyc[1]["presented"], cyc[1]["present"]), (0, "none"))
                self.assertEqual(r.of("present"), [])
        run(go())


class SameAndLatest(unittest.TestCase):
    def test_a_show_during_a_hold_that_changes_nothing_does_not_refresh_and_the_end_adds_nothing(self):
        async def go():
            async with Rig() as r:
                await r.hold(5)
                await r.show(1)
                self.assertIsNotNone(await r.wait_for("present", 1, 2.0))
                await r.show(1)                                  # 一模一樣
                self.assertIsNone(await r.wait_for("present", 2, 1.5), "畫面沒變，不能再刷")
                cyc = await r.wait_for("cycle", 1, 15.0)
                self.assertEqual(len(r.of("present")), 1)
                self.assertEqual((cyc[1]["presented"], cyc[1]["present"]), (1, "full"), "這一輪真的刷過的那一次要留在結果裡，不被後來的「沒變」蓋掉")
        run(go())

    def test_shows_that_arrive_while_the_panel_is_refreshing_are_merged_into_the_last_one(self):
        """第一張在刷新（阻塞 1.5 秒）時，連續來了三張新的：刷完之後只刷最後一張（共兩次），不是每張都刷。"""
        async def go():
            async with Rig(block_ms=1500, settle_ms=300) as r:
                await r.hold(8)
                await r.show(1)
                self.assertIsNotNone(await r.wait_for("present", 1, 3.0))        # 第一次刷新開始（節點被阻塞）
                await asyncio.gather(r.show(2), r.show(3), r.show(4))            # 阻塞中送出，刷完才一起被處理
                self.assertIsNotNone(await r.wait_for("present", 2, 6.0), "刷完之後要把最後一張刷出來")
                self.assertIsNone(await r.wait_for("present", 3, 3.0), "三張只刷最後一張，不能排隊刷好幾次")
                snap = await r.tool.rpc(r.nid, "screen", "snapshot", {})
                spec = next(c["spec"] for c in r.hub.directory.nodes[r.nid]["caps"] if c["kind"] == "display.scene")
                from scene.binding import lib as scene_lib
                res, want = scene_lib().render(spec, scene_k(4))
                self.assertTrue(res.ok)
                self.assertEqual(snap["pixels"], want, "畫的要是最後那一張")
                cyc = await r.wait_for("cycle", 1, 20.0)
                self.assertEqual(len(r.of("present")), 2)
                second = r.of("present")[1][1]                   # 板子 toml 是 ghost_hard＝1：第一張整頁之後，第一次變動（那些格子沒有債）是局部（外框＝第 2 到第 4 個方塊的聯集）
                self.assertEqual((second["partial"], tuple(second["rect"])), (1, (20 + 60, 100 + 30, 30 + 120, 30 + 60)))
                self.assertEqual(cyc[1]["present"], "partial")
        run(go())

    def test_the_board_as_declared_alternates_and_an_early_partial_is_not_washed_in_the_same_round(self):
        """板子 toml：ghost_hard＝1、ghost_low＝1、partial_clean＝true（局部和整頁交替，2026-11-23 owner）。
        同一輪 hold 中：第一張整頁、小變動局部（第一次）、再改同一塊整頁（碰到有債的格子）；局部之後同一輪又收到一模一樣的 show 不會馬上整頁洗白
        （洗白留給下一次醒來：這一輪面板才剛刷過）。"""
        async def go():
            async with Rig() as r:
                await r.hold(8)
                await r.show(1)
                await r.wait_for("present", 1, 2.0)
                await r.show(2)                                  # 只多一個 30×30 的方塊：第一次局部
                await r.wait_for("present", 2, 2.0)
                await r.show(2)                                  # 局部之後一模一樣：同一輪不洗白、不刷
                self.assertIsNone(await r.wait_for("present", 3, 1.5), "同一輪剛刷過的局部不能馬上又整頁洗白")
                await r.show(1)                                  # 把剛畫的方塊拿掉：碰到有債的格子，整頁
                await r.wait_for("present", 3, 2.0)
                got = [e for _, e in r.of("present")]
                self.assertEqual([(e["partial"], tuple(e["rect"])) for e in got],
                                 [(0, (0, 0, 800, 480)), (1, (20 + 60, 100 + 30, 30, 30)), (0, (0, 0, 800, 480))])
        run(go())


if __name__ == "__main__":
    unittest.main()
