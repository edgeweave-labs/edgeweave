"""電子紙的「沒變就不刷新」與局部刷新（firmware/node_core/node_refresh.c ＋ node_core.c 的 present_cycle；模擬節點 sim/node.py 同一份決策）。

這裡驗的是：
- 決策規則本身（C 的純函式，經 sim/refresh.py）：full、沒有舊畫面、沒變、不支援局部、強制局部、面積過半、次數到上限、一般局部；
- 差異外框（逐像素、打包的存檔格式）；
- 節點核心：沒變不刷新也不寫存檔、局部外框、連續局部到 partial_max 次整頁、refresh=full 洗白、refresh=partial 強制、計數跨深睡與斷電保存、離線標記只驅動那一小塊；
- 模擬節點（Python）和 Linux 版 C 節點對同一串 show 做出同樣的決定（模式、外框、連續局部次數）；
- 不支援局部的板子（epd154g）只有「沒變就不刷新」；發光螢幕（lcd349）完全照舊。
這裡的結果是模擬與 Linux 上的 C 節點，不是真機（面板、SPI、BUSY 都沒有驗）。
"""
import asyncio
import os
import random
import socket
import unittest

from hub import ids
from hub.client import Client
from hub.hub import Hub
from sim import refresh as R
from sim.node import SimNode
from tests.support import build, e1002_partial_board
from tests.support_aiq import TOKEN
from tests.support_fw import FwNode

E1002 = "seeed-reterminal-e1002"
HOST_E1002 = "build/fw/edgeweave-node-host-e1002"
HOST_EPD = "build/fw/edgeweave-node-host"
HOST_LCD = "build/fw/edgeweave-node-host-349"
W, H = 800, 480
CAP = 4                                      # 局部刷新機制的測試用的 partial_max：板子 toml 現在是 0（局部刷新關閉），這裡用副本／--partial-max 打開


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 180))


def rect_k(k):
    return (20 + k * 60, 100 + k * 30, 30, 30)


def scene_k(k, bg="white"):
    """第 k 張：白底加 k 個互不重疊的黑方塊。第 k 張和第 k-1 張只差第 k-1 個方塊，所以改變的外框就是 rect_k(k-1)。"""
    return {"background": bg, "elements": [
        {"kind": "rect", "x": rect_k(i)[0], "y": rect_k(i)[1], "w": 30, "h": 30, "color": "black", "filled": True} for i in range(k)]}


BIG = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": W, "h": H, "color": "black", "filled": True}]}
FULL = (0, 0, W, H)
NONE = (0, 0, 0, 0)


class Decide(unittest.TestCase):
    """node_refresh_decide 的每一條規則（依序，第一條成立就停）。"""

    def d(self, req="auto", base=True, changed=(100, 100, 20, 20), pmax=4, n=0):
        return R.decide(req, base, changed, W, H, pmax, n)

    def test_full_always_wins_even_when_nothing_changed(self):
        p = self.d("full", changed=NONE, n=3)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("full", FULL, 0, "forced_full"))

    def test_no_trusted_old_picture_means_a_full_refresh(self):
        p = self.d(base=False, changed=NONE)
        self.assertEqual((p["mode"], p["why"]), ("full", "no_baseline"))
        self.assertEqual(self.d("partial", base=False)["why"], "no_baseline")

    def test_identical_picture_is_skipped_and_the_partial_count_is_kept(self):
        p = self.d(changed=NONE, n=3)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("skip", NONE, 3, "unchanged"))
        self.assertEqual(self.d("partial", changed=NONE, n=2)["mode"], "skip")

    def test_a_board_without_partial_support_always_refreshes_the_whole_page(self):
        for pmax in (0, None):
            p = self.d(pmax=pmax)
            self.assertEqual((p["mode"], p["why"], p["partial_n"]), ("full", "no_partial", 0))
        self.assertEqual(self.d("partial", pmax=0)["mode"], "full")

    def test_a_small_change_is_a_partial_refresh_of_exactly_the_changed_box(self):
        p = self.d(changed=(10, 20, 30, 40), n=1)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("partial", (10, 20, 30, 40), 2, "partial"))

    def test_more_than_half_the_page_is_a_full_refresh_exactly_half_is_still_partial(self):
        self.assertEqual(self.d(changed=(0, 0, W, H // 2))["mode"], "partial")                      # 剛好一半：不算超過
        p = self.d(changed=(0, 0, W, H // 2 + 1), n=2)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("full", FULL, 0, "over_half"))

    def test_the_count_cap_turns_the_next_one_into_a_full_refresh_and_resets(self):
        self.assertEqual(self.d(n=CAP - 1)["mode"], "partial")
        p = self.d(n=CAP)
        self.assertEqual((p["mode"], p["partial_n"], p["why"]), ("full", 0, "cap"))

    def test_forced_partial_ignores_the_cap_and_the_area_but_not_the_missing_old_picture(self):
        p = self.d("partial", changed=(0, 0, W, H), n=99)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("partial", (0, 0, W, H), 100, "forced_partial"))


class Diff(unittest.TestCase):
    def test_bounding_box_of_scattered_changes(self):
        old = bytearray(W * H)
        new = bytearray(old)
        for x, y in ((10, 20), (700, 400), (300, 5)):
            new[y * W + x] = 3
        n, box = R.diff(old, new, W, H)
        self.assertEqual((n, box), (3, (10, 5, 691, 396)))
        self.assertEqual(R.diff(old, old, W, H), (0, NONE))

    def test_packed_store_format_gives_the_same_answer_as_the_plain_one(self):
        rng = random.Random(7)
        w, h = 37, 19
        for bpp, colors in ((1, 2), (2, 4), (4, 6)):
            old = bytes(rng.randrange(colors) for _ in range(w * h))
            new = bytearray(old)
            for _ in range(15):
                new[rng.randrange(w * h)] = rng.randrange(colors)
            packed = bytearray((w * h * bpp + 7) // 8)
            for i, v in enumerate(old):                                   # node_core 的 fb_save 同一個排法
                bit = i * bpp
                packed[bit >> 3] |= v << (bit & 7)
            self.assertEqual(R.diff_packed(packed, bpp, new, w, h), R.diff(old, new, w, h), "bpp %d" % bpp)

    def test_union_and_marker_rect(self):
        self.assertEqual(R.union((10, 10, 5, 5), (20, 30, 5, 5)), (10, 10, 15, 25))
        self.assertEqual(R.union(NONE, (1, 2, 3, 4)), (1, 2, 3, 4))
        self.assertEqual(R.marker_rect(W, H), (W - 12, 2, 10, 10))


# ---------------------------------------------------------------- 同一串 show 在模擬節點與 C 節點上各跑一次

class Rig:
    def __init__(self, hub_port=0, **kw):
        self.hub_port, self.kw = hub_port, kw

    async def __aenter__(self):
        self.hub = Hub(TOKEN, port=self.hub_port)
        await self.hub.start()
        self.port = self.hub.port
        self.tool = Client("tool", "cli", [], TOKEN)
        await self.tool.connect("127.0.0.1", self.port)
        await self.tool.watch_directory()
        await self.open()
        self.nid = ids.node_id_for("e1002")
        return self

    async def __aexit__(self, *exc):
        await self.close()
        await self.tool.close()
        await self.hub.stop()

    async def restart_hub(self):
        await self.hub.stop()
        self.hub = Hub(TOKEN, port=self.port)
        await self.hub.start()
        await self.tool.close()
        self.tool = Client("tool", "cli", [], TOKEN)
        await self.tool.connect("127.0.0.1", self.port)
        await self.tool.watch_directory()

    async def stop_hub(self):
        await self.hub.stop()

    async def show(self, scene, refresh=None):
        args = {"scene": scene, "next_wake_seconds": 600}
        if refresh is not None:
            args["refresh"] = refresh
        for _ in range(800):
            if self.hub.directory.nodes.get(self.nid) is not None and self.hub.directory.nodes[self.nid]["boot_id"] != self.before:
                break
            await asyncio.sleep(0.02)
        else:
            raise AssertionError("節點沒有醒來")
        r = await self.tool.rpc(self.nid, "screen", "show", args)
        assert r["ok"], r

    def boot(self):
        return self.hub.directory.nodes.get(ids.node_id_for("e1002"), {}).get("boot_id")


class SimRig(Rig):
    async def open(self):
        self.node = SimNode(self.board(), "e1002", TOKEN, deep=True)
        self.first = True

    def __init__(self, partial_max=CAP, **kw):
        super().__init__(**kw)
        self.partial_max = partial_max

    def board(self):
        return e1002_partial_board(self.partial_max) if self.partial_max else E1002      # None／0＝板子 toml 原樣（現在是 0）

    async def close(self):
        await self.node.close()

    async def cycle(self, scene=None, refresh=None):
        """醒來一輪：scene 給了就在這一輪 show；回傳這一輪面板怎麼處理。"""
        self.before = self.boot()
        fut = asyncio.ensure_future(self.node.cycle("127.0.0.1", self.port, "first_boot" if self.first else "timer", wait=10 if scene else 0.3))
        self.first = False
        if scene is not None:
            await self.show(scene, refresh)
        r = await fut
        return r


class CRig(Rig):
    def __init__(self, binary=HOST_E1002, state_dir=None, extra=(), partial_max=CAP, **kw):
        super().__init__(**kw)
        self.binary, self.state_dir, self.extra = binary, state_dir, list(extra)
        if partial_max is not None:                      # None＝照板子 toml 宣告的（現在是 0）
            self.extra += ["--partial-max", str(partial_max)]

    async def open(self):
        self.node = FwNode("e1002", self.port, binary=str(build(self.binary)), deep=True, wait_ms=3000, linger_ms=100, state_dir=self.state_dir,
                           extra=self.extra)
        self.state_dir = self.node.state_dir
        self.first = True
        self.before = None
        await self.node.start()
        await self.node.wait_in_pool(self.hub)

    async def close(self):
        await self.node.close()

    async def cycle(self, scene=None, refresh=None):
        if self.first:
            self.first = False
            if scene is not None:
                await self.show(scene, refresh)
            return await self.node.read_cycle()
        self.before = self.boot()
        fut = asyncio.ensure_future(self.node.cycle("timer"))
        if scene is not None:
            await self.show(scene, refresh)
        return await fut

    async def log_lines(self):
        """再醒一輪（不 show），讀節點記的 log（sys.log）的文字行。"""
        self.before = self.boot()
        fut = asyncio.ensure_future(self.node.cycle("timer"))
        for _ in range(800):
            cur = self.hub.directory.nodes.get(self.nid)
            if cur is not None and cur["boot_id"] != self.before:
                break
            await asyncio.sleep(0.02)
        await self.tool.rpc(self.nid, "sleep", "hold", {"seconds": 5})
        tail = await self.tool.rpc(self.nid, "log", "tail", {"after": -1, "epoch": 0, "lines": 40})
        await fut
        return [l["text"].strip() for l in tail["lines"]]


def brief(r):
    return (r["present"], tuple(r["rect"]), r["partial_n"])


# 一串 show：(scene, refresh) → 期望 (模式, 外框, 這次之後的連續局部次數)。局部刷新機制用 partial_max＝4 測（板子 toml 現在是 0）。
STEPS = [
    ((scene_k(1), None), ("full", FULL, 0)),                       # 第一張：沒有舊畫面可比
    ((scene_k(1), None), ("skip", NONE, 0)),                       # 一模一樣：不刷新
    ((scene_k(2), None), ("partial", rect_k(1), 1)),               # 加一個方塊：只刷那一塊
    ((scene_k(3), None), ("partial", rect_k(2), 2)),
    ((scene_k(3), None), ("skip", NONE, 2)),                       # 沒變：次數不變
    ((scene_k(4), None), ("partial", rect_k(3), 3)),
    ((scene_k(5), None), ("partial", rect_k(4), 4)),               # 第 4 次局部
    ((scene_k(6), None), ("full", FULL, 0)),                       # 到上限：這次整頁、歸零
    ((scene_k(7), None), ("partial", rect_k(6), 1)),
    ((scene_k(7), "full"), ("full", FULL, 0)),                     # full：沒變也整頁（夜間洗白）
    ((BIG, None), ("full", FULL, 0)),                              # 改變面積超過一半
    ((scene_k(1), "partial"), ("partial", FULL, 1)),               # 強制局部：BIG → scene_k(1) 的外框幾乎整頁，仍然局部
    ((scene_k(1), "partial"), ("skip", NONE, 1)),                  # 強制局部但沒變：沒東西可畫
]


async def play(rig, steps):
    out = []
    for (scene, refresh), _ in steps:
        out.append(brief(await rig.cycle(scene, refresh)))
    return out


def bbox_of(a, b):
    n, box = R.diff(a, b, W, H)
    return box


class Sequence(unittest.TestCase):
    def want(self):
        return [w for _, w in STEPS]

    def fixed_steps(self):
        """BIG → scene_k(1) 的外框不是整頁：用真的差異算，免得把期望寫死成錯的數字。"""
        from scene.binding import lib
        spec = {"width": W, "height": H, "palette": ["white", "black", "red", "yellow", "green", "blue"], "font_tiers": ["small"],
                "max_elements": 120, "max_mask_bytes": 48000}
        _, big = lib().render(spec, BIG)
        _, one = lib().render(spec, scene_k(1))
        box = bbox_of(big, one)
        steps = list(STEPS)
        steps[11] = (steps[11][0], ("partial", box, 1))
        return steps

    def test_simulated_node_follows_the_rules(self):
        steps = self.fixed_steps()

        async def go():
            async with SimRig() as rig:
                self.assertEqual(await play(rig, steps), [w for _, w in steps])
        run(go())

    def test_c_node_follows_the_same_rules(self):
        steps = self.fixed_steps()

        async def go():
            async with CRig() as rig:
                self.assertEqual(await play(rig, steps), [w for _, w in steps])
        run(go())

    def test_simulated_and_c_node_make_identical_decisions(self):
        steps = self.fixed_steps()

        async def go():
            async with SimRig() as a:
                sim = await play(a, steps)
            async with CRig() as b:
                c = await play(b, steps)
            self.assertEqual(sim, c)
        run(go())

    def test_a_cycle_without_a_show_does_not_touch_the_panel(self):
        async def go():
            async with CRig() as rig:
                self.assertEqual(brief(await rig.cycle(scene_k(2)))[0], "full")
                r = await rig.cycle()                                      # 沒人理這一輪
                self.assertEqual((r["present"], r["presented"]), ("none", 0))
            async with SimRig() as rig:
                await rig.cycle(scene_k(2))
                r = await rig.cycle()
                self.assertEqual(r["present"], "none")
        run(go())

    def test_a_skipped_refresh_leaves_the_stored_picture_alone_and_says_so_in_the_log(self):
        async def go():
            async with CRig() as rig:
                await rig.cycle(scene_k(2))
                fb = os.path.join(rig.state_dir, "fb")
                before = os.stat(fb).st_mtime_ns
                with open(fb, "rb") as f:
                    saved = f.read()
                self.assertEqual(brief(await rig.cycle(scene_k(2)))[0], "skip")
                self.assertEqual(os.stat(fb).st_mtime_ns, before, "沒變就不該重寫存檔")
                r = await rig.cycle(scene_k(3))                            # 真的有變才寫
                self.assertEqual(r["present"], "partial")
                self.assertNotEqual(os.stat(fb).st_mtime_ns, before)
                with open(fb, "rb") as f:
                    self.assertNotEqual(f.read(), saved)
                tail = await rig.log_lines()
            self.assertEqual(sum(1 for t in tail if t == "epd skip unchanged"), 1, tail)
            self.assertTrue(any(t.startswith("epd plan mode=partial why=partial rect=%d,%d,%d,%d n=1" % rect_k(2)) for t in tail), tail)
        run(go())

    def test_the_partial_count_survives_a_power_loss(self):
        """計數放 NVS（state 的第 11 個 byte）：斷電（行程重開、面板內容還在存檔）之後接著數，不是從零開始。"""
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="edgeweave-epd-", dir="/var/tmp")

        async def go():
            async with CRig(state_dir=d) as rig:
                await rig.cycle(scene_k(1))
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("partial", rect_k(1), 1))
                self.assertEqual(brief(await rig.cycle(scene_k(3))), ("partial", rect_k(2), 2))
            async with CRig(state_dir=d) as rig:                              # 新的行程、同一個 state 目錄
                self.assertEqual(brief(await rig.cycle(scene_k(4))), ("partial", rect_k(3), 3))
                self.assertEqual(brief(await rig.cycle(scene_k(5))), ("partial", rect_k(4), 4))
                self.assertEqual(brief(await rig.cycle(scene_k(6)))[0], "full")
        try:
            run(go())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_after_a_failed_refresh_the_panel_is_not_trusted_so_the_next_one_is_a_full_refresh_not_a_skip(self):
        """面板刷新失敗（SPI、BUSY 逾時…）：面板上是什麼不確定，存檔已經是新畫面。下一次就算畫面和存檔一模一樣也要整頁，不能跳過；整頁成功後才恢復比對。"""
        async def go():
            async with CRig(extra=["--fail-present", "3"]) as rig:                 # 第 3 次交給面板的刷新失敗
                out = [brief(await rig.cycle(scene_k(1))),                         # 整頁
                       brief(await rig.cycle(scene_k(2))),                         # 局部 n=1
                       brief(await rig.cycle(scene_k(3))),                         # 局部，但這次失敗
                       brief(await rig.cycle(scene_k(3))),                         # 和存檔一樣，可是不可信：整頁（成功）
                       brief(await rig.cycle(scene_k(3))),                         # 現在可信了：跳過
                       brief(await rig.cycle(scene_k(4)))]
                return out
        got = run(go())
        self.assertEqual([g[0] for g in got], ["full", "partial", "partial", "full", "skip", "partial"])
        self.assertEqual([g[2] for g in got], [0, 1, 0, 0, 0, 1])               # 失敗時次數歸零（保守：面板狀態不明）

    def test_without_a_stored_picture_there_is_nothing_to_compare_so_every_show_is_a_full_refresh(self):
        async def go():
            async with CRig(extra=["--no-fb-store"]) as rig:
                return [brief(await rig.cycle(scene_k(1))), brief(await rig.cycle(scene_k(1))), brief(await rig.cycle(scene_k(2)))]
        self.assertEqual([g[0] for g in run(go())], ["full", "full", "full"])


# E1002 現在照板子 toml 的宣告（partial_max＝0，局部刷新關閉：2026-11-23 owner 真機目視漸層偏藍）：一律整頁，內容沒變仍然不刷。
OFF_STEPS = [
    (scene_k(1), None, ("full", FULL, 0)),                         # 第一張：沒有舊畫面可比
    (scene_k(1), None, ("skip", NONE, 0)),                         # 一模一樣：不刷
    (scene_k(2), None, ("full", FULL, 0)),                         # 只多一個小方塊：開局部的話這會是局部，現在整頁
    (scene_k(3), None, ("full", FULL, 0)),
    (scene_k(3), None, ("skip", NONE, 0)),
    (scene_k(4), "partial", ("full", FULL, 0)),                    # 連 app 強制局部也不行：這塊板子不支援
    (scene_k(4), "full", ("full", FULL, 0)),                       # full：沒變也整頁（照舊）
]


class PartialOff(unittest.TestCase):
    def test_the_board_as_declared_never_refreshes_a_partial_window_and_still_skips_unchanged_pictures(self):
        async def go():
            async with CRig(partial_max=None) as c:
                got_c = [brief(await c.cycle(s, r)) for s, r, _ in OFF_STEPS]
            async with SimRig(partial_max=None) as a:                     # 板子 toml 原樣（partial_max＝0）
                got_s = [brief(await a.cycle(s, r)) for s, r, _ in OFF_STEPS]
            return got_c, got_s
        got_c, got_s = run(go())
        want = [w for _, _, w in OFF_STEPS]
        self.assertEqual(got_c, want)
        self.assertEqual(got_s, want)

    def test_a_skipped_picture_is_neither_redrawn_nor_saved_again(self):
        async def go():
            async with CRig(partial_max=None) as rig:
                await rig.cycle(scene_k(2))
                fb = os.path.join(rig.state_dir, "fb")
                before = os.stat(fb).st_mtime_ns
                r = await rig.cycle(scene_k(2))
                return r["present"], r["presented"], os.stat(fb).st_mtime_ns == before
        self.assertEqual(run(go()), ("skip", 0, True))


class OtherBoards(unittest.TestCase):
    def one(self, binary, board, scene_a, scene_b):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("nb", hub.port, binary=str(build(binary)), deep=True, wait_ms=10000, linger_ms=100)
            tool = Client("tool", "cli", [], TOKEN)
            nid = ids.node_id_for("nb")
            out = []
            try:
                await n.start()
                await n.wait_in_pool(hub)
                await tool.connect("127.0.0.1", hub.port)
                await tool.watch_directory()
                for i, scene in enumerate((scene_a, scene_a, scene_b)):
                    before = hub.directory.nodes.get(nid, {}).get("boot_id")
                    fut = None if i == 0 else asyncio.ensure_future(n.cycle("timer"))
                    for _ in range(800):
                        cur = hub.directory.nodes.get(nid)
                        if cur is not None and (i == 0 or cur["boot_id"] != before):
                            break
                        await asyncio.sleep(0.02)
                    self.assertTrue((await tool.rpc(nid, "screen", "show", {"scene": scene, "next_wake_seconds": 60}))["ok"])
                    out.append(brief(await (n.read_cycle() if i == 0 else fut)))
            finally:
                await tool.close()
                await n.close()
                await hub.stop()
            return out
        return run(go())

    def test_an_epaper_board_without_partial_support_only_gets_skip_on_identical_pictures(self):
        a = {"background": "white", "elements": [{"kind": "rect", "x": 10, "y": 10, "w": 20, "h": 20, "color": "black", "filled": True}]}
        b = {"background": "white", "elements": [{"kind": "rect", "x": 10, "y": 10, "w": 30, "h": 20, "color": "black", "filled": True}]}
        got = self.one(HOST_EPD, "epd154g", a, b)
        self.assertEqual([g[0] for g in got], ["full", "skip", "full"])             # 小變動也整頁：這塊沒宣告 partial_max
        self.assertEqual(got[2][1], (0, 0, 200, 200))
        self.assertEqual(got[2][2], 0)

    def test_an_emissive_screen_is_untouched_it_still_refreshes_every_time(self):
        a = {"background": "key", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 20, "h": 20, "color": "ok_fg", "filled": True}]}
        b = {"background": "key", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 30, "h": 20, "color": "ok_fg", "filled": True}]}
        got = self.one(HOST_LCD, "lcd349", a, b)
        self.assertEqual([g[0] for g in got], ["full", "full", "full"])


# ---------------------------------------------------------------- 離線標記

def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class OfflineMarker(unittest.TestCase):
    """連續連不上 3 次才畫離線標記：畫面沒變，只驅動右上角 10×10 那一小塊；回來之後（畫面沒變）再驅動同一塊把它擦掉。"""

    async def scenario(self, rig):
        out = [brief(await rig.cycle(scene_k(2)))]                       # 有舊畫面了（整頁）
        await rig.stop_hub()
        for _ in range(3):
            out.append(brief(await rig.fail_cycle()))                    # 前兩次什麼都不畫，第三次畫標記
        await rig.restart_hub()
        out.append(brief(await rig.cycle(scene_k(2))))                   # 回來了、畫面沒變：把標記擦掉（局部）
        out.append(brief(await rig.cycle(scene_k(3))))                   # 之後一切照常
        return out

    WANT = [("full", FULL, 0), ("none", NONE, 0), ("none", NONE, 0), ("partial", (W - 12, 2, 10, 10), 1),
            ("partial", (W - 12, 2, 10, 10), 2), ("partial", rect_k(2), 3)]

    def test_simulated_node(self):
        async def fail_cycle(self):
            return await self.node.cycle("127.0.0.1", self.port, "timer", wait=0.3)
        SimRig.fail_cycle = fail_cycle

        async def go():
            async with SimRig(hub_port=free_port()) as rig:
                self.assertEqual(await self.scenario(rig), self.WANT)
        run(go())

    def test_c_node(self):
        async def fail_cycle(self):
            return await self.node.cycle("timer")
        CRig.fail_cycle = fail_cycle

        async def go():
            async with CRig(hub_port=free_port()) as rig:
                self.assertEqual(await self.scenario(rig), self.WANT)
        run(go())


if __name__ == "__main__":
    unittest.main()
