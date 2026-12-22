"""hub.launcher: Hub 當用戶端，經啟動器的區網 JSON API 管理 app（列出／安裝／切換／刪除）。

用假的啟動器（照 recovery/main/lan_api.c 的合約）在本機跑：不接玩具。
另驗板子包 board.toml（sys.launcher 種類）用平台契約驗得過。
"""
import asyncio
import io
import threading
import unittest
from http.server import HTTPServer

import contract
from contract import boardprofile
from hub.launcher import Launcher
from tests.fake_device import launcher
from tests.fake_device.node import FakeDevice
from tests.paths import FIXTURE_BOARDS
from tests.support_deploy import ProdEnv

GRID = 3 * 4096          # 註冊表和玩具一樣 4K 對齊：一個 1000 bytes 的 app 佔 4096


class FakeToy:
    """照 lan_api.c 合約的假啟動器：狀態機是 tests/fake_device/launcher 共用的註冊表。"""

    def __init__(self):
        self.registry = launcher.LauncherRegistry(grid_size=GRID)
        base = launcher.make_handler(self.registry)

        class H(base):
            def do_POST(self):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                # 測試專用：size 9999 模擬玩具下載中（busy），只在這裡有，產品碼沒有。
                if 0 < length <= 4096 and self.path == "/api/install":
                    raw = self.rfile.read(length)
                    if b"9999" in raw:
                        return self._json(500, {"code": "busy"})
                    self.rfile = io.BytesIO(raw)
                return base.do_POST(self)

        self.handler_class = H
        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.server.server_address
        return "http://%s:%d" % (host, port)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


PACK = FIXTURE_BOARDS / "ai-passport-c3.toml"
SHA = "ab" * 32


class LauncherEnv(ProdEnv):
    async def _boot(self):
        await super()._boot()
        self.control.extensions["launcher"] = Launcher(self.hub, self.control)

    async def launch(self, method, timeout=30, **args):
        return await self.tool.rpc(self.tool.hub_id, "launcher", method, args, timeout=timeout)


def conforms(case, method, result):
    spec = contract.load()["capabilities"]["hub.launcher"]["methods"][method]["result"]
    case.assertEqual(set(result) - set(spec), set(), "%s answers fields the contract does not list" % method)


class ContractTests(unittest.TestCase):
    def test_kinds_exist(self):
        c = contract.load()["capabilities"]
        self.assertIn("sys.launcher", c)
        self.assertIn("hub.launcher", c)
        self.assertEqual(sorted(c["hub.launcher"]["methods"]), ["install", "list", "remove", "switch"])

    def test_board_validates(self):
        data, problems = boardprofile.load_and_validate(str(PACK))
        self.assertEqual(problems, [])
        self.assertEqual(data["id"], "ai-passport-c3")
        kinds = [c["kind"] for c in data["capability"]]
        self.assertIn("sys.launcher", kinds)
        self.assertIn("display.scene", kinds)
        self.assertEqual([c["id"] for c in data["capability"] if c["kind"] == "input.button"], ["key_up", "key_down", "key_ok"])


class LauncherTests(unittest.TestCase):
    def test_list_install_switch_remove(self):
        async def go():
            with FakeToy() as toy:
                async with LauncherEnv() as env:
                    r = await env.launch("list", launcher=toy.url)
                    conforms(self, "list", r)
                    self.assertEqual((r["ok"], r["apps"], r["free"]), (True, [], GRID))
                    r = await env.launch("install", launcher=toy.url, file=toy.url + "/f.bin",
                                         size=1000, sha256=SHA, name="demo", source="test:1")
                    conforms(self, "install", r)
                    self.assertTrue(r["ok"])
                    rid = r["id"]
                    r = await env.launch("list", launcher=toy.url)
                    self.assertEqual([(a["id"], a["name"]) for a in r["apps"]], [(rid, "demo")])
                    self.assertEqual(r["free"], GRID - 4096)
                    r = await env.launch("switch", launcher=toy.url, id=rid)
                    conforms(self, "switch", r)
                    self.assertTrue(r["ok"])
                    r = await env.launch("list", launcher=toy.url)
                    self.assertEqual(r["active"], rid)
                    r = await env.launch("remove", launcher=toy.url, id=rid)
                    conforms(self, "remove", r)
                    self.assertEqual((r["ok"], r["free"]), (True, GRID))
        run(go())

    def test_errors(self):
        async def go():
            with FakeToy() as toy:
                async with LauncherEnv() as env:
                    r = await env.launch("install", launcher=toy.url, file=toy.url + "/f.bin",
                                         size=1000, sha256="zz")
                    self.assertEqual((r["ok"], r["code"]), (False, "bad_args"))
                    r = await env.launch("install", launcher="ftp://x", file=toy.url + "/f.bin",
                                         size=1000, sha256=SHA)
                    self.assertEqual((r["ok"], r["code"]), (False, "bad_args"))
                    r = await env.launch("switch", launcher=toy.url, id="a9")
                    self.assertEqual((r["ok"], r["code"]), (False, "not_found"))
                    r = await env.launch("remove", launcher=toy.url, id="a9")
                    self.assertEqual((r["ok"], r["code"]), (False, "not_found"))
                    r = await env.launch("list", launcher="http://127.0.0.1:1/")
                    self.assertEqual((r["ok"], r["code"]), (False, "unreachable"))
                    big = GRID + 1
                    r = await env.launch("install", launcher=toy.url, file=toy.url + "/f.bin",
                                         size=big, sha256=SHA)
                    self.assertEqual((r["ok"], r["code"]), (False, "no_space"))
                    r = await env.launch("install", launcher=toy.url, file=toy.url + "/f.bin",
                                         size=9999, sha256=SHA)
                    self.assertEqual((r["ok"], r["code"]), (False, "busy"))
        run(go())


class SimTests(unittest.TestCase):
    def test_sim_node_builds_and_runs_the_launcher_registry(self):
        n = FakeDevice(str(PACK), "x", "t")
        kinds = {c["kind"]: c for c in n.caps}
        self.assertIn("sys.launcher", kinds)
        self.assertEqual(kinds["sys.launcher"]["methods"], [])
        prov = n.providers["launcher"]
        r = prov.m_install({"size": 1000, "sha256": SHA, "name": "demo"})
        self.assertTrue(r["ok"])
        rid = r["id"]
        r = prov.m_list({})
        self.assertEqual([(a["id"], a["name"]) for a in r["apps"]], [(rid, "demo")])
        self.assertEqual(r["active"], rid)
        r = prov.m_switch({"id": "a9"})
        self.assertEqual((r["ok"], r["code"]), (False, "not_found"))
        r = prov.m_remove({"id": rid})
        self.assertTrue(r["ok"])
        r = prov.m_install({"size": 0, "sha256": SHA})
        self.assertEqual((r["ok"], r["code"]), (False, "bad_args"))
