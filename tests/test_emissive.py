"""螢幕宣告「自己會發光」（display.scene.spec.emissive）與 app 依它選深色／淺色配色。

驗：契約欄位是選用的（舊宣告照過、型別不對被拒）、板子資料誰是 true、weave.layout.theme 的規則、
C 節點（韌體）的宣告帶得出 emissive。
"""
import asyncio
import atexit
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import contract
from cli import imaging
from hub import ids
from plugins.library import load_board
from tests.support import ROOT, build
from tests.support_env import C6, EPAPER, TOKEN, Env, shots_dir
from tests.support_fw import FwNode
from tests.test_runtime import SPEC_E, RuntimeCase, cap
from tests.paths import TEST_BOARDS  # noqa: E402

TOUCH349 = "waveshare-esp32-s3-touch-lcd-3.49"
HOST349 = "build/fw/edgeweave-node-host-349"
FULL = ["white", "black", "red", "yellow", "green", "blue", "gray"]


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 90))


def screen_spec(board_id):
    return next(c["spec"] for c in load_board(board_id)["capability"] if c["kind"] == "display.scene")


def legacy_349_board():
    """3.49 的板子描述，但螢幕規格沒有 emissive（等於還沒重燒的舊韌體宣告的樣子）。"""
    text = (TEST_BOARDS / (TOUCH349 + ".toml")).read_text(encoding="utf-8")
    text, n = re.subn(r"^\s*emissive\s*=.*\n", "", text, flags=re.M)
    assert n == 1
    d = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="emissive-"))
    atexit.register(shutil.rmtree, d, True)
    p = d / "legacy-349.toml"
    p.write_text(text, encoding="utf-8")
    return str(p)


class ContractTests(unittest.TestCase):
    def test_emissive_is_an_optional_bool_in_the_screen_spec(self):
        ck = contract.checker()
        fields = contract.load()["capabilities"]["display.scene"]["spec"]
        base = dict(SPEC_E)
        self.assertNotIn("emissive", base)
        self.assertEqual(ck.fields(fields, base), base)                                   # 舊宣告：沒有這個欄位照過
        self.assertTrue(ck.fields(fields, dict(base, emissive=True))["emissive"])
        self.assertFalse(ck.fields(fields, dict(base, emissive=False))["emissive"])
        with self.assertRaises(ValueError):
            ck.fields(fields, dict(base, emissive="yes"))                                 # 型別不對照樣被拒

    def test_which_boards_declare_it(self):
        self.assertIs(screen_spec(TOUCH349).get("emissive"), True)
        self.assertIs(screen_spec(C6).get("emissive"), True)
        self.assertNotIn("emissive", screen_spec(EPAPER))                                 # 電子紙：不寫＝不發光
        self.assertNotIn("emissive", screen_spec("sim-mono-128x64"))

    def test_the_contract_version_is_unchanged_by_an_optional_field(self):
        # an optional field of the contract kinds itself does not bump; the version moves only with an optional field a *device sends*, and every bump is written down in the SDK's contract document
        import re
        text = (Path(contract.__file__).resolve().parent.parent / "docs" / "capability-contract.md").read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if l.startswith("Versions so far:"))
        self.assertEqual(contract.load()["version"], max(int(n) for n in re.findall(r"\*\*(\d+)\*\*", line)))


class ThemeTests(RuntimeCase):
    def theme(self, spec):
        needs = {"s": {"count": "one", "optional": False,
                       "caps": [cap(1, "display.scene", methods={"show": ["scene"]}, spec=spec)]}}
        r = self.rt('''local weave = require "weave"
          local s = weave.need("s")
          local t = weave.layout.theme(s.spec)
          weave.log(tostring(t.dark), t.bg, t.fg, t.dim, t.accent)''', init={"needs": needs})
        return r.logs(1)[0]

    def test_emissive_color_screen_is_dark(self):
        spec = dict(SPEC_E, palette=FULL, emissive=True)
        self.assertEqual(self.theme(spec), "true black white gray blue")

    def test_not_emissive_or_not_declared_is_the_old_white_on_black(self):
        spec = dict(SPEC_E, palette=FULL)
        self.assertEqual(self.theme(spec), "false white black black blue")                # 沒有 emissive 欄位
        self.assertEqual(self.theme(dict(spec, emissive=False)), "false white black black blue")
        self.assertEqual(self.theme(SPEC_E), "false white black black red")               # 電子紙（無藍、無灰）

    def test_a_palette_that_cannot_make_a_dark_theme_stays_light(self):
        spec = dict(SPEC_E, palette=["white", "red"], emissive=True)                      # 沒有黑：湊不出深色
        self.assertEqual(self.theme(spec).split()[0], "false")

    def test_dark_without_gray_uses_white_for_secondary(self):
        spec = dict(SPEC_E, palette=["white", "black", "red", "yellow"], emissive=True)
        self.assertEqual(self.theme(spec), "true black white white red")


def colors_of(scene):
    return {e["color"] for e in scene["elements"]}


class FirmwareDeclarationTests(unittest.TestCase):
    def test_c_node_declares_emissive(self):
        """韌體（3.49 標頭）宣告的規格帶 emissive；Hub 看到的就是它。"""
        from hub.hub import Hub

        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            n = FwNode("bar", hub.port, binary=str(build(HOST349)))
            try:
                await n.start()
                await n.wait_in_pool(hub)
                nid = ids.node_id_for("bar")
                spec = next(c["spec"] for c in hub.directory.nodes[nid]["caps"] if c["kind"] == "display.scene")
                self.assertIs(spec.get("emissive"), True)
            finally:
                await n.close()
                await hub.stop()
        run(go())


if __name__ == "__main__":
    unittest.main()
