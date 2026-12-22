"""What the pages of a process that serves other people do not say (plugins/offers.py told): where files are on this computer and how its Hub is reached. On your own computer they say it.
And an address in the browser that nobody made on purpose still opens a page."""
import json
import re
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from plugins import offers
from tests.support import ROOT
from workbench import server
from workbench.core import Workbench
from workbench.httpd import Request

NODE = shutil.which("node")
MODEL = 'id = "x1"\nname = "x"\nchip = "none"\n\n[[capability]]\nid = "t"\nkind = "sense.temperature"\n'
LISTEN = {"n": 1, "ev": "hub_listen", "host": "127.0.0.1", "port": 40123, "platform": {"commit": "abc"}}


class ToldTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(prefix="ew-told-", dir="/var/tmp")
        self.addCleanup(t.cleanup)
        self.addCleanup(offers.everything)
        self.dir = Path(t.name)

    async def _said(self):
        wb = Workbench({"host": "127.0.0.1", "port": 40123, "token": "t", "platform": {"commit": "abc"}}, [])
        wb.timeline.append({"n": 1, "raw": dict(LISTEN)})
        srv = server.build(wb)

        async def ask(method, path, body=None):
            r = await srv._dispatch(Request(method, path, {}, {}, json.dumps(body or {}).encode()))
            return json.loads(r.body)
        return {"import": await ask("POST", "/api/models/import", {"text": MODEL}), "models": await ask("GET", "/api/models"), "model": await ask("GET", "/api/models/x1"),
                "state": await ask("GET", "/api/state"), "event": await ask("GET", "/api/event/1")}

    async def test_no_path_and_no_port_of_this_computer(self):
        offers.only((), self.dir / "own")
        said = await self._said()
        for what, v in said.items():
            for word in (str(self.dir), str(ROOT), "40123", "commit"):
                self.assertNotIn(word, json.dumps(v), what)
        self.assertEqual((said["model"]["model"]["id"], said["event"]["ev"]), ("x1", "hub_listen"))

    async def test_your_own_computer_says_it(self):
        with unittest.mock.patch.dict("os.environ", {"EDGEWEAVE_BOARDS_DIR": str(self.dir / "mine")}):
            said = await self._said()
        self.assertEqual(said["model"]["model"]["path"], str(self.dir / "mine" / "x1.toml"))
        self.assertEqual(said["models"]["boards_dir"], str(self.dir / "mine"))
        self.assertEqual((said["event"], said["state"]["platform"]["hub"]), (LISTEN, {"commit": "abc"}))


class AddressTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "needs node")
    def test_an_address_that_cannot_be_decoded_still_has_parts(self):
        src = (ROOT / "workbench" / "static" / "app.js").read_text(encoding="utf-8")
        fn = re.search(r"^function hashParts\(.*?^}", src, re.S | re.M)
        self.assertIsNotNone(fn)
        cases = ["", "#", "#/", "#%", "#/models/%E0%A4%A", "#/node/%E5%AD%97", "#/devices/add/a%20b"]
        out = subprocess.run([NODE, "-e", fn[0] + "\nconsole.log(JSON.stringify(%s.map(hashParts)))" % json.dumps(cases)], capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(out.stdout), [[], [], [], ["%"], ["models", "%E0%A4%A"], ["node", "字"], ["devices", "add", "a b"]])
        self.assertEqual([p.name for p in sorted((ROOT / "workbench" / "static").glob("*.js")) if "decodeURIComponent" in p.read_text(encoding="utf-8").replace(fn[0], "")], [])

    def test_a_tab_that_is_not_there_is_the_first_one(self):
        src = (ROOT / "workbench" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("this.tab = tabs.some(([k]) => k === tab) ? tab : 'events'", src)


if __name__ == "__main__":
    unittest.main()
