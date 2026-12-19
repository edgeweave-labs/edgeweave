"""Dead code removed 2026-12-12 stays removed: five uncalled definitions are gone.

Re-verified against main @ 671e37e (2026-12-12 盤點員第二輪複查): each qualified
name had zero references repo-wide (main + the plugin and app repos +
deps/edgeweave-sdk, incl. string literals and getattr dispatch) before removal.
Excluded false positives must stay: SimNode.touch_provider is a test-double
interface used cross-repo, workbench route handlers live by registration,
m_* RPC methods live by getattr dispatch, dunders live by protocol.

Correction (2026-12-20): tools/ewfont.py:parse_ewf was one of the six, but the
audit missed a dependent device-product repository's tests/test_ew_font.py,
which still calls it; it is restored and pinned by test_ewfont_parse_ewf_kept
below. The guard against repeating that mistake: before removing a public
helper, run tools/check_deadcode_cross_repo.py <name> — it greps every sibling
dependent repository next to this checkout (device-product, home-layer, SDK
and the other family repositories) — pinned by
test_cross_repo_guard_catches_a_dependent_reference.
"""
import importlib.util
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DeadCodeRemovedTest(unittest.TestCase):
    def test_capref_to_dict_gone(self):
        from hub.directory import CapRef
        self.assertFalse(hasattr(CapRef, "to_dict"))
        # CapRef itself stays: binding/devbind/deployplan build it.
        self.assertTrue(hasattr(CapRef, "__init__"))

    def test_plugin_merge_into_gone(self):
        from plugins.loader import Plugin
        self.assertFalse(hasattr(Plugin, "merge_into"))
        self.assertTrue(hasattr(Plugin, "describe"))

    def test_provider_method_names_gone(self):
        from sim.node import Provider
        self.assertFalse(hasattr(Provider, "method_names"))

    def test_touchstream_swallow_contact_gone(self):
        from sim.touchstream import TouchStream
        self.assertFalse(hasattr(TouchStream, "swallow_contact"))
        self.assertTrue(hasattr(TouchStream, "poll"))

    def test_ewfont_parse_ewf_kept(self):
        # Restored 2026-12-20: 7a59433 removed it on a zero-call verdict that missed
        # a dependent device-product repo's tests/test_ew_font.py (cross-repo test/debug helper).
        ewfont = load("ewfont_tool", "tools/ewfont.py")
        self.assertTrue(hasattr(ewfont, "parse_ewf"))
        self.assertTrue(hasattr(ewfont, "pack_ewf"))
        self.assertIn("測試與除錯用", ewfont.parse_ewf.__doc__)
        data = ewfont.pack_ewf(16, 13, 3, [(97, 8, 8, 8, 0, 0, b"\xff" * 8), (32, 4, 0, 0, 0, 0, b"")])
        p = ewfont.parse_ewf(data)
        self.assertEqual(p["px"], 16)
        self.assertEqual(sorted(p["glyphs"]), [32, 97])
        self.assertEqual(p["glyphs"][97]["bits"], b"\xff" * 8)
        self.assertEqual(p["glyphs"][32]["bits"], b"")
        with self.assertRaises(ewfont.FontError):
            ewfont.parse_ewf(b"not an ewf file....")

    def test_cross_repo_guard_catches_a_dependent_reference(self):
        # The 7a59433 shape: the name is uncalled in this repo but called by a
        # dependent repo's test. The guard must find the dependent hit.
        guard = load("deadcode_guard", "tools/check_deadcode_cross_repo.py")
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="deadcode-guard-") as d:
            dep_root = Path(d) / "edgeweave-dependent"
            dep = dep_root / "tests"
            dep.mkdir(parents=True)
            (dep / "test_ew_font.py").write_text("p = ewfont.parse_ewf(a)\n", encoding="utf-8")
            (dep / "clean.py").write_text("x = 1\n", encoding="utf-8")
            unrelated = Path(d) / "unrelated" / "tests"
            unrelated.mkdir(parents=True)
            (unrelated / "test_elsewhere.py").write_text("p = ewfont.parse_ewf(a)\n", encoding="utf-8")
            # Sibling discovery: only prefix-named dependent repos are searched as dependents.
            self.assertEqual(guard.dependent_roots([d]), [dep_root])
            hits = guard.find_references("parse_ewf", [dep_root])
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0][0].name, "test_ew_font.py")
            self.assertEqual(guard.main(["parse_ewf", "--root", str(dep_root)]), 1)
            self.assertEqual(guard.main(["some_other_name", "--root", str(dep_root)]), 0)
            self.assertEqual(guard.main(["parse_ewf", "--dependent-root", d]), 1)

    def test_field_screen_nodes_gone(self):
        from vibe.field import Field
        self.assertFalse(hasattr(Field, "screen_nodes"))

    def test_touch_provider_kept(self):
        # Excluded false positive: cross-repo test double (edgeweave-apps touch-bar tests).
        from sim.node import SimNode
        self.assertTrue(hasattr(SimNode, "touch_provider"))


if __name__ == "__main__":
    unittest.main()
