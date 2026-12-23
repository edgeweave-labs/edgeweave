"""The guides' examples can be copied and run: this file loads the write-an-app
manifest through the same loader the Hub uses. When the contract changes the
test turns red, so the guide cannot silently go stale."""
import re
import tempfile
import unittest
from pathlib import Path

import contract
from hub.apphost import load_app
from tests.support import ROOT


class WriteAnAppTests(unittest.TestCase):
    def test_the_manifest_in_the_guide_loads(self):
        text = (ROOT / "docs" / "guides" / "write-an-app.md").read_text(encoding="utf-8")
        blocks = re.findall(r"```toml\n(.*?)```", text, re.S)
        self.assertEqual(len(blocks), 1)
        lua = re.findall(r"```lua\n(.*?)```", text, re.S)
        self.assertTrue(lua)                              # the page shows the program, not just the manifest
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "app.toml").write_text(blocks[0], encoding="utf-8")
            (Path(tmp) / "main.lua").write_text("\n".join(lua), encoding="utf-8")
            app = load_app(Path(tmp))
        # The page's program asks for exactly these three; the kinds must match too.
        self.assertEqual({name: need["kind"] for name, need in app["needs"].items()},
                         {"screen": "display.scene", "text": "raster.text", "net": "net.http"})
        for name in ("screen", "text", "net"):
            self.assertIn('weave.need("%s")' % name, "\n".join(lua))
        # Every need() in the page's programs names a need the manifest declares:
        # an undeclared name errors at runtime ("app.toml 沒有宣告需要 ..."), so a
        # renamed need must change the programs too, not just the manifest.
        asked = set(re.findall(r'weave\.need\("([^"]+)"\)', "\n".join(lua)))
        self.assertTrue(asked)
        self.assertEqual(asked - set(app["needs"]), set())
        # The guide pins the current contract: a contract bump turns this red on purpose.
        self.assertEqual(app["requires_contract"], contract.version())


if __name__ == "__main__":
    unittest.main()
