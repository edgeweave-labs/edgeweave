"""假裝置（tests/fake_device/node.py）的簡單輸出：actuator.led 與 audio.tone（照契約的方法與結果）。

任何宣告這兩個能力的板子都要能被模擬，不寫死某一塊（2026-11-23：E1002 的 deploy 模擬檢查被「模擬器還不會做 actuator.led」擋下）。
所以這裡用一塊自己寫的、色名和 e1002 不同的假板子驗行為，另外確認 e1002 的板子描述真的能起一個假裝置。
"""
import tempfile
import unittest
from pathlib import Path

from hub.client import Client, RpcError
from tests.fake_device.node import FakeDevice
from tests.support import ROOT
from tests.support_async import TOKEN, asynctest
from tests.paths import TEST_BOARDS  # noqa: E402

BOARD = """
id = "test-outputs"
name = "test"
chip = "none"
[[capability]]
id = "lamp"
kind = "actuator.led"
  [capability.spec]
  colors = ["amber", "cyan"]
[[capability]]
id = "beeper"
kind = "audio.tone"
"""


class OutputTests(unittest.TestCase):
    def board(self):
        d = tempfile.TemporaryDirectory(dir="/var/tmp", prefix="edgeweave-simout-")
        self.addCleanup(d.cleanup)
        p = Path(d.name) / "test-outputs.toml"
        p.write_text(BOARD, encoding="utf-8")
        return str(p)

    async def pair(self, env):
        n = FakeDevice(self.board(), "out1", TOKEN)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        t = Client("tool", "tool", [], TOKEN)
        await t.connect("127.0.0.1", env.hub.port)
        env.clients.append(t)
        await t.watch_directory()
        return n, t

    @asynctest
    async def test_declares_both_with_their_contract_methods(self, env):
        n, _ = await self.pair(env)
        caps = {c["id"]: c for c in env.hub.directory.nodes[n.client.node_id]["caps"]}
        self.assertEqual(caps["lamp"]["methods"], ["set"])
        self.assertEqual(caps["beeper"]["methods"], ["play"])
        self.assertEqual(caps["lamp"]["spec"]["colors"], ["amber", "cyan"])

    @asynctest
    async def test_led_set_records_the_state_and_the_history_and_logs_it(self, env):
        n, t = await self.pair(env)
        led = n.providers["lamp"]
        self.assertEqual(await t.rpc(n.client.node_id, "lamp", "set", {"color": "amber", "on": True}), {"ok": True})
        self.assertEqual((led.on, led.color), (True, "amber"))
        self.assertEqual(await t.rpc(n.client.node_id, "lamp", "set", {"color": "cyan", "on": False}), {"ok": True})
        self.assertEqual((led.on, led.color), (False, "cyan"))
        self.assertEqual(led.history, [{"color": "amber", "on": True}, {"color": "cyan", "on": False}])
        # 這塊假板子沒宣告 sys.log；看節點自己的環形緩衝
        text = n.logring.read(-1, 40)["lines"]
        self.assertTrue(any("led: amber on" in l for _, l in text))

    @asynctest
    async def test_a_color_the_led_does_not_have_is_an_error_and_changes_nothing(self, env):
        n, t = await self.pair(env)
        led = n.providers["lamp"]
        for bad in ({"color": "green", "on": True}, {"color": "amber", "on": "yes"}, {"color": 5, "on": True}, {"on": True}):
            with self.assertRaises(RpcError, msg=str(bad)):
                await t.rpc(n.client.node_id, "lamp", "set", bad)
        self.assertEqual((led.on, led.color, led.history), (False, None, []))

    @asynctest
    async def test_tone_play_records_and_checks_the_firmwares_range(self, env):
        n, t = await self.pair(env)
        tone = n.providers["beeper"]
        self.assertEqual(await t.rpc(n.client.node_id, "beeper", "play", {"hz": 2700, "ms": 200}), {"ok": True})
        self.assertEqual(await t.rpc(n.client.node_id, "beeper", "play", {"hz": 20, "ms": 2000}), {"ok": True})
        self.assertEqual(tone.played, [{"hz": 2700, "ms": 200}, {"hz": 20, "ms": 2000}])
        for hz, ms in ((19, 100), (20001, 100), (440, 0), (440, 2001)):
            with self.assertRaises(RpcError, msg=str((hz, ms))) as cm:
                await t.rpc(n.client.node_id, "beeper", "play", {"hz": hz, "ms": ms})
            self.assertIn("bad_tone", str(cm.exception))
        self.assertEqual(len(tone.played), 2)

    @asynctest
    async def test_calls_show_up_in_the_hubs_trace(self, env):
        n, t = await self.pair(env)
        await t.rpc(n.client.node_id, "lamp", "set", {"color": "amber", "on": True})
        await t.rpc(n.client.node_id, "beeper", "play", {"hz": 440, "ms": 50})
        seen = [(e.get("cap"), e.get("method")) for e in env.hub.trace.events if e.get("method") in ("set", "play")]
        self.assertIn(("lamp", "set"), seen)
        self.assertIn(("beeper", "play"), seen)


class RealBoardsCanBeSimulated(unittest.TestCase):
    def test_every_board_file_builds_a_sim_node(self):
        """boards/*.toml 每一塊都起得了假裝置（e1002 宣告 actuator.led 與 audio.tone，以前就是這裡擋下 deploy 的模擬檢查）。"""
        for p in sorted((TEST_BOARDS).glob("*.toml")):
            with self.subTest(board=p.name):
                n = FakeDevice(str(p), "x", "t")
                self.assertTrue(n.caps)

    def test_e1002_has_its_led_and_buzzer_in_the_simulation(self):
        n = FakeDevice(str(TEST_BOARDS / "seeed-reterminal-e1002.toml"), "x", "t")
        kinds = {c["kind"]: c for c in n.caps}
        self.assertEqual(kinds["actuator.led"]["methods"], ["set"])
        self.assertEqual(kinds["audio.tone"]["methods"], ["play"])
        self.assertEqual(kinds["actuator.led"]["spec"]["colors"], ["green"])


if __name__ == "__main__":
    unittest.main()
