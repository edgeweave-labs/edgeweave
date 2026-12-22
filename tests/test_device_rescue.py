"""weave device rescue: a device without a rescue image does not declare sys.firmware.rescue; the command then says so in plain words, sends nothing, and changes nothing."""
import asyncio
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cli import hubfile, main
from hub.client import Client
from hub.hub import Hub

TOKEN = "rescue-test"


class RescueTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-rescue-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def rescue(self, methods, answer=None, lang="en", args=()):
        """The real command line against a device that declares `methods` and answers a rescue with `answer`: (exit code, the JSON, the methods the device was called with)."""
        calls = []

        async def on_rpc(source, req):
            calls.append(req["method"])
            return answer

        def call(out):
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                return main.main(["--json", "device", "rescue", "dev-1", "--hub-file", str(self.dir / "hub.json"), *args])     # always named: without it this verb talks to the Live Hub of the machine

        async def run():
            hub = Hub(TOKEN)
            await hub.start()
            hubfile.write({"host": "127.0.0.1", "port": hub.port, "token": TOKEN, "pid": os.getpid()}, self.dir / "hub.json")
            dev = Client("dev-1", "board-x", [{"id": "fw", "kind": "sys.firmware", "spec": {}, "data": {}, "methods": methods}], TOKEN)
            dev.rpc_handler = on_rpc
            try:
                await dev.connect("127.0.0.1", hub.port)
                out = io.StringIO()
                code = await asyncio.to_thread(call, out)
                return code, json.loads(out.getvalue()), calls
            finally:
                await dev.close()
                await hub.stop()
        with mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": lang, "EDGEWEAVE_STATE_DIR": str(self.dir)}):
            return asyncio.run(asyncio.wait_for(run(), 60))

    def test_a_device_that_declares_no_rescue_has_no_rescue_image_and_is_not_called(self):
        code, r, calls = self.rescue(["status", "restart"], {"ok": True})
        self.assertEqual((code, r["ok"], calls), (1, False, []))
        self.assertIn("dev-1 has no rescue image", r["error"])
        self.assertIn("Nothing was changed", r["error"])
        self.assertNotIn("no_such_method", r["error"])

    def test_the_same_in_chinese(self):
        code, r, calls = self.rescue(["status"], {"ok": True}, lang="zh-TW")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("dev-1 沒有救援映像", r["error"])

    def test_waiting_for_the_device_does_not_change_the_answer(self):
        code, r, calls = self.rescue(["status"], {"ok": True}, args=("--wait", "5"))
        self.assertEqual((code, calls), (1, []))
        self.assertIn("has no rescue image", r["error"])

    def test_older_firmware_that_declares_it_and_answers_not_supported_reads_the_same(self):
        code, r, calls = self.rescue(["status", "rescue"], {"ok": False, "error": "not_supported: no factory image"})
        self.assertEqual((code, calls), (1, ["rescue"]))
        self.assertIn("has no rescue image", r["error"])

    def test_another_refusal_keeps_its_reason(self):
        code, r, _ = self.rescue(["status", "rescue"], {"ok": False, "error": "busy: later"})
        self.assertEqual(code, 1)
        self.assertIn("refused the rescue: busy: later", r["error"])

    def test_a_device_with_a_rescue_image_gets_the_command_once(self):
        code, r, calls = self.rescue(["status", "rescue"], {"ok": True})
        self.assertEqual((code, r["ok"], calls), (0, True, ["rescue"]))


if __name__ == "__main__":
    unittest.main()
