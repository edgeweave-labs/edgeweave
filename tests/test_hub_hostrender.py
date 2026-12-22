"""An app draws on a screen that takes only images (no fonts, one small frame) without knowing it: the pool offers the screen with the host renderer's abilities and
the Hub draws the scene (hub/hostrender.py) before it forwards the call. A tool that sends a scene itself (`weave show --no-host-render`) gets the device's own answer."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hub import hostrender
from hub.directory import CapRef
from scene.binding import lib
from tests.support_deploy import ProdEnv
from tests.test_deploy_flow import Base, run
from tests.test_hostrender import BOARD, SCENE, spec

TOML = 'id = "%s"\n[needs.s]\nkind = "display.scene"\ncount = "all"\n'
LUA = '''local weave = require "weave"
local screens = weave.need("s")
for _, s in ipairs(screens) do
  weave.log("tiers " .. table.concat(s.spec.font_tiers, ","))
  s:show(weave.layout.big_number(s.spec, { title = "Temp", value = 23, unit = "C" }))
end
'''
FULL = '''local weave = require "weave"
for _, s in ipairs(weave.need("s")) do
  local els, colors = {}, { "black", "red", "yellow", "green", "blue", "gray" }
  for i = 1, 6 do els[i] = { kind = "rect", x = 0, y = (i - 1) * 53, w = 240, h = 50, color = colors[i], filled = true } end
  s:show({ background = "white", elements = els })
end
'''
IMAGES = '''local weave = require "weave"
for _, s in ipairs(weave.need("s")) do
  local bits = string.rep("\\x11", 32)
  s:show({ background = "white", elements = {
    { kind = "image", x = 0, y = 0, w = 8, h = 8, bpp = 4, bits = bits },
    { kind = "image", x = 232, y = 312, w = 8, h = 8, bpp = 4, bits = bits } } })
end
'''
OUTSIDE = '''local weave = require "weave"
for _, s in ipairs(weave.need("s")) do
  s:show({ background = "white", elements = { { kind = "text", x = 4000, y = 4, text = "x", tier = "small", color = "black" } } })
end
'''


class PoolTests(unittest.TestCase):
    def test_the_pool_offers_an_image_only_screen_with_the_host_renderer(self):
        raw = spec()
        ref = CapRef(1, "toy", "b", {"id": "screen", "kind": "display.scene", "spec": raw, "data": {}, "methods": ["show"]})
        self.assertEqual(ref.spec["font_tiers"], ["small", "medium", "large"])
        self.assertEqual(ref.spec["max_image_bytes"], raw["max_image_bytes"])           # the frame budget of the device stays visible
        self.assertEqual((ref.device_spec, raw["font_tiers"]), (raw, []))               # what the device said is not changed

    def test_other_capabilities_are_offered_as_declared(self):
        full = dict(spec(), font_tiers=["small"])
        for kind, sp in (("display.scene", full), ("sense.temperature", {"unit": "C"})):
            ref = CapRef(1, "n", "b", {"id": "x", "kind": kind, "spec": sp, "data": {}, "methods": []})
            self.assertIs(ref.spec, sp)


class StripTests(unittest.TestCase):
    """A screen of 240x320 with 9600 bytes holds one full frame at one bit per pixel. A colored line must not make the whole frame cost more."""

    def scene(self, *els):
        return {"background": "white", "elements": [{"kind": "rect", "x": x, "y": y, "w": w, "h": h, "color": c, "filled": True} for x, y, w, h, c in els]}

    def test_a_colored_line_in_a_full_page_fits_in_strips(self):
        sc = self.scene((0, 0, 240, 100, "black"), (0, 110, 240, 2, "red"), (0, 120, 240, 150, "black"), (0, 300, 20, 4, "gray"))
        out, fb = hostrender.to_images(spec(), sc)
        self.assertEqual([(e["y"], e["h"], e["bpp"]) for e in out["elements"]], [(0, 100, 1), (110, 2, 2), (120, 150, 1), (300, 4, 4)])
        self.assertTrue(hostrender.draws_itself(spec(), out))
        self.assertEqual(bytes(lib().render(spec(), out)[1]), fb)              # what the device pastes is what the host drew

    def test_never_more_strips_than_the_screen_takes(self):
        sc = self.scene(*[(0, y * 16, 240, 8, "black" if y % 2 else "red") for y in range(20)])
        out, fb = hostrender.to_images(dict(spec(), max_image_bytes=16000), sc)
        self.assertLessEqual(len(out["elements"]), spec()["max_elements"])
        self.assertEqual(bytes(lib().render(dict(spec(), max_image_bytes=16000), out)[1]), fb)


class AppTests(Base):
    def env(self, go, **kw):
        async def outer():
            with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
                board = Path(d) / "test-image-only.toml"
                board.write_text(BOARD)
                with mock.patch.dict(os.environ, {"EDGEWEAVE_BOARDS_DIR": d}):          # the simulation check finds the board by its id
                    async with ProdEnv(**kw) as env:
                        await env.add_node("toy", board=str(board))
                        await go(env)
        run(outer())

    def test_an_app_that_draws_text_shows_on_the_screen(self):
        async def go(env):
            env.repo.commit("a", "text", toml=TOML % "a", lua=LUA)
            r = await env.deploy("a", ["toy"])
            self.assertTrue(r["ok"], r)
            self.assertEqual((await env.status("a"))["state"], "running", env.events("app_error"))
            logs = [e["msg"] for e in env.events("app_log")]
            self.assertIn("tiers small,medium,large", logs)
            sent = [e for e in env.events("rpc_request", method="show") if e["status"] == "forwarded"][-1]
            self.assertTrue(any(el["kind"] == "text" for el in sent["args"]["scene"]["elements"]))         # the trace keeps what the app drew
            self.assertLessEqual(sent["host_render"]["bytes"], 9600)
            shot = await env.shot("toy")
            _, want = lib().render(hostrender.render_spec(spec()), sent["args"]["scene"])
            self.assertEqual(bytes(shot["pixels"]), bytes(want))                                           # pixel for pixel what the full renderer draws
        self.env(go)

    def test_the_simulation_check_draws_it_too(self):
        async def go(env):
            env.repo.commit("a", "text", toml=TOML % "a", lua=LUA)
            r = await env.deploy("a", ["toy"])
            self.assertTrue(r["ok"], r)
            self.assertEqual((r["check"]["sim_check"]["state"], r["check"]["sim_check"]["ok"]), ("ran", True), r["check"]["sim_check"])
        self.env(go, sim_check=True)

    def test_a_picture_the_device_can_show_goes_out_untouched(self):
        async def go(env):
            env.repo.commit("a", "images", toml=TOML % "a", lua=IMAGES)
            await env.deploy("a", ["toy"])
            sent = [e for e in env.events("rpc_request", method="show") if e["status"] == "forwarded"][-1]
            self.assertNotIn("host_render", sent)                                # two small images far apart: one box around both would be over the budget
            self.assertTrue([e for e in env.events("rpc_reply", method="show")][-1]["result"]["ok"])
        self.env(go)

    def test_a_picture_over_the_frame_budget_is_refused_with_the_numbers(self):
        async def go(env):
            env.repo.commit("a", "full", toml=TOML % "a", lua=FULL)
            await env.deploy("a", ["toy"], wait=0.5)
            await env.settle()
            err = [e for e in env.events("rpc_reply", method="show")][-1]
            self.assertFalse(err["result"]["ok"])
            self.assertIn("9600", err["result"]["error"])
            self.assertEqual([e for e in env.events("rpc_request", method="show") if e["status"] == "forwarded"], [])
        self.env(go)

    def test_a_bad_scene_is_refused_with_the_renderers_words(self):
        async def go(env):
            env.repo.commit("a", "outside", toml=TOML % "a", lua=OUTSIDE)
            await env.deploy("a", ["toy"], wait=0.5)
            await env.settle()
            err = [e for e in env.events("rpc_reply", method="show")][-1]
            self.assertIn("out_of_bounds", err["result"]["error"])
            self.assertTrue(env.deployer.runs["a"].errors)                       # it counts as a refused picture like on any screen
        self.env(go)

    def test_a_tool_that_sends_a_scene_itself_gets_the_devices_answer(self):
        async def go(env):
            n = env.nodes["toy"]
            r = await env.tool.rpc(n.client.node_id, "screen", "show", {"scene": SCENE})
            self.assertFalse(r["ok"])
        self.env(go)


if __name__ == "__main__":
    unittest.main()
