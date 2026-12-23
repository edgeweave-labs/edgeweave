"""tools/embed_sysapps.py refuses a bad app.toml in the language of the person who builds (a build tool is a process of its own: it chooses the language at its start, as cli/main.py does)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import sdk_path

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


class OnlyTheDescriptionTests(unittest.TestCase):
    def test_a_build_needs_no_hub_and_no_connection_layer(self):
        """A board repository builds with the SDK that it has pinned, which may be older than the one of the platform: what only a running Hub needs of the SDK must not stop a build."""
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            sdk, app = Path(d) / "sdk", Path(d) / "apps" / "one"
            sdk.mkdir()
            for p in sdk_path.SDK_ROOT.iterdir():
                if p.name != "link":
                    (sdk / p.name).symlink_to(p.resolve())
            app.mkdir(parents=True)
            (app / "app.toml").write_text('id = "one"\n', encoding="utf-8")
            (app / "main.lua").write_text("", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            r = subprocess.run([sys.executable, str(ROOT / "tools" / "embed_sysapps.py"), str(Path(d) / "out.c"), str(app.parent)],
                               env={**env, "EDGEWEAVE_SDK": str(sdk)}, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr[-600:])
            self.assertIn("{m_one, ", (Path(d) / "out.c").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
