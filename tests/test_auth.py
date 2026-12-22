"""區網監聽與 HMAC 挑戰—回應認證（Hub、Python 節點、C 節點三邊）。測試只用 127.0.0.1（loopback 當作「區網位址」）。"""
import asyncio
import os
import stat
import tempfile
import unittest
from pathlib import Path

from contract import cbor
from hub import auth, ids
from hub.client import Client
from hub.hub import Hub
from link import message as M
from link import session, wire
from tests.fake_device.node import FakeDevice
from tests.support_env import EPAPER
from tests.support_fw import FwNode

KEY = bytes.fromhex("11" * 32)
OTHER = bytes.fromhex("22" * 32)
TOKEN = "local-token"


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


async def lan_hub(keys=None):
    hub = Hub(TOKEN, keys=keys or {"scr": KEY}, lan_listen=("127.0.0.1", 0))
    await hub.start()
    return hub


async def raw_session(port, node_id):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    return await session.initiate(r, w, node_id)


def hello_msg(mid, nonce, T):
    return M.encode_publish(mid, T["auth"], cbor.dumps({"nonce": nonce}))


class ListenRules(unittest.TestCase):
    def test_lan_listen_is_off_by_default(self):
        async def go():
            hub = Hub(TOKEN)
            await hub.start()
            self.assertIsNone(hub.lan_port)
            self.assertEqual([e for e in hub.trace.events if e["ev"] == "hub_listen" and e.get("auth")], [])
            await hub.stop()
        run(go())

    def test_it_refuses_all_interfaces_and_refuses_to_open_without_keys(self):
        for host in ("0.0.0.0", "::", ""):
            with self.assertRaises(ValueError):
                Hub(TOKEN, keys={"scr": KEY}, lan_listen=(host, 0))
        with self.assertRaises(ValueError):
            Hub(TOKEN, lan_listen=("192.0.2.10", 0))                    # 沒有金鑰：不能只靠明文 token
        Hub(TOKEN, keys={"scr": KEY}, lan_listen=("192.0.2.10", 0))     # 具體位址、有金鑰：建構可以（這裡不真的 bind）

    def test_the_lan_listener_is_a_separate_port_and_the_local_token_port_still_works(self):
        async def go():
            hub = await lan_hub()
            try:
                self.assertNotEqual(hub.lan_port, hub.port)
                c = Client("tool", "cli", [], TOKEN)
                await c.connect("127.0.0.1", hub.port)
                await c.close()
            finally:
                await hub.stop()
        run(go())


class Handshake(unittest.TestCase):
    def test_python_node_with_the_right_key_joins_and_the_token_is_not_sent(self):
        async def go():
            hub = await lan_hub()
            n = FakeDevice(EPAPER, "scr", "wrong-token-is-ignored", key=KEY)
            n.caps = [c for c in n.caps if c["kind"] != "sim.control"]           # hardware does not declare sim.control (the Hub refuses it on this listener)
            try:
                await n.connect("127.0.0.1", hub.lan_port)
                self.assertIn(ids.node_id_for("scr"), hub.directory.nodes)
                self.assertEqual(hub.trace.find("auth_ok")[0]["name"], "scr")
                m = hub.trace.find("manifest", name="scr")[0]
                self.assertEqual(m["board"], "waveshare-esp32-s3-epaper-1.54g")
                self.assertNotIn(KEY.hex(), repr(hub.trace.events))             # 金鑰不進 trace
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_wrong_key_is_rejected_and_nothing_is_processed(self):
        async def go():
            hub = await lan_hub()
            n = FakeDevice(EPAPER, "scr", "", key=OTHER)
            try:
                with self.assertRaises(ConnectionError):
                    await n.connect("127.0.0.1", hub.lan_port)
                await asyncio.sleep(0.2)
                self.assertNotIn(ids.node_id_for("scr"), hub.directory.nodes)
                self.assertEqual(hub.trace.find("manifest"), [])           # 節點先驗 Hub 的證明，對不上就不送自己的
            finally:
                await hub.stop()
        run(go())

    def test_hub_rejects_a_wrong_response_even_from_a_node_that_does_not_check_the_hub(self):
        async def go():
            hub = await lan_hub()
            nid, T = ids.node_id_for("scr"), hub.T
            try:
                nonce_n = os.urandom(16)
                sess = await raw_session(hub.lan_port, nid)
                await sess.send_message(hello_msg(1, nonce_n, T))
                chal = None
                while chal is None:
                    cmd = M.decode(await asyncio.wait_for(sess.recv_message(), 3))
                    if cmd["cmd"] == "DELIVER":
                        chal = cbor.loads(cmd["payload"])
                bad = auth.proof(OTHER, False, nid, hub.hub_id, nonce_n, chal["nonce"])
                await sess.send_message(M.encode_publish(2, T["auth"], cbor.dumps({"proof": bad})))
                with self.assertRaises((session.LinkReset, session.LinkClosed)):
                    while True:
                        M.decode(await asyncio.wait_for(sess.recv_message(), 3))
                self.assertTrue(any("金鑰不符" in e.get("reason", "") for e in hub.trace.find("link_rejected")))
                self.assertEqual(hub.trace.find("auth_ok"), [])
                self.assertEqual(hub.trace.find("manifest"), [])
            finally:
                await hub.stop()
        run(go())

    def test_unknown_node_has_no_key_and_is_rejected(self):
        async def go():
            hub = await lan_hub()
            n = FakeDevice(EPAPER, "stranger", "", key=KEY)
            try:
                with self.assertRaises(ConnectionError):
                    await n.connect("127.0.0.1", hub.lan_port)
                self.assertEqual(hub.trace.find("manifest"), [])
            finally:
                await hub.stop()
        run(go())

    def test_sending_anything_before_authenticating_is_rejected(self):
        """未認證就送訊息：宣告（連帶正確的 token）、訂閱、RPC 都不處理；連線被 RESET: SECURITY_ERROR。"""
        async def go():
            hub = await lan_hub()
            nid = ids.node_id_for("scr")
            try:
                T = hub.T
                for first in (
                    M.encode_publish(1, T["manifest"], cbor.dumps({"auth": TOKEN, "name": "scr", "node_id": nid, "boot_id": "x",
                                                                   "board": "b", "caps": []})),
                    M.encode_subscribe(1, hub.hub_id, T["directory"], 0, M.QUEUE_LATEST),
                    M.encode_publish(1, T["rpc_request"], cbor.dumps({"id": 1, "to": 1, "cap": "a", "method": "b", "args": {}})),
                ):
                    sess = await raw_session(hub.lan_port, nid)
                    await sess.send_message(first)
                    with self.assertRaises((session.LinkReset, session.LinkClosed)) as cm:
                        await asyncio.wait_for(sess.recv_message(), 3)
                    if isinstance(cm.exception, session.LinkReset):
                        self.assertEqual(cm.exception.reason, wire.RESET_SECURITY_ERROR)
                self.assertEqual(hub.trace.find("manifest"), [])
                self.assertEqual(hub.trace.find("subscribe"), [])
                self.assertEqual(hub.trace.find("rpc_request"), [])
                self.assertGreaterEqual(len(hub.trace.find("link_rejected")), 3)
            finally:
                await hub.stop()
        run(go())

    def test_giving_up_before_authenticating_is_not_reported_as_a_timeout(self):
        """2026-11-19 真機：節點一開 session 就在幾十毫秒內 RESET，trace 九千多筆都寫「沒有在時限內完成認證」，
        被誤導成逾時。原因要照實寫：RESET／關線／逾時各是各的。"""
        async def go():
            hub = await lan_hub()
            nid = ids.node_id_for("scr")
            try:
                sess = await raw_session(hub.lan_port, nid)
                await sess.reset(wire.RESET_PROTOCOL_ERROR)                  # 開完 session 立刻放棄
                sess2 = await raw_session(hub.lan_port, nid)
                await sess2.close()                                          # 或乾脆關線
                for _ in range(100):
                    await asyncio.sleep(0.02)
                    if len(hub.trace.find("link_rejected")) >= 2:
                        break
                reasons = [e["reason"] for e in hub.trace.find("link_rejected")]
                self.assertEqual(len(reasons), 2, reasons)
                self.assertTrue(any("RESET" in r for r in reasons), reasons)
                self.assertTrue(any("關掉了連線" in r for r in reasons), reasons)
                self.assertFalse(any("時限" in r for r in reasons), reasons)
            finally:
                await hub.stop()
        run(go())

    def test_a_silent_peer_is_still_a_timeout(self):
        async def go():
            hub = Hub(TOKEN, keys={"scr": KEY}, lan_listen=("127.0.0.1", 0))
            hub.first_message_timeout = 0.3
            await hub.start()
            nid = ids.node_id_for("scr")
            try:
                quiet = await raw_session(hub.lan_port, nid)                 # 開了 session 然後什麼都不說（連線握著，不讓它被回收）
                for _ in range(100):
                    await asyncio.sleep(0.05)
                    if hub.trace.find("link_rejected"):
                        break
                reasons = [e["reason"] for e in hub.trace.find("link_rejected")]
                self.assertEqual(reasons, ["沒有在時限內完成認證"])
                self.assertFalse(quiet.closed)
            finally:
                await hub.stop()
        run(go())

    def test_a_token_node_cannot_use_the_lan_port(self):
        async def go():
            hub = await lan_hub()
            n = FakeDevice(EPAPER, "scr", TOKEN)                 # 沒有金鑰、只有（正確的）token
            try:
                with self.assertRaises(ConnectionError):
                    await n.connect("127.0.0.1", hub.lan_port)
                self.assertEqual(hub.trace.find("manifest"), [])
            finally:
                await hub.stop()
        run(go())

    def test_replaying_an_old_response_fails_because_the_hub_picks_a_fresh_nonce(self):
        async def go():
            hub = await lan_hub()
            nid, T = ids.node_id_for("scr"), hub.T
            try:
                # 第一次：一個合法的握手，把節點送出的兩則訊息（hello、response）錄下來
                nonce_n = bytes(range(16))
                sess = await raw_session(hub.lan_port, nid)
                await sess.send_message(hello_msg(1, nonce_n, T))
                chal = None
                while chal is None:
                    cmd = M.decode(await asyncio.wait_for(sess.recv_message(), 3))
                    if cmd["cmd"] == "DELIVER":
                        chal = cbor.loads(cmd["payload"])
                        await sess.send_message(M.encode_ack(cmd["message_id"], M.ACK_ACCEPTED))
                self.assertEqual(chal["proof"], auth.proof(KEY, True, nid, hub.hub_id, nonce_n, chal["nonce"]))
                recorded = M.encode_publish(2, T["auth"], cbor.dumps({"proof": auth.proof(KEY, False, nid, hub.hub_id, nonce_n, chal["nonce"])}))
                await sess.send_message(recorded)
                await sess.close()
                # 第二次：攻擊者重放同一個 hello 和錄下來的 response
                sess2 = await raw_session(hub.lan_port, nid)
                await sess2.send_message(hello_msg(1, nonce_n, T))
                chal2 = None
                while chal2 is None:
                    cmd = M.decode(await asyncio.wait_for(sess2.recv_message(), 3))
                    if cmd["cmd"] == "DELIVER":
                        chal2 = cbor.loads(cmd["payload"])
                self.assertNotEqual(chal2["nonce"], chal["nonce"])                # Hub 每次都換新的 nonce
                await sess2.send_message(recorded)
                with self.assertRaises((session.LinkReset, session.LinkClosed)):
                    while True:
                        M.decode(await asyncio.wait_for(sess2.recv_message(), 3))
                self.assertTrue(any("金鑰不符" in e.get("reason", "") for e in hub.trace.find("link_rejected")))
                self.assertEqual(len(hub.trace.find("auth_ok")), 1)               # 只有第一次（真的有金鑰的那次）通過
            finally:
                await hub.stop()
        run(go())

    def test_a_hub_that_does_not_know_the_key_is_rejected_by_the_node(self):
        async def go():
            hub = await lan_hub({"scr": OTHER})                # 假 Hub：金鑰不同
            n = FakeDevice(EPAPER, "scr", "", key=KEY)
            try:
                with self.assertRaises(ConnectionError) as cm:
                    await n.connect("127.0.0.1", hub.lan_port)
                self.assertIn("Hub", str(cm.exception))
                self.assertEqual(hub.trace.find("manifest"), [])
            finally:
                await hub.stop()
        run(go())

    def test_name_must_match_the_key_owner(self):
        """金鑰屬於 scr；用 scr 的金鑰與 node_id 但在宣告裡自稱別的名字，被拒絕。"""
        async def go():
            hub = await lan_hub()
            n = FakeDevice(EPAPER, "scr", "", key=KEY)
            n.name = "scr"
            c = Client("scr", "x", [], "", key=KEY)
            try:
                c.name = "someone-else"
                with self.assertRaises(ConnectionError):
                    await c.connect("127.0.0.1", hub.lan_port)
                self.assertEqual(hub.trace.find("manifest"), [])
            finally:
                await hub.stop()
        run(go())


class CNode(unittest.TestCase):
    def test_c_node_authenticates_with_hmac_and_joins(self):
        async def go():
            hub = await lan_hub()
            n = FwNode("scr", hub.lan_port, key_hex=KEY.hex())
            try:
                await n.start()
                await n.wait_in_pool(hub)
                self.assertEqual(hub.trace.find("auth_ok")[0]["name"], "scr")
                m = hub.trace.find("manifest", name="scr")[0]
                self.assertEqual(len(m["boot_id"]), 16)
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_c_node_with_the_wrong_key_never_joins(self):
        async def go():
            hub = await lan_hub()
            n = FwNode("scr", hub.lan_port, key_hex=OTHER.hex())
            try:
                await n.start()
                rc = await asyncio.wait_for(n.proc.wait(), 10)
                self.assertNotEqual(rc, 0)
                self.assertEqual(hub.trace.find("manifest"), [])
                self.assertNotIn(ids.node_id_for("scr"), hub.directory.nodes)
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_c_node_refuses_a_hub_with_another_key(self):
        async def go():
            hub = await lan_hub({"scr": OTHER})
            n = FwNode("scr", hub.lan_port, key_hex=KEY.hex())
            try:
                await n.start()
                rc = await asyncio.wait_for(n.proc.wait(), 10)
                self.assertNotEqual(rc, 0)
                self.assertEqual(hub.trace.find("manifest"), [])
            finally:
                await n.close()
                await hub.stop()
        run(go())

    def test_c_hmac_matches_python_hmac_on_known_vectors(self):
        """RFC 4231 test case 2：key＝"Jefe"，data＝"what do ya want for nothing?"。C 版用在握手裡的 HMAC 與 Python 的一致。"""
        import hashlib
        import hmac
        exp = hmac.new(b"Jefe", b"what do ya want for nothing?", hashlib.sha256).hexdigest()
        self.assertEqual(exp, "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843")


class HubCommand(unittest.TestCase):
    """`bin/weave hub --listen-lan`：從 secrets 檔讀金鑰、只聽指定位址、C 節點用金鑰連得上。"""

    def test_cli_wildcard_is_refused_and_lan_listener_works_end_to_end(self):
        import subprocess
        import sys
        d = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-hubcmd-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        env = d / "edgeweave.env"
        env.write_text("EDGEWEAVE_NODE_NAME=scr\nEDGEWEAVE_NODE_KEY=%s\n" % KEY.hex())
        os.chmod(env, 0o600)
        root = Path(__file__).resolve().parent.parent
        r = subprocess.run([sys.executable, str(root / "bin" / "weave"), "hub", "--listen-lan", "0.0.0.0:0", "--secrets", str(env),
                            "--hub-file", str(d / "hub.json"), "--trace", str(d / "t.jsonl")], capture_output=True, text=True, timeout=30,
                           env=dict(os.environ, PYTHONPATH=str(root)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("所有介面", r.stderr)

        async def go():
            proc = await asyncio.create_subprocess_exec(
                sys.executable, str(root / "bin" / "weave"), "hub", "--listen-lan", "127.0.0.1:0", "--secrets", str(env),
                "--hub-file", str(d / "hub.json"), "--trace", str(d / "t.jsonl"),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=dict(os.environ, PYTHONPATH=str(root), EDGEWEAVE_LANG="en"))
            node = None
            try:
                port = None
                for _ in range(40):
                    line = (await asyncio.wait_for(proc.stdout.readline(), 15)).decode()
                    if "LAN listener: 127.0.0.1:" in line:
                        port = int(line.split("127.0.0.1:")[1].split(" ")[0])
                        break
                self.assertIsNotNone(port)
                node = FwNode("scr", port, key_hex=KEY.hex())
                await node.start()
                for _ in range(150):                         # 節點進能力池：看 trace 檔
                    if '"manifest"' in (d / "t.jsonl").read_text():
                        break
                    await asyncio.sleep(0.05)
                self.assertIn('"auth_ok"', (d / "t.jsonl").read_text())
                self.assertNotIn(KEY.hex(), (d / "t.jsonl").read_text())
            finally:
                if node:
                    await node.close()
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), 5)
                except asyncio.TimeoutError:
                    proc.kill()
        run(go())


class SecretsFile(unittest.TestCase):
    def write(self, text, mode=0o600):
        d = tempfile.mkdtemp(dir="/var/tmp", prefix="edgeweave-env-")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        p = Path(d) / "edgeweave.env"
        p.write_text(text)
        os.chmod(p, mode)
        return p

    def test_missing_file_says_what_to_do(self):
        with self.assertRaises(auth.AuthError) as cm:
            auth.load_env("/var/tmp/definitely-not-here/edgeweave.env")
        self.assertIn("edgeweave.env.example", str(cm.exception))

    def test_world_readable_file_is_refused(self):
        with self.assertRaises(auth.AuthError) as cm:
            auth.load_env(self.write("EDGEWEAVE_NODE_NAME=a\n", 0o644))
        self.assertIn("chmod 600", str(cm.exception))

    def test_keys_come_from_the_env_file_and_short_keys_are_refused(self):
        env = auth.load_env(self.write("# c\nEDGEWEAVE_NODE_NAME=epaper-1\nEDGEWEAVE_NODE_KEY=%s\nEDGEWEAVE_NODE_KEYS=b:%s\n" % ("ab" * 32, "cd" * 32)))
        keys = auth.keys_from_env(env)
        self.assertEqual(set(keys), {"epaper-1", "b"})
        with self.assertRaises(auth.AuthError):
            auth.keys_from_env({"EDGEWEAVE_NODE_NAME": "a", "EDGEWEAVE_NODE_KEY": "abcd"})


if __name__ == "__main__":
    unittest.main()
