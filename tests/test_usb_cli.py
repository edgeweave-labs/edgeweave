"""`weave device usb`: the command line on the USB cable. The device here is a small stand-in for the far end of the frames (link/usbdebug.py) on a pty; the real device side, with the same client, is tested in the
SDK (tests/test_ew_usbdbg.py) and against the whole system layer in the Metalio product (tests/test_usb_debug.py). No test here opens a real serial port: the list of ports is always given."""
import contextlib
import io
import json
import os
import tempfile
import threading
import tty
import unittest
import zlib
from base64 import b64decode, b64encode
from pathlib import Path
from unittest import mock

from cli import device, main, usbdev
from contract import cbor
from link import usbdebug

W, H = 8, 4


class FarEnd:
    """Answers whole requests on a pty the way the device does; `calls` is what it was asked."""

    def __init__(self, silent=False):
        self.master, self.slave = os.openpty()
        tty.setraw(self.slave)
        self.path = os.ttyname(self.slave)
        self.calls, self.silent, self.locked, self.uptime, self.installed, self.files = [], silent, False, 5000, [], None
        self.settings = [{"key": "standby", "label": "待機時間", "kind": "choice", "value": "3 分鐘", "options": ["3 分鐘", "10 分鐘"]},
                         {"key": "sound", "label": "提示音", "kind": "toggle", "value": True}, {"key": "every", "label": "更新", "kind": "number", "value": 30}]
        self.stop = False
        self.t = threading.Thread(target=self.run, daemon=True)
        self.t.start()

    def close(self):
        self.stop = True
        self.t.join(5)
        os.close(self.slave)
        os.close(self.master)

    def answer(self, k, m, a):
        self.calls.append((k, m, a))
        px = bytes(i % 2 for i in range(W * H))
        if (k, m) == ("usb.debug", "hello"):
            return {"protocol": 1, "name": "desk", "node_id": "00000000000000aa", "boot_id": "b1", "version": "v9.9.9", "uptime_ms": self.uptime, "width": W, "height": H, "keys": ["left"], "locked": self.locked, "foreground": "home"}
        if (k, m) == ("display.scene", "snapshot"):
            from cli import imaging
            return {"width": W, "height": H, "palette": ["white", "black"], "pixels": px, "sha256": imaging.sha256(px), "node_id": 0xaa, "boot_id": "b1"}
        if k == "usb.debug" and m in ("lock", "unlock"):
            self.locked = m == "lock"
        if (k, m) == ("usb.debug", "restart"):
            self.uptime = 100
        if k == "usb.debug":
            return {"ok": True, "locked": self.locked}
        if (k, m) == ("sys.status", "get"):
            return {"battery": 77, "boots": 12}
        if (k, m) == ("sys.debug", "status"):
            return {"enabled": True, "on_power": False, "budget_left_min": 21, "usb": True}
        if (k, m) == ("sys.settings", "system") or (k, m) == ("sys.settings", "app"):
            return {"ok": True, "items": self.settings}
        if (k, m) == ("sys.settings", "set") or (k, m) == ("sys.settings", "app_set"):
            return {"ok": True}
        if (k, m) == ("sys.apps", "launch"):
            return {"ok": True, "foreground": a["id"]} if a["id"] != "gone" else {"ok": False, "error": "no such app"}
        if (k, m) == ("sys.log", "tail"):
            rows = [{"seq": i, "text": "line %d" % i} for i in range(1, 91)]
            got = rows[-a["lines"]:] if a["after"] < 0 else [r for r in rows if r["seq"] > a["after"]][:a["lines"]]
            return {"lines": got, "epoch": 5, "next": got[-1]["seq"] if got else 90, "dropped": 0, "more": False, "reset": False}
        if k == "sys.install":
            if m == "begin":
                self.files = a
            if m == "commit":
                self.installed = [{"id": self.files["id"], "version": "1.0", "rev": self.files["rev"], "store": self.files["target"], "prev": False}]
            if m == "remove":
                self.installed = []
            return {"begin": {"ok": True, "chunk_max": 4096}, "status": {"state": "done"}, "list": {"apps": self.installed, "total": len(self.installed)}}.get(m, {"ok": True})
        return None

    def run(self):
        buf, parts = b"", {}
        os.set_blocking(self.master, False)
        while not self.stop:
            try:
                buf += os.read(self.master, 65536)
            except BlockingIOError:
                threading.Event().wait(0.002)
                continue
            except OSError:
                return
            *lines, buf = buf.split(b"\n")
            for ln in lines:
                f = ln.strip().split(b" ")
                if len(f) != 6 or f[0] != b"@ewq" or self.silent:
                    continue
                data = b64decode(f[4])
                self.send(b"@ewa %s %s ok" % (f[1], f[2]))
                parts[int(f[2], 16)] = data
                if f[3] == b"e":
                    req = cbor.loads(b"".join(parts[i] for i in sorted(parts)))
                    parts = {}
                    r = self.answer(req["k"], req["m"], req["a"])
                    out = cbor.dumps({"ok": True, "result": r} if r is not None else {"ok": False, "error": "not_allowed: %s.%s" % (req["k"], req["m"])})
                    pieces = [out[i:i + 300] for i in range(0, len(out), 300)]
                    for i, p in enumerate(pieces):
                        self.send(b"@ewr %s %04x %s %s" % (f[1], i, b"er" if i == len(pieces) - 1 else b"mr", b64encode(p)))

    def send(self, body):
        os.set_blocking(self.master, True)
        os.write(self.master, b"\n" + body + b" %08x\n" % zlib.crc32(body))
        os.set_blocking(self.master, False)


class UsbCli(unittest.TestCase):
    def setUp(self):
        self.d = FarEnd()
        self.addCleanup(self.d.close)
        self.env = mock.patch.dict(os.environ, {"EDGEWEAVE_LANG": "en"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def weave(self, *args, ports=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(device, "list_ports", lambda: [{"path": self.d.path, "by_id": "usb-Espressif_USB_JTAG_serial_debug_unit_AA"}] if ports is None else ports):
            try:
                code = main.main(["device", "usb", *args])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def data(self, *args):
        code, out, err = self.weave(*args, "--json")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    def asked(self):
        return [(k, m) for k, m, _ in self.d.calls]

    def test_status_names_the_device_and_the_time_left(self):
        code, out, _ = self.weave("status")
        self.assertEqual(code, 0)
        for needle in ("desk", "v9.9.9", "00000000000000aa", "home", "77%", "21 minutes"):
            self.assertIn(needle, out)
        self.assertEqual(self.data("status")["hello"]["keys"], ["left"])

    def test_a_screenshot_is_a_png_with_evidence(self):
        with tempfile.TemporaryDirectory() as t:
            r = self.data("shot", "-o", t + "/a.png")
            self.assertTrue(r["sha256_verified"])
            from PIL import Image
            with Image.open(t + "/a.png") as im:
                self.assertEqual(im.size, (W, H))

    def test_keys_and_touches(self):
        self.weave("key", "left", "--how", "long")
        self.weave("tap", "3", "2")
        self.weave("swipe", "0", "0", "7", "3", "--ms", "80")
        acts = [(m, a) for k, m, a in self.d.calls if k == "usb.debug"]
        self.assertEqual(acts[0], ("key", {"key": "left", "how": "long"}))
        self.assertEqual(acts[1], ("touch", {"kind": "tap", "x": 3, "y": 2}))
        self.assertEqual((acts[2][1]["kind"], acts[-2][1]["kind"], acts[-1][1]), ("down", "move", {"kind": "up", "x": 7, "y": 3}))
        self.assertEqual((acts[-2][1]["x"], acts[-2][1]["y"]), (7, 3))

    def test_a_locked_device_is_said(self):
        self.assertEqual(self.weave("lock")[0], 0)
        self.assertIn("unlock", self.weave("key", "left")[1])

    def test_the_last_lines_of_the_log_in_order_and_no_more_than_asked(self):
        _, out, _ = self.weave("log", "-n", "85")
        self.assertEqual(out.splitlines(), ["line %d" % i for i in range(6, 91)])
        self.assertEqual(self.weave("log", "-n", "2")[1].splitlines(), ["line 89", "line 90"])

    def test_settings_are_typed_by_the_device_s_own_declaration(self):
        for key, text, want in (("standby", "10 分鐘", "10 分鐘"), ("sound", "off", False), ("every", "45", 45)):
            self.assertEqual(self.weave("set", key, text)[0], 0)
            self.assertEqual(self.d.calls[-1], ("sys.settings", "set", {"key": key, "value": want}))
        self.weave("set", "every", "5", "--app", "todo")
        self.assertEqual(self.d.calls[-1], ("sys.settings", "app_set", {"id": "todo", "key": "every", "value": 5}))
        n = self.asked().count(("sys.settings", "set"))
        for key, text in (("standby", "soon"), ("sound", "maybe"), ("every", "x"), ("nothere", "1")):
            code, _, err = self.weave("set", key, text)
            self.assertEqual(code, 1)
            self.assertIn(key, err)
        self.assertEqual(self.asked().count(("sys.settings", "set")), n)                       # nothing was sent

    def test_install_and_remove_are_read_back(self):
        with tempfile.TemporaryDirectory() as t:
            app = Path(t) / "hi"
            app.mkdir()
            (app / "app.toml").write_text('id = "hi"\nname = "Hi"\nversion = "1.0"\n[needs.screen]\nkind = "display.scene"\ncount = "one"\n', encoding="utf-8")
            (app / "main.lua").write_text('local weave = require "weave"\nweave.log("hi")\n', encoding="utf-8")
            r = self.data("install", str(app), "--permission", "net=auto")
            self.assertEqual((r["id"], r["store"]), ("hi", "sd"))
            self.assertRegex(self.d.files["rev"], r"^[0-9a-f]{40}$")
            self.assertEqual(self.d.files["perms"], {"net": "auto"})
            self.assertEqual({f["p"] for f in self.d.files["files"]}, {"app.cbor", "app.toml", "main.lua"})
            self.assertEqual(self.weave("install", str(app), "--permission", "net=always")[0], 1)
            self.assertEqual(self.weave("install", t)[0], 1)
        self.assertEqual(self.weave("remove", "hi")[0], 0)

    def test_a_refusal_of_the_device_is_the_answer(self):
        code, _, err = self.weave("launch", "gone")
        self.assertEqual((code, "no such app" in err), (1, True))
        code, _, err = self.weave("call", "net.wifi", "known")
        self.assertEqual((code, "not_allowed" in err), (1, True))
        self.assertEqual(self.weave("call", "sys.status", "get", "[1]")[0], 1)

    def test_a_reboot_is_proved_by_the_uptime(self):
        self.d.uptime = 10 ** 7
        self.assertEqual(self.weave("reboot", "--wait", "5")[0], 0)
        self.d.uptime = 10 ** 7
        real = self.d.answer
        self.d.answer = lambda k, m, a: {"ok": True} if m == "restart" else real(k, m, a)       # says yes and does nothing
        code, _, err = self.weave("reboot", "--wait", "1.5")
        self.assertEqual((code, "did not restart" in err), (1, True))

    def test_a_closed_device_tells_how_to_open_it(self):
        self.d.silent = True
        with mock.patch.object(usbdebug.Client, "ACK_S", 0.02):
            code, _, err = self.weave("status")
        self.assertEqual(code, 1)
        self.assertIn("Open Debug Mode on the device", err)

    def test_which_port(self):
        jtag = "usb-Espressif_USB_JTAG_serial_debug_unit_"
        self.assertEqual(usbdev.pick([{"path": "/dev/ttyUSB0", "by_id": "usb-1a86_x"}, {"path": "/dev/ttyACM0", "by_id": jtag + "A"}]), "/dev/ttyACM0")
        self.assertEqual(usbdev.pick([], "/dev/x"), "/dev/x")
        self.assertEqual(self.weave("status", ports=[])[0], 1)
        self.assertEqual(self.weave("status", ports=[{"path": "/dev/no1", "by_id": jtag + "A"}, {"path": "/dev/no2", "by_id": jtag + "B"}])[0], 1)
        self.assertEqual(self.d.calls, [])
        self.assertEqual(self.weave("--port", self.d.path, "status", ports=[])[0], 0)
        self.assertEqual(self.weave("status", "--port", self.d.path, ports=[])[0], 0)

    def test_a_port_in_use_is_said_and_not_shared(self):
        from link.usbport import Port
        with Port(self.d.path):
            code, _, err = self.weave("status")
        self.assertEqual((code, "in use" in err), (1, True))


if __name__ == "__main__":
    unittest.main()
