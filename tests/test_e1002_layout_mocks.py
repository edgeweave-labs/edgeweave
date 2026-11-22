"""E1002 版面 mock 產生器（docs/e1002-layouts/make_mocks.py）：六個版面都要通過 800×480 六色模擬板子的驗證，
而且文字沒有重疊、沒有超出邊界。mock 只是設計預覽，不是節點讀回的畫面。"""
import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from sim.raster import RasterText

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("e1002_make_mocks", ROOT / "docs/e1002-layouts/make_mocks.py")
mocks = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mocks)


@unittest.skipUnless(RasterText().available(), "這台沒有 Noto Sans CJK TC")
class LayoutMocks(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="e1002-mocks-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_six_layouts_render(self):
        self.assertEqual(mocks.main(self.tmp), 0)
        for name, _ in mocks.LAYOUTS:
            self.assertTrue((self.tmp / (name + ".png")).stat().st_size > 1000, name)
        self.assertEqual(len(mocks.LAYOUTS), 6)

    def test_scene_uses_only_board_palette(self):
        palette = {"white", "black", "red", "yellow", "blue", "green"}
        for name, sc in mocks.build_all().items():
            used = {e["color"] for e in sc.els} | {sc.scene()["background"]}
            self.assertTrue(used <= palette, (name, used - palette))

    def test_overlap_check_catches_overlap(self):
        sc = mocks.Scene("測試")
        sc.text("重疊", 40, x=100, top=100)
        sc.text("重疊", 40, x=110, top=110)
        with self.assertRaises(AssertionError):
            sc.check()

    def test_board_is_rejecting_out_of_bounds(self):
        bad = {"background": "white", "elements": [{"kind": "rect", "x": 700, "y": 0, "w": 200, "h": 10, "color": "black", "filled": True}]}
        p = self.tmp / "bad.json"
        p.write_text(json.dumps(bad))
        r = subprocess.run([str(ROOT / "bin/weave"), "mock", mocks.BOARD, str(p), "-o", str(self.tmp / "bad.png")],
                           capture_output=True, text=True, cwd=ROOT)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
