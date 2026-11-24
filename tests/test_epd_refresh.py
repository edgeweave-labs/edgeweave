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
from tests.support_env import TOKEN
from tests.support_fw import FwNode

E1002 = "seeed-reterminal-e1002"
HOST_E1002 = "build/fw/edgeweave-node-host-e1002"
HOST_EPD = "build/fw/edgeweave-node-host"
HOST_LCD = "build/fw/edgeweave-node-host-349"
W, H = 800, 480
CAP = 4                                      # 局部刷新機制的測試用的 partial_max：板子 toml 現在是 1（局部和整頁交替）並開了 partial_clean，這裡用副本／--partial-max／--partial-clean 換成 4、不洗白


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

    def d(self, req="auto", base=True, changed=(100, 100, 20, 20), pmax=4, n=0, clean=False):
        return R.decide(req, base, changed, W, H, pmax, n, clean)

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

    def test_partial_clean_washes_once_after_a_partial_refresh_even_when_nothing_changed(self):
        """上一次是局部（n > 0）、這次沒變：整頁一次、why＝clean、歸零；洗完（n＝0）再沒變就跳過。"""
        p = self.d(changed=NONE, n=1, pmax=1, clean=True)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("full", FULL, 0, "clean"))
        self.assertEqual(self.d(changed=NONE, n=3, clean=True)["why"], "clean")
        p = self.d(changed=NONE, n=0, pmax=1, clean=True)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("skip", NONE, 0, "unchanged"))

    def test_a_board_without_partial_clean_still_skips_unchanged_pictures_after_a_partial_one(self):
        p = self.d(changed=NONE, n=1, pmax=1, clean=False)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("skip", NONE, 1, "unchanged"))

    def test_partial_clean_does_not_change_the_other_rules(self):
        self.assertEqual(self.d("full", changed=NONE, n=1, clean=True)["why"], "forced_full")           # 第 1 條在前
        self.assertEqual(self.d(base=False, changed=NONE, n=1, clean=True)["why"], "no_baseline")       # 第 2 條在前：沒舊畫面不能說「沒變」
        self.assertEqual(self.d(changed=(10, 20, 30, 40), n=0, pmax=1, clean=True)["why"], "partial")   # 有變動照舊：第一次局部
        self.assertEqual(self.d(changed=(10, 20, 30, 40), n=1, pmax=1, clean=True)["why"], "cap")       # partial_max＝1：第二次變動一定整頁
        self.assertEqual(self.d(changed=(0, 0, W, H // 2 + 1), n=0, pmax=1, clean=True)["why"], "over_half")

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

    async def wait_awake(self):
        for _ in range(800):
            if self.hub.directory.nodes.get(self.nid) is not None and self.hub.directory.nodes[self.nid]["boot_id"] != self.before:
                return
            await asyncio.sleep(0.02)
        raise AssertionError("節點沒有醒來")

    async def show(self, scene, refresh=None):
        args = {"scene": scene, "next_wake_seconds": 600}
        if refresh is not None:
            args["refresh"] = refresh
        await self.wait_awake()
        r = await self.tool.rpc(self.nid, "screen", "show", args)
        assert r["ok"], r

    async def hint(self):
        """這一輪 app 只回 hint（告訴節點下次什麼時候來），沒有 show：節點算「有人理」，但沒有新場景。"""
        await self.wait_awake()
        assert (await self.tool.rpc(self.nid, "sleep", "hint", {"next_wake_seconds": 600}))["ok"]

    def boot(self):
        return self.hub.directory.nodes.get(ids.node_id_for("e1002"), {}).get("boot_id")


class SimRig(Rig):
    async def open(self):
        extra = {"clock": self.clock} if self.clock is not None else {}
        self.node = SimNode(self.board(), "e1002", TOKEN, deep=True, **extra)
        self.first = True

    def __init__(self, partial_max=CAP, partial_clean=False, spec=None, clock=None, **kw):
        super().__init__(**kw)
        self.partial_max, self.partial_clean, self.spec, self.clock = partial_max, partial_clean, dict(spec or {}), clock

    def board(self):
        return e1002_partial_board(self.partial_max, self.partial_clean, **self.spec) if self.partial_max else E1002      # None／0＝板子 toml 原樣（現在是 partial_max＝1、partial_clean＝true）

    async def close(self):
        await self.node.close()

    async def cycle(self, scene=None, refresh=None, hint=False):
        """醒來一輪：scene 給了就在這一輪 show（hint＝只回 hint、不 show）；回傳這一輪面板怎麼處理。"""
        self.before = self.boot()
        fut = asyncio.ensure_future(self.node.cycle("127.0.0.1", self.port, "first_boot" if self.first else "timer",
                                                    wait=10 if scene or hint else 0.3))
        self.first = False
        if scene is not None:
            await self.show(scene, refresh)
        elif hint:
            await self.hint()
        r = await fut
        return r


class CRig(Rig):
    SPEC_FLAGS = {"partial_area_pct": "--partial-area-pct", "partial_budget_pct": "--partial-budget-pct", "full_after_s": "--full-after-s", "clean_fast": "--clean-fast"}

    def __init__(self, binary=HOST_E1002, state_dir=None, extra=(), partial_max=CAP, partial_clean=False, spec=None, **kw):
        super().__init__(**kw)
        self.binary, self.state_dir, self.extra = binary, state_dir, list(extra)
        if partial_max is not None:                      # None＝照板子 toml 宣告的（現在是 partial_max＝1、partial_clean＝true）
            self.extra += ["--partial-max", str(partial_max), "--partial-clean", "1" if partial_clean else "0"]
        for k, v in sorted((spec or {}).items()):
            self.extra += [self.SPEC_FLAGS[k], str(int(v))]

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

    async def cycle(self, scene=None, refresh=None, hint=False):
        if self.first:
            self.first = False
            if scene is not None:
                await self.show(scene, refresh)
            elif hint:
                await self.hint()
            return await self.node.read_cycle()
        self.before = self.boot()
        fut = asyncio.ensure_future(self.node.cycle("timer"))
        if scene is not None:
            await self.show(scene, refresh)
        elif hint:
            await self.hint()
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


# 一串 show：(scene, refresh) → 期望 (模式, 外框, 這次之後的連續局部次數)。局部刷新機制用 partial_max＝4、不洗白測（板子 toml 現在是 1 加洗白，下面另有一組）。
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


# E1002 現在照板子 toml 的宣告（2026-11-23 owner：局部和整頁交替；partial_max＝1、partial_clean＝true）。
# 每次醒來一輪：(場景, refresh, 期望 (模式, 外框, 這次之後的連續局部次數))。
ALT_STEPS = [
    (scene_k(1), None, ("full", FULL, 0)),                         # 第一張：沒有舊畫面可比
    (scene_k(1), None, ("skip", NONE, 0)),                         # 一模一樣、前一次不是局部：跳過
    (scene_k(2), None, ("partial", rect_k(1), 1)),                 # 第一次變動：局部
    (scene_k(2), None, ("full", FULL, 0)),                         # 局部之後的下一次醒來，內容沒變：整頁洗白（why＝clean）、歸零
    (scene_k(2), None, ("skip", NONE, 0)),                         # 再下一次沒變：跳過
    (scene_k(3), None, ("partial", rect_k(2), 1)),                 # 又變動：局部
    (scene_k(4), None, ("full", FULL, 0)),                         # partial_max＝1：第二次變動（局部之後又變）一定整頁
    (scene_k(5), None, ("partial", rect_k(4), 1)),
    (scene_k(5), "full", ("full", FULL, 0)),                       # full：照舊（夜間洗白）
    (scene_k(6), "partial", ("partial", rect_k(5), 1)),            # 強制局部：照舊不看上限
    (scene_k(6), "partial", ("full", FULL, 0)),                    # 強制局部但沒變：上一次是局部，所以先洗白
]

# 同一塊板子關掉 partial_clean（partial_max＝1）：局部之後沒變仍然跳過，髒的局部次數留著，下一次變動才整頁。
NOCLEAN_STEPS = [
    (scene_k(1), None, ("full", FULL, 0)),
    (scene_k(2), None, ("partial", rect_k(1), 1)),
    (scene_k(2), None, ("skip", NONE, 1)),                         # 沒開 partial_clean：沒變就跳過，行為和以前完全一樣
    (scene_k(2), None, ("skip", NONE, 1)),
    (scene_k(3), None, ("full", FULL, 0)),                         # 第二次變動：到上限，整頁
]


class AlternatePartialAndFull(unittest.TestCase):
    def test_the_board_as_declared_alternates_partial_and_full_and_washes_once_after_a_partial_one(self):
        async def go():
            async with CRig(partial_max=None) as c:
                got_c = [brief(await c.cycle(s, r)) for s, r, _ in ALT_STEPS]
            async with SimRig(partial_max=None) as a:                     # 板子 toml 原樣（partial_max＝1、partial_clean＝true）
                got_s = [brief(await a.cycle(s, r)) for s, r, _ in ALT_STEPS]
            return got_c, got_s
        got_c, got_s = run(go())
        want = [w for _, _, w in ALT_STEPS]
        self.assertEqual(got_c, want)
        self.assertEqual(got_s, want)

    def test_the_second_change_in_a_row_is_always_a_full_refresh_with_partial_max_1(self):
        async def go():
            async with CRig(partial_max=1, partial_clean=False) as c:
                got_c = [brief(await c.cycle(scene_k(k))) for k in (1, 2, 3, 4)]
            async with SimRig(partial_max=1, partial_clean=False) as a:
                got_s = [brief(await a.cycle(scene_k(k))) for k in (1, 2, 3, 4)]
            return got_c, got_s
        got_c, got_s = run(go())
        want = [("full", FULL, 0), ("partial", rect_k(1), 1), ("full", FULL, 0), ("partial", rect_k(3), 1)]
        self.assertEqual(got_c, want)
        self.assertEqual(got_s, want)

    def test_without_partial_clean_an_unchanged_picture_after_a_partial_one_is_still_skipped(self):
        async def go():
            async with CRig(partial_max=1, partial_clean=False) as c:
                got_c = [brief(await c.cycle(s, r)) for s, r, _ in NOCLEAN_STEPS]
            async with SimRig(partial_max=1, partial_clean=False) as a:
                got_s = [brief(await a.cycle(s, r)) for s, r, _ in NOCLEAN_STEPS]
            return got_c, got_s
        got_c, got_s = run(go())
        want = [w for _, _, w in NOCLEAN_STEPS]
        self.assertEqual(got_c, want)
        self.assertEqual(got_s, want)

    def test_the_wash_is_logged_as_clean(self):
        async def go():
            async with CRig(partial_max=None) as rig:
                await rig.cycle(scene_k(1))
                await rig.cycle(scene_k(2))
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("full", FULL, 0))
                return await rig.log_lines()
        tail = run(go())
        self.assertTrue(any(t.startswith("epd plan mode=full why=clean rect=0,0,800,480 n=0") for t in tail), tail)

    def test_the_wash_also_happens_when_the_app_only_answers_with_a_hint_and_shows_nothing(self):
        """這一輪 app 沒有 show（只回 hint）也算「醒來」：上一次是局部，就整頁洗一次；洗完之後再只回 hint 就不動面板。"""
        async def go():
            async with CRig(partial_max=None) as c:
                await c.cycle(scene_k(1))
                await c.cycle(scene_k(2))                                       # 局部 n=1
                got_c = [brief(await c.cycle(hint=True)), brief(await c.cycle(hint=True))]
            async with SimRig(partial_max=None) as a:
                await a.cycle(scene_k(1))
                await a.cycle(scene_k(2))
                got_s = [brief(await a.cycle(hint=True)), brief(await a.cycle(hint=True))]
            return got_c, got_s
        got_c, got_s = run(go())
        self.assertEqual(got_c, [("full", FULL, 0), ("none", NONE, 0)])
        self.assertEqual(got_s, [("full", FULL, 0), ("none", NONE, 0)])

    def test_a_cycle_nobody_answers_never_washes(self):
        async def go():
            async with CRig(partial_max=None) as c:
                await c.cycle(scene_k(1))
                await c.cycle(scene_k(2))
                r = await c.cycle()                                              # 沒人理：不動面板，局部次數留著
                return brief(r), r["presented"]
        self.assertEqual(run(go()), (("none", NONE, 0), 0))

    def test_the_partial_count_and_the_wash_survive_a_power_loss(self):
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="edgeweave-epd-", dir="/var/tmp")

        async def go():
            async with CRig(state_dir=d, partial_max=None) as rig:
                await rig.cycle(scene_k(1))
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("partial", rect_k(1), 1))
            async with CRig(state_dir=d, partial_max=None) as rig:             # 斷電重開：計數在 NVS
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("full", FULL, 0))
                self.assertEqual(brief(await rig.cycle(scene_k(2)))[0], "skip")
        try:
            run(go())
        finally:
            shutil.rmtree(d, ignore_errors=True)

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


class CleaningRules(unittest.TestCase):
    """殘影清除的旋鈕（單次面積上限、累積面積、定時整頁、清殘影用快速整頁）：決策是 C 的純函式 node_refresh_decide，全是 0 時和以前完全一樣。"""

    def d(self, req="auto", base=True, changed=(100, 100, 20, 20), pmax=4, n=0, clean=False, **kw):
        return R.decide(req, base, changed, W, H, pmax, n, clean, **kw)

    def test_with_no_knob_set_the_rules_are_exactly_the_old_ones(self):
        for changed in ((10, 20, 30, 40), (0, 0, W, H // 2), (0, 0, W, H // 2 + 1), (0, 0, W, H), NONE):
            for n in (0, 3, CAP):
                for clean in (False, True):
                    old = self.d(changed=changed, n=n, clean=clean)
                    new = self.d(changed=changed, n=n, clean=clean, partial_area_pct=0, partial_budget_pct=0, area_acc=10 ** 9, full_after_s=0, since_full_s=10 ** 6, clean_fast=False)
                    self.assertEqual(old, new)
                    self.assertFalse(old["fast"])

    def test_the_area_limit_is_a_percentage_of_the_page(self):
        self.assertEqual(self.d(changed=(0, 0, W, H), partial_area_pct=100)["why"], "partial")             # 100＝不限：整頁大的改變也走局部（SSD1677 的局刷時間和面積無關）
        self.assertEqual(self.d(changed=(0, 0, W, H * 8 // 10), partial_area_pct=100)["mode"], "partial")
        self.assertEqual(self.d(changed=(0, 0, W, H // 4 + 1), partial_area_pct=25)["why"], "over_half")   # 名字沿用：超過上限
        self.assertEqual(self.d(changed=(0, 0, W, H // 4), partial_area_pct=25)["why"], "partial")         # 剛好等於：不算超過
        self.assertEqual(self.d(changed=(0, 0, W, H // 2 + 1), partial_area_pct=0)["why"], "over_half")    # 0＝預設 50

    def test_the_accumulated_area_budget_washes_before_the_next_partial(self):
        screen = W * H
        under = self.d(partial_budget_pct=100, area_acc=screen - 1)
        self.assertEqual((under["mode"], under["why"]), ("partial", "partial"))
        p = self.d(partial_budget_pct=100, area_acc=screen, n=1)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"]), ("full", FULL, 0, "budget"))
        self.assertEqual(self.d(partial_budget_pct=250, area_acc=screen * 2)["why"], "partial")
        self.assertEqual(self.d(partial_budget_pct=250, area_acc=screen * 5 // 2)["why"], "budget")
        self.assertEqual(self.d(partial_budget_pct=0, area_acc=screen * 99)["why"], "partial")             # 0＝不用

    def test_a_page_that_is_too_old_is_washed_with_a_normal_full_refresh(self):
        p = self.d(full_after_s=1800, since_full_s=1800, clean_fast=True)
        self.assertEqual((p["mode"], p["partial_n"], p["why"], p["fast"]), ("full", 0, "aged", False))      # 定時洗是一般整頁，不用快速
        self.assertEqual(self.d(full_after_s=1800, since_full_s=1799)["why"], "partial")
        self.assertEqual(self.d(full_after_s=0, since_full_s=10 ** 6)["why"], "partial")
        self.assertEqual(self.d(full_after_s=1800, since_full_s=9999, changed=NONE)["mode"], "skip")        # 沒東西要畫就不刷（定時洗只在「要刷新的時候」）
        self.assertEqual(self.d("partial", full_after_s=1, since_full_s=99)["why"], "forced_partial")       # 實驗用的強制局部照舊不看這些

    def test_only_the_cleaning_washes_are_fast_and_only_when_the_board_asks_for_it(self):
        screen = W * H
        cases = {                                                    # 原因 → (呼叫參數, 該不該快速)
            "cap": (dict(n=CAP), True),
            "budget": (dict(partial_budget_pct=100, area_acc=screen), True),
            "clean": (dict(changed=NONE, n=1, clean=True), True),
            "aged": (dict(full_after_s=1, since_full_s=5), False),
            "over_half": (dict(changed=(0, 0, W, H)), False),
            "forced_full": (dict(req="full"), False),
            "no_baseline": (dict(base=False), False),
            "no_partial": (dict(pmax=0), False),
        }
        for why, (kw, fast) in cases.items():
            with self.subTest(why=why):
                on = self.d(clean_fast=True, **kw)
                off = self.d(clean_fast=False, **kw)
                self.assertEqual((on["mode"], on["why"], on["fast"]), ("full", why, fast))
                self.assertEqual((off["mode"], off["why"], off["fast"]), ("full", why, False))
        self.assertFalse(self.d(clean_fast=True)["fast"])             # 局部沒有快速這回事
        self.assertFalse(self.d(clean_fast=True, changed=NONE)["fast"])

    def test_precedence_is_area_then_age_then_count_then_budget(self):
        screen = W * H
        all_on = dict(n=CAP, partial_budget_pct=1, area_acc=screen, full_after_s=1, since_full_s=9, clean_fast=True)
        self.assertEqual(self.d(changed=(0, 0, W, H), **all_on)["why"], "over_half")
        self.assertEqual(self.d(**all_on)["why"], "aged")
        all_on.update(full_after_s=0)
        self.assertEqual(self.d(**all_on)["why"], "cap")
        all_on.update(n=0)
        self.assertEqual(self.d(**all_on)["why"], "budget")


BUDGET = {"partial_budget_pct": 1}                  # 1％的 800×480＝3840 像素：scene_k 的每個方塊 30×30＝900 像素，累積到第 5 次（4500）就到了
BUDGET_STEPS = [
    (scene_k(1), ("full", FULL, 0)),
    (scene_k(2), ("partial", rect_k(1), 1)),
    (scene_k(3), ("partial", rect_k(2), 2)),
    (scene_k(4), ("partial", rect_k(3), 3)),
    (scene_k(5), ("partial", rect_k(4), 4)),
    (scene_k(6), ("partial", rect_k(5), 5)),        # 累積 4500 ≥ 3840
    (scene_k(7), ("full", FULL, 0)),                # 到了：這次整頁、累積歸零
    (scene_k(8), ("partial", rect_k(7), 1)),
]


class CleaningSequence(unittest.TestCase):
    """模擬節點和 C 節點對同一串 show 做出同樣的清殘影決定（累積面積、單次面積上限、快速整頁記進 log）。"""

    def test_the_area_budget_washes_in_both_nodes_and_the_wash_is_fast_when_the_board_says_so(self):
        spec = dict(BUDGET, clean_fast=True)

        async def go():
            async with SimRig(partial_max=9, spec=spec) as a:
                got_s = [brief(await a.cycle(s)) for s, _ in BUDGET_STEPS]
                plans = [(r["mode"], r["why"], r["fast"]) for r in a.node.display_provider().present_log]
            async with CRig(partial_max=9, spec=spec) as c:
                got_c = [brief(await c.cycle(s)) for s, _ in BUDGET_STEPS]
                tail = await c.log_lines()
            return got_s, got_c, plans, tail
        got_s, got_c, plans, tail = run(go())
        want = [w for _, w in BUDGET_STEPS]
        self.assertEqual(got_s, want)
        self.assertEqual(got_c, want)
        self.assertIn(("full", "budget", True), plans)
        self.assertEqual(plans.count(("full", "budget", True)), 1)
        self.assertTrue(any("why=budget" in t and t.endswith(" fast") for t in tail), tail)                 # C 節點的 log：整頁、原因 budget、fast

    def test_without_clean_fast_the_same_wash_is_a_normal_full_refresh(self):
        async def go():
            async with CRig(partial_max=9, spec=BUDGET) as c:
                for s, _ in BUDGET_STEPS:
                    await c.cycle(s)
                return await c.log_lines()
        tail = run(go())
        self.assertTrue(any("why=budget" in t and not t.endswith(" fast") for t in tail), tail)

    def test_a_big_change_stays_partial_when_the_area_limit_is_off(self):
        steps = [BIG, scene_k(1)]

        async def go():
            async with SimRig(partial_max=9, spec={"partial_area_pct": 100}) as a:
                got_s = [brief(await a.cycle(s)) for s in steps]
            async with CRig(partial_max=9, spec={"partial_area_pct": 100}) as c:
                got_c = [brief(await c.cycle(s)) for s in steps]
            return got_s, got_c
        got_s, got_c = run(go())
        want = [("full", FULL, 0), ("partial", FULL, 1)]            # BIG → scene_k(1)：幾乎整頁都變了，預設會整頁，這裡不限面積所以局部
        self.assertEqual(got_s, want)
        self.assertEqual(got_c, want)

    def test_a_page_older_than_full_after_s_is_washed_by_the_next_change_in_the_simulated_node(self):
        now = [1000.0]
        steps = [(scene_k(1), ("full", FULL, 0)), (scene_k(2), ("partial", rect_k(1), 1)), (scene_k(3), ("full", FULL, 0)), (scene_k(4), ("partial", rect_k(3), 1))]

        async def go():
            async with SimRig(partial_max=9, spec={"full_after_s": 1800}, clock=lambda: now[0]) as a:
                out = [brief(await a.cycle(steps[0][0])), brief(await a.cycle(steps[1][0]))]
                now[0] += 1800
                out.append(brief(await a.cycle(steps[2][0])))                  # 距離上一次整頁已經 1800 秒：下一次變動整頁
                out.append(brief(await a.cycle(steps[3][0])))                  # 洗過之後重新計時
                why = [r["why"] for r in a.node.display_provider().present_log]
            return out, why
        out, why = run(go())
        self.assertEqual(out, [w for _, w in steps])
        self.assertEqual(why, ["no_baseline", "partial", "aged", "partial"])

    def test_the_c_node_washes_a_page_older_than_full_after_s(self):
        async def go():
            async with CRig(partial_max=9, spec={"full_after_s": 1}) as c:
                out = [brief(await c.cycle(scene_k(1))), brief(await c.cycle(scene_k(2)))]
                await asyncio.sleep(1.2)                                       # 真的過 1 秒（C 節點用平台的單調時間）
                out.append(brief(await c.cycle(scene_k(3))))
                tail = await c.log_lines()
            return out, tail
        out, tail = run(go())
        self.assertEqual(out, [("full", FULL, 0), ("partial", rect_k(1), 1), ("full", FULL, 0)])
        self.assertTrue(any("why=aged" in t and not t.endswith(" fast") for t in tail), tail)


class DeferredCleaning(unittest.TestCase):
    """互動中不洗殘影（Metalio，2026-11-24）：使用者最近 quiet_after_ms 毫秒內碰過畫面，因為次數、累積面積、定時、沒變而要洗的那一次先改成局部（deferred）；
    等閒置夠久再由 node_core 補洗。沒給 quiet_after_ms（0）的板子與呼叫端完全照舊。"""

    def d(self, req="auto", base=True, changed=(100, 100, 20, 20), pmax=4, n=0, clean=False, **kw):
        return R.decide(req, base, changed, W, H, pmax, n, clean, **kw)

    def test_with_the_knob_off_nothing_changes_however_recent_the_input_was(self):
        for kw in (dict(n=CAP), dict(partial_budget_pct=100, area_acc=W * H), dict(full_after_s=1, since_full_s=5), dict(changed=NONE, n=1, clean=True)):
            with self.subTest(kw=kw):
                old = self.d(**kw)
                self.assertEqual(self.d(quiet_after_ms=0, since_input_ms=0, **kw), old)
                self.assertFalse(old["deferred"])

    def test_a_cap_wash_during_interaction_becomes_a_partial_refresh_of_the_changed_box(self):
        p = self.d(n=CAP, quiet_after_ms=2000, since_input_ms=100, clean_fast=True)
        self.assertEqual((p["mode"], p["rect"], p["partial_n"], p["why"], p["fast"], p["deferred"]), ("partial", (100, 100, 20, 20), CAP + 1, "partial", False, True))

    def test_the_budget_and_age_washes_are_deferred_too(self):
        screen = W * H
        b = self.d(partial_budget_pct=100, area_acc=screen, quiet_after_ms=2000, since_input_ms=1999)
        self.assertEqual((b["mode"], b["why"], b["deferred"]), ("partial", "partial", True))
        a = self.d(full_after_s=1800, since_full_s=9999, quiet_after_ms=2000, since_input_ms=0)
        self.assertEqual((a["mode"], a["why"], a["deferred"]), ("partial", "partial", True))

    def test_the_wash_after_a_partial_refresh_with_nothing_changed_is_deferred_to_a_skip(self):
        p = self.d(changed=NONE, n=1, clean=True, quiet_after_ms=2000, since_input_ms=10)
        self.assertEqual((p["mode"], p["partial_n"], p["deferred"]), ("skip", 1, True))

    def test_once_the_user_has_been_idle_long_enough_the_wash_runs_as_before(self):
        p = self.d(n=CAP, quiet_after_ms=2000, since_input_ms=2000, clean_fast=True)
        self.assertEqual((p["mode"], p["why"], p["fast"], p["deferred"]), ("full", "cap", True, False))
        self.assertEqual(self.d(n=CAP, quiet_after_ms=2000, since_input_ms=2000)["why"], "cap")

    def test_what_the_page_itself_needs_is_never_deferred(self):
        kw = dict(quiet_after_ms=2000, since_input_ms=0)
        self.assertEqual(self.d(req="full", **kw)["why"], "forced_full")                        # app 明確要求
        self.assertEqual(self.d(base=False, **kw)["why"], "no_baseline")                        # 不知道面板上是什麼
        self.assertEqual(self.d(pmax=0, **kw)["why"], "no_partial")                             # 板子不支援局部
        self.assertEqual(self.d(changed=(0, 0, W, H), **kw)["why"], "over_half")                # 整頁都變了、面板要求整頁
        self.assertEqual(self.d("partial", n=CAP, **kw)["why"], "forced_partial")
        self.assertFalse(self.d(req="full", **kw)["deferred"])

    def test_a_plain_partial_or_skip_is_not_marked_deferred(self):
        kw = dict(quiet_after_ms=2000, since_input_ms=0)
        self.assertFalse(self.d(**kw)["deferred"])
        self.assertFalse(self.d(changed=NONE, **kw)["deferred"])

    def test_idle_wait_says_how_long_until_the_owed_wash_may_run(self):
        self.assertEqual(R.idle_clean_wait(True, 2000, 0), 2000)
        self.assertEqual(R.idle_clean_wait(True, 2000, 1500), 500)
        self.assertEqual(R.idle_clean_wait(True, 2000, 2000), 0)
        self.assertEqual(R.idle_clean_wait(True, 2000, 99999), 0)
        self.assertEqual(R.idle_clean_wait(False, 2000, 0), -1)                                # 沒欠洗
        self.assertEqual(R.idle_clean_wait(True, 0, 0), -1)                                    # 板子或平台沒開這個功能


if __name__ == "__main__":
    unittest.main()
