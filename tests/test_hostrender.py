"""Host rendering (hub/hostrender.py) and `weave show` (cli/show.py).

The image element the host sends must make an image-only screen show exactly what the full renderer draws: checked by drawing the result again with the
image-only spec (the same C renderer the simulator and the devices use) and comparing framebuffers. End to end: a Hub, a simulated image-only screen,
`weave show` with --preview, then `weave shot` reads the screen back and its pixels must equal the preview."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import contract
from hub import hostrender
from scene.binding import lib
from tests.support import ROOT, build

WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]

# The AI Passport recovery node's screen (recovery/main/shared/ew_proto.c of the launcher): no fonts, images up to one 1-bpp frame.
SPEC = {"width": 240, "height": 320, "palette": ["white", "black", "red", "yellow", "green", "blue", "gray"], "font_tiers": [],
        "max_elements": 8, "max_mask_bytes": 0, "max_image_bytes": 9600, "refresh": "fast", "sleepy": False, "emissive": True}

SCENE = {"background": "white", "elements": [
    {"kind": "text", "x": 12, "y": 20, "color": "black", "text": "EdgeWeave", "tier": "medium"},
    {"kind": "text", "x": 12, "y": 80, "color": "red", "text": "Hub -> AI Passport", "tier": "small"},
    {"kind": "rect", "x": 10, "y": 130, "w": 120, "h": 40, "color": "blue", "filled": True, "radius": 4},
]}

BOARD = '''id = "test-image-only"
name = "Image-only screen (test)"
chip = "esp32c3"
source = "tests/test_hostrender.py"
status = "verified"

[[capability]]
id   = "screen"
kind = "display.scene"
  [capability.spec]
  width = 240
  height = 320
  palette = ["white", "black", "red", "yellow", "green", "blue", "gray"]
  font_tiers = []
  max_elements = 8
  max_mask_bytes = 0
  max_image_bytes = 9600
  refresh = "fast"
  sleepy = false
  emissive = true

[[capability]]
id   = "key_ok"
kind = "input.button"
  [capability.spec]
  label = "ok"
'''


def spec():
    cdef = contract.load()["capabilities"]["display.scene"]
    return contract.checker().fields(cdef["spec"], SPEC, "spec")


class HostRenderTests(unittest.TestCase):
    def setUp(self):
        build("build/libweave_scene.so")

    def test_image_only(self):
        self.assertTrue(hostrender.image_only(SPEC))
        self.assertFalse(hostrender.image_only(dict(SPEC, font_tiers=["small"])))
        self.assertFalse(hostrender.image_only(dict(SPEC, max_image_bytes=None)))

    def test_screen_refuses_text_but_shows_the_host_drawing_exactly(self):
        sp = spec()
        scene = contract.checker().check("Scene", SCENE)
        res, _ = lib().render(sp, scene)
        self.assertFalse(res.ok)                                    # the image-only screen cannot draw text itself
        out, fb = hostrender.to_images(sp, scene)
        self.assertEqual(len(out["elements"]), 1)
        el = out["elements"][0]
        self.assertEqual(el["kind"], "image")
        self.assertEqual(el["bpp"], 4)                              # blue is index 5: needs 4 bits
        self.assertLessEqual(len(el["bits"]), sp["max_image_bytes"])
        self.assertEqual((el["x"], el["y"]) > (0, 0), True)         # cropped to what is drawn, not the whole screen
        res, again = lib().render(sp, out)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(bytes(again), fb)
        full, want = lib().render(hostrender.render_spec(sp), scene)
        self.assertTrue(full.ok)
        self.assertEqual(bytes(want), fb)

    def test_fewest_bits(self):
        sp = spec()
        one = contract.checker().check("Scene", {"background": "white", "elements": [SCENE["elements"][0]]})
        out, fb = hostrender.to_images(sp, one)
        self.assertEqual(out["elements"][0]["bpp"], 1)
        res, again = lib().render(sp, out)
        self.assertTrue(res.ok)
        self.assertEqual(bytes(again), fb)
        red = contract.checker().check("Scene", {"background": "white", "elements": SCENE["elements"][:2]})
        self.assertEqual(hostrender.to_images(sp, red)[0]["elements"][0]["bpp"], 2)

    def test_empty_and_too_big(self):
        sp = spec()
        out, fb = hostrender.to_images(sp, contract.checker().check("Scene", {"background": "black", "elements": []}))
        self.assertEqual(out["elements"], [])
        self.assertEqual(set(fb), {1})
        frame = {"background": "white", "elements": [{"kind": "rect", "x": 0, "y": 0, "w": 240, "h": 320, "color": "red", "filled": False}]}
        with self.assertRaises(hostrender.HostRenderError) as cm:
            hostrender.to_images(sp, contract.checker().check("Scene", frame))
        self.assertEqual(cm.exception.code, "too_big")
        self.assertEqual(cm.exception.params["need"], 60 * 320)


class ShowCliTests(unittest.TestCase):
    def sh(self, *args):
        return subprocess.run(WEAVE + list(args), capture_output=True, text=True, cwd=ROOT, timeout=60,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", EDGEWEAVE_LANG="en"))

    def test_show_on_a_simulated_image_only_screen(self):
        build("build/libweave_scene.so")
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            hf, board, scene = Path(d) / "hub.json", Path(d) / "test-image-only.toml", Path(d) / "scene.json"
            board.write_text(BOARD)
            scene.write_text(json.dumps(SCENE))
            procs = []

            def spawn(*args):
                p = subprocess.Popen(WEAVE + ["--hub-file", str(hf)] + list(args), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     cwd=ROOT, start_new_session=True)
                procs.append(p)
            try:
                spawn("hub")
                end = time.time() + 10
                while not hf.exists() and time.time() < end:
                    time.sleep(0.05)
                procs.append(subprocess.Popen([WEAVE[0], "-m", "tests.device_process", str(hf), str(board), "toy"], stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL, cwd=ROOT, start_new_session=True))
                end = time.time() + 15
                while time.time() < end:
                    p = self.sh("pool", "--json", "--hub-file", str(hf))
                    if p.returncode == 0 and any(n["name"] == "toy" for n in json.loads(p.stdout)["directory"]["nodes"]):
                        break
                    time.sleep(0.2)
                r = self.sh("show", "toy", str(scene), "--no-host-render", "--json", "--hub-file", str(hf))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)          # the screen refuses text
                prev = Path(d) / "preview.png"
                r = self.sh("show", "toy", str(scene), "--preview", str(prev), "--json", "--hub-file", str(hf))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                shown = json.loads(r.stdout)
                self.assertTrue(shown["host_render"])
                self.assertEqual(len(shown["images"]), 1)
                s = json.loads(self.sh("shot", "toy", "-o", str(Path(d) / "shot.png"), "--json", "--hub-file", str(hf)).stdout)
                self.assertTrue(s["sha256_verified"])
                self.assertEqual(s["sha256"], shown["sha256"])                # the device shows exactly the host's drawing
            finally:
                for p in procs:
                    if p.poll() is None:
                        os.killpg(p.pid, signal.SIGTERM)
                for p in procs:
                    try:
                        p.wait(8)
                    except subprocess.TimeoutExpired:
                        os.killpg(p.pid, signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
