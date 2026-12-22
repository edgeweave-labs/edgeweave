"""app.toml: an optional need whose kind this Hub's contract does not know is left out of the loaded needs (and named), not a load error; a required one is still refused.

Same class as the launch (tests/test_bind_unknown_optional.py): newer firmware or a newer app adds an optional capability kind and an older Hub must still read, pack and check the app.
"""
import tempfile
import unittest
from pathlib import Path

from hub import msg
from hub.apphost import AppError, load_app

UNKNOWN = "net.cellular-not-in-this-contract"
SCREEN = '[needs.s]\nkind = "display.scene"\ncount = "all"\n'


def make_app(tmp, toml):
    d = Path(tmp) / "t"
    d.mkdir()
    (d / "app.toml").write_text(toml, encoding="utf-8")
    (d / "main.lua").write_text('local weave = require "weave"\n', encoding="utf-8")
    return d


class LoadUnknownOptional(unittest.TestCase):
    def test_optional_unknown_kind_is_dropped_and_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = load_app(make_app(tmp, 'id = "t"\n' + SCREEN + '[needs.cell]\nkind = "%s"\ncount = "one"\noptional = true\n' % UNKNOWN))
        self.assertEqual(set(a["needs"]), {"s"})
        self.assertEqual(a.get("unknown_optional"), {"cell": UNKNOWN})

    def test_known_kinds_leave_nothing_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = load_app(make_app(tmp, 'id = "t"\n' + SCREEN))
        self.assertEqual(a.get("unknown_optional"), {})

    def test_required_unknown_kind_is_still_refused(self):
        self.addCleanup(msg.reset, msg.use("zh-TW"))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(AppError) as cm:
                load_app(make_app(tmp, 'id = "t"\n' + SCREEN + '[needs.cell]\nkind = "%s"\ncount = "one"\n' % UNKNOWN))
        self.assertIn("不在契約", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
