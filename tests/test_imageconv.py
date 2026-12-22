"""照片轉成 image 元素（cli/imageconv.py）與 `weave image`。全部用 Pillow 現畫的圖。"""
import base64
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import contract
from cli import imageconv
from cli import main as cli_main
from cli import scenefile
from plugins.library import load_board
from scene.binding import lib
from tests.support_photos import blocks, gradient, landscape

PAL6 = ["white", "black", "red", "yellow", "green", "blue"]
PANEL = {"white": "#f5f5f0", "black": "#000000", "red": "#c4323a", "yellow": "#e6c828", "green": "#3c8c4b", "blue": "#2855b4"}
SPEC = {"width": 48, "height": 30, "palette": PAL6, "font_tiers": ["small"], "max_elements": 4, "max_mask_bytes": 10,
        "max_image_bytes": 48 * 30 // 2, "refresh": "slow", "sleepy": False, "panel_rgb": PANEL}


class PackTests(unittest.TestCase):
    def test_pack_unpack_roundtrip_all_bpp(self):
        for bpp in (1, 2, 4):
            for w in (1, 3, 5, 7, 8, 9, 31):
                h = 3
                idx = bytes((x * 7 + y * 3) % (1 << bpp) for y in range(h) for x in range(w))
                bits = imageconv.pack(idx, w, h, bpp)
                self.assertEqual(len(bits), ((w * bpp + 7) // 8) * h)
                self.assertEqual(imageconv.unpack(bits, w, h, bpp), idx)

    def test_pack_layout_is_row_major_high_bits_left_padded_rows(self):
        self.assertEqual(imageconv.pack(bytes([1, 2, 3]), 3, 1, 4), bytes([0x12, 0x30]))       # 4 bpp：高 nibble 在左
        self.assertEqual(imageconv.pack(bytes([1, 0, 1]), 3, 1, 1), bytes([0b10100000]))
        self.assertEqual(imageconv.pack(bytes([3, 0, 1, 2, 1]), 5, 1, 2), bytes([0b11000110, 0b01000000]))
        self.assertEqual(imageconv.pack(bytes([1, 2, 3, 0]), 2, 2, 4), bytes([0x12, 0x30]))     # 每列補齊：一列剛好 1 byte

    def test_bpp_for(self):
        self.assertEqual([imageconv.bpp_for(n) for n in (1, 2, 3, 4, 5, 6, 16)], [1, 1, 2, 2, 4, 4, 4])
        for n in (0, 17):
            with self.assertRaises(imageconv.ImageConvError):
                imageconv.bpp_for(n)


class ConvertTests(unittest.TestCase):
    def test_output_always_exact_size_and_valid_for_the_c_validator(self):
        L = lib()
        for src in ((1600, 1200), (300, 900), (48, 30), (17, 5)):
            for fit in ("cover", "contain"):
                el = imageconv.convert(landscape(*src), PAL6, PANEL, (48, 30), fit)
                self.assertEqual((el["w"], el["h"], el["bpp"]), (48, 30, 4))
                r, fb = L.render(SPEC, {"background": "white", "elements": [el]})
                self.assertTrue(r.ok, r.message)
                self.assertEqual(fb, imageconv.unpack(el["bits"], 48, 30, 4))      # 渲染器畫出來的就是打包的索引

    def test_only_palette_indices(self):
        idx = imageconv.to_indices(landscape(), PAL6, PANEL, (80, 48))[2]
        self.assertTrue(set(idx) <= set(range(6)))
        two = imageconv.to_indices(landscape(), ["white", "black"], None, (80, 48))[2]
        self.assertTrue(set(two) <= {0, 1})
        self.assertEqual(imageconv.convert(landscape(), ["white", "black"], None, (80, 48))["bpp"], 1)

    def test_target_is_panel_rgb_not_ideal_rgb(self):
        # 面板的黃是 #e6c828（230,200,40）：純色這個黃的圖，不抖動就要正好對到黃（索引 3）；
        # 換成「理想色」當目標時最近的也是黃，所以再用只有實拍色才分得開的灰：實拍白 #f5f5f0 比理想白更接近它
        yellow = Image.new("RGB", (4, 4), (230, 200, 40))
        self.assertEqual(set(imageconv.to_indices(yellow, PAL6, PANEL, (4, 4), dither="none")[2]), {3})
        off_white = Image.new("RGB", (4, 4), (244, 244, 238))
        self.assertEqual(set(imageconv.to_indices(off_white, PAL6, PANEL, (4, 4), dither="none")[2]), {0})
        # 兩個很近的目標色：panel_rgb 把「黃」改成偏橘，一個偏橘的像素在實拍色下選黃、在理想色下選紅
        orange = Image.new("RGB", (4, 4), (240, 150, 20))
        warm = dict(PANEL, yellow="#f09614")
        self.assertEqual(set(imageconv.to_indices(orange, PAL6, warm, (4, 4), dither="none")[2]), {3})
        self.assertEqual(set(imageconv.to_indices(orange, PAL6, None, (4, 4), dither="none")[2]), {3})   # 理想黃 #f0d000 也比紅近
        very_warm = dict(PANEL, red="#f09614")
        self.assertEqual(set(imageconv.to_indices(orange, PAL6, very_warm, (4, 4), dither="none")[2]), {2})
        self.assertNotEqual(set(imageconv.to_indices(orange, PAL6, None, (4, 4), dither="none")[2]), {2})

    def test_none_is_nearest_color_and_fs_mixes_colors(self):
        grad = gradient(64, 32, (0, 0, 0), (255, 255, 255))
        none_idx = imageconv.to_indices(grad, ["white", "black"], None, (64, 32), dither="none")[2]
        fs_idx = imageconv.to_indices(grad, ["white", "black"], None, (64, 32), dither="fs")[2]
        row = lambda idx, y: idx[y * 64:(y + 1) * 64]        # noqa: E731
        # 不抖動：一列裡最多換一次顏色（黑→白的門檻）；抖動：中間帶是黑白交錯
        changes = lambda r: sum(1 for a, b in zip(r, r[1:]) if a != b)   # noqa: E731
        self.assertLessEqual(changes(row(none_idx, 5)), 1)
        self.assertGreater(changes(row(fs_idx, 5)), 8)
        # 抖動後整張圖的平均亮度要接近原圖（FS 的特性）：白色的比例約一半
        white = sum(1 for v in fs_idx if v == 0) / len(fs_idx)
        self.assertAlmostEqual(white, 0.5, delta=0.1)

    def test_deterministic(self):
        a = imageconv.convert(landscape(400, 300), PAL6, PANEL, (80, 48))
        b = imageconv.convert(landscape(400, 300), PAL6, PANEL, (80, 48))
        self.assertEqual(a, b)

    def test_cover_crops_and_contain_pads_with_white(self):
        # 100×50 的圖：左半紅、右半上黃下綠。轉成 50×50：
        src = blocks(100, 50)
        cover = imageconv.to_indices(src, PAL6, PANEL, (50, 50), "cover", "none")[2]
        at = lambda idx, x, y: idx[y * 50 + x]     # noqa: E731
        # cover：填滿並裁邊，取中間 50×50：左邊 0–24 是紅、右邊 25–49 上黃下綠；沒有白邊
        self.assertEqual((at(cover, 5, 25), at(cover, 40, 5), at(cover, 40, 45)), (2, 3, 4))
        self.assertNotIn(0, set(cover))
        contain = imageconv.to_indices(src, PAL6, PANEL, (50, 50), "contain", "none")[2]
        # contain：整張縮成 50×25 放在中間，上下各 12 列空白（white＝索引 0）
        self.assertEqual({at(contain, x, 3) for x in range(50)}, {0})
        self.assertEqual({at(contain, x, 46) for x in range(50)}, {0})
        self.assertEqual((at(contain, 5, 25), at(contain, 40, 14), at(contain, 40, 36)), (2, 3, 4))

    def test_contain_pad_color_when_palette_has_no_white(self):
        el = imageconv.to_indices(blocks(100, 50), ["black", "red"], None, (50, 50), "contain", "none")[2]
        self.assertEqual(el[3 * 50 + 3], 0)       # 沒有 white 就用第 0 色

    def test_bad_arguments(self):
        im = landscape(40, 30)
        for kw in ({"fit": "stretch"}, {"dither": "atkinson"}):
            with self.assertRaises(imageconv.ImageConvError):
                imageconv.to_indices(im, PAL6, PANEL, (8, 8), **kw)
        with self.assertRaises(imageconv.ImageConvError):
            imageconv.to_indices(im, PAL6, PANEL, (0, 8))
        with self.assertRaises(imageconv.ImageConvError):
            imageconv.to_indices(im, ["white", "mauve"], None, (8, 8))
        with self.assertRaises(imageconv.ImageConvError):
            imageconv.to_indices(im, PAL6, {"white": "red"}, (8, 8))


class PhotoDitherTests(unittest.TestCase):
    """dither="photo"：照片專用（拉開對比與飽和度、Atkinson 蛇行擴散、Lab 最近色）。"""

    def idx(self, im, dither="photo", palette=PAL6, panel=PANEL, size=(64, 64)):
        return imageconv.to_indices(im, palette, panel, size, dither=dither)[2]

    def test_default_dither_is_photo(self):
        self.assertEqual(imageconv.DEFAULT_DITHER, "photo")
        self.assertIn("photo", imageconv.DITHERS)
        im = landscape(64, 64)
        self.assertEqual(imageconv.to_indices(im, PAL6, PANEL, (64, 64))[2], self.idx(im, "photo"))

    def test_flat_grey_uses_only_black_and_white(self):
        grey = Image.new("RGB", (64, 64), (128, 128, 128))
        self.assertEqual(set(self.idx(grey)) - {0, 1}, set())        # 0＝white、1＝black
        self.assertEqual(set(self.idx(grey)), {0, 1})                # 兩色都要用到才抖得出灰
        # 舊的 fs 沒有灰色原色，會用紅綠黃藍的細點湊出灰：這就是 photo 要解決的問題
        self.assertTrue(set(self.idx(grey, "fs")) & {2, 3, 4, 5})

    def test_grey_ramp_has_no_coloured_speckle(self):
        ramp = Image.new("RGB", (64, 64))
        ramp.putdata([(x * 4,) * 3 for y in range(64) for x in range(64)])
        self.assertEqual(set(self.idx(ramp)) - {0, 1}, set())

    def test_saturated_patch_maps_to_its_palette_colour(self):
        for name, rgb, want in (("red", (196, 50, 58), 2), ("yellow", (230, 200, 40), 3),
                                ("green", (60, 140, 75), 4), ("blue", (40, 85, 180), 5)):
            got = self.idx(Image.new("RGB", (64, 64), rgb))
            share = got.count(want) / len(got)
            self.assertGreater(share, 0.9, "%s 的純色應該幾乎全選到自己的色（實際 %.2f）" % (name, share))

    def test_deterministic(self):
        im = landscape(120, 90)
        a = imageconv.to_indices(im, PAL6, PANEL, (80, 48), dither="photo")
        self.assertEqual(a, imageconv.to_indices(im, PAL6, PANEL, (80, 48), dither="photo"))
        self.assertEqual(imageconv.convert(im, PAL6, PANEL, (80, 48), dither="photo")["bits"],
                         imageconv.convert(im, PAL6, PANEL, (80, 48), dither="photo")["bits"])

    def test_other_modes_unchanged_and_different(self):
        im = landscape(120, 90)
        photo, fs, none = (imageconv.to_indices(im, PAL6, PANEL, (80, 48), dither=d)[2] for d in ("photo", "fs", "none"))
        self.assertNotEqual(photo, fs)
        self.assertNotEqual(photo, none)
        # none 仍是純最近色（RGB 距離），和擴散無關：全白圖與全黑圖
        self.assertEqual(set(self.idx(Image.new("RGB", (8, 8), (245, 245, 240)), "none", size=(8, 8))), {0})

    def test_palette_without_black_and_white_still_works(self):
        grey = Image.new("RGB", (32, 32), (128, 128, 128))
        got = self.idx(grey, palette=["red", "blue", "green"], size=(32, 32))
        self.assertTrue(set(got) <= {0, 1, 2})
        self.assertEqual(len(got), 32 * 32)

    def test_two_colour_palette_and_output_in_range(self):
        got = self.idx(landscape(), palette=["white", "black"], panel=None, size=(80, 48))
        self.assertTrue(set(got) <= {0, 1})
        self.assertEqual(len(got), 80 * 48)

    def test_two_colour_photo_dithers_flat_grey_by_density(self):
        # 中性調色盤（只有黑白）走 photo：中間灰要由黑白點密度呈現，不能整片純白
        # （2026-12-20 Metalio 實機回報照片方格有、內容純色，根因在 _photo_prep 的逐通道拉伸）
        got = self.idx(Image.new("RGB", (64, 64), (128, 128, 128)), palette=["white", "black"], panel=None)
        share = got.count(1) / len(got)
        self.assertTrue(0.35 < share < 0.65, "中間灰的黑色占比應近一半（實際 %.2f）" % share)
        rows = [got[y * 64:(y + 1) * 64] for y in range(64)]
        same = sum(1 for r in rows for a, b in zip(r, r[1:]) if a == b) / (64 * 63)
        self.assertLess(same, 0.9, "相鄰像素應有抖色紋理，不是整片純色（實際 same=%.2f）" % same)

    def test_two_colour_photo_saturated_colour_uses_luminance(self):
        # 純紅的亮度偏暗，走 photo 到黑白調色盤應該多數為黑（用亮度算密度），不能因為飽和度高就全白
        got = self.idx(Image.new("RGB", (64, 64), (255, 0, 0)), palette=["white", "black"], panel=None)
        share = got.count(1) / len(got)
        self.assertGreater(share, 0.5, "純紅在中性調色盤的黑色占比應過半（實際 %.2f）" % share)

    def test_serpentine_symmetry(self):
        # 蛇行掃描：左右鏡射的圖，結果不會逐像素鏡射（奇偶列方向不同），但整體各色占比要接近
        im = landscape(96, 64)
        a = imageconv.to_indices(im, PAL6, PANEL, (96, 64), dither="photo")[2]
        b = imageconv.to_indices(im.transpose(Image.FLIP_LEFT_RIGHT), PAL6, PANEL, (96, 64), dither="photo")[2]
        for c in range(6):
            self.assertAlmostEqual(a.count(c) / len(a), b.count(c) / len(b), delta=0.03)


class CliImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/var/tmp", prefix="edgeweave-img-")
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        landscape(640, 480).save(self.d / "p.jpg")

    def run_cli(self, *args):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main.main(["--json", "image", str(self.d / "p.jpg")] + list(args))
        return rc, json.loads(buf.getvalue()) if buf.getvalue().strip() else {}

    def test_board_spec_writes_scene_json_and_preview(self):
        out = self.d / "s.json"
        rc, res = self.run_cli("--board", "sim-spectra6-800x480", "-o", str(out))
        self.assertEqual(rc, 0, res)
        scene = json.loads(out.read_text(encoding="utf-8"))
        el = scene["elements"][0]
        self.assertEqual((el["kind"], el["w"], el["h"], el["bpp"]), ("image", 800, 480, 4))
        bits = base64.b64decode(el["bits_b64"])
        self.assertEqual(len(bits), 192000)
        im = Image.open(self.d / "s.preview.png")
        self.assertEqual(im.size, (800, 480))
        panel = set(contract_panel_colors())
        self.assertTrue({c for _, c in im.getcolors(1 << 20)} <= panel)      # 預覽只有面板的六個實拍色
        # the scene JSON is one that the screen accepts
        spec = next(c["spec"] for c in load_board("sim-spectra6-800x480")["capability"] if c["kind"] == "display.scene")
        r, _ = lib().render(contract.checker().fields(contract.load()["capabilities"]["display.scene"]["spec"], spec, "spec"), contract.checker().check("Scene", scenefile.load(out, spec["width"])))
        self.assertTrue(r.ok, r.message)

    def test_board_without_image_support_is_rejected_with_reason(self):
        rc, res = self.run_cli("--board", "waveshare-esp32-s3-epaper-1.54g", "-o", str(self.d / "s.json"))
        self.assertNotEqual(rc, 0)
        self.assertEqual(res["rejected"]["rule"], "image_unsupported")
        self.assertFalse((self.d / "s.json").exists())

    def test_palette_mode_needs_size_and_honors_options(self):
        rc, _ = self.run_cli("--palette", "white,black", "-o", str(self.d / "a.json"))
        self.assertNotEqual(rc, 0)
        rc, res = self.run_cli("--palette", "white,black", "--size", "64x32", "--fit", "contain", "--dither", "none",
                               "-o", str(self.d / "a.json"))
        self.assertEqual(rc, 0, res)
        el = json.loads((self.d / "a.json").read_text(encoding="utf-8"))["elements"][0]
        self.assertEqual((el["w"], el["h"], el["bpp"]), (64, 32, 1))
        rc, _ = self.run_cli("--palette", "white,black", "--size", "64", "-o", str(self.d / "b.json"))
        self.assertNotEqual(rc, 0)
        rc, _ = self.run_cli("--palette", "white,black,red", "--size", "8x8", "--panel-rgb", "red=notacolor", "-o", str(self.d / "c.json"))
        self.assertNotEqual(rc, 0)

    def test_not_an_image_is_a_clear_failure(self):
        (self.d / "x.txt").write_text("hello")
        import io
        from contextlib import redirect_stdout, redirect_stderr
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            rc = cli_main.main(["--json", "image", str(self.d / "x.txt"), "--palette", "white,black", "--size", "8x8"])
        self.assertNotEqual(rc, 0)


def contract_panel_colors():
    out = []
    for hexv in PANEL.values():
        out.append((int(hexv[1:3], 16), int(hexv[3:5], 16), int(hexv[5:7], 16)))
    return out


if __name__ == "__main__":
    unittest.main()
