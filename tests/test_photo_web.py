"""photo.library 的網路來源（Wikimedia Commons）：選圖與過濾、暫存只留兩張、斷網退回本機、設定預設是 local、UA 不含個人資訊、
授權記錄。網路請求一律用假的（tests/support_photoweb.FakeCommons，或換掉 urllib 的 opener）；這個檔案不打外網。"""
import asyncio
import io
import json
import os
import random
import shutil
import socket
import tempfile
import tomllib
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from PIL import Image

from sim import photoscore, photos as photos_mod, photoweb, photoweb_source
from tests.support import ROOT
from tests.support_aiq import AiqEnv
from tests.support_photos import gradient, landscape
from tests.support_photoweb import FakeCommons, flat, good, landscape_commons

PAL6 = ["white", "black", "red", "yellow", "green", "blue"]
PANEL = {"white": "#f5f5f0", "black": "#000000", "red": "#c4323a", "yellow": "#e6c828", "green": "#3c8c4b", "blue": "#2855b4"}
CATS = photoweb.DEFAULT_CATEGORIES


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-photoweb-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cache = self.tmp / "cache"
        self.local = self.tmp / "local"
        self.local.mkdir()
        gradient(80, 60).save(self.local / "home.png")

    def source(self, fc, **kw):
        kw.setdefault("rng", random.Random(1))
        kw.setdefault("background", False)
        return photoweb_source.WebPhotoSource(photoweb.CommonsProvider(fc, rng=random.Random(2)), self.cache, **kw)

    def images(self):
        """暫存目錄頂層的圖檔（不含候選清單與授權記錄）。"""
        return sorted(p.name for p in self.cache.iterdir() if p.is_file() and p.suffix in (".jpg", ".png", ".webp", ".part", ".img")) \
            if self.cache.exists() else []


class ProviderTests(unittest.TestCase):
    def test_only_wide_enough_bitmaps_with_a_license_are_usable_and_the_closest_to_five_by_three_comes_first(self):
        fc = FakeCommons()
        fc.add("ok-wide.jpg", 4000, 2400)                       # 5:3
        fc.add("ok-16x9.png", 3840, 2160, mime="image/png")
        fc.add("ok-4x3.webp", 4000, 3000, mime="image/webp")
        fc.add("logo.svg", 5000, 3000, mime="image/svg+xml")
        fc.add("anim.gif", 5000, 3000, mime="image/gif")
        fc.add("scan.tiff", 5000, 3000, mime="image/tiff")
        fc.add("small.jpg", 1200, 720)
        fc.add("portrait.jpg", 2000, 3000)
        fc.add("square.jpg", 3000, 3000)
        fc.add("pano.jpg", 9000, 2000)
        fc.add("nolicense.jpg", 4000, 2400, license="")
        p = photoweb.CommonsProvider(fc)
        got = p.describe(list(fc.files))
        self.assertEqual(len(got), 11)
        ok = sorted((c for c in got if p.usable(c)), key=p.rank)
        self.assertEqual([c.id for c in ok], ["File:ok-wide.jpg", "File:ok-16x9.png", "File:ok-4x3.webp"])

    def test_describe_asks_for_a_1600_wide_thumbnail_not_the_original_and_cleans_the_author_html(self):
        fc = FakeCommons()
        fc.add("a.jpg", author='<a href="//commons.wikimedia.org/wiki/User:Foo" title="User:Foo">Foo &amp; Bar</a>')
        c = photoweb.CommonsProvider(fc).describe(["File:a.jpg"])[0]
        req = [r[1] for r in fc.requests if r[0] == "json"][0]
        self.assertEqual(req["iiurlwidth"], "1600")
        self.assertIn("extmetadata", req["iiprop"])
        self.assertEqual((c.author, c.license), ("Foo & Bar", "CC BY-SA 4.0"))
        self.assertIn("thumb", c.thumb_url)                         # 縮圖網址，不是原圖
        self.assertTrue(c.page_url.startswith("https://commons.wikimedia.org/wiki/"))

    def test_default_candidates_are_the_two_landscape_categories_with_bounded_subcategory_depth(self):
        fc = FakeCommons()
        for c in CATS:
            fc.category(c, subcats=["Category:sub-%s-%d" % (c[9:12], i) for i in range(30)])
        for name, cat in list(fc.categories.items()):
            for s in cat["subcats"]:
                fc.category(s, subcats=["Category:deep-" + s])               # 孫分類：深度上限要擋住
        fc.add("top.jpg", cats=[CATS[0]])
        for name in [s for c in CATS for s in fc.categories[c]["subcats"]][:5]:
            fc.add("in-%s.jpg" % name[-6:], cats=[name])
        titles = photoweb.CommonsProvider(fc, rng=random.Random(3)).list_titles("")
        asked = [r[1]["cmtitle"] for r in fc.requests]
        self.assertEqual(asked[:2], list(CATS))
        self.assertFalse([a for a in asked if a.startswith("Category:deep-")], "不該走到孫分類（深度上限 1）")
        self.assertLessEqual(len(asked), photoweb.MAX_CATEGORIES)
        self.assertLessEqual(len(asked), photoweb.MAX_LIST_REQUESTS)
        self.assertIn("File:top.jpg", titles)
        self.assertTrue(all(r[1]["cmtype"] == "file|subcat" and r[1]["cmlimit"] == "500" for r in fc.requests))

    def test_keyword_search_uses_list_search_in_the_file_namespace_limited_to_each_default_category(self):
        fc = landscape_commons(8)
        titles = photoweb.CommonsProvider(fc).list_titles("sea")
        reqs = [r[1] for r in fc.requests]
        self.assertEqual(len(reqs), 2)                                      # 每個預設分類各一次
        for r, cat in zip(reqs, CATS):
            self.assertEqual((r["list"], r["srnamespace"]), ("search", "6"))
            self.assertIn('incategory:"%s"' % cat[9:].replace("_", " "), r["srsearch"])
            self.assertTrue(r["srsearch"].startswith("sea "))
            self.assertIn("filetype:bitmap", r["srsearch"])
        self.assertTrue(titles)
        self.assertTrue(all(fc.files[t]["tags"].startswith("sea") for t in titles))     # 只有帶 sea 的

    def test_a_search_with_no_hits_is_an_error_not_an_empty_success(self):
        with self.assertRaises(photoweb.WebPhotoError):
            photoweb.CommonsProvider(landscape_commons(4)).list_titles("zebra")

    def test_quotes_in_the_search_text_are_refused(self):
        with self.assertRaises(photoweb.WebPhotoError):
            photoweb.CommonsProvider(landscape_commons(2)).list_titles('sea" OR "x')


class SourceTests(TmpCase):
    def test_a_low_scoring_photo_is_swapped_for_another_and_the_bad_one_is_deleted(self):
        fc = FakeCommons()
        fc.category(CATS[0])
        fc.add("grey.jpg", data=flat(), cats=[CATS[0]])
        fc.add("nice.jpg", data=good(), cats=[CATS[0]])
        src = self.source(fc, rng=random.Random(0))
        src.provider.rank = lambda c: 0 if "grey" in c.id else 1            # 先抓灰的，逼它換
        r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertEqual(r["name"], "nice.jpg")
        self.assertGreaterEqual(r["score"], photoscore.THRESHOLD)
        self.assertEqual(fc.count("bytes"), 2 + 1)                          # 灰的下載了、被換掉；加預先抓下一張的 1 次
        self.assertNotIn("best.jpg", self.images())

    def test_when_every_try_scores_low_it_stops_at_the_limit_and_uses_the_best_one(self):
        fc = FakeCommons()
        fc.category(CATS[0])
        for i in range(8):
            fc.add("grey%d.jpg" % i, data=flat(), cats=[CATS[0]])
        src = self.source(fc, max_tries=3)
        r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertTrue(r["ok"])
        self.assertLess(r["score"], photoscore.THRESHOLD)
        self.assertEqual(fc.count("bytes"), 3 + 1)                          # 3 次嘗試＋預先抓的下一張，不會無限換
        self.assertLessEqual(len(self.images()), 2)

    def test_the_temp_dir_keeps_only_the_current_photo_and_the_prefetched_next_one(self):
        fc = landscape_commons(8)
        src = self.source(fc)
        seen = []
        for _ in range(6):
            r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
            seen.append(r["name"])
            self.assertEqual(self.images(), ["current.jpg", "next.jpg"])
            self.assertEqual(len([p for p in self.cache.rglob("*") if p.suffix in (".jpg", ".png", ".webp")]), 2)
        self.assertGreater(len(set(seen)), 2)
        cur = (self.cache / "current.jpg").read_bytes()
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertNotEqual((self.cache / "current.jpg").read_bytes(), cur)  # 舊的被換掉，不是累積

    def test_a_restart_sweeps_the_leftovers_of_the_previous_process(self):
        src = self.source(landscape_commons(6))
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        (self.cache / "best.png").write_bytes(b"x")
        (self.cache / "next.webp.part").write_bytes(b"x")
        self.assertEqual(len(self.images()), 4)
        self.source(landscape_commons(6))                                    # 新行程
        self.assertEqual(self.images(), [])
        self.assertTrue((self.cache / "credits.jsonl").exists())             # 授權記錄與候選清單不動
        self.assertTrue((self.cache / "candidates").is_dir())

    def test_the_next_photo_is_prefetched_so_a_swap_costs_no_download_and_a_round_costs_at_most_three_requests(self):
        fc = landscape_commons(8)
        src = self.source(fc)
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")                 # 第一次：沒有預先抓好的
        before = fc.count()
        r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        used = fc.count() - before                                          # 這一次換圖（含替下一張預先抓）
        self.assertTrue(r["ok"])
        self.assertLessEqual(used, 3)
        self.assertEqual(fc.count("bytes"), 3)                              # 第一次 2 張（目前＋預先抓的），這一次再補 1 張下一張

    def test_prefetch_runs_in_the_background_and_the_next_call_uses_it(self):
        fc = landscape_commons(8)
        src = self.source(fc, background=True)
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        src.wait()
        self.assertEqual(self.images(), ["current.jpg", "next.jpg"])
        n = fc.count()
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")                 # 直接用預先抓好的，不用等下載
        src.wait()
        self.assertLessEqual(fc.count() - n, 3)

    def test_the_candidate_list_is_cached_for_a_day_and_refreshed_after(self):
        fc = landscape_commons(8)
        t = [1000.0]
        src = self.source(fc, clock=lambda: t[0])
        lists = lambda: len([r for r in fc.requests if r[0] == "json" and r[1].get("list")])
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        first = lists()
        self.assertGreater(first, 0)
        for _ in range(3):
            src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertEqual(lists(), first)                                    # 一天內不重整理清單
        t[0] += 24 * 3600 + 1
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertGreater(lists(), first)
        # 重新建立來源（重啟）也讀得到快取
        again = self.source(fc, clock=lambda: t[0])
        n = lists()
        again.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertEqual(lists(), n)

    def test_a_failed_refresh_keeps_using_the_stale_candidate_list(self):
        fc = landscape_commons(8)
        t = [1000.0]
        src = self.source(fc, clock=lambda: t[0])
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        t[0] += 3 * 24 * 3600
        real = fc.get_json
        fc.get_json = lambda url, params: (_ for _ in ()).throw(photoweb.WebPhotoError("斷了")) if params.get("list") else real(url, params)
        self.assertTrue(src.next(800, 480, PAL6, PANEL, "cover", "fs", "")["ok"])

    def test_a_different_query_does_not_reuse_the_prefetched_photo_of_the_old_one(self):
        fc = landscape_commons(10)
        src = self.source(fc)
        src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "snow")
        self.assertIn("snow", fc.files["File:" + r["name"]]["tags"])
        self.assertLessEqual(len(self.images()), 2)

    def test_the_result_is_an_image_of_the_requested_crop_size_for_a_half_screen_layout(self):
        src = self.source(landscape_commons(6))
        r = src.next(480, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertEqual((r["w"], r["h"], r["bpp"]), (480, 480, 4))
        self.assertEqual(len(r["bits"]), ((480 * 4 + 7) // 8) * 480)

    def test_author_license_and_page_url_are_returned_and_logged_for_lookup(self):
        fc = FakeCommons()
        fc.category(CATS[0])
        fc.add("Lake.jpg", author="<a href='x'>Jane Doe</a>", license="CC BY 4.0", cats=[CATS[0]])
        src = self.source(fc)
        r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertIn("Jane Doe", r["credit"])
        self.assertIn("CC BY 4.0", r["credit"])
        self.assertIn("https://commons.wikimedia.org/wiki/File", r["credit"])
        line = json.loads((self.cache / "credits.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((line["author"], line["license"], line["title"]), ("Jane Doe", "CC BY 4.0", "File:Lake.jpg"))
        self.assertTrue(line["page"].startswith("https://commons.wikimedia.org/wiki/"))

    def test_the_credits_log_stays_short(self):
        src = self.source(landscape_commons(4))
        for _ in range(photoweb_source.CREDITS_KEEP + 5):
            src._record(photoweb.Candidate("File:x.jpg", 1, 1, "image/jpeg", "u", "p", "a", "l"), 1.0, "")
        self.assertEqual(len((self.cache / "credits.jsonl").read_text(encoding="utf-8").splitlines()), photoweb_source.CREDITS_KEEP)

    def test_a_broken_download_is_skipped_not_fatal(self):
        fc = FakeCommons()
        fc.category(CATS[0])
        fc.add("broken.jpg", data=b"not an image", cats=[CATS[0]])
        fc.add("fine.jpg", cats=[CATS[0]])
        src = self.source(fc, rng=random.Random(0))
        src.provider.rank = lambda c: 0 if "broken" in c.id else 1
        self.assertEqual(src.next(800, 480, PAL6, PANEL, "cover", "fs", "")["name"], "fine.jpg")


class BudgetTests(TmpCase):
    def test_a_swap_that_takes_too_long_gives_up_so_the_hub_rpc_does_not_time_out(self):
        fc = landscape_commons(8)
        now = [0.0]
        real = fc.get_json

        def slow(url, params):
            now[0] += 31.0                                                   # 每次查資料「花」31 秒
            return real(url, params)
        fc.get_json = slow
        src = self.source(fc, mono=lambda: now[0], budget=30)
        with self.assertRaises(photoweb.WebPhotoError):
            src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertEqual(fc.count("bytes"), 0)                               # 預算用完就不再下載
        self.assertEqual(self.images(), [])

    def test_a_slow_swap_that_already_has_a_mediocre_photo_uses_it_instead_of_failing(self):
        fc = FakeCommons()
        fc.category(CATS[0])
        for i in range(6):
            fc.add("grey%d.jpg" % i, data=flat(), cats=[CATS[0]])
        now = [0.0]
        real = fc.get_bytes

        def slow(url, max_bytes=0):
            now[0] += 20.0
            return real(url)
        fc.get_bytes = slow
        src = self.source(fc, mono=lambda: now[0], budget=30)
        r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertTrue(r["ok"])
        self.assertLessEqual(fc.count("bytes"), 2 + 1)                       # 預算內最多 2 次嘗試，加預先抓下一張（預算重新算）

    def test_if_the_network_dies_after_a_mediocre_photo_was_downloaded_that_photo_is_used(self):
        fc = FakeCommons()
        fc.category(CATS[0])
        for i in range(4):
            fc.add("grey%d.jpg" % i, data=flat(), cats=[CATS[0]])
        real = fc.get_bytes
        n = [0]

        def dies_after_first(url, max_bytes=0):
            n[0] += 1
            if n[0] > 1:
                raise photoweb.WebPhotoError("連不上")
            return real(url)
        fc.get_bytes = dies_after_first
        src = self.source(fc)
        r = src.next(800, 480, PAL6, PANEL, "cover", "fs", "")
        self.assertTrue(r["ok"])
        self.assertEqual(self.images(), ["current.jpg"])                      # 沒有留下 best／next

    def test_the_hub_gives_photo_library_calls_more_than_the_default_ten_seconds_but_less_than_the_source_budget_plus_slack(self):
        from hub import hub as hub_mod
        t = hub_mod.KIND_RPC_TIMEOUT["photo.library"]
        self.assertGreater(t, hub_mod.RPC_TIMEOUT)
        self.assertGreater(t, photoweb_source.BUDGET_SECONDS + 20)           # 預算＋最後一個請求的逾時（Http timeout 20 秒）


class ScoreTests(unittest.TestCase):
    def sc(self, im):
        return photoscore.score(im, PAL6, PANEL, (800, 480))[0]

    def test_colourful_calm_photos_beat_flat_blank_and_noisy_ones(self):
        nice = self.sc(landscape(640, 384))
        self.assertGreaterEqual(nice, photoscore.THRESHOLD)
        for name, im in (("灰", Image.new("RGB", (640, 384), (128, 128, 128))), ("白", Image.new("RGB", (640, 384), (245, 245, 240))),
                         ("黑", Image.new("RGB", (640, 384), (5, 5, 5)))):
            self.assertLess(self.sc(im), photoscore.THRESHOLD, name)
        rng = random.Random(1)
        busy = Image.new("RGB", (640, 384))
        cols = [(196, 50, 58), (230, 200, 40), (60, 140, 75), (40, 85, 180), (255, 255, 255), (0, 0, 0)]
        for x in range(0, 640, 6):                                           # 6 px 一格的隨機色塊（細碎的圖案）
            for y in range(0, 384, 6):
                busy.paste(rng.choice(cols), (x, y, x + 6, y + 6))
        calm = Image.new("RGB", (640, 384), (60, 140, 75))
        calm.paste(Image.new("RGB", (320, 384), (40, 85, 180)), (0, 0))
        from PIL import ImageEnhance
        self.assertLess(self.sc(ImageEnhance.Brightness(landscape(640, 384)).enhance(0.18)), photoscore.THRESHOLD)    # 太暗（夜景、洞穴）
        self.assertLess(self.sc(busy), self.sc(calm))                        # 太碎的分數比整齊的低
        self.assertLess(photoscore.score(busy, PAL6, PANEL, (800, 480))[1]["calm"], 0.2)


class FallbackTests(TmpCase):
    def lib(self, web):
        return photos_mod.PhotoLibrary(self.local, rng=random.Random(1), web=web)

    def test_offline_falls_back_to_the_local_folder_and_says_why(self):
        fc = landscape_commons(4)
        fc.fail = photoweb.WebPhotoError("連不上：offline")
        r = self.lib(self.source(fc)).next(32, 20, PAL6, PANEL, "cover", "fs", "web", "")
        self.assertTrue(r["ok"])
        self.assertEqual((r["name"], r["source"]), ("home.png", "local"))
        self.assertIn("退回本機", r["note"])
        self.assertIn("offline", r["note"])
        self.assertEqual(self.images(), [])                                  # 斷網時暫存沒有留東西

    def test_a_real_socket_failure_also_falls_back(self):
        def boom(req, timeout=None):
            raise urllib.error.URLError(socket.gaierror(-3, "Temporary failure in name resolution"))
        http = photoweb.Http(opener=boom, sleep=lambda s: None)
        web = photoweb_source.WebPhotoSource(photoweb.CommonsProvider(http), self.cache, background=False)
        r = self.lib(web).next(32, 20, PAL6, PANEL, "cover", "fs", "web", "")
        self.assertEqual((r["ok"], r["source"]), (True, "local"))

    def test_api_errors_and_unexpected_bugs_fall_back_too(self):
        fc = landscape_commons(4)
        fc.api_error = "internal_api_error"
        r = self.lib(self.source(fc)).next(32, 20, PAL6, PANEL, "cover", "fs", "web", "")
        self.assertEqual(r["source"], "local")
        boom = mock.Mock()
        boom.next.side_effect = RuntimeError("意外")
        r = self.lib(boom).next(32, 20, PAL6, PANEL, "cover", "fs", "web", "")
        self.assertEqual((r["ok"], r["source"]), (True, "local"))
        self.assertIn("RuntimeError", r["note"])

    def test_nothing_usable_on_the_web_falls_back(self):
        fc = FakeCommons()
        fc.category(CATS[0])
        fc.add("tiny.jpg", 800, 400, cats=[CATS[0]])
        r = self.lib(self.source(fc)).next(32, 20, PAL6, PANEL, "cover", "fs", "web", "")
        self.assertEqual(r["source"], "local")

    def test_offline_and_no_local_photos_is_an_error_that_names_both(self):
        (self.local / "home.png").unlink()
        fc = landscape_commons(2)
        fc.fail = photoweb.WebPhotoError("離線")
        r = self.lib(self.source(fc)).next(32, 20, PAL6, PANEL, "cover", "fs", "web", "")
        self.assertFalse(r["ok"])
        self.assertIn("離線", r["note"])
        self.assertTrue(r["error"].startswith("no_photos"))

    def test_a_web_success_reports_web_and_never_touches_the_local_folder(self):
        r = self.lib(self.source(landscape_commons(4))).next(32, 20, PAL6, PANEL, "cover", "fs", "web", "")
        self.assertEqual((r["ok"], r["source"]), (True, "web"))
        self.assertNotIn("note", r)
        self.assertTrue(r["credit"])

    def test_the_default_source_is_local_and_never_builds_or_calls_the_web_source(self):
        web = mock.Mock()
        lib = self.lib(web)
        for args in ((), ("local", ""), (None, None)):
            r = lib.next(32, 20, PAL6, PANEL, "cover", "fs", *args)
            self.assertEqual((r["ok"], r["source"]), (True, "local"))
        web.next.assert_not_called()
        with mock.patch.object(photoweb_source, "from_environment", side_effect=AssertionError("不該建網路來源")):
            self.assertTrue(photos_mod.PhotoLibrary(self.local).next(32, 20, PAL6, PANEL)["ok"])

    def test_an_unknown_source_is_a_bad_argument(self):
        r = self.lib(mock.Mock()).next(32, 20, PAL6, PANEL, "cover", "fs", "unsplash", "")
        self.assertTrue(r["error"].startswith("bad_args"))


class HttpTests(unittest.TestCase):
    """真的 sim.photoweb.Http（只換掉 urllib 的 opener）：UA、maxlag、等待、網址限制。"""

    class Resp:
        def __init__(self, body, headers=None):
            self.body, self.headers = body, headers or {}

        def read(self, n=-1):
            return self.body[:n] if n >= 0 else self.body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def http(self, replies, **kw):
        seen = []
        queue = list(replies)

        def opener(req, timeout=None):
            seen.append(req)
            r = queue.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        sleeps = []
        h = photoweb.Http(opener=opener, sleep=sleeps.append, clock=lambda: 0.0, **kw)
        return h, seen, sleeps

    def test_user_agent_is_the_generic_name_with_no_personal_information(self):
        h, seen, _ = self.http([self.Resp(b"{}")])
        h.get_json(photoweb.COMMONS_API, {"action": "query"})
        ua = seen[0].get_header("User-agent")
        self.assertEqual(ua, "EdgeWeave-photo-frame/0.1")
        self.assertEqual(photoweb.USER_AGENT, ua)
        private = {os.environ.get("USER", ""), os.environ.get("LOGNAME", ""), socket.gethostname(), str(Path.home()), Path.home().name,
                   "@", "user", "edgeweave-labs", "gmail"}
        for bad in private - {""}:
            self.assertNotIn(bad.lower(), ua.lower())
        self.assertEqual(list(seen[0].headers), ["User-agent"])             # 除了 UA 沒有別的自訂標頭（沒有 Cookie、Authorization、Referer）

    def test_every_api_call_carries_maxlag_and_asks_for_json(self):
        h, seen, _ = self.http([self.Resp(b"{}")])
        h.get_json(photoweb.COMMONS_API, {"action": "query"})
        q = dict(x.split("=") for x in seen[0].full_url.split("?")[1].split("&"))
        self.assertEqual((q["maxlag"], q["format"]), (str(photoweb.MAX_LAG), "json"))

    def test_a_maxlag_answer_waits_the_retry_after_once_then_tries_again(self):
        lag = json.dumps({"error": {"code": "maxlag"}}).encode()
        h, seen, sleeps = self.http([self.Resp(lag, {"Retry-After": "4"}), self.Resp(b'{"ok": 1}')])
        self.assertEqual(h.get_json(photoweb.COMMONS_API, {}), {"ok": 1})
        self.assertIn(4.0, sleeps)
        self.assertEqual(len(seen), 2)

    def test_still_lagging_after_one_retry_gives_up_so_the_frame_falls_back(self):
        lag = json.dumps({"error": {"code": "maxlag"}}).encode()
        h, seen, _ = self.http([self.Resp(lag), self.Resp(lag), self.Resp(lag)])
        with self.assertRaises(photoweb.WebPhotoError):
            h.get_json(photoweb.COMMONS_API, {})
        self.assertEqual(len(seen), 2)                                       # 只重試一次，不連環敲

    def test_429_and_503_honour_retry_after_once(self):
        err = urllib.error.HTTPError("https://x", 429, "slow down", {"Retry-After": "7"}, None)
        h, seen, sleeps = self.http([err, self.Resp(b"{}")])
        h.get_json(photoweb.COMMONS_API, {})
        self.assertIn(7.0, sleeps)
        err2 = urllib.error.HTTPError("https://x", 500, "boom", {}, None)
        h, seen, _ = self.http([err2])
        with self.assertRaises(photoweb.WebPhotoError):
            h.get_json(photoweb.COMMONS_API, {})
        self.assertEqual(len(seen), 1)

    def test_after_giving_up_on_429_it_stays_quiet_until_the_cooldown_is_over(self):
        err = lambda: urllib.error.HTTPError("https://x", 429, "slow", {"Retry-After": "23"}, None)
        now = [0.0]
        queue = [err(), err()]
        seen = []

        def opener(req, timeout=None):
            seen.append(req)
            if queue:
                raise queue.pop(0)
            return self.Resp(b"{}")
        h = photoweb.Http(opener=opener, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0], min_interval=0)
        with self.assertRaises(photoweb.WebPhotoError):
            h.get_json(photoweb.COMMONS_API, {})
        self.assertEqual(len(seen), 2)
        for _ in range(5):                                                   # 冷卻中：連請求都不送
            with self.assertRaises(photoweb.WebPhotoError):
                h.get_json(photoweb.COMMONS_API, {})
        self.assertEqual(len(seen), 2)
        now[0] += 24
        self.assertEqual(h.get_json(photoweb.COMMONS_API, {}), {})           # 冷卻過了才再試
        self.assertEqual(len(seen), 3)

    def test_requests_are_spaced_by_min_interval(self):
        now = [0.0]
        sleeps = []
        h = photoweb.Http(opener=lambda req, timeout=None: self.Resp(b"{}"), sleep=lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)),
                          clock=lambda: now[0], min_interval=1.0)
        h.get_json(photoweb.COMMONS_API, {})
        h.get_json(photoweb.COMMONS_API, {})
        self.assertEqual(sleeps, [1.0])
        self.assertEqual(h.requests, 2)

    def test_downloads_only_from_wikimedia_upload_hosts_over_https_and_have_a_size_cap(self):
        h, seen, _ = self.http([self.Resp(b"x" * 10)])
        for bad in ("http://upload.wikimedia.org/a.jpg", "https://evil.example/a.jpg", "file:///etc/passwd"):
            with self.assertRaises(photoweb.WebPhotoError):
                h.get_bytes(bad)
        self.assertEqual(seen, [])
        self.assertEqual(h.get_bytes("https://upload.wikimedia.org/a.jpg"), b"x" * 10)
        h, _, _ = self.http([self.Resp(b"x" * 100)])
        with self.assertRaises(photoweb.WebPhotoError):
            h.get_bytes("https://upload.wikimedia.org/a.jpg", max_bytes=50)

    def test_a_non_json_body_is_an_error_not_a_crash(self):
        h, _, _ = self.http([self.Resp(b"<html>oops</html>")])
        with self.assertRaises(photoweb.WebPhotoError):
            h.get_json(photoweb.COMMONS_API, {})

    def test_the_provider_registry_defaults_to_commons(self):
        with mock.patch.dict(os.environ, {"EDGEWEAVE_PHOTO_WEB_PROVIDER": ""}):
            self.assertEqual(photoweb_source.from_environment().provider.name, "commons")
        with mock.patch.dict(os.environ, {"EDGEWEAVE_PHOTO_WEB_PROVIDER": "nope"}):
            with self.assertRaises(photoweb.WebPhotoError):
                photoweb_source.from_environment()

    def test_cache_dir_defaults_to_the_documented_place(self):
        with mock.patch.dict(os.environ, {"EDGEWEAVE_PHOTO_WEB_DIR": ""}):
            self.assertEqual(photoweb_source.cache_dir(), Path("~/.cache/edgeweave/photo-web").expanduser())


class SettingsTests(unittest.TestCase):
    def test_both_apps_default_to_local_with_an_empty_query(self):
        for app in ("photo-frame", "home-panel"):
            cfg = tomllib.loads((ROOT / "apps" / app / "app.toml").read_text(encoding="utf-8"))
            self.assertEqual(cfg["settings"]["source"], "local", app)
            self.assertEqual(cfg["settings"]["web_query"], "", app)

    def test_the_contract_lets_apps_pass_source_and_query_and_read_credit_back(self):
        import contract
        m = contract.load()["capabilities"]["photo.library"]["methods"]["next"]
        self.assertEqual(list(m["args"])[-2:], ["source", "query"])
        for k in ("source", "credit", "note"):
            self.assertIn(k, m["result"])


class AppCase(TmpCase):
    """端到端：真的 Hub、weave-rt、E1002 的板子描述；網路換成假的 Commons，照片資料夾是暫存目錄。"""

    BOARD = "seeed-reterminal-e1002"

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"EDGEWEAVE_PHOTOS_DIR": str(self.local), "EDGEWEAVE_PHOTO_WEB_DIR": str(self.cache)})
        p.start()
        self.addCleanup(p.stop)
        self.fc = landscape_commons(8)
        self.calls = []
        self.build = lambda: photoweb_source.WebPhotoSource(photoweb.CommonsProvider(self.fc, rng=random.Random(2)), self.cache,
                                                           rng=random.Random(1), background=False)
        real = photos_mod.PhotoLibrary.next

        def spy(lib, *a, **kw):                          # app 對 photo.library.next 傳了什麼：寬、高、色盤、實拍色、fit、dither、source、query
            self.calls.append(a)
            return real(lib, *a, **kw)
        for p in (mock.patch.object(photoweb_source, "from_environment", lambda: self.build()),
                  mock.patch.object(photos_mod.PhotoLibrary, "next", spy)):
            p.start()
            self.addCleanup(p.stop)

    def app(self, name, **settings):
        src = ROOT / "apps" / name
        d = self.tmp / ("app-" + name)
        d.mkdir()
        (d / "main.lua").write_text((src / "main.lua").read_text(encoding="utf-8"), encoding="utf-8")
        toml = (src / "app.toml").read_text(encoding="utf-8")
        for k, v in settings.items():
            old = [ln for ln in toml.splitlines() if ln.startswith(k + " =")][0]
            toml = toml.replace(old, "%s = %s" % (k, v), 1)
        (d / "app.toml").write_text(toml, encoding="utf-8")
        return d

    def env(self, app_dir, **kw):
        from sim import ha as H
        from sim.node import SimNode
        from tests.support_aiq import TOKEN

        class Awake(AiqEnv):
            async def make_screen(self, name, board):
                n = SimNode(board, name, TOKEN, clock=self.clock, deep=False)
                await n.connect("127.0.0.1", self.hub.port)
                return n
        fixed = H.FixedHa()
        env = Awake("all-ok", boards=(self.BOARD,), app_dir=app_dir, ha=fixed, raster=False, **kw)
        fixed.clock = env.clock
        return env

    @staticmethod
    def logs(env):
        return [e["msg"] for e in env.trace_events("app_log")]


class PhotoFrameWebTests(AppCase):
    def test_default_settings_never_touch_the_network_and_show_the_local_photo(self):
        async def go():
            async with self.env(ROOT / "apps" / "photo-frame") as env:
                self.assertEqual(self.fc.requests, [])
                self.assertEqual([c[-2:] for c in self.calls], [("local", "")])
                self.assertEqual(self.images(), [])
                self.assertTrue(any("home.png" in m for m in self.logs(env)))
                self.assertEqual(env.app_errors(), [])
        run(go())

    def test_source_web_shows_a_commons_photo_full_screen_and_logs_author_license_and_page(self):
        async def go():
            async with self.env(self.app("photo-frame", source='"web"')) as env:
                self.assertEqual(env.app_errors(), [])
                el = env.shows("screen0")[0]["args"]["scene"]["elements"][0]
                self.assertEqual((el["kind"], el["w"], el["h"]), ("image", 800, 480))
                self.assertEqual(self.calls[0][-2:], ("web", ""))                   # source、query 從設定傳到主機
                self.assertEqual(self.calls[0][:2], (800, 480))
                logs = self.logs(env)
                self.assertTrue(any(m.startswith("已換照片：Scene") for m in logs), logs)
                credit = [m for m in logs if m.startswith("照片授權：")]
                self.assertEqual(len(credit), 1)
                self.assertIn("Some Author", credit[0])
                self.assertIn("CC BY-SA 4.0", credit[0])
                self.assertIn("commons.wikimedia.org/wiki/", credit[0])
                texts = [e for e in env.shows("screen0")[0]["args"]["scene"]["elements"] if e["kind"] != "image"]
                self.assertEqual(texts, [])                                          # 畫面上不顯示署名
                self.assertEqual(self.images(), ["current.jpg", "next.jpg"])
        run(go())

    def test_web_query_reaches_the_source(self):
        async def go():
            async with self.env(self.app("photo-frame", source='"web"', web_query='"snow"')) as env:
                self.assertEqual(self.calls[0][-2:], ("web", "snow"))
                name = [m for m in self.logs(env) if m.startswith("已換照片：")][0].split("：")[1].split("（")[0]
                self.assertIn("snow", self.fc.files["File:" + name]["tags"])
        run(go())

    def test_offline_web_still_shows_the_local_photo_and_logs_the_reason(self):
        self.fc.fail = photoweb.WebPhotoError("連不上：離線")

        async def go():
            async with self.env(self.app("photo-frame", source='"web"')) as env:
                self.assertEqual(len(env.shows("screen0")), 1)
                logs = self.logs(env)
                self.assertTrue(any(m.startswith("已換照片：home.png") for m in logs), logs)
                self.assertTrue(any("退回本機" in m and "離線" in m for m in logs), logs)
                self.assertEqual(env.app_errors(), [])
        run(go())

    def test_each_interval_changes_the_web_photo_and_the_temp_dir_stays_at_two_files(self):
        async def go():
            async with self.env(self.app("photo-frame", source='"web"')) as env:
                for _ in range(3):
                    await env.tick(3600)
                    self.assertEqual(self.images(), ["current.jpg", "next.jpg"])
                self.assertEqual(len([m for m in self.logs(env) if m.startswith("已換照片：")]), 4)
        run(go())


class HomePanelWebTests(AppCase):
    def test_the_half_screen_photo_is_requested_at_the_layout_crop_size(self):
        async def go():
            async with self.env(self.app("home-panel", source='"web"', web_query='"sea"')) as env:
                self.assertEqual(env.app_errors(), [])
                self.assertEqual(len(self.calls), 1)
                w, h = self.calls[0][:2]
                self.assertEqual((w, h), (480, 480))             # photo_half_area(E1002, "list")：左 3/5 寬、整個高
                self.assertEqual(self.calls[0][-2:], ("web", "sea"))
                self.assertTrue(any(m.startswith("照片授權：") for m in self.logs(env)))
        run(go())

    def test_default_home_panel_stays_local(self):
        async def go():
            async with self.env(ROOT / "apps" / "home-panel") as env:
                self.assertEqual([c[-2:] for c in self.calls], [("local", "")])
                self.assertEqual(self.fc.requests, [])
        run(go())


if __name__ == "__main__":
    unittest.main()
