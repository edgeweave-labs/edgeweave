"""hub.launcher: Hub 當用戶端，經啟動器的區網 JSON API 管理 app（列出／安裝／切換／刪除）。

用假的啟動器（照 recovery/main/lan_api.c 的合約）在本機跑：不接玩具。
另驗板子包 board.toml（sys.launcher 種類）用平台契約驗得過。
"""
import asyncio
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import contract
from contract import boardprofile
from hub.launcher import Launcher
from tests.support_deploy import ProdEnv

GRID = 3000


class FakeToy:
    """照 lan_api.c 合約的最小啟動器：8 格先到先得，記 id/name/version/source/size/sha。"""

    def __init__(self):
        self.apps = {}
        self.active = None
        self.seq = 0
        self.server = HTTPServer(("127.0.0.1", 0), self.handler())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self):
        host, port = self.server.server_address
        return "http://%s:%d" % (host, port)

    def free(self):
        return GRID - sum(a["size"] for a in self.apps.values())

    def handler(self):
        toy = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, doc):
                body = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > 4096:
                    return None
                try:
                    return json.loads(self.rfile.read(length).decode())
                except ValueError:
                    return None

            def do_GET(self):
                if self.path != "/api/apps":
                    return self._json(404, {})
                self._json(200, {"active": toy.active or "",
                                 "free": toy.free(),
                                 "apps": [dict(a) for a in toy.apps.values()]})

            def do_POST(self):
                doc = self._body()
                if doc is None:
                    return self._json(400, {})
                if self.path == "/api/install":
                    size = doc.get("size")
                    sha = doc.get("sha256", "")
                    if (not isinstance(size, int) or size <= 0 or
                            not isinstance(sha, str) or len(sha) != 64):
                        return self._json(400, {})
                    if size == 9999:
                        return self._json(500, {"code": "busy"})
                    if size > toy.free():
                        return self._json(500, {"code": "no_space"})
                    toy.seq += 1
                    rid = "a%d" % toy.seq
                    toy.apps[rid] = {"id": rid, "name": doc.get("name") or rid,
                                     "version": doc.get("version") or "",
                                     "source": doc.get("source") or "",
                                     "size": size, "sha256": sha, "wifi_mode": 0}
                    return self._json(202, {"id": rid})
                rid = doc.get("id")
                if self.path == "/api/switch":
                    if rid not in toy.apps:
                        return self._json(404, {})
                    toy.active = rid
                    return self._json(200, {"ok": True})
                if self.path == "/api/delete":
                    if rid not in toy.apps:
                        return self._json(404, {})
                    del toy.apps[rid]
                    if toy.active == rid:
                        toy.active = None
                    return self._json(200, {"ok": True, "free": toy.free()})
                return self._json(404, {})

        return H

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *a):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 120))


PACK = Path(__file__).resolve().parent.parent.parent / "edgeweave-board-aipassport"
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
        data, problems = boardprofile.load_and_validate(str(PACK / "board.toml"))
        self.assertEqual(problems, [])
        self.assertEqual(data["id"], "ai-passport-c3")
        kinds = [c["kind"] for c in data["capability"]]
        self.assertIn("sys.launcher", kinds)
        self.assertIn("display.scene", kinds)
        self.assertNotIn("device", data)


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
                    self.assertEqual(r["free"], GRID - 1000)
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
