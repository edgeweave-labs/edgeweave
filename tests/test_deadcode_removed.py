"""Dead code removed 2026-12-12 stays removed: six uncalled definitions are gone.

Re-verified against main @ 671e37e (2026-12-12 盤點員第二輪複查): each qualified
name had zero references repo-wide (main + edgeweave-apps / edgeweave-sdk /
own-plugin / edgeweave-checkout / edgeweave-borrowlink / edgeweave-molt +
deps/edgeweave-sdk, incl. string literals and getattr dispatch) before removal.
Excluded false positives must stay: SimNode.touch_provider is a test-double
interface used cross-repo, workbench route handlers live by registration,
m_* RPC methods live by getattr dispatch, dunders live by protocol.
"""
import importlib.util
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

    def test_ewfont_parse_ewf_gone(self):
        ewfont = load("ewfont_tool", "tools/ewfont.py")
        self.assertFalse(hasattr(ewfont, "parse_ewf"))
        self.assertTrue(hasattr(ewfont, "pack_ewf"))

    def test_field_screen_nodes_gone(self):
        from vibe.field import Field
        self.assertFalse(hasattr(Field, "screen_nodes"))

    def test_touch_provider_kept(self):
        # Excluded false positive: cross-repo test double (edgeweave-apps touch-bar tests).
        from sim.node import SimNode
        self.assertTrue(hasattr(SimNode, "touch_provider"))


if __name__ == "__main__":
    unittest.main()
