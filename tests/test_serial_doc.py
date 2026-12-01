"""使用說明與 Hub 方法清單要提到這條唯讀 USB 連線。指南是英文。"""
import re
import unittest

from tests.support import ROOT


class SerialDocs(unittest.TestCase):
    def test_the_workbench_guide_explains_the_usb_panel(self):
        text = (ROOT / "docs" / "guides" / "workbench.md").read_text(encoding="utf-8")
        missing = [s for s in ("USB connection", "read-only", "115200") if s not in text]
        self.assertEqual(missing, [])

    def test_the_hub_reference_lists_serial_decode(self):
        text = (ROOT / "docs" / "reference" / "production-hub.md").read_text(encoding="utf-8")
        self.assertRegex(text, r"hub\.serial[\s\S]{0,800}\bdecode\b")
