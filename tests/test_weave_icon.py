"""weave icon：把 assets 裡的真圖（svg／png）縮成 16x16 1-bit 點陣，輸出 main.lua 能內嵌的一行
`<名稱> = "<64 個 hex>",`（16 列 x 每列 2 bytes，row-major MSB-first；和 ai-quota 的 ICON_HEX、raster 遮罩同格式）。

只用標準函式庫＋Pillow：SVG 用內建的 path 光柵化（Simple Icons 那種 viewBox 0 0 24 24、單一 path 的圖），
所以這裡用幾何上答案確定的 path 驗：全滿、上半、左半（相對座標＋科學記號）、挖洞、圓（弧線）、隱含的連續 lineto。
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from tests.support import ROOT
from vibe.guard import Deny, Guard

PY = "/usr/bin/python3"


def svg(d, extra=""):
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"%s><path d="%s"/></svg>' % (extra, d)


def bits(hexs):
    rows = []
    for y in range(16):
        v = int(hexs[y * 4:y * 4 + 4], 16)
        rows.append([(v >> (15 - x)) & 1 for x in range(16)])
    return rows


class IconTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ew-icon-", dir="/var/tmp")).resolve()
        self.assets = self.root / "apps/foo/assets"
        self.assets.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def icon(self, name, content, *extra):
        p = self.assets / name
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content)
        r = subprocess.run([PY, str(ROOT / "bin/weave"), "icon", str(p), *extra], cwd=self.root, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, "weave icon 失敗：%s%s" % (r.stdout, r.stderr))
        stem = p.stem
        m = re.search(r'^\s*%s = "([0-9a-f]{64})",\s*$' % re.escape(stem), r.stdout, re.M)
        self.assertIsNotNone(m, "輸出要有一行 %s = \"<64 hex>\",：%r" % (stem, r.stdout))
        return bits(m.group(1))

    def test_full_square(self):
        b = self.icon("full.svg", svg("M0 0h24v24H0z"))
        self.assertTrue(all(all(r) for r in b))

    def test_top_half(self):
        b = self.icon("top.svg", svg("M0 0H24V12H0Z"))
        self.assertTrue(all(all(r) for r in b[:8]))
        self.assertFalse(any(any(r) for r in b[8:]))

    def test_left_half_relative_and_exponent_and_implicit_lineto(self):
        b = self.icon("left.svg", svg("M0,0l1.2e1,0 0,24-12,0z"))
        for r in b:
            self.assertEqual(r, [1] * 8 + [0] * 8)

    def test_hole_stays_empty(self):
        b = self.icon("ring.svg", svg("M0 0H24V24H0Z M6 6V18H18V6Z"))
        self.assertEqual(b[0][0], 1)
        self.assertEqual(b[2][2], 1)
        self.assertEqual(b[7][7], 0)
        self.assertEqual(b[8][8], 0)

    def test_circle_from_arcs(self):
        b = self.icon("dot.svg", svg("M12 2a10 10 0 1 0 0 20a10 10 0 1 0 0-20z"))
        self.assertEqual(b[7][7], 1)
        self.assertEqual(b[8][8], 1)
        self.assertEqual(b[7][1], 1)
        for y, x in ((0, 0), (0, 15), (15, 0), (15, 15)):
            self.assertEqual(b[y][x], 0, (y, x))

    def test_cubic_curve(self):
        # 用四段三次貝茲近似的圓（半徑 10）
        d = "M12 2C17.52 2 22 6.48 22 12S17.52 22 12 22 2 17.52 2 12 6.48 2 12 2z"
        b = self.icon("bez.svg", svg(d))
        self.assertEqual(b[8][8], 1)
        self.assertEqual(b[0][0], 0)
        self.assertEqual(b[15][15], 0)

    def test_png_alpha_is_ink(self):
        img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        for y in range(64):
            for x in range(32):
                img.putpixel((x, y), (20, 20, 20, 255))
        p = self.assets / "half.png"
        img.save(p)
        b = self.icon("half.png", p.read_bytes())
        for r in b:
            self.assertEqual(r, [1] * 8 + [0] * 8)

    def test_preview_png(self):
        out = self.root / "prev.png"
        self.icon("full2.svg", svg("M0 0h24v24H0z"), "-o", str(out))
        self.assertTrue(out.is_file())
        with Image.open(out) as im:
            self.assertGreaterEqual(im.width, 32)

    def test_not_an_image_is_an_error(self):
        p = self.assets / "x.svg"
        p.write_text("<html>nope</html>")
        r = subprocess.run([PY, str(ROOT / "bin/weave"), "icon", str(p)], cwd=self.root, capture_output=True, text=True,
                           timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)


class IconGuardTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ew-icong-", dir="/var/tmp")).resolve()
        for d in ("apps/foo/assets", "apps/bar/assets", "out/vibe/foo"):
            (self.root / d).mkdir(parents=True)
        self.g = Guard(self.root, "foo")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_icon_is_allowed_on_own_assets_even_with_network_off(self):
        for cmd in ("bin/weave icon apps/foo/assets/claude.svg",
                    "bin/weave icon apps/foo/assets/claude.svg -o out/vibe/foo/claude-icon.png"):
            try:
                self.g.decide("Bash", {"command": cmd})
            except Deny as e:
                self.fail("%s 應該放行：%s" % (cmd, e))

    def test_icon_input_and_output_stay_in_own_app(self):
        for cmd in ("bin/weave icon /etc/passwd", "bin/weave icon apps/bar/assets/x.svg", "bin/weave icon hub/hub.json",
                    "bin/weave icon apps/foo/assets/x.svg -o hub/x.png", "bin/weave icon apps/foo/assets/x.svg; ls"):
            with self.assertRaises(Deny, msg=cmd):
                self.g.decide("Bash", {"command": cmd})


if __name__ == "__main__":
    unittest.main()
