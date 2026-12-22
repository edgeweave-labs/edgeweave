"""A rule for a whole text ends in \\Z. The `$` of Python also matches before a line feed that ends the text: a name with a line feed behind it would pass the rule and become a file name, a
header or a line of a file."""
import re
import unittest

from hub import devices, settingsdecl
from hub.deploysrc import VERSION_RE
from plugins import appsource, loader
from tests.support import ROOT
from vibe import store

SOURCES = ("hub", "plugins", "hostnode", "vibe", "cli", "workbench", "boardai", "i18n")
WHOLE = re.compile(r"""r(["'])\^((?:(?!\1).)*)\$\1""")
READERS = {                     # these read lines or sentences, they do not decide whether something is a name
    ("cli/timeline.py", r"trace-(\d{8}-\d{6})\.jsonl"), ("vibe/engine.py", r"\s*(回到上一版|上一版|回上一版|undo)\s*[。.!！]?\s*"), ("vibe/engine.py", r"\s*回到第\s*(\d+)\s*版\s*[。.!！]?\s*")}


class PatternTests(unittest.TestCase):
    def test_a_line_feed_behind_a_name_is_no_part_of_it(self):
        for rule, name in ((devices.NAME_RE, "frame-1"), (settingsdecl.KEY_RE, "city"), (VERSION_RE, "1.2"), (appsource.APP_NAME_RE, "clock"), (loader.ID_RE, "home"), (store.NAME_RE, "clock")):
            with self.subTest(rule.pattern):
                self.assertTrue(rule.match(name))
                self.assertFalse(rule.match(name + "\n"))

    def test_no_rule_ends_in_a_dollar(self):
        found = []
        for d in SOURCES:
            for p in sorted((ROOT / d).rglob("*.py")):
                for m in WHOLE.finditer(p.read_text(encoding="utf-8")):
                    if (str(p.relative_to(ROOT)), m.group(2)) not in READERS:
                        found.append("%s: %s" % (p.relative_to(ROOT), m.group(0)))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
