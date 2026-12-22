"""tools/embed_sysapps.py refuses a bad app.toml in the language of the person who builds (a build tool is a process of its own: it chooses the language at its start, as cli/main.py does)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class Language(unittest.TestCase):
    def refused(self, lang):
        with tempfile.TemporaryDirectory(prefix="embed-lang-") as d:
            app = Path(d) / "x"
            app.mkdir()
            (app / "app.toml").write_text('id = "y"\n', encoding="utf-8")
            (app / "main.lua").write_text("", encoding="utf-8")
            r = subprocess.run([sys.executable, str(ROOT / "tools" / "embed_sysapps.py"), str(Path(d) / "out.c"), d],
                               capture_output=True, text=True, env=dict(os.environ, EDGEWEAVE_LANG=lang, PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(r.returncode, 1, r.stderr)
        return r.stderr

    def test_the_reason_follows_the_language_of_the_builder(self):
        self.assertIn("要和目錄名稱一樣", self.refused("zh-TW"))
        self.assertIn("must be the name of the folder", self.refused("en"))


if __name__ == "__main__":
    unittest.main()
