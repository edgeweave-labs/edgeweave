"""電子紙的「沒變就不刷新」與局部刷新（firmware/node_core/node_refresh.c ＋ node_core.c 的 present_cycle；假裝置 tests/fake_device/node.py 同一份決策與記帳）。

決策與帳本本身的規則（純函式）在 tests/test_ghost_debt.py；這裡驗的是接起來之後：
- 差異外框（逐像素、打包的存檔格式）；
- 節點核心：沒變不刷新也不寫存檔、局部外框、局部刷新記殘影債、大更新搭便車整頁（why＝piggyback）、小更新碰到債高的格子才整頁（why＝debt）、
  refresh=full 洗白、refresh=partial 強制、債跨深睡與斷電保存、離線標記只驅動那一小塊；
- 假裝置（Python）和 Linux 版 C 節點對同一串 show 做出同樣的決定（模式、外框、這次之後全螢幕最大的債）；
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
from tests.fake_device import refresh as R
from tests.fake_device.node import FakeDevice
from tests.support import build, e1002_ghost_board
from tests.support_env import TOKEN
from tests.support_fw import FwNode

E1002 = "seeed-reterminal-e1002"
HOST_E1002 = "build/fw/edgeweave-node-host-e1002"
HOST_EPD = "build/fw/edgeweave-node-host"
HOST_LCD = "build/fw/edgeweave-node-host-349"
W, H = 800, 480
HARD, LOW = 200, 100                         # 測試用的殘影債門檻：scene_k 一次新增一個 30x30 的方塊，最多把一個格子記 256（≥ HARD、≥ LOW）；板子 toml 現在是 1／1（局部和整頁交替）並開了 partial_clean，這裡用副本／--ghost-hard／--ghost-low／--partial-clean 換掉、不洗白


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


# ---------------------------------------------------------------- 同一串 show 在假裝置與 C 節點上各跑一次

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
        self.node = FakeDevice(self.board(), "e1002", TOKEN, deep=True, **extra)
        self.first = True

    def __init__(self, ghost_hard=HARD, ghost_low=LOW, partial_clean=False, spec=None, clock=None, **kw):
        super().__init__(**kw)
        self.ghost_hard, self.ghost_low, self.partial_clean, self.spec, self.clock = ghost_hard, ghost_low, partial_clean, dict(spec or {}), clock

    def board(self):
        return e1002_ghost_board(self.ghost_hard, self.ghost_low, self.partial_clean, **self.spec) if self.ghost_hard else E1002      # None／0＝板子 toml 原樣（現在是 ghost_hard＝1、ghost_low＝1、partial_clean＝true）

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
    SPEC_FLAGS = {"partial_area_pct": "--partial-area-pct", "clean_fast": "--clean-fast"}

    def __init__(self, binary=HOST_E1002, state_dir=None, extra=(), ghost_hard=HARD, ghost_low=LOW, partial_clean=False, spec=None, **kw):
        super().__init__(**kw)
        self.binary, self.state_dir, self.extra = binary, state_dir, list(extra)
        if ghost_hard is not None:                       # None＝照板子 toml 宣告的（現在是 ghost_hard＝1、ghost_low＝1、partial_clean＝true）
            self.extra += ["--ghost-hard", str(ghost_hard), "--ghost-low", str(ghost_low), "--partial-clean", "1" if partial_clean else "0"]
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
    return (r["present"], tuple(r["rect"]), r["ghost_max"])


# 一串 show：(scene, refresh) → 期望 (模式, 外框, 這次之後全螢幕最大的債)。scene_k 每次新增一個互不重疊、也不共用格子的 30x30 方塊：
# 一個方塊在它蓋到的格子裡最多記 256（整格黑白互換），別的方塊碰不到那個格子；門檻 ghost_hard＝200、ghost_low＝100（不洗白）。
STEPS = [
    ((scene_k(1), None), ("full", FULL, 0)),                       # 第一張：沒有舊畫面可比
    ((scene_k(1), None), ("skip", NONE, 0)),                       # 一模一樣：不刷新
    ((scene_k(2), None), ("partial", rect_k(1), 256)),             # 加一個方塊：只刷那一塊，記債
    ((scene_k(3), None), ("partial", rect_k(2), 256)),             # 別的格子：債不累加
    ((scene_k(3), None), ("skip", NONE, 256)),                     # 沒變：債不變
    ((scene_k(4), None), ("partial", rect_k(3), 256)),
    ((scene_k(5), None), ("partial", rect_k(4), 256)),             # 沒有「連續幾次」的上限：只要碰到的格子沒債就一直局部
    ((scene_k(4), None), ("full", FULL, 0)),                       # 把第 5 個方塊拿掉：碰到的格子債 256 ≥ 200，整頁（why＝debt）、債歸零
    ((scene_k(5), None), ("partial", rect_k(4), 256)),
    ((scene_k(5), "full"), ("full", FULL, 0)),                     # full：沒變也整頁（夜間洗白），債歸零
    ((scene_k(6), None), ("partial", rect_k(5), 256)),
    ((BIG, None), ("full", FULL, 0)),                              # 改變面積超過一半（這塊板子的 partial_area_pct 是預設 50）
    ((scene_k(1), "partial"), ("partial", FULL, 256)),             # 強制局部：BIG → scene_k(1) 的外框幾乎整頁（下面用真的差異算），仍然局部、不看債
    ((scene_k(1), "partial"), ("skip", NONE, 256)),                # 強制局部但沒變：沒東西可畫
]


async def play(rig, steps):
    out = []
    for (scene, refresh), _ in steps:
        out.append(brief(await rig.cycle(scene, refresh)))
    return out


def bbox_of(a, b):
    n, box = R.diff(a, b, W, H)
    return box


def box_between(scene_a, scene_b):
    """兩張場景畫出來的畫面差在哪（外框）：用真的差異算，免得把期望寫死成錯的數字。"""
    from scene.binding import lib
    spec = {"width": W, "height": H, "palette": ["white", "black", "red", "yellow", "green", "blue"], "font_tiers": ["small"],
            "max_elements": 120, "max_mask_bytes": 48000}
    _, a = lib().render(spec, scene_a)
    _, b = lib().render(spec, scene_b)
    return bbox_of(a, b)


class Sequence(unittest.TestCase):
    def fixed_steps(self):
        steps = list(STEPS)
        steps[12] = (steps[12][0], ("partial", box_between(BIG, scene_k(1)), 256))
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
            self.assertEqual(sum(1 for t in tail if t.startswith("epd skip unchanged")), 1, tail)
            self.assertTrue(any(t == "epd plan mode=partial why=partial rect=%d,%d,%d,%d area=0%% debt=0" % rect_k(2) for t in tail), tail)    # 決策當下全螢幕沒有債
        run(go())

    def test_every_refresh_logs_the_mode_the_reason_the_changed_area_and_the_debt(self):
        """裝置 log 要能拿來調門檻：每一次都寫 mode、why、外框、改變面積佔整頁幾％、決策當下全螢幕最大的債。"""
        async def go():
            async with CRig(spec={"partial_area_pct": 100, "clean_fast": True}) as rig:
                for s in (scene_k(1), scene_k(2), BIG, scene_k(1)):
                    await rig.cycle(s)
                return await rig.log_lines()
        tail = [t for t in run(go()) if t.startswith("epd plan")]
        bx, by, bw, bh = box_between(BIG, scene_k(1))
        self.assertEqual(tail, ["epd plan mode=full why=no_baseline rect=0,0,800,480 area=0% debt=0",
                                "epd plan mode=partial why=partial rect=%d,%d,%d,%d area=0%% debt=0" % rect_k(1),
                                "epd plan mode=full why=piggyback rect=0,0,800,480 area=100% debt=256 fast",
                                "epd plan mode=partial why=partial rect=%d,%d,%d,%d area=%d%% debt=0" % (bx, by, bw, bh, 100 * bw * bh // (W * H))])

    def test_after_a_failed_refresh_the_panel_is_not_trusted_so_the_next_one_is_a_full_refresh_not_a_skip(self):
        """面板刷新失敗（SPI、BUSY 逾時…）：面板上是什麼不確定，存檔已經是新畫面。下一次就算畫面和存檔一模一樣也要整頁，不能跳過；整頁成功後才恢復比對。"""
        async def go():
            async with CRig(extra=["--fail-present", "3"]) as rig:                 # 第 3 次交給面板的刷新失敗
                out = [brief(await rig.cycle(scene_k(1))),                         # 整頁
                       brief(await rig.cycle(scene_k(2))),                         # 局部，債 256
                       brief(await rig.cycle(scene_k(3))),                         # 局部，但這次失敗（債照記）
                       brief(await rig.cycle(scene_k(3))),                         # 和存檔一樣，可是不可信：整頁（成功）、債歸零
                       brief(await rig.cycle(scene_k(3))),                         # 現在可信了：跳過
                       brief(await rig.cycle(scene_k(4)))]
                return out
        got = run(go())
        self.assertEqual([g[0] for g in got], ["full", "partial", "partial", "full", "skip", "partial"])
        self.assertEqual([g[2] for g in got], [0, 256, 256, 0, 0, 256])

    def test_without_a_stored_picture_there_is_nothing_to_compare_so_every_show_is_a_full_refresh(self):
        async def go():
            async with CRig(extra=["--no-fb-store"]) as rig:
                return [brief(await rig.cycle(scene_k(1))), brief(await rig.cycle(scene_k(1))), brief(await rig.cycle(scene_k(2)))]
        self.assertEqual([g[0] for g in run(go())], ["full", "full", "full"])


# 板子的殘影債設定同上（ghost_hard＝200、ghost_low＝100），加上 partial_area_pct＝100（不因為面積整頁）與 clean_fast：大更新搭便車整頁用快速整頁。
PIGGY = {"partial_area_pct": 100, "clean_fast": True}


def piggy_steps():
    big_to_one = box_between(BIG, scene_k(1))
    return [
        (scene_k(1), ("full", FULL, 0)),
        (scene_k(2), ("partial", rect_k(1), 256)),                 # 一個小更新留下債
        (BIG, ("full", FULL, 0)),                                  # 大更新（外框遠超過 40％）而且螢幕上有債 ≥ 100：搭便車整頁，債歸零
        (scene_k(1), ("partial", big_to_one, 256)),                # 大更新但沒有債：局部（不閃），整片都記了債
        (scene_k(2), ("full", FULL, 0)),                           # 小更新碰到債 256 ≥ 200 的格子：整頁（why＝debt），債歸零
        (scene_k(1), ("partial", rect_k(1), 256)),
    ]


class Piggyback(unittest.TestCase):
    """清殘影搭真正的更新：大更新搭便車整頁、小更新碰到債高的格子才整頁，沒有獨立的清殘影刷新。假裝置和 C 節點同樣的決定，原因與 fast 記進 log。"""

    def test_both_nodes_piggyback_a_large_update_and_only_wash_a_small_one_when_its_own_tiles_are_dirty(self):
        steps = piggy_steps()

        async def go():
            async with SimRig(spec=PIGGY) as a:
                got_s = [brief(await a.cycle(s)) for s, _ in steps]
                plans = [(r["mode"], r["why"], r["fast"]) for r in a.node.display_provider().present_log]
            async with CRig(spec=PIGGY) as c:
                got_c = [brief(await c.cycle(s)) for s, _ in steps]
                tail = await c.log_lines()
            return got_s, got_c, plans, tail
        got_s, got_c, plans, tail = run(go())
        want = [w for _, w in steps]
        self.assertEqual(got_s, want)
        self.assertEqual(got_c, want)
        self.assertEqual([p for p in plans if p[0] == "full"], [("full", "no_baseline", False), ("full", "piggyback", True), ("full", "debt", True)])
        self.assertTrue(any("why=piggyback" in t and t.endswith(" fast") for t in tail), tail)
        self.assertTrue(any("why=debt" in t and t.endswith(" fast") for t in tail), tail)

    def test_without_clean_fast_the_same_washes_are_normal_full_refreshes(self):
        steps = piggy_steps()

        async def go():
            async with CRig(spec={"partial_area_pct": 100}) as c:
                got = [brief(await c.cycle(s)) for s, _ in steps]
                return got, await c.log_lines()
        got, tail = run(go())
        self.assertEqual(got, [w for _, w in steps])
        washes = [t for t in tail if "why=piggyback" in t or "why=debt" in t]
        self.assertEqual(len(washes), 2, tail)
        self.assertFalse(any(t.endswith(" fast") for t in washes), washes)

    def test_a_large_update_does_not_wash_while_the_debt_is_under_the_low_threshold(self):
        """低門檻 300 比一個格子最多的債（一次 256）高：小更新留下的債還不夠，大更新照樣局部。"""
        steps = [scene_k(1), scene_k(2), BIG]
        big_box = box_between(scene_k(2), BIG)

        async def go():
            async with SimRig(ghost_low=300, ghost_hard=1000, spec=PIGGY) as a:
                got_s = [brief(await a.cycle(s)) for s in steps]
            async with CRig(ghost_low=300, ghost_hard=1000, spec=PIGGY) as c:
                got_c = [brief(await c.cycle(s)) for s in steps]
            return got_s, got_c
        got_s, got_c = run(go())
        want = [("full", FULL, 0), ("partial", rect_k(1), 256), ("partial", big_box, 256)]
        self.assertEqual(got_s, want)
        self.assertEqual(got_c, want)

    def test_a_big_change_stays_partial_when_the_area_limit_is_off_and_there_is_no_debt(self):
        steps = [BIG, scene_k(1)]

        async def go():
            async with SimRig(spec={"partial_area_pct": 100}) as a:
                got_s = [brief(await a.cycle(s)) for s in steps]
            async with CRig(spec={"partial_area_pct": 100}) as c:
                got_c = [brief(await c.cycle(s)) for s in steps]
            return got_s, got_c
        got_s, got_c = run(go())
        want = [("full", FULL, 0), ("partial", box_between(BIG, scene_k(1)), 256)]       # 沒有債：不閃
        self.assertEqual(got_s, want)
        self.assertEqual(got_c, want)


class DebtSurvivesPowerLoss(unittest.TestCase):
    """殘影債跟著面板上的畫面存在同一筆存檔（store "fb"：打包的畫面後面接帳本，每格 2 bytes）：斷電（行程重開、面板內容還在存檔）之後債還在。"""
    PACKED = 800 * 480 * 4 // 8                  # E1002 的調色盤 6 色＝4 bpp
    LEDGER = 50 * 30 * 2

    def test_the_debt_is_still_there_after_a_restart(self):
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="edgeweave-epd-", dir="/var/tmp")

        async def go():
            async with CRig(state_dir=d) as rig:
                await rig.cycle(scene_k(1))
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("partial", rect_k(1), 256))
            self.assertEqual(os.path.getsize(os.path.join(d, "fb")), self.PACKED + self.LEDGER)
            async with CRig(state_dir=d) as rig:                              # 新的行程、同一個 state 目錄
                self.assertEqual(brief(await rig.cycle(scene_k(1))), ("full", FULL, 0))        # 同一塊格子的債還記得：整頁
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("partial", rect_k(1), 256))
        try:
            run(go())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_wash_that_changes_nothing_but_the_ledger_is_saved_too(self):
        """沒有新場景的整頁（洗白）：畫面沒變、債歸零；重開之後債不會又冒出來。"""
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="edgeweave-epd-", dir="/var/tmp")

        async def go():
            async with CRig(state_dir=d, ghost_hard=None) as rig:             # 板子 toml 原樣：partial_clean
                await rig.cycle(scene_k(1))
                await rig.cycle(scene_k(2))
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("full", FULL, 0))        # 洗白
            async with CRig(state_dir=d, ghost_hard=None) as rig:
                self.assertEqual(brief(await rig.cycle(scene_k(2)))[0], "skip")                # 債已經歸零：不再洗
        try:
            run(go())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_picture_without_a_ledger_is_assumed_dirty_once_and_then_the_ledger_starts_from_zero(self):
        """舊韌體升上來：存檔只有畫面、沒有帳本。不知道面板上有多少殘影，當作債很高：第一次更新整頁，之後從頭記。"""
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="edgeweave-epd-", dir="/var/tmp")

        async def go():
            async with CRig(state_dir=d) as rig:
                await rig.cycle(scene_k(1))
            with open(os.path.join(d, "fb"), "r+b") as f:
                f.truncate(self.PACKED)                                       # 舊韌體存的：只有打包的畫面
            async with CRig(state_dir=d) as rig:
                self.assertEqual(brief(await rig.cycle(scene_k(2)))[:2], ("full", FULL))
                self.assertEqual(brief(await rig.cycle(scene_k(3))), ("partial", rect_k(2), 256))
        try:
            run(go())
        finally:
            shutil.rmtree(d, ignore_errors=True)


# E1002 現在照板子 toml 的宣告（2026-11-23：局部和整頁交替；ghost_hard＝1、ghost_low＝1、partial_clean＝true）。
# 每次醒來一輪：(場景, refresh, 期望 (模式, 外框, 這次之後全螢幕最大的債))。
ALT_STEPS = [
    (scene_k(1), None, ("full", FULL, 0)),                         # 第一張：沒有舊畫面可比
    (scene_k(1), None, ("skip", NONE, 0)),                         # 一模一樣、沒有債：跳過
    (scene_k(2), None, ("partial", rect_k(1), 256)),               # 第一次變動：局部
    (scene_k(2), None, ("full", FULL, 0)),                         # 局部之後的下一次醒來，內容沒變、債 ≥ ghost_low：整頁洗白（why＝clean）、債歸零
    (scene_k(2), None, ("skip", NONE, 0)),                         # 再下一次沒變：跳過
    (scene_k(3), None, ("partial", rect_k(2), 256)),               # 又變動：局部
    (scene_k(2), None, ("full", FULL, 0)),                         # 把剛畫的方塊拿掉：碰到的格子有債（≥ ghost_hard＝1），整頁
    (scene_k(3), None, ("partial", rect_k(2), 256)),
    (scene_k(3), "full", ("full", FULL, 0)),                       # full：照舊（夜間洗白）
    (scene_k(4), "partial", ("partial", rect_k(3), 256)),          # 強制局部：照舊不看債
    (scene_k(4), "partial", ("full", FULL, 0)),                    # 強制局部但沒變：有債，所以先洗白
]

# 同一塊板子關掉 partial_clean：局部之後沒變仍然跳過，債留著，下一次碰到那一格的變動才整頁。
NOCLEAN_STEPS = [
    (scene_k(1), None, ("full", FULL, 0)),
    (scene_k(2), None, ("partial", rect_k(1), 256)),
    (scene_k(2), None, ("skip", NONE, 256)),                       # 沒開 partial_clean：沒變就跳過
    (scene_k(2), None, ("skip", NONE, 256)),
    (scene_k(3), None, ("partial", rect_k(2), 256)),               # 別的格子：沒有債，局部
    (scene_k(1), None, ("full", FULL, 0)),                         # 拿掉方塊 1，碰到有債的格子：整頁（它的外框是兩個方塊的聯集，碰到的格子都算）
]


class AlternatePartialAndFull(unittest.TestCase):
    def test_the_board_as_declared_alternates_partial_and_full_on_the_same_tiles_and_washes_once_after_a_partial_one(self):
        async def go():
            async with CRig(ghost_hard=None) as c:
                got_c = [brief(await c.cycle(s, r)) for s, r, _ in ALT_STEPS]
            async with SimRig(ghost_hard=None) as a:                          # 板子 toml 原樣（ghost_hard＝1、ghost_low＝1、partial_clean＝true）
                got_s = [brief(await a.cycle(s, r)) for s, r, _ in ALT_STEPS]
            return got_c, got_s
        got_c, got_s = run(go())
        want = [w for _, _, w in ALT_STEPS]
        self.assertEqual(got_c, want)
        self.assertEqual(got_s, want)

    def test_without_partial_clean_an_unchanged_picture_after_a_partial_one_is_still_skipped(self):
        async def go():
            async with CRig(ghost_hard=1, ghost_low=1, partial_clean=False) as c:
                got_c = [brief(await c.cycle(s, r)) for s, r, _ in NOCLEAN_STEPS]
            async with SimRig(ghost_hard=1, ghost_low=1, partial_clean=False) as a:
                got_s = [brief(await a.cycle(s, r)) for s, r, _ in NOCLEAN_STEPS]
            return got_c, got_s
        got_c, got_s = run(go())
        want = [w for _, _, w in NOCLEAN_STEPS]
        self.assertEqual(got_c, want)
        self.assertEqual(got_s, want)

    def test_the_wash_is_logged_as_clean(self):
        async def go():
            async with CRig(ghost_hard=None) as rig:
                await rig.cycle(scene_k(1))
                await rig.cycle(scene_k(2))
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("full", FULL, 0))
                return await rig.log_lines()
        tail = run(go())
        self.assertTrue(any(t.startswith("epd plan mode=full why=clean rect=0,0,800,480 area=0% debt=256") for t in tail), tail)

    def test_the_wash_also_happens_when_the_app_only_answers_with_a_hint_and_shows_nothing(self):
        """這一輪 app 沒有 show（只回 hint）也算「醒來」：上一次是局部、有債，就整頁洗一次；洗完之後再只回 hint 就不動面板。"""
        async def go():
            async with CRig(ghost_hard=None) as c:
                await c.cycle(scene_k(1))
                await c.cycle(scene_k(2))                                       # 局部，債 256
                got_c = [brief(await c.cycle(hint=True)), brief(await c.cycle(hint=True))]
            async with SimRig(ghost_hard=None) as a:
                await a.cycle(scene_k(1))
                await a.cycle(scene_k(2))
                got_s = [brief(await a.cycle(hint=True)), brief(await a.cycle(hint=True))]
            return got_c, got_s
        got_c, got_s = run(go())
        self.assertEqual(got_c, [("full", FULL, 0), ("none", NONE, 0)])
        self.assertEqual(got_s, [("full", FULL, 0), ("none", NONE, 0)])

    def test_a_cycle_nobody_answers_never_washes(self):
        async def go():
            async with CRig(ghost_hard=None) as c:
                await c.cycle(scene_k(1))
                await c.cycle(scene_k(2))
                r = await c.cycle()                                              # 沒人理：不動面板，債留著
                return brief(r), r["presented"]
        self.assertEqual(run(go()), (("none", NONE, 0), 0))

    def test_the_debt_and_the_wash_survive_a_power_loss(self):
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="edgeweave-epd-", dir="/var/tmp")

        async def go():
            async with CRig(state_dir=d, ghost_hard=None) as rig:
                await rig.cycle(scene_k(1))
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("partial", rect_k(1), 256))
            async with CRig(state_dir=d, ghost_hard=None) as rig:              # 斷電重開：債在 NVS
                self.assertEqual(brief(await rig.cycle(scene_k(2))), ("full", FULL, 0))
                self.assertEqual(brief(await rig.cycle(scene_k(2)))[0], "skip")
        try:
            run(go())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_a_skipped_picture_is_neither_redrawn_nor_saved_again(self):
        async def go():
            async with CRig() as rig:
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
        self.assertEqual([g[0] for g in got], ["full", "skip", "full"])             # 小變動也整頁：這塊沒宣告 ghost_hard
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
    """連續連不上 3 次才畫離線標記：畫面沒變，只驅動右上角 10×10 那一小塊（沒有舊畫面可比，那一塊每個像素都記債）；回來之後（畫面沒變）再驅動同一塊把它擦掉。"""

    async def scenario(self, rig):
        out = [brief(await rig.cycle(scene_k(2)))]                       # 有舊畫面了（整頁）
        await rig.stop_hub()
        for _ in range(3):
            out.append(brief(await rig.fail_cycle()))                    # 前兩次什麼都不畫，第三次畫標記
        await rig.restart_hub()
        out.append(brief(await rig.cycle(scene_k(2))))                   # 回來了、畫面沒變：把標記擦掉（局部）
        out.append(brief(await rig.cycle(scene_k(3))))                   # 之後一切照常
        return out

    # 標記那一塊（10x10＝100 個像素，在同一個格子裡）畫上去記 100 的債、擦掉又記 100；之後的 scene_k(3) 碰的是別的格子（債 0），仍是局部
    WANT = [("full", FULL, 0), ("none", NONE, 0), ("none", NONE, 0), ("partial", (W - 12, 2, 10, 10), 100),
            ("partial", (W - 12, 2, 10, 10), 200), ("partial", rect_k(2), 256)]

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


def _e1002_old_spec():
    """E1002 板子描述改成舊世代宣告（partial_max＝1、去掉 ghost_*），即已出貨舊韌體實際宣告的規格。"""
    from plugins.library import load_board
    spec = next(c.get("spec", {}) for c in load_board(E1002)["capability"] if c["kind"] == "display.scene")
    old = {k: v for k, v in spec.items() if k not in ("ghost_hard", "ghost_low")}
    old["partial_max"] = 1
    return old


class CountRig(SimRig):
    """假裝置的螢幕規格來自裝置宣告（display_specs），不是板子描述。"""

    def __init__(self, display_spec, **kw):
        super().__init__(**kw)
        self._display_spec = display_spec

    async def open(self):
        self.node = FakeDevice(E1002, "e1002", TOKEN, deep=True, display_specs=[self._display_spec])
        self.first = True


class CountGenerationTests(unittest.TestCase):
    """count 世代（舊韌體 partial_max 連續次數制）：裝置宣告舊規格時，模擬照舊制的次數規則決策，
    與 ghost 世代同一串 show 的結果不同——刷新的世代與門檻會真的改變結果，不能只看「支不支援局部」就放行。"""

    def modes(self, rig):
        log = [r for r in rig.node.display_provider().present_log if not r["marker"]]
        return [(r["mode"], r["why"]) for r in log]

    def test_count_scheme_follows_partial_n_not_ghost_debt(self):
        async def go():
            async with CountRig(_e1002_old_spec(), hub_port=free_port()) as rig:
                for k in range(4):
                    await rig.cycle(scene_k(k))
                self.assertEqual(self.modes(rig), [("full", "no_baseline"), ("partial", "partial"),
                                                   ("full", "cap"), ("partial", "partial")])
                log = [r for r in rig.node.display_provider().present_log if not r["marker"]]
                self.assertEqual([r["partial_n"] for r in log], [0, 1, 0, 1])
        run(go())

    def test_same_shows_under_the_ghost_scheme_decide_differently(self):
        from plugins.library import load_board
        ghost_spec = next(c.get("spec", {}) for c in load_board(E1002)["capability"] if c["kind"] == "display.scene")
        async def go():
            async with CountRig(ghost_spec, hub_port=free_port()) as rig:
                for k in range(4):
                    await rig.cycle(scene_k(k))
                self.assertEqual(self.modes(rig), [("full", "no_baseline"), ("partial", "partial"),
                                                   ("partial", "partial"), ("partial", "partial")])
        run(go())

    def test_mixed_generation_spec_is_refused(self):
        mixed = {**_e1002_old_spec(), "ghost_hard": 1}
        with self.assertRaises(ValueError):
            FakeDevice(E1002, "e1002", TOKEN, display_specs=[mixed])


if __name__ == "__main__":
    unittest.main()
