"""工作台把序列埠當機文字交給 Hub，Hub 只轉呼既有的 decode_idf_panic。

能力 id 是 hub.serial，方法 decode，permission 是 read，參數 text。
工作台路由是 POST /api/serial/decode，由 serialview.mount(srv, decode) 掛上；decode 吃一段文字。
"""
import asyncio
import http.client
import importlib.util
import json
import unittest
from pathlib import Path
from unittest import mock

from hub.client import RpcError
from tests.support import ROOT


def post(port, body, lang="en"):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    raw = json.dumps(body).encode("utf-8")
    conn.request("POST", "/api/serial/decode", raw, {"Content-Type": "application/json", "X-Weave-Wb": "1", "X-Weave-Lang": lang})
    resp = conn.getresponse()
    data = resp.read()
    status = resp.status
    conn.close()
    return status, data



class ReaderLanguage(unittest.TestCase):
    """What a module of hub/ says during a request of the workbench is in the language of that browser, and so is why a crash was not decoded."""

    def test_the_reason_and_the_errors_follow_the_request(self):
        from hub import crashdecode, msg
        from workbench import serialview
        from workbench.httpd import Server

        async def decode(text):
            if text == "gone":
                raise ConnectionError(msg.M("client.closed"))
            return crashdecode.decode_panic("/nonexistent", [text])

        async def go():
            srv = Server("127.0.0.1", 0)
            serialview.mount(srv, decode)
            port = await srv.start()
            try:
                return [json.loads((await asyncio.to_thread(post, port, {"text": t}, lang))[1]) for t in ("task=a cause=1", "gone") for lang in ("en", "zh-TW")]
            finally:
                await srv.stop()
        en, zh, en_gone, zh_gone = asyncio.run(go())
        self.assertEqual((en["state"], zh["state"]), (crashdecode.NO_ADDR, crashdecode.NO_ADDR))
        self.assertIn("no address", en["reason"])
        self.assertIn("沒有位址", zh["reason"])
        self.assertIn("The connection ended", en_gone["error"])
        self.assertIn("連線結束", zh_gone["error"])


class SizeOfTheText(unittest.TestCase):
    def test_a_text_that_would_not_fit_into_one_message_is_refused_here(self):
        """Counted in bytes, with room for what goes around it: what passes here can be sent to the Hub."""
        from contract import cbor
        from hub import crashdecode
        from link import session
        from workbench import serialview
        from workbench.httpd import Server
        got = []

        async def decode(text):
            got.append(len(cbor.dumps({"id": 1, "to": 1, "cap": "serial", "method": "decode", "args": {"text": text}})))
            return crashdecode.decode_panic("/nonexistent", ["x"])

        async def go():
            srv = Server("127.0.0.1", 0)
            serialview.mount(srv, decode)
            port = await srv.start()
            try:
                return [(await asyncio.to_thread(post, port, {"text": t}))[0] for t in ("x" * serialview.MAX_TEXT, "x" * (serialview.MAX_TEXT + 1), "\u4e2d" * (serialview.MAX_TEXT // 3 + 1))]
            finally:
                await srv.stop()
        self.assertEqual(asyncio.run(go()), [200, 400, 400])
        self.assertEqual(len(got), 1)
        self.assertLess(got[0], session.DEFAULT_MAX_MESSAGE - 1000)


class SerialContract(unittest.TestCase):
    def test_hub_serial_decode_is_a_read_method(self):
        import hub  # noqa: F401  registers platform contract extras
        import contract
        contract.reset()
        cap = contract.load()["capabilities"].get("hub.serial")
        self.assertIsNotNone(cap)
        self.assertEqual(cap.get("permission"), "read")
        method = (cap.get("methods") or {}).get("decode")
        self.assertIsNotNone(method)
        self.assertEqual((method.get("args") or {}).get("text"), "text")
        for key in ("state", "reason", "app", "elf", "addrs", "frames"):
            self.assertIn(key, method.get("result") or {})
        plugins = (ROOT / "plugins" / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("set_extras", plugins)
        self.assertIn("serialdecode", plugins)


class SerialHandler(unittest.TestCase):
    def test_decode_forwards_the_text_and_does_not_own_elf_lookup(self):
        self.assertIsNotNone(importlib.util.find_spec("hub.serialdecode"))
        src = (ROOT / "hub" / "serialdecode.py").read_text(encoding="utf-8")
        self.assertRegex(src, r"crashdecode\.decode_idf_panic\s*\(")
        self.assertNotIn("find_elf", src)
        self.assertNotIn("run_addr2line", src)
        self.assertNotIn("resets.jsonl", src)
        from hub import crashdecode, serialdecode
        fake = {"state": "ok", "reason": None, "app": "a" * 64, "elf": "a" * 64,
                "addrs": ["0x42001234"],
                "frames": [{"addr": "0x42001234", "func": "app_main", "file": "main.c", "line": 3, "inlined": False}]}
        with mock.patch.object(crashdecode, "decode_idf_panic", return_value=fake) as caught:
            out = serialdecode.decode("THE TEXT")
            if asyncio.iscoroutine(out):
                out = asyncio.run(out)
        self.assertEqual(out["frames"][0]["func"], "app_main")
        blob = " ".join(str(a) for a in caught.call_args.args)
        blob += " " + " ".join(str(a) for a in caught.call_args.kwargs.values())
        self.assertIn("THE TEXT", blob)


class SerialRoute(unittest.TestCase):
    def test_post_returns_frames_and_a_plain_failure(self):
        self.assertIsNotNone(importlib.util.find_spec("workbench.serialview"))
        self.assertIn("serialview", (ROOT / "workbench" / "server.py").read_text(encoding="utf-8"))
        deploy = (ROOT / "hub" / "stack.py").read_text(encoding="utf-8")
        self.assertIn("serialdecode", deploy)
        self.assertRegex(deploy, r"""extensions\[\s*['"]serial['"]\s*\]""")
        self.assertIn("NightWash.from_env(", deploy)
        from workbench import serialview
        from workbench.httpd import Server

        seen = []

        async def decode(text):
            seen.append(text)
            if text == "boom":
                raise RpcError("disk broke")                   # what a call of the Hub fails with (hub/client.py)
            return {"state": "ok", "reason": None, "app": None, "elf": None, "addrs": ["0x42001234"],
                    "frames": [{"addr": "0x42001234", "func": "app_main", "file": "main.c", "line": 10, "inlined": False}]}

        async def go():
            srv = Server("127.0.0.1", 0)
            serialview.mount(srv, decode)
            await srv.start()
            try:
                return srv.port, await asyncio.to_thread(post, srv.port, {"text": "Guru Meditation Error: x"})
            finally:
                await srv.stop()

        _port, (status, raw) = asyncio.run(go())
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["frames"][0]["func"], "app_main")
        self.assertEqual(seen, ["Guru Meditation Error: x"])

        async def go_empty():
            srv = Server("127.0.0.1", 0)
            serialview.mount(srv, decode)
            await srv.start()
            try:
                return await asyncio.to_thread(post, srv.port, {"text": ""})
            finally:
                await srv.stop()

        status, raw = asyncio.run(go_empty())
        self.assertEqual(status, 400)
        self.assertNotIn(b"Traceback", raw)

        async def go_boom():
            srv = Server("127.0.0.1", 0)
            serialview.mount(srv, decode)
            await srv.start()
            try:
                return await asyncio.to_thread(post, srv.port, {"text": "boom"})
            finally:
                await srv.stop()

        status, raw = asyncio.run(go_boom())
        failed = json.loads(raw.decode("utf-8"))
        self.assertEqual(status, 200)
        self.assertFalse(failed["ok"])
        self.assertNotIn("Traceback", raw.decode("utf-8"))
        self.assertIsInstance(failed.get("error") or failed.get("reason"), str)
        self.assertTrue(failed.get("error") or failed.get("reason"))
