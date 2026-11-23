"""夜間整頁洗白（hub/nightwash.py ＋ hub/hub.py 的 _night_wash）：每天一次、時段內、對宣告了 partial_max 的螢幕，Hub 把 show 的 refresh 改成 full。

節點端的反應用模擬節點驗（一直醒著的模式：show 完馬上處理面板，present_log 記每次是整頁、局部還是跳過）。這裡不碰真機。
"""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from hub import ids
from hub.client import Client
from hub.hub import Hub
from hub.nightwash import NightWash, parse_window
from sim.node import SimNode
from tests.support import e1002_partial_board
from tests.support_aiq import EPAPER, TOKEN

E1002 = "seeed-reterminal-e1002"


def at(day, hh, mm=0):
    """本地時間 2026-11-<day> hh:mm 的 epoch 秒（不管主機在哪個時區，測試都照本地時間算）。"""
    return time.mktime((2026, 11, day, hh, mm, 0, 0, 0, -1))


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def scene(k):
    return {"background": "white", "elements": [
        {"kind": "rect", "x": 20 + i * 60, "y": 100 + i * 30, "w": 30, "h": 30, "color": "black", "filled": True} for i in range(k)]}


class Window(unittest.TestCase):
    def test_default_window_is_3_to_5_local_time(self):
        w = NightWash(wall=Clock(at(24, 2, 59)))
        self.assertFalse(w.in_window())
        for hh, mm, want in ((3, 0, True), (4, 59, True), (5, 0, False), (12, 0, False), (23, 59, False)):
            w.wall = Clock(at(24, hh, mm))
            self.assertEqual(w.in_window(), want, (hh, mm))

    def test_the_window_can_be_changed_and_turned_off_and_a_bad_one_is_refused_not_replaced_by_the_default(self):
        self.assertEqual(parse_window("01:30-02:15"), (90, 135))
        self.assertIsNone(parse_window("off"))
        for bad in ("", "3-5", "05:00-03:00", "03:00-03:00", "25:00-26:00", "03:60-04:00", "abc"):
            with self.assertRaises(ValueError, msg=bad):
                parse_window(bad)
        self.assertFalse(NightWash(window="off", wall=Clock(at(24, 4))).in_window())
        self.assertEqual(NightWash.from_env(env={"EDGEWEAVE_WASH_WINDOW": "10:00-11:00"}, wall=Clock(at(24, 10, 5))).in_window(), True)
        with self.assertRaises(ValueError):
            NightWash.from_env(env={"EDGEWEAVE_WASH_WINDOW": "nonsense"})

    def test_once_per_node_per_day_and_again_the_next_day(self):
        c = Clock(at(24, 3, 30))
        w = NightWash(wall=c)
        self.assertTrue(w.due("a"))
        w.done("a")
        self.assertFalse(w.due("a"))
        self.assertTrue(w.due("b"))                                   # 另一個節點照樣要洗
        c.t = at(24, 4, 50)
        self.assertFalse(w.due("a"))
        c.t = at(25, 3, 1)
        self.assertTrue(w.due("a"))
        c.t = at(25, 9, 0)
        self.assertFalse(w.due("a"))                                  # 時段外不洗（就算昨天沒洗過）

    def test_the_record_survives_a_hub_restart(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="edgeweave-wash-") as d:
            p = Path(d) / "nightwash.json"
            c = Clock(at(24, 3, 30))
            NightWash(wall=c, state_path=p).done("a")
            again = NightWash(wall=c, state_path=p)
            self.assertFalse(again.due("a"))
            self.assertTrue(again.due("b"))
            p.write_text("{ not json", encoding="utf-8")
            self.assertTrue(NightWash(wall=c, state_path=p).due("a"))   # 壞掉的記錄：多洗一次，不能讓 Hub 起不來


class Rig:
    def __init__(self, board=None, clock=None, wash=True):
        # E1002 的 partial_max 現在是 1（局部和整頁交替）並開了 partial_clean，洗白機制用 partial_max＝4、不洗白的副本測各條規則
        self.board, self.clock, self.use_wash = board or e1002_partial_board(4), clock or Clock(at(24, 3, 30)), wash

    async def __aenter__(self):
        self.hub = Hub(TOKEN, night_wash=NightWash(wall=self.clock) if self.use_wash else None)
        await self.hub.start()
        self.node = SimNode(self.board, "n1", TOKEN)
        await self.node.connect("127.0.0.1", self.hub.port)
        self.tool = Client("tool", "cli", [], TOKEN)
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()
        self.nid = ids.node_id_for("n1")
        self.screen = self.node.providers["screen"]
        return self

    async def __aexit__(self, *exc):
        await self.tool.close()
        await self.node.close()
        await self.hub.stop()

    async def show(self, k, **extra):
        r = await self.tool.rpc(self.nid, "screen", "show", dict({"scene": scene(k)}, **extra))
        self.last = r
        return r

    def forwarded(self):
        return [e for e in self.hub.trace.events if e["ev"] == "rpc_request" and e.get("status") == "forwarded" and e.get("method") == "show"]

    def modes(self):
        return [r["mode"] for r in self.screen.present_log]


class Washing(unittest.TestCase):
    def test_the_first_show_in_the_window_becomes_a_full_refresh_and_only_that_one(self):
        async def go():
            async with Rig() as r:
                await r.show(1)                                       # 第一張本來就是整頁（沒有舊畫面）
                await r.show(2)                                       # 一般情況這是局部刷新……
                await r.show(3)
                return r.modes(), [e["args"].get("refresh") for e in r.forwarded()], [bool(e.get("night_wash")) for e in r.forwarded()]
        modes, refresh, flag = asyncio.run(asyncio.wait_for(go(), 60))
        self.assertEqual(refresh, ["full", None, None])               # 只有今天第一則被改成 full
        self.assertEqual(flag, [True, False, False])
        self.assertEqual(modes, ["full", "partial", "partial"])

    def test_it_really_washes_a_picture_that_has_not_changed(self):
        """夜間洗白的目的：就算畫面沒變，也整頁刷新一次（沒變不刷新的規則不能把洗白也跳掉）。"""
        async def go():
            async with Rig(clock=Clock(at(24, 2, 0))) as r:           # 還沒到時段
                await r.show(2)
                await r.show(3)
                r.clock.t = at(24, 3, 10)                             # 進時段
                await r.show(3)                                       # 同一張
                await r.show(3)
                r.clock.t = at(25, 3, 10)                             # 隔天
                await r.show(3)
                return r.modes()
        self.assertEqual(asyncio.run(asyncio.wait_for(go(), 60)), ["full", "partial", "full", "skip", "full"])

    def test_outside_the_window_and_without_the_feature_nothing_is_changed(self):
        async def go(**kw):
            async with Rig(**kw) as r:
                await r.show(1)
                await r.show(2)
                return [e["args"].get("refresh") for e in r.forwarded()], r.modes()
        self.assertEqual(asyncio.run(asyncio.wait_for(go(clock=Clock(at(24, 12, 0))), 60)), ([None, None], ["full", "partial"]))
        self.assertEqual(asyncio.run(asyncio.wait_for(go(wash=False), 60)), ([None, None], ["full", "partial"]))

    def test_the_e1002_as_declared_is_back_on_the_wash_list(self):
        """2026-11-23 owner：局部和整頁交替（partial_max＝1）。宣告了 partial_max>0，Hub 夜間洗白對它照做：時段內第一則 show 帶 refresh=full。"""
        async def go():
            async with Rig(board=E1002) as r:
                spec = next(c["spec"] for c in r.hub.directory.nodes[r.nid]["caps"] if c["kind"] == "display.scene")
                self.assertEqual(spec.get("partial_max"), 1)
                self.assertIs(spec.get("partial_clean"), True)
                await r.show(1)
                await r.show(2)
                await r.show(3)
                return [e["args"].get("refresh") for e in r.forwarded()], r.modes()
        refresh, modes = asyncio.run(asyncio.wait_for(go(), 60))
        self.assertEqual(refresh, ["full", None, None])
        self.assertEqual(modes, ["full", "partial", "full"])           # 第三張：局部之後又變，partial_max＝1 一定整頁

    def test_a_screen_without_partial_max_is_never_touched(self):
        async def go():
            async with Rig(board=EPAPER) as r:
                spec = next(c["spec"] for c in r.hub.directory.nodes[r.nid]["caps"] if c["kind"] == "display.scene")
                self.assertFalse(spec.get("partial_max"))
                ok = await r.tool.rpc(r.nid, "screen", "show", {"scene": {"background": "white", "elements": []}})
                self.assertTrue(ok["ok"])
                return [e["args"].get("refresh") for e in r.forwarded()]
        self.assertEqual(asyncio.run(asyncio.wait_for(go(), 60)), [None])

    def test_what_the_app_asked_for_wins_and_an_app_full_counts_as_the_wash(self):
        async def go():
            async with Rig() as r:
                await r.show(1, refresh="partial")                    # app 明說：不改
                await r.show(2, refresh="full")                       # app 自己洗了：今天算洗過
                await r.show(3)                                       # 之後的一般 show 不再被改
                return [e["args"].get("refresh") for e in r.forwarded()], [bool(e.get("night_wash")) for e in r.forwarded()], r.modes()
        refresh, flag, modes = asyncio.run(asyncio.wait_for(go(), 60))
        self.assertEqual(refresh, ["partial", "full", None])
        self.assertEqual(flag, [False, True, False])
        self.assertEqual(modes[1], "full")
        self.assertEqual(modes[2], "partial")

    def test_a_show_the_node_refuses_does_not_count_as_washed(self):
        async def go():
            async with Rig() as r:
                bad = await r.tool.rpc(r.nid, "screen", "show", {"scene": {"background": "white", "elements": [
                    {"kind": "rect", "x": 0, "y": 0, "w": 5000, "h": 5, "color": "black", "filled": True}]}})
                self.assertFalse(bad["ok"])
                await r.show(1)
                return [e["args"].get("refresh") for e in r.forwarded()]
        self.assertEqual(asyncio.run(asyncio.wait_for(go(), 60)), ["full", "full"])      # 第一次被拒絕，所以第二次還是要洗

    def test_hub_entry_points_install_it(self):
        for f in ("cli/main.py", "cli/deploy.py"):
            self.assertIn("night_wash=NightWash.from_env(", (Path(__file__).resolve().parent.parent / f).read_text(encoding="utf-8"), f)


if __name__ == "__main__":
    unittest.main()
