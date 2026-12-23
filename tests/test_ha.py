"""ha.entity：WebSocket 客戶端（hostnode/wsclient.py）、HA 提供者（hostnode/ha.py）、節點送進 HA（hostnode/haexport.py）、掛在假裝置上的樣子（SPEC-E1002 C1、C2）。

全部打本機的假 HA（tests/support_ha.py），不碰真的 HA、不碰主機的設定與憑證檔（tests/__init__.py 把路徑指到不存在的地方）。
"""
import asyncio
import base64
import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import contract
from contract import cbor
from hub.client import Client, RpcError
from hub.hub import Hub
from hub.perms import Policy
from link import message as M
from hostnode import ha as H
from hostnode import haexport
from hostnode import wsclient as W
from tests.fake_device.node import FakeDevice
from tests.support_async import TOKEN
from tests.support_ha import TOKEN as HA_TOKEN
from tests.support_ha import FakeHa

BOTH_CAPS = '[[capability]]\nid = "ha"\nkind = "ha.entity"\n[[capability]]\nid = "hactl"\nkind = "ha.control"\n'

SENSORS = {"sensor.living_room_temperature": ("23.5", {"unit_of_measurement": "°C", "friendly_name": "Living Room Temperature"}),
           "sensor.pm25": ("18", {"unit_of_measurement": "µg/m³", "friendly_name": "PM2.5", "entity_picture": "/api/x?token=abc",
                                  "access_token": "zzz", "nested": {"a": 1}, "long": "x" * 200, "rssi": -55}),
           "light.living_room": ("on", {"friendly_name": "Living Room Light", "brightness": 180}),
           "light.bedroom": ("off", {"friendly_name": "Bedroom Light"}),
           "lock.front_door": ("locked", {"friendly_name": "Front Door"})}


def run(coro, t=30):
    return asyncio.run(asyncio.wait_for(coro, t))


def cfg(**kw):
    return H.normalize_config({"call": {"allow": ["light.living_room", "light.bedroom"]}, **kw})


async def wait_for(pred, t=5.0, step=0.02):
    end = asyncio.get_running_loop().time() + t
    while asyncio.get_running_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(step)
    return pred()


class Logs:
    def __init__(self):
        self.lines = []

    def __call__(self, s):
        self.lines.append(s)


# ---------------------------------------------------------------- WebSocket frame（純函式，RFC 6455 的範例）

class FrameTests(unittest.TestCase):
    def test_rfc_accept_key(self):
        self.assertEqual(W.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_rfc_masked_hello(self):
        raw = bytes.fromhex("818537fa213d7f9f4d5158")
        self.assertEqual(W.encode_frame(W.OP_TEXT, "Hello", mask=True, mask_key=bytes.fromhex("37fa213d")), raw)
        self.assertEqual(W.decode_frame(raw), (True, W.OP_TEXT, b"Hello", len(raw)))

    def test_rfc_unmasked_hello_and_fragments(self):
        self.assertEqual(W.encode_frame(W.OP_TEXT, "Hello", mask=False), bytes.fromhex("810548656c6c6f"))
        self.assertEqual(W.decode_frame(bytes.fromhex("010348656c")), (False, W.OP_TEXT, b"Hel", 5))
        self.assertEqual(W.decode_frame(bytes.fromhex("80026c6f")), (True, W.OP_CONT, b"lo", 4))

    def test_rfc_ping_pong(self):
        self.assertEqual(W.decode_frame(bytes.fromhex("890548656c6c6f"))[:3], (True, W.OP_PING, b"Hello"))
        self.assertEqual(W.encode_frame(W.OP_PONG, b"Hello", mask=True, mask_key=bytes.fromhex("37fa213d")), bytes.fromhex("8a8537fa213d7f9f4d5158"))

    def test_rfc_extended_lengths(self):
        b256 = W.encode_frame(W.OP_BINARY, b"\x00" * 256, mask=False)
        self.assertEqual(b256[:4], bytes.fromhex("827e0100"))
        b64k = W.encode_frame(W.OP_BINARY, b"\x00" * 65536, mask=False)
        self.assertEqual(b64k[:10], bytes.fromhex("827f0000000000010000"))
        for raw, n in ((b256, 256), (b64k, 65536)):
            self.assertEqual(len(W.decode_frame(raw)[2]), n)

    def test_partial_input_asks_for_more(self):
        raw = W.encode_frame(W.OP_TEXT, "x" * 300, mask=True)
        for cut in (0, 1, 2, 3, 5, 100, len(raw) - 1):
            self.assertIsNone(W.decode_frame(raw[:cut]), cut)
        self.assertEqual(W.decode_frame(raw + b"extra")[3], len(raw))

    def test_bad_frames_are_refused(self):
        with self.assertRaises(W.WsError):
            W.decode_frame(bytes.fromhex("c10548656c6c6f"))                 # 保留位元
        with self.assertRaises(W.WsError):
            W.decode_frame(bytes.fromhex("097e0100") + b"\x00" * 256)       # 控制 frame 太長（也沒有 fin）
        with self.assertRaises(W.WsError):
            W.decode_frame(bytes.fromhex("827f0000000100000000"), max_payload=1 << 20)    # 宣稱 4 GiB：不等資料就拒絕

    def test_parse_url(self):
        self.assertEqual(W.parse_url("http://ha.local:8123/api/websocket"), (False, "ha.local", 8123, "/api/websocket"))
        self.assertEqual(W.parse_url("https://ha.example/x?a=1"), (True, "ha.example", 443, "/x?a=1"))
        with self.assertRaises(W.WsError):
            W.parse_url("ftp://x/")


class WsClientTests(unittest.TestCase):
    """真的 TCP：假伺服器照 RFC 回握手，再送分片、ping、close。"""

    async def serve(self, handler, bad_accept=False):
        async def on(reader, writer):
            head = b""
            while b"\r\n\r\n" not in head:
                head += await reader.read(4096)
            key = next(ln.split(":", 1)[1].strip() for ln in head.decode().split("\r\n") if ln.lower().startswith("sec-websocket-key"))
            acc = "bogus" if bad_accept else W.accept_key(key)
            writer.write(("HTTP/1.1 101 x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" % acc).encode())
            await writer.drain()
            try:
                await handler(reader, writer)
            except (OSError, ConnectionError):
                pass
            finally:
                writer.close()
        srv = await asyncio.start_server(on, "127.0.0.1", 0)
        self.addCleanup(lambda: None)
        return srv, "ws://127.0.0.1:%d/x" % srv.sockets[0].getsockname()[1]

    def test_handshake_message_ping_fragments_close(self):
        async def handler(reader, writer):
            writer.write(W.encode_frame(W.OP_TEXT, "one", mask=False))
            writer.write(W.encode_frame(W.OP_PING, b"hi", mask=False))
            writer.write(W.encode_frame(W.OP_TEXT, "fr", mask=False, fin=False) + W.encode_frame(W.OP_CONT, "ag", mask=False, fin=False)
                         + W.encode_frame(W.OP_CONT, "ment", mask=False))
            writer.write(W.encode_frame(W.OP_BINARY, b"\x00\x01", mask=False))
            await writer.drain()
            got = await reader.read(64)                  # 客戶端的 pong 要是遮罩過的
            self.assertEqual(got[0], 0x8A)
            self.assertTrue(got[1] & 0x80)
            writer.write(W.encode_frame(W.OP_CLOSE, b"\x03\xe8", mask=False))
            await writer.drain()
            await asyncio.sleep(0.2)

        async def go():
            srv, url = await self.serve(handler)
            async with srv:
                ws = await W.WsClient.connect(url, timeout=3)
                self.assertEqual(await ws.recv(), "one")
                self.assertEqual(await ws.recv(), "fragment")
                self.assertEqual(await ws.recv(), b"\x00\x01")
                with self.assertRaises(W.WsClosed):
                    await ws.recv()
                await ws.close()
        run(go())

    def test_wrong_accept_key_is_refused(self):
        async def go():
            srv, url = await self.serve(lambda r, w: asyncio.sleep(0), bad_accept=True)
            async with srv:
                with self.assertRaises(W.WsError):
                    await W.WsClient.connect(url, timeout=3)
        run(go())

    def test_connection_refused_is_a_plain_error(self):
        async def go():
            with self.assertRaises(W.WsError) as cm:
                await W.WsClient.connect("ws://127.0.0.1:1/x", timeout=2)
            self.assertNotIn("127.0.0.1", str(cm.exception))
        run(go())


# ---------------------------------------------------------------- 設定與憑證

class TmpDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ha-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, name, text, mode=0o600):
        p = self.tmp / name
        p.write_text(text, encoding="utf-8")
        p.chmod(mode)
        return p


class ConfigTests(TmpDir):
    def bad(self, raw, needle=None):
        with self.assertRaises(H.ConfigError) as cm:
            H.normalize_config(raw)
        if needle:
            self.assertIn(needle, str(cm.exception))

    def test_defaults_mean_nothing_callable_nothing_exported(self):
        c = H.normalize_config(None)
        self.assertEqual((c["call_allow"], c["read_allow"], c["export_nodes"], c["export_buttons"]), ([], None, [], True))

    def test_full_example_is_valid(self):
        raw = H.load_config_file(Path(__file__).resolve().parent.parent / "config" / "ha.example.toml")
        c = H.normalize_config(raw)
        self.assertTrue(c["call_allow"] and c["export_nodes"])

    def test_every_bad_shape_is_refused_whole(self):
        self.bad({"callz": {}}, "不認得")
        self.bad({"call": {"allow": ["Light.Bad"]}}, "不合格")
        self.bad({"call": {"allow": ["light.a", "light.a"]}}, "重複")
        self.bad({"call": {"allow": "light.a"}}, "字串陣列")
        self.bad({"call": {"allow": ["light.*"]}}, "不合格")             # call 只收精確的 entity_id，不收萬用字元
        self.bad({"call": {"oops": 1}}, "不認得")
        self.bad({"read": {"allow": ["bad pattern"]}}, "不合格")
        self.bad({"export": {"nodes": ["a b", "a-b"]}}, "同一個")
        self.bad({"export": {"nodes": ["!!!"]}}, "轉不出")
        self.bad({"export": {"buttons": "yes"}}, "true 或 false")
        self.bad({"timeout_seconds": 99}, "timeout_seconds")

    def test_load_config_file(self):
        self.assertIsNone(H.load_config_file(self.tmp / "nope.toml"))
        p = self.write("ha.toml", "[call\n")
        with self.assertRaises(H.ConfigError):
            H.load_config_file(p)

    def test_env_file_parsing_and_loose_permission_warning(self):
        p = self.write("e.env", "# c\nexport HA_URL='http://h:8123'\nHA_TOKEN=\"tok-123\"\n\nJUNK\n")
        env, loose = H.load_env_file(p)
        self.assertEqual((env["HA_URL"], env["HA_TOKEN"], loose), ("http://h:8123", "tok-123", False))
        warned = []
        q = self.write("loose.env", "HA_URL=http://h:8123\nHA_TOKEN=tok-123\n", 0o644)
        c = H.load_credentials(q, warn=warned.append)
        self.assertEqual(len(warned), 1)
        self.assertNotIn("tok-123", warned[0])
        self.assertNotIn("tok-123", repr(c))
        self.assertNotIn("tok-123", str(c))

    def test_credentials_errors_never_contain_the_token(self):
        p = self.write("a.env", "HA_URL=ftp://h\nHA_TOKEN=secret-tok-999\n")
        with self.assertRaises(H.ConfigError) as cm:
            H.load_credentials(p)
        self.assertNotIn("secret-tok-999", str(cm.exception))
        p = self.write("b.env", "HA_URL=http://h\n")
        with self.assertRaises(H.ConfigError) as cm:
            H.load_credentials(p)
        self.assertIn("HA_TOKEN", str(cm.exception))
        with self.assertRaises(H.ConfigError):
            H.load_credentials(self.tmp / "missing.env")

    def sandbox(self, text):
        p = self.tmp / "ha-sandbox.toml"
        p.write_text(text, encoding="utf-8")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"EDGEWEAVE_HA_SANDBOX": str(p)}), contextlib.redirect_stderr(err):
            return H.sandbox_source(), err.getvalue()

    def test_the_entities_of_a_trial_come_from_a_file_of_this_computer(self):
        """The ids of one home are settings, not code: with the file a trial shows exactly its entities, without it the invented ones."""
        src, err = self.sandbox('''
[states."light.shelf"]
state = "on"
attributes = { friendly_name = "Shelf", brightness = 90 }
[states."weather.garden"]
state = "sunny"
''')
        self.assertEqual(err, "")
        self.assertIsInstance(src, H.FixedHa)                                    # offline, whatever the file says
        self.assertEqual(src.states, {"light.shelf": {"state": "on", "attributes": {"friendly_name": "Shelf", "brightness": 90}},
                                      "weather.garden": {"state": "sunny", "attributes": {}}})
        self.assertEqual(src.spec_defaults("ha.control"), {"callable": ["light.shelf"]})
        self.assertEqual(set(H.sandbox_source().states), set(H.SANDBOX_STATES))
        self.assertEqual(H.sandbox_source().spec_defaults("ha.control"), {"callable": ["light.desk", "light.bed", "light.hall"]})

    def test_the_example_of_the_trial_file_is_the_built_in_set(self):
        raw = H._load_toml(Path(__file__).resolve().parent.parent / "config" / "ha-sandbox.example.toml", "x")
        self.assertEqual(H.sandbox_states(raw), H.SANDBOX_STATES)

    def test_a_bad_trial_file_is_refused_as_a_whole(self):
        for text, says in (("states = 3", "[states]"), ("", "空的"), ("[other]\na = 1", "other"), ("[states.light.desk]\nstate = 'on'", "引號"), ("[states.'light.a']\nstate = 1", "light.a"),
                           ("[states.'light.a']\nstate = 'on'\nmore = 1", "light.a"), ("[states.'light.a']\nattributes = {}", "light.a"), ("[states", "TOML")):
            src, err = self.sandbox(text)
            self.assertNotIsInstance(src, H.FixedHa, text)
            self.assertIn(says, err, text)
            with self.assertRaises(H.HaRpc, msg=text):
                run(src.get(["light.desk"]))

    def test_from_environment_without_anything_is_quiet_and_not_configured(self):
        src = H.from_environment(warn=False)
        self.assertIsNotNone(src.error)
        self.assertEqual(src.spec_defaults("ha.control")["callable"], [])
        with self.assertRaises(H.HaRpc) as cm:
            run(src.get(["sensor.a"]))
        self.assertTrue(str(cm.exception).startswith("not_configured"))

    def test_from_environment_reads_both_files(self):
        c = self.write("ha.toml", '[call]\nallow = ["light.a"]\n')
        e = self.write("ha.env", "HA_URL=http://127.0.0.1:9\nHA_TOKEN=t0k\n")
        old = {k: os.environ.get(k) for k in ("EDGEWEAVE_HA_CONFIG", "EDGEWEAVE_HA_ENV")}
        os.environ["EDGEWEAVE_HA_CONFIG"], os.environ["EDGEWEAVE_HA_ENV"] = str(c), str(e)
        try:
            src = H.from_environment(warn=False)
        finally:
            for k, v in old.items():
                os.environ[k] = v
        self.assertIsNone(src.error)
        self.assertEqual(src.spec_defaults("ha.control")["callable"], ["light.a"])


class TestsNeverTouchTheLiveHa(unittest.TestCase):
    def test_default_paths_are_not_under_the_real_home(self):
        for p in (H.default_config_path(), H.default_env_path()):
            self.assertFalse(str(p).startswith(str(Path.home())), p)
            self.assertFalse(Path(p).exists(), p)


# ---------------------------------------------------------------- 提供者（接到假 HA）

class FakeHaCase(unittest.TestCase):
    async def make(self, config=None, states=None, **kw):
        self.fake = await FakeHa(states=states if states is not None else SENSORS).start()
        self.logs = Logs()
        src = H.HaSource(config or cfg(), H.Credentials(self.fake.url, HA_TOKEN), log=self.logs, **kw)
        self.src = src
        return src

    async def finish(self):
        await self.src.close()
        await self.fake.stop()

    def assertNoToken(self, *things):
        for t in things:
            self.assertNotIn(HA_TOKEN, repr(t))
        self.assertNotIn(HA_TOKEN, repr(self.logs.lines))


class GetTests(FakeHaCase):
    def test_get_returns_state_unit_name_and_clean_attributes_in_order(self):
        async def go():
            src = await self.make()
            r = await src.get(["light.living_room", "sensor.pm25", "sensor.living_room_temperature"])
            self.assertEqual([e["entity_id"] for e in r["entities"]], ["light.living_room", "sensor.pm25", "sensor.living_room_temperature"])
            temp = r["entities"][2]
            self.assertEqual((temp["ok"], temp["state"], temp["unit"], temp["name"]), (True, "23.5", "°C", "Living Room Temperature"))
            self.assertIsInstance(temp["changed_at"], int)
            pm = r["entities"][1]["attributes"]
            self.assertEqual(pm, {"rssi": -55})            # 圖片網址、token、巢狀、太長的都不傳
            self.assertEqual(r["entities"][0]["attributes"], {"brightness": 180})
            self.assertTrue(all(q["auth_ok"] for q in self.fake.requests))
            self.assertIsInstance(r["now"], int)
            await self.finish()
        run(go())

    def test_missing_entity_is_ok_false_not_found(self):
        async def go():
            src = await self.make()
            r = await src.get(["sensor.nope", "light.bedroom"])
            self.assertEqual(r["entities"][0], {"entity_id": "sensor.nope", "ok": False, "error": "not_found"})
            self.assertTrue(r["entities"][1]["ok"])
            await self.finish()
        run(go())

    def test_read_allow_hides_everything_else_without_asking_ha(self):
        async def go():
            src = await self.make(cfg(read={"allow": ["sensor.*", "light.living_room"]}))
            r = await src.get(["lock.front_door", "light.living_room", "sensor.pm25"])
            self.assertEqual(r["entities"][0], {"entity_id": "lock.front_door", "ok": False, "error": "not_allowed"})
            self.assertTrue(r["entities"][1]["ok"] and r["entities"][2]["ok"])
            self.assertFalse([q for q in self.fake.requests if "lock." in q["path"]])
            await self.finish()
        run(go())

    def test_bad_arguments_never_reach_ha(self):
        async def go():
            src = await self.make()
            for bad in ([], "light.a", [1], ["../states"], ["light.a/../../x"], ["Light.A"], ["light.a?x=1"], ["a"] * 65 and ["x.y%d" % i for i in range(65)]):
                with self.assertRaises(H.HaRpc) as cm:
                    await src.get(bad)
                self.assertTrue(str(cm.exception).startswith("bad_args"), bad)
            self.assertEqual(self.fake.requests, [])
            await self.finish()
        run(go())

    def test_ha_down_wrong_token_and_redirect_are_plain_rpc_errors(self):
        async def go():
            src = await self.make()
            self.fake.down = True
            with self.assertRaises(H.HaRpc) as cm:
                await src.get(["light.living_room"])
            self.assertTrue(str(cm.exception).startswith("unreachable"))
            self.fake.down = False
            self.fake.leak_token_in_errors = True
            self.fake.token = "something-else"                # 憑證失效
            with self.assertRaises(H.HaRpc) as cm:
                await src.get(["light.living_room"])
            self.assertTrue(str(cm.exception).startswith("ha_auth"))
            self.assertNoToken(str(cm.exception), self.fake.token)
            self.fake.token = HA_TOKEN
            await self.finish()
        run(go())

    def test_redirect_is_not_followed_so_the_token_never_goes_elsewhere(self):
        async def go():
            other = await FakeHa(states=SENSORS).start()
            src = await self.make()
            self.fake.redirect_to = other.url + "/api/states/light.living_room"
            with self.assertRaises(H.HaRpc):
                await src.get(["light.living_room"])
            self.assertEqual(other.requests, [])
            await other.stop()
            await self.finish()
        run(go())

    def test_error_bodies_from_ha_are_never_passed_on(self):
        async def go():
            src = await self.make()
            self.fake.leak_token_in_errors = True
            r = await src.get(["sensor.nope"])
            self.assertNoToken(r)
            r = await src.call("light", "no_such", "light.living_room", None)
            self.assertEqual(r["error"], "unknown_service")
            self.assertNoToken(r)
            await self.finish()
        run(go())

    def test_slow_ha_times_out_inside_the_rpc_budget(self):
        async def go():
            src = await self.make(cfg(timeout_seconds=0.3))
            self.fake.slow = 2.0
            t0 = asyncio.get_running_loop().time()
            with self.assertRaises(H.HaRpc) as cm:
                await src.get(["light.living_room"])
            self.assertLess(asyncio.get_running_loop().time() - t0, 3.0)
            self.assertTrue(str(cm.exception).startswith("timeout"))
            self.fake.slow = 0
            await self.finish()
        run(go())


class CallTests(FakeHaCase):
    def test_whitelisted_call_posts_the_service_with_data(self):
        async def go():
            src = await self.make()
            r = await src.call("light", "turn_off", "light.living_room", {"transition": 2})
            self.assertTrue(r["ok"], r)
            self.assertEqual(self.fake.services, [("light", "turn_off", {"transition": 2, "entity_id": "light.living_room"})])
            self.assertEqual(self.fake.states["light.living_room"]["state"], "off")
            self.assertEqual(set(r), {"ok", "message"})            # HA 的回應內容不傳回
            await self.finish()
        run(go())

    def test_everything_outside_the_whitelist_is_refused_before_any_request(self):
        async def go():
            src = await self.make()
            for eid in ("lock.front_door", "sensor.pm25", "light.nonexistent", "fan.air_purifier"):
                r = await src.call("light", "turn_on", eid, None)
                self.assertEqual((r["ok"], r["error"]), (False, "not_allowed"), eid)
            self.assertEqual(self.fake.requests, [])
            await self.finish()
        run(go())

    def test_empty_whitelist_means_nothing_is_callable(self):
        async def go():
            src = await self.make(H.normalize_config(None))
            r = await src.call("light", "turn_on", "light.living_room", None)
            self.assertEqual(r["error"], "not_allowed")
            self.assertEqual(self.fake.requests, [])
            await self.finish()
        run(go())

    def test_a_service_of_another_domain_cannot_ride_on_a_whitelisted_entity(self):
        async def go():
            src = await self.make()
            for domain in ("shell_command", "script", "rest_command", "automation"):
                r = await src.call(domain, "anything", "light.living_room", None)
                self.assertEqual((r["ok"], r["error"]), (False, "not_allowed"), domain)
            r = await src.call("homeassistant", "turn_on", "light.living_room", None)       # 這個是 HA 慣用寫法
            self.assertTrue(r["ok"])
            self.assertEqual([s[:2] for s in self.fake.services], [("homeassistant", "turn_on")])
            await self.finish()
        run(go())

    def test_data_cannot_retarget_the_call(self):
        async def go():
            src = await self.make()
            for key in ("entity_id", "area_id", "device_id", "floor_id", "label_id"):
                with self.assertRaises(H.HaRpc) as cm:
                    await src.call("light", "turn_on", "light.living_room", {key: "all"})
                self.assertTrue(str(cm.exception).startswith("bad_args"), key)
            with self.assertRaises(H.HaRpc):
                await src.call("light", "turn_on", "light.living_room", {"blob": "x" * 5000})
            with self.assertRaises(H.HaRpc):
                await src.call("light", "turn_on", "light.living_room", [1])
            for bad in (("li/ght", "turn_on"), ("light", "../x"), ("", "x"), ("Light", "x")):
                with self.assertRaises(H.HaRpc):
                    await src.call(bad[0], bad[1], "light.living_room", None)
            self.assertEqual(self.fake.requests, [])
            await self.finish()
        run(go())

    def test_ha_side_failures_become_codes(self):
        async def go():
            src = await self.make()
            self.assertEqual((await src.call("light", "no_such", "light.living_room", None))["error"], "unknown_service")
            self.assertEqual((await src.call("light", "turn_on", "light.living_room", {"bad": True}))["error"], "bad_request")
            self.fake.token = "rotated"
            self.assertEqual((await src.call("light", "turn_on", "light.living_room", None))["error"], "ha_auth")
            self.fake.token = HA_TOKEN
            self.fake.down = True
            self.assertEqual((await src.call("light", "turn_on", "light.living_room", None))["error"], "unreachable")
            await self.finish()
        run(go())

    def test_not_configured_call_is_refused(self):
        async def go():
            src = H.HaSource.broken("還沒設定")
            with self.assertRaises(H.HaRpc):
                await src.call("light", "turn_on", "light.living_room", None)
        run(go())


class SubscribeTests(FakeHaCase):
    def test_nothing_connects_until_the_first_subscribe(self):
        async def go():
            src = await self.make()
            await src.get(["light.living_room"])
            await asyncio.sleep(0.2)
            self.assertEqual(self.fake.ws_connects, 0)
            await self.finish()
        run(go())

    def test_changes_of_watched_entities_are_emitted_others_are_not(self):
        async def go():
            src = await self.make()
            got = []
            src.on_change = got.append
            r = await src.subscribe(["sensor.living_room_temperature", "light.living_room"])
            self.assertEqual((r["ok"], r["watching"]), (True, 2))
            self.assertTrue(await wait_for(lambda: self.fake.ws_clients))
            await self.fake.push_change("sensor.living_room_temperature", "24.1")
            await self.fake.push_change("lock.front_door", "unlocked")            # 沒訂閱的
            await self.fake.push_change("light.living_room", "off")
            self.assertTrue(await wait_for(lambda: len(got) == 2))
            self.assertEqual([(e["entity_id"], e["state"], e["unit"] if "unit" in e else None) for e in got],
                             [("sensor.living_room_temperature", "24.1", "°C"), ("light.living_room", "off", None)])
            self.assertEqual(src.ws_state, "watching")
            self.assertNoToken(got)
            await self.finish()
        run(go())

    def test_subscribe_is_cumulative_and_respects_read_allow(self):
        async def go():
            src = await self.make(cfg(read={"allow": ["sensor.*", "light.*"]}))
            r = await src.subscribe(["sensor.pm25"])
            r = await src.subscribe(["light.bedroom", "lock.front_door"])
            self.assertEqual((r["ok"], r["watching"]), (False, 2))
            self.assertTrue(r["error"].startswith("not_allowed"))
            self.assertEqual(src.watch, {"sensor.pm25", "light.bedroom"})
            await self.finish()
        run(go())

    def test_removed_entity_is_reported(self):
        async def go():
            src = await self.make()
            got = []
            src.on_change = got.append
            await src.subscribe(["light.bedroom"])
            self.assertTrue(await wait_for(lambda: self.fake.ws_clients))
            await self.fake._broadcast({"id": 1, "type": "event", "event": {"event_type": "state_changed",
                                                                          "data": {"entity_id": "light.bedroom", "old_state": {}, "new_state": None}}})
            self.assertTrue(await wait_for(lambda: got))
            self.assertEqual(got[0], {"entity_id": "light.bedroom", "ok": False, "error": "removed"})
            await self.finish()
        run(go())

    def test_reconnects_after_a_drop_and_fills_the_gap(self):
        async def go():
            src = await self.make()
            got = []
            src.on_change = got.append
            await src.subscribe(["light.living_room"])
            self.assertTrue(await wait_for(lambda: self.fake.ws_clients and src._last))       # connected and read once: what is missed is told by comparing with that
            await self.fake.drop_ws()
            self.fake.set_state("light.living_room", "off")                         # 斷線期間變的
            self.assertTrue(await wait_for(lambda: got and self.fake.ws_connects >= 2, t=10))
            self.assertEqual((got[-1]["entity_id"], got[-1]["state"]), ("light.living_room", "off"))
            await self.fake.push_change("light.living_room", "on")                  # 重連之後照常
            self.assertTrue(await wait_for(lambda: got[-1]["state"] == "on"))
            await self.finish()
        run(go())

    def test_rejected_websocket_token_is_not_logged_or_retried_with_garbage(self):
        async def go():
            src = await self.make()
            self.fake.ws_auth_ok = False
            await src.subscribe(["light.living_room"])
            self.assertTrue(await wait_for(lambda: src.error is not None))
            self.assertNoToken(src.error)
            with self.assertRaises(H.HaRpc) as cm:
                await src.get(["light.living_room"])
            self.assertNoToken(str(cm.exception))
            await self.finish()
        run(go())


class WriteGuardTests(FakeHaCase):
    def test_only_edgeweave_states_and_one_event_can_be_written(self):
        async def go():
            src = await self.make()
            for eid in ("light.living_room", "sensor.other", "sensor.edgeweave", "sensor.edgeweave_../x"):
                with self.assertRaises(ValueError):
                    await src.post_state(eid, "1", {})
            with self.assertRaises(ValueError):
                await src.post_event("call_service", {})
            self.assertEqual(self.fake.requests, [])
            await src.post_state("sensor.edgeweave_a_temperature", "21", {"unit_of_measurement": "°C"})
            await src.post_event("edgeweave_button", {"node": "a"})
            self.assertEqual([q["path"] for q in self.fake.requests], ["/api/states/sensor.edgeweave_a_temperature", "/api/events/edgeweave_button"])
            await self.finish()
        run(go())


# ---------------------------------------------------------------- 掛在假裝置上（Hub、RPC、權限、數據點）

# HA weather.get_forecasts（daily）的真實形狀（2026-11-23 用主機的 HA 讀過）：每天有 condition、datetime、temperature（高溫）、templow、precipitation 等
FORECAST = [{"datetime": "2026-11-23T00:00:00+08:00", "condition": "partlycloudy", "temperature": 26.0, "templow": 19.0, "precipitation": 0.0,
             "humidity": 68, "uv_index": 5.2, "wind_speed": 11.0, "wind_bearing": 90.0},
            {"datetime": "2026-11-24T00:00:00+08:00", "condition": "rainy", "temperature": 20.4, "templow": 16.1, "precipitation": 4.1, "humidity": 90},
            {"datetime": "2026-11-25T00:00:00+08:00", "condition": "cloudy", "temperature": 19, "templow": 16}]


class ForecastTests(FakeHaCase):
    """ha.entity.forecast：唯讀、寫死只對 weather.* 與 daily、讀取範圍照 [read] allow、不放寬 [call] allow。"""

    async def weather(self, config=None):
        src = await self.make(config)
        self.fake.set_state("weather.home", "partlycloudy", {"friendly_name": "Home", "temperature": 27})
        self.fake.forecasts["weather.home"] = FORECAST
        return src

    def test_reads_the_daily_forecast_and_keeps_only_the_five_fields(self):
        async def go():
            src = await self.weather()
            r = await src.forecast("weather.home")
            self.assertTrue(r["ok"], r)
            self.assertEqual((r["entity_id"], r["type"]), ("weather.home", "daily"))
            self.assertIsInstance(r["now"], int)
            self.assertIsInstance(r["utc_offset_minutes"], int)
            self.assertEqual(r["days"][0], {"datetime": "2026-11-23T00:00:00+08:00", "condition": "partlycloudy", "temperature": 26.0,
                                            "templow": 19.0, "precipitation": 0.0})        # 濕度、紫外線、風都不傳
            self.assertEqual(r["days"][1]["precipitation"], 4.1)
            self.assertEqual(r["days"][2], {"datetime": "2026-11-25T00:00:00+08:00", "condition": "cloudy", "temperature": 19.0, "templow": 16.0})   # 沒有雨量就沒有這個欄位
            # 送給 HA 的就是固定的那一個只回傳資料的服務；token 只在標頭
            self.assertEqual(self.fake.forecast_calls, [{"entity_id": "weather.home", "type": "daily"}])
            req = [q for q in self.fake.requests if "get_forecasts" in q["path"]][0]
            self.assertEqual((req["method"], req["path"], req["auth_ok"]), ("POST", "/api/services/weather/get_forecasts?return_response", True))
            self.assertEqual(self.fake.services, [])                                       # 沒有呼叫任何會改變東西的服務
            self.assertEqual(self.fake.posted_states, {})
            self.assertNoToken(r)
            await self.finish()
        run(go())

    def test_it_is_read_only_the_call_whitelist_is_not_involved_or_relaxed(self):
        async def go():
            src = await self.weather(H.normalize_config({"read": {"allow": ["weather.*"]}}))     # 一個 [call] allow 都沒有
            self.assertEqual(src.cfg["call_allow"], [])
            r = await src.forecast("weather.home")
            self.assertTrue(r["ok"], r)                                                    # 讀預報不需要 call 的許可
            before = len(self.fake.requests)
            for service in ("get_forecasts", "turn_on", "reload"):                         # 想經 ha.control 呼叫同一個服務：照舊被白名單擋下，連請求都不送
                c = await src.call("weather", service, "weather.home", {"type": "daily"})
                self.assertEqual((c["ok"], c["error"]), (False, "not_allowed"), service)
            self.assertEqual(len(self.fake.requests), before)
            self.assertEqual(src.cfg["call_allow"], [])
            await self.finish()
        run(go())

    def test_only_weather_entities_and_only_daily_and_bad_arguments_never_reach_ha(self):
        async def go():
            src = await self.weather()
            for eid in ("light.living_room", "sensor.pm25", "lock.front_door", "shell_command.x", "weather", "weather.a/../b", "Weather.home",
                        "weather.home?x=1", None, 5, ["weather.home"]):
                with self.assertRaises(H.HaRpc, msg=repr(eid)) as cm:
                    await src.forecast(eid)
                self.assertTrue(str(cm.exception).startswith("bad_args"), eid)
            for t in ("hourly", "twice_daily", "daily/../x", "", 3):
                if t == "":
                    continue                                                                # 空字串＝沒給＝daily
                with self.assertRaises(H.HaRpc, msg=repr(t)) as cm:
                    await src.forecast("weather.home", t)
                self.assertTrue(str(cm.exception).startswith("bad_args"), t)
            self.assertEqual(self.fake.forecast_calls, [])
            self.assertEqual([q for q in self.fake.requests if "get_forecasts" in q["path"]], [])
            await self.finish()
        run(go())

    def test_read_allow_applies_like_get(self):
        async def go():
            src = await self.weather(cfg(read={"allow": ["sensor.*"]}))                    # weather.* 不在讀取名單
            r = await src.forecast("weather.home")
            self.assertEqual((r["ok"], r["error"]), (False, "not_allowed"))
            self.assertEqual(self.fake.forecast_calls, [])
            await self.finish()
            src = await self.weather(cfg(read={"allow": ["weather.*"]}))
            self.assertTrue((await src.forecast("weather.home"))["ok"])
            await self.finish()
        run(go())

    def test_unknown_entity_and_ha_failures_are_plain(self):
        async def go():
            src = await self.weather()
            r = await src.forecast("weather.nope")
            self.assertEqual((r["ok"], r["error"]), (False, "not_found"))
            self.fake.leak_token_in_errors = True
            self.assertNoToken(await src.forecast("weather.nope"))
            self.fake.forecasts["weather.home"] = "not a list"                              # HA 回怪東西：當作沒有預報，不丟例外
            self.assertEqual((await src.forecast("weather.home"))["error"], "not_found")
            self.fake.forecasts["weather.home"] = [{"condition": "x"}, 5, {"datetime": "2026-11-23", "temperature": True, "templow": "9"}]
            r = await src.forecast("weather.home")
            self.assertEqual(r["days"], [{"datetime": "2026-11-23"}])                       # 沒有 datetime 的丟掉；布林、字串不算數字
            self.fake.forecasts["weather.home"] = [{"datetime": "2026-11-%02d" % (i % 28 + 1)} for i in range(40)]
            self.assertEqual(len((await src.forecast("weather.home"))["days"]), H.MAX_FORECAST_DAYS)
            await self.finish()
            src = await self.weather()
            self.fake.token = "other-token"                                                  # HA 拒絕憑證
            with self.assertRaises(H.HaRpc) as cm:
                await src.forecast("weather.home")
            self.assertTrue(str(cm.exception).startswith("ha_auth"))
            await self.finish()
            src = await self.weather()
            await self.fake.stop()
            with self.assertRaises(H.HaRpc) as cm:
                await src.forecast("weather.home")
            self.assertTrue(str(cm.exception).split(":")[0] in ("unreachable", "timeout"))
            await src.close()
        run(go())

    def test_not_configured_is_an_rpc_error_and_the_sandbox_has_a_fixed_forecast(self):
        async def go():
            with self.assertRaises(H.HaRpc) as cm:
                await H.HaSource.broken("沒設定").forecast("weather.home")
            self.assertTrue(str(cm.exception).startswith("not_configured"))
            fixed = H.sandbox_source()                                                       # 模擬場：不連網路，從「現在」起六天
            r = await fixed.forecast("weather.forecast_home")
            self.assertTrue(r["ok"], r)
            self.assertEqual(len(r["days"]), 6)
            self.assertEqual(r["days"][0]["datetime"][:10], datetime.fromtimestamp(r["now"]).astimezone().date().isoformat())
            self.assertEqual((await fixed.forecast("weather.nope"))["error"], "not_found")
            with self.assertRaises(H.HaRpc):
                await fixed.forecast("light.desk")
        run(go())


class OnTheFakeDeviceTests(FakeHaCase):
    async def hub_with_ha_node(self, config=None, policy=None):
        self.hub = Hub(TOKEN, policy=policy) if policy else Hub(TOKEN)
        await self.hub.start()
        src = await self.make(config)
        board = self.tmp / "host-ha.toml"
        board.write_text('id = "host-ha"\nname = "t"\nchip = "host"\nflash_mb = 0\npsram_mb = 0\nsource = "test"\n'
                         + BOTH_CAPS, encoding="utf-8")
        self.node = FakeDevice(str(board), "host", TOKEN, ha=src)
        await self.node.connect("127.0.0.1", self.hub.port)
        self.tool = Client("tool", "cli", [], TOKEN)
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()
        return src

    async def stop(self):
        await self.tool.close()
        await self.node.close()
        await self.hub.stop()
        await self.fake.stop()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ha-node-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def rpc(self, method, args):
        cap = "hactl" if method == "call" else "ha"           # 讀（ha.entity）與控制（ha.control）是兩個能力
        return self.tool.rpc(self.node.client.node_id, cap, method, args)

    def test_capability_is_declared_with_spec_and_works_over_the_hub(self):
        async def go():
            await self.hub_with_ha_node()
            caps = {c["kind"]: c for c in self.tool.find_node("host")["caps"]}
            self.assertEqual(caps["ha.entity"]["spec"], {"max_entities": 64})
            self.assertEqual(sorted(caps["ha.entity"]["methods"]), ["forecast", "get", "subscribe"])  # 讀：沒有 call
            self.assertEqual(caps["ha.control"]["spec"], {"callable": ["light.living_room", "light.bedroom"]})
            self.assertEqual(caps["ha.control"]["methods"], ["call"])
            c = contract.load()["capabilities"]
            self.assertEqual((c["ha.entity"]["permission"], c["ha.control"]["permission"]), ("read", "control"))
            r = await self.rpc("get", {"entity_ids": ["sensor.living_room_temperature"]})
            self.assertEqual(r["entities"][0]["state"], "23.5")
            self.fake.set_state("weather.home", "cloudy", {})
            self.fake.forecasts["weather.home"] = FORECAST
            r = await self.rpc("forecast", {"entity_id": "weather.home"})                  # type 省略＝daily；結果過契約檢查（HaForecastDay）
            self.assertEqual((r["ok"], len(r["days"]), r["days"][1]["precipitation"]), (True, 3, 4.1))
            r = await self.rpc("call", {"domain": "light", "service": "turn_off", "entity_id": "light.living_room"})
            self.assertTrue(r["ok"])
            r = await self.rpc("call", {"domain": "light", "service": "turn_off", "entity_id": "lock.front_door", "data": {"a": 1}})
            self.assertEqual((r["ok"], r["error"]), (False, "not_allowed"))
            with self.assertRaises(RpcError) as cm:
                await self.rpc("get", {"entity_ids": ["../x"]})
            self.assertIn("bad_args", str(cm.exception))
            await self.stop()
        run(go())

    def test_changed_is_published_to_hub_subscribers(self):
        async def go():
            await self.hub_with_ha_node()
            decl = next(c for c in self.tool.find_node("host")["caps"] if c["kind"] == "ha.entity")
            got = []
            await self.tool.subscribe(self.node.client.node_id, decl["data"]["changed"], got.append, 0, M.QUEUE_ONLINE_ONLY)
            r = await self.rpc("subscribe", {"entity_ids": ["light.living_room"]})
            self.assertEqual(r["watching"], 1)
            self.assertTrue(await wait_for(lambda: self.fake.ws_clients))
            await self.fake.push_change("light.living_room", "off")
            self.assertTrue(await wait_for(lambda: got))
            self.assertEqual((got[0]["entity_id"], got[0]["state"], got[0]["ok"]), ("light.living_room", "off", True))
            await self.stop()
        run(go())

    def test_control_deny_blocks_call_but_reading_still_works(self):
        async def go():
            for mode in ("deny",):                    # ask lets the owner's own tool through (tests/test_permission_modes.py)
                pol = Policy(["read", "control", "capture", "network"], {"control": mode})
                await self.hub_with_ha_node(policy=pol)
                with self.assertRaises(RpcError) as cm:
                    await self.rpc("call", {"domain": "light", "service": "turn_on", "entity_id": "light.living_room"})
                self.assertIn("permission_denied", str(cm.exception))
                self.assertEqual(self.fake.services, [])
                r = await self.rpc("get", {"entity_ids": ["sensor.living_room_temperature"]})          # 儀表板照樣讀得到
                self.assertEqual(r["entities"][0]["state"], "23.5")
                r = await self.rpc("subscribe", {"entity_ids": ["light.living_room"]})
                self.assertEqual(r["watching"], 1)
                await self.stop()
        run(go())

    def test_unconfigured_ha_is_an_rpc_error_not_a_crash(self):
        async def go():
            self.hub = Hub(TOKEN)
            await self.hub.start()
            board = self.tmp / "host-ha.toml"
            board.write_text('id = "host-ha"\nname = "t"\nchip = "host"\nflash_mb = 0\npsram_mb = 0\nsource = "test"\n'
                             + BOTH_CAPS, encoding="utf-8")
            self.node = FakeDevice(str(board), "host", TOKEN)            # ha 不給：讀環境（測試指到不存在的檔案）
            await self.node.connect("127.0.0.1", self.hub.port)
            self.tool = Client("tool", "cli", [], TOKEN)
            await self.tool.connect("127.0.0.1", self.hub.port)
            await self.tool.watch_directory()
            with self.assertRaises(RpcError) as cm:
                await self.rpc("get", {"entity_ids": ["sensor.a"]})
            self.assertIn("not_configured", str(cm.exception))
            await self.tool.close()
            await self.node.close()
            await self.hub.stop()
        run(go())

    def test_sandbox_source_is_offline_and_toggles_in_memory(self):
        async def go():
            self.hub = Hub(TOKEN)
            await self.hub.start()
            self.fake = await FakeHa().start()           # 只為了 stop() 成對；沙箱不會連它
            board = self.tmp / "host-ha.toml"
            board.write_text('id = "host-ha"\nname = "t"\nchip = "host"\nflash_mb = 0\npsram_mb = 0\nsource = "test"\n'
                             + BOTH_CAPS, encoding="utf-8")
            self.node = FakeDevice(str(board), "host", TOKEN, ha=H.sandbox_source())
            await self.node.connect("127.0.0.1", self.hub.port)
            self.tool = Client("tool", "cli", [], TOKEN)
            await self.tool.connect("127.0.0.1", self.hub.port)
            await self.tool.watch_directory()
            lamp = "light.desk"
            r = await self.rpc("get", {"entity_ids": [lamp, "weather.forecast_home", "sensor.edgeweave_e1002_1_temperature"]})
            self.assertEqual([e["state"] for e in r["entities"]], ["on", "partlycloudy", "23.5"])
            r = await self.rpc("call", {"domain": "light", "service": "toggle", "entity_id": lamp})
            self.assertTrue(r["ok"])
            self.assertEqual((await self.rpc("get", {"entity_ids": [lamp]}))["entities"][0]["state"], "off")
            self.assertEqual(self.fake.requests, [])
            await self.stop()
        run(go())


# ---------------------------------------------------------------- C2：節點 → HA

class ExportTests(FakeHaCase):
    EPAPER = "waveshare-esp32-s3-epaper-1.54g"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="ha-export-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    async def env(self, nodes=("e1002-1",), buttons=True, **cfg_kw):
        self.hub = Hub(TOKEN)
        await self.hub.start()
        raw = {"call": {"allow": ["light.living_room"]}, "export": {"nodes": list(nodes), "buttons": buttons}, **cfg_kw}
        src = await self.make(H.normalize_config(raw))
        board = self.tmp / "host-ha.toml"
        board.write_text('id = "host-ha"\nname = "t"\nchip = "host"\nflash_mb = 0\npsram_mb = 0\nsource = "test"\n'
                         + BOTH_CAPS, encoding="utf-8")
        self.host = FakeDevice(str(board), "host", TOKEN, ha=src)
        await self.host.connect("127.0.0.1", self.hub.port)
        self.nodes = []
        return src

    async def add_node(self, name):
        n = FakeDevice(self.EPAPER, name, TOKEN)
        await n.connect("127.0.0.1", self.hub.port)
        self.nodes.append(n)
        return n

    async def stop(self):
        for n in self.nodes:
            await n.close()
        await self.host.close()
        await self.hub.stop()
        await self.fake.stop()

    def test_sensors_become_ha_sensors_with_unit_and_device_class(self):
        async def go():
            await self.env()
            n = await self.add_node("e1002-1")
            await wait_for(lambda: self.src.exporter and self.src.exporter._subscribed)
            await n.inject("temp", 21.456)
            await n.inject("humidity", 48.0)
            await n.inject("battery", {"value": 87.0, "voltage": 3900.0})
            self.assertTrue(await wait_for(lambda: len(self.fake.posted_states) >= 3))
            p = self.fake.posted_states
            self.assertEqual(set(p), {"sensor.edgeweave_e1002_1_temperature", "sensor.edgeweave_e1002_1_humidity", "sensor.edgeweave_e1002_1_battery"})
            t = p["sensor.edgeweave_e1002_1_temperature"]
            self.assertEqual(t["state"], "21.46")
            self.assertEqual((t["attributes"]["unit_of_measurement"], t["attributes"]["device_class"], t["attributes"]["state_class"]),
                             ("°C", "temperature", "measurement"))
            self.assertEqual(p["sensor.edgeweave_e1002_1_humidity"]["attributes"]["unit_of_measurement"], "%")
            self.assertEqual(p["sensor.edgeweave_e1002_1_battery"]["state"], "87")
            self.assertEqual(p["sensor.edgeweave_e1002_1_battery"]["attributes"]["device_class"], "battery")
            self.assertTrue(all(q["auth_ok"] for q in self.fake.requests))
            self.assertNoToken(self.fake.requests)
            await self.stop()
        self.src = None
        run(go())

    def test_only_configured_nodes_are_exported_and_late_nodes_are_picked_up(self):
        async def go():
            src = await self.env(nodes=("e1002-1", "late-node"))
            self.src = src
            other = await self.add_node("kitchen")
            await other.inject("temp", 30.0)
            await asyncio.sleep(0.3)
            self.assertEqual(self.fake.posted_states, {})                       # 沒列在 [export] nodes 的節點完全不碰
            late = await self.add_node("late-node")                             # 設定裡有、之後才上線的
            await wait_for(lambda: src.exporter._subscribed)
            await late.inject("temp", 19.0)
            self.assertTrue(await wait_for(lambda: "sensor.edgeweave_late_node_temperature" in self.fake.posted_states))
            self.assertEqual(list(self.fake.posted_states), ["sensor.edgeweave_late_node_temperature"])
            await self.stop()
        run(go())

    def test_no_export_nodes_means_no_exporter(self):
        async def go():
            src = await self.env(nodes=())
            self.assertIsNone(src.exporter)
            n = await self.add_node("e1002-1")
            await n.inject("temp", 20.0)
            await asyncio.sleep(0.3)
            self.assertEqual(self.fake.requests, [])
            await self.stop()
        run(go())

    def test_button_events_are_fired_as_ha_events(self):
        async def go():
            src = await self.env()
            n = await self.add_node("e1002-1")
            await wait_for(lambda: src.exporter._subscribed)
            await n.inject("boot", "click")
            self.assertTrue(await wait_for(lambda: len(self.fake.events) >= 3))
            self.assertEqual([e[0] for e in self.fake.events], ["edgeweave_button"] * 3)
            self.assertEqual([e[1]["event"] for e in self.fake.events], ["down", "up", "click"])
            self.assertEqual(self.fake.events[0][1], {"node": "e1002-1", "key": "boot", "label": "BOOT", "event": "down"})
            await self.stop()
        run(go())

    def test_buttons_can_be_switched_off(self):
        async def go():
            src = await self.env(buttons=False)
            n = await self.add_node("e1002-1")
            await wait_for(lambda: src.exporter._subscribed)
            await n.inject("boot", "click")
            await n.inject("temp", 20.0)
            self.assertTrue(await wait_for(lambda: self.fake.posted_states))
            await asyncio.sleep(0.2)
            self.assertEqual(self.fake.events, [])
            await self.stop()
        run(go())

    def test_restarting_the_exporter_does_not_replay_the_last_old_button_press(self):
        async def go():
            src = await self.env()
            n = await self.add_node("e1002-1")
            await wait_for(lambda: src.exporter._subscribed)
            await n.inject("boot", "click")
            await wait_for(lambda: len(self.fake.events) >= 3)
            before = len(self.fake.events)
            src.start_export(self.host.client)                                  # 重啟匯出：Hub 的 broker 還記得最後一次按鍵
            await wait_for(lambda: src.exporter._subscribed)
            await asyncio.sleep(0.4)
            self.assertEqual(len(self.fake.events), before)
            await self.stop()
        run(go())

    def test_ha_outage_keeps_the_latest_value_and_retries(self):
        async def go():
            src = await self.env()
            src.exporter.retry_base = 0.1
            n = await self.add_node("e1002-1")
            await wait_for(lambda: src.exporter._subscribed)
            self.fake.down = True
            await n.inject("temp", 20.0)
            await n.inject("temp", 21.0)
            await n.inject("temp", 22.0)
            await asyncio.sleep(0.4)
            self.assertEqual(self.fake.posted_states, {})
            self.fake.down = False
            self.assertTrue(await wait_for(lambda: self.fake.posted_states, t=10))
            self.assertEqual(self.fake.posted_states["sensor.edgeweave_e1002_1_temperature"]["state"], "22")      # 只留最新的一筆
            await asyncio.sleep(0.2)
            self.assertEqual(sum(1 for q in self.fake.requests if q["method"] == "POST" and q["path"].endswith("temperature") and q["auth_ok"]), 1)
            self.assertNoToken(self.src.exporter.pending)
            await self.stop()
        run(go())

    def test_old_button_events_are_dropped_instead_of_fired_late(self):
        async def go():
            clock = [1000.0]
            src = await self.env()
            ex = src.exporter
            ex.clock = lambda: clock[0]
            ex.retry_base = 0.1
            n = await self.add_node("e1002-1")
            await wait_for(lambda: ex._subscribed)
            self.fake.down = True
            await n.inject("boot", "click")
            await asyncio.sleep(0.3)
            clock[0] += 120
            self.fake.down = False
            await n.inject("temp", 20.0)                                       # 叫醒送出迴圈
            self.assertTrue(await wait_for(lambda: self.fake.posted_states, t=10))
            self.assertEqual(self.fake.events, [])
            await self.stop()
        run(go())

    def test_two_sensors_of_the_same_kind_get_distinct_entities(self):
        ex = haexport.Exporter(None.__class__ and type("S", (), {"clock": staticmethod(lambda: 0)})(), None, ["n"])
        caps = [{"id": "t1", "kind": "sense.temperature", "data": {"value": 256}, "spec": {}},
                {"id": "t2", "kind": "sense.temperature", "data": {"value": 257}, "spec": {}}]
        plan = ex.plan({"nodes": [{"node_id": 1, "name": "n", "caps": caps}, {"node_id": 2, "name": "skip", "caps": caps}]})
        self.assertEqual(len(plan), 2)                                           # 沒列的節點不在計畫裡
        for _, _, _, cb in plan:
            cb(20.0)
        self.assertEqual(sorted(ex.pending), ["sensor.edgeweave_n_temperature_t1", "sensor.edgeweave_n_temperature_t2"])

    def test_junk_values_are_ignored(self):
        ex = haexport.Exporter(type("S", (), {"clock": staticmethod(lambda: 0)})(), None, ["n"])
        cap = {"id": "t", "kind": "sense.temperature", "data": {"value": 256}, "spec": {}}
        ex._on_sensor("n", cap, False, True)
        ex._on_sensor("n", cap, False, "21")
        ex._on_sensor("n", cap, False, None)
        self.assertEqual(ex.pending, {})


if __name__ == "__main__":
    unittest.main()
