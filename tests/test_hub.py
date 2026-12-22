import asyncio
import unittest

from contract import cbor
from hub.client import Client, RpcError
from hub.perms import DENY
from link import message as M
from link import session, wire
from tests.support_async import TOKEN, HubEnv, asynctest, screen_decl, temp_decl


async def raw_session(env, node_id=0x1234, **kw):
    r, w = await asyncio.open_connection("127.0.0.1", env.hub.port)
    s = await session.initiate(r, w, node_id, **kw)
    return s


async def expect_reset(sess, reason):
    with unittest.TestCase().assertRaises(session.LinkReset) as cm:
        await asyncio.wait_for(sess.recv_message(), 3)
    unittest.TestCase().assertEqual(cm.exception.reason, reason)


def manifest(name="n", node_id=0x1234, auth=TOKEN, caps=None):
    return cbor.dumps({"auth": auth, "name": name, "node_id": node_id, "boot_id": "b", "board": "x",
                       "caps": caps or []})


async def accepted_raw_session(env, name="rawn"):
    s = await raw_session(env)
    await s.send_message(M.encode_publish(1, 1, manifest(name=name)))
    ack = M.decode(await asyncio.wait_for(s.recv_message(), 3))
    unittest.TestCase().assertEqual((ack["cmd"], ack["status"]), ("ACK", M.ACK_ACCEPTED))
    return s


class EndStream(unittest.TestCase):
    """PROTOCOL.md §8：邏輯訊息中途 END_STREAM 是錯誤；對方結束後，Hub 要先送自己的 END_STREAM 再關。"""

    @asynctest
    async def test_end_stream_in_the_middle_of_a_message_gets_reset(self, env):
        s = await accepted_raw_session(env)
        await s._send_frame(wire.OP_DATA, b"\x03\x00")              # 一則 PUBLISH 只傳了開頭
        await s._send_frame(wire.OP_DATA_END_STREAM, b"")
        await expect_reset(s, wire.RESET_PROTOCOL_ERROR)
        await asyncio.sleep(0.1)
        self.assertEqual(env.hub.directory.nodes, {})                # 節點被當成斷線處理
        self.assertTrue(env.trace.find("link_down", how="reset"))

    @asynctest
    async def test_hub_answers_end_stream_with_its_own_end_stream(self, env):
        s = await accepted_raw_session(env)
        await s._send_frame(wire.OP_DATA_END_STREAM, b"")
        with self.assertRaises(session.LinkClosed):
            await asyncio.wait_for(s.recv_message(), 3)
        self.assertTrue(s._eof, "Hub 沒有先送 DATA_END_STREAM 就直接關了 TCP")
        self.assertTrue(env.trace.find("link_down", how="closed"))

    @asynctest
    async def test_end_stream_after_complete_messages_is_not_an_error(self, env):
        s = await accepted_raw_session(env)
        await s.send_message(M.encode_subscribe(2, env.hub.hub_id, env.hub.T["directory"], 0, 1))
        await s._send_frame(wire.OP_DATA_END_STREAM, b"")
        got = []
        while True:
            try:
                got.append(M.decode(await asyncio.wait_for(s.recv_message(), 3))["cmd"])
            except session.LinkClosed:
                break
        self.assertIn("ACK", got)
        self.assertTrue(s._eof)


class HandshakeAndAuth(unittest.TestCase):
    @asynctest
    async def test_wrong_token_is_refused(self, env):
        with self.assertRaises(ConnectionError):
            await env.client("evil", token="nope")
        s = await raw_session(env)
        await s.send_message(M.encode_publish(1, 1, manifest(auth="bad")))
        await expect_reset(s, wire.RESET_SECURITY_ERROR)
        self.assertEqual(env.hub.directory.nodes, {})
        self.assertTrue(env.trace.find("link_rejected"))
        self.assertNotIn("nope", str(env.trace.events))
        self.assertNotIn(TOKEN, str(env.trace.events))

    @asynctest
    async def test_first_message_must_be_manifest(self, env):
        s = await raw_session(env)
        await s.send_message(M.encode_subscribe(1, env.hub.hub_id, 4, 0, 1))
        await expect_reset(s, wire.RESET_SECURITY_ERROR)

    @asynctest
    async def test_manifest_node_id_must_match_hello(self, env):
        s = await raw_session(env, node_id=0x1234)
        await s.send_message(M.encode_publish(1, 1, manifest(node_id=0x9999)))
        await expect_reset(s, wire.RESET_SECURITY_ERROR)

    @asynctest
    async def test_garbage_manifest_rejected(self, env):
        s = await raw_session(env)
        await s.send_message(M.encode_publish(1, 1, b"\xff\xff"))
        await expect_reset(s, wire.RESET_REJECTED)

    @asynctest
    async def test_other_profiles_unsupported(self, env):
        with self.assertRaises(session.LinkReset) as cm:
            await raw_session(env, profile=wire.PROFILE_STREAM)
        self.assertEqual(cm.exception.reason, wire.RESET_UNSUPPORTED_PROFILE)

    @asynctest
    async def test_silent_connection_times_out(self, env):
        env.hub.first_message_timeout = 0.2
        s = await raw_session(env)
        with self.assertRaises((session.LinkClosed, session.LinkReset)):
            await asyncio.wait_for(s.recv_message(), 3)

    @asynctest
    async def test_name_cannot_be_taken_by_another_node_id(self, env):
        await env.client("same", node_id=0x111)
        with self.assertRaises(ConnectionError):
            await env.client("same", node_id=0x222)

    @asynctest
    async def test_reconnect_replaces_old_connection(self, env):
        a = await env.client("dev", [temp_decl()])
        b = await env.client("dev", [temp_decl()])
        await asyncio.wait_for(a.closed.wait(), 3)
        self.assertTrue(env.trace.find("node_replaced"))
        self.assertEqual(len(env.hub.directory.nodes), 1)
        self.assertNotEqual(a.boot_id, b.boot_id)


class DirectoryTests(unittest.TestCase):
    @asynctest
    async def test_pool_and_change_notifications(self, env):
        watcher = await env.client("w")
        d = await watcher.watch_directory()
        self.assertEqual(d["nodes"], [])
        watcher.dir_event.clear()
        a = await env.client("a", [temp_decl(), screen_decl()])
        await asyncio.wait_for(watcher.dir_event.wait(), 3)
        self.assertEqual([n["name"] for n in watcher.directory["nodes"]], ["a"])
        self.assertEqual(watcher.directory["nodes"][0]["boot_id"], a.boot_id)
        watcher.dir_event.clear()
        await a.close()
        await asyncio.wait_for(watcher.dir_event.wait(), 3)
        self.assertEqual(watcher.directory["nodes"], [])

    @asynctest
    async def test_bad_capability_dropped_node_stays(self, env):
        bad_spec = screen_decl("s2")
        bad_spec["spec"] = dict(bad_spec["spec"], width="wide")
        unknown = {"id": "x", "kind": "teleport.beam", "spec": {}, "data": {}, "methods": []}
        bad_topic = temp_decl("t2", topic=5)
        bad_method = dict(screen_decl("s3"), methods=["explode"])
        await env.client("a", [temp_decl(), bad_spec, unknown, bad_topic, bad_method])
        kinds = [(c["id"]) for c in env.hub.directory.nodes[next(iter(env.hub.directory.nodes))]["caps"]]
        self.assertEqual(kinds, ["t"])
        reasons = {e["cap"]: e["reason"] for e in env.trace.find("cap_rejected")}
        self.assertEqual(set(reasons), {"s2", "x", "t2", "s3"})

    @asynctest
    async def test_query_by_kind_and_spec(self, env):
        await env.client("a", [screen_decl("s1"), temp_decl()])
        d = env.hub.directory
        self.assertEqual([c.id for c in d.query("display.scene")], ["s1"])
        self.assertEqual([c.id for c in d.query("display.scene", {"width": {"min": 20}})], ["s1"])
        self.assertEqual(d.query("display.scene", {"width": {"min": 21}}), [])
        self.assertEqual([c.id for c in d.query("display.scene", {"palette": {"has": "black"}})], ["s1"])
        self.assertEqual(d.query("display.scene", {"refresh": "slow"}), [])
        self.assertEqual(d.query("display.scene", {"nope": 1}), [])
        with self.assertRaises(ValueError):
            d.query("display.scene", {"width": {"around": 1}})


class DataTests(unittest.TestCase):
    @asynctest
    async def test_fan_out_with_hub_filled_source(self, env):
        pub = await env.client("pub", [temp_decl()])
        s1 = await env.client("s1")
        s2 = await env.client("s2")
        got = {1: [], 2: []}
        for i, s in ((1, s1), (2, s2)):
            st = await s.subscribe(pub.node_id, 0x100, got[i].append, 0, M.QUEUE_ONLINE_ONLY)
            self.assertEqual(st, M.ACK_ACCEPTED)
        self.assertEqual(await pub.publish(0x100, cbor.dumps(21.5)), M.ACK_ACCEPTED)
        await asyncio.sleep(0.1)
        self.assertEqual(got, {1: [21.5], 2: [21.5]})
        # 訂閱者收到的 source 是 Hub 驗證過的 pub，不是 payload 說的：另一個節點發同一個 topic 號碼不會被當成 pub
        other = await env.client("other", [temp_decl()])
        await other.publish(0x100, cbor.dumps(99.0))
        await asyncio.sleep(0.1)
        self.assertEqual(got, {1: [21.5], 2: [21.5]})

    @asynctest
    async def test_publish_rules(self, env):
        pub = await env.client("pub", [temp_decl()])
        self.assertEqual(await pub.publish(0x100, cbor.dumps("hot")), M.ACK_REJECTED)       # 型別不對
        self.assertEqual(await pub.publish(0x101, cbor.dumps(1.0)), M.ACK_REJECTED)         # 沒宣告
        self.assertEqual(await pub.publish(0x0004, cbor.dumps({})), M.ACK_REJECTED)         # 保留 topic
        self.assertEqual(await pub.publish(0x0002, b"\xff"), M.ACK_REJECTED)                # 壞 RPC
        self.assertEqual(await pub.publish(0x100, b"\xff"), M.ACK_REJECTED)
        self.assertEqual(await pub.publish(0x100, cbor.dumps(3)), M.ACK_ACCEPTED)           # int 對 float 欄位

    @asynctest
    async def test_subscribe_rules(self, env):
        pub = await env.client("pub", [temp_decl()])
        s = await env.client("s")
        self.assertEqual(await s.subscribe(0xDEAD, 0x100), M.ACK_UNKNOWN_SOURCE)
        self.assertEqual(await s.subscribe(pub.node_id, 0x555), M.ACK_REJECTED)
        self.assertEqual(await s.subscribe(pub.node_id, 0x0001), M.ACK_REJECTED)
        self.assertEqual(await s.subscribe(env.hub.hub_id, 0x0100), M.ACK_REJECTED)
        self.assertEqual(await s.subscribe(pub.node_id, 0x100), M.ACK_ACCEPTED)

    @asynctest
    async def test_latest_and_retained_reach_late_subscriber(self, env):
        pub = await env.client("pub", [temp_decl()])
        await pub.publish(0x100, cbor.dumps(18.0))
        s = await env.client("s")
        got = []
        await s.subscribe(pub.node_id, 0x100, got.append, 0, M.QUEUE_LATEST)
        await asyncio.sleep(0.1)
        self.assertEqual(got, [18.0])

    @asynctest
    async def test_offline_mailbox_redelivered_on_reconnect(self, env):
        pub = await env.client("pub", [temp_decl()])
        s = await env.client("sub")
        await s.subscribe(pub.node_id, 0x100, None, 60, M.QUEUE_LATEST)
        await s.close()
        await asyncio.sleep(0.1)
        for v in (1.0, 2.0, 3.0):
            self.assertEqual(await pub.publish(0x100, cbor.dumps(v)), M.ACK_ACCEPTED)
        s2 = Client("sub", "test-board", [], TOKEN)             # 同名 → 同 node_id
        got = []
        s2._subs[(pub.node_id, 0x100)] = got.append
        await s2.connect("127.0.0.1", env.hub.port)
        env.clients.append(s2)
        await asyncio.sleep(0.2)
        self.assertEqual(got, [3.0])

    @asynctest
    async def test_lease_zero_subscription_gone_after_reconnect(self, env):
        pub = await env.client("pub", [temp_decl()])
        s = await env.client("sub")
        await s.subscribe(pub.node_id, 0x100, None, 0, M.QUEUE_LATEST)
        await s.close()
        await asyncio.sleep(0.1)
        self.assertEqual(env.hub.broker.subs, {})

    @asynctest
    async def test_fifo_full_gives_no_capacity(self, env):
        env.hub.broker.fifo_capacity = 2
        pub = await env.client("pub", [temp_decl()])
        s = await env.client("sub")
        await s.subscribe(pub.node_id, 0x100, None, 60, M.QUEUE_FIFO_BOUNDED)
        await s.close()
        await asyncio.sleep(0.1)
        sts = [await pub.publish(0x100, cbor.dumps(float(i))) for i in range(4)]
        self.assertEqual(sts, [0, 0, M.ACK_NO_CAPACITY, M.ACK_NO_CAPACITY])


class PermissionTests(unittest.TestCase):
    @asynctest
    async def test_read_denied_blocks_subscribe(self, env):
        pub = await env.client("pub", [temp_decl()])
        s = await env.client("s")
        env.hub.policy.set("read", DENY)
        self.assertEqual(await s.subscribe(pub.node_id, 0x100), M.ACK_NOT_AUTHORIZED)
        ev = env.trace.find("perm", subject="s", category="read", decision="deny")
        self.assertTrue(ev)

    @asynctest
    async def test_control_denied_blocks_rpc_and_checkpoint_always_runs(self, env):
        dev = await env.client("dev", [screen_decl()])
        dev.rpc_handler = lambda src, req: {"ok": True}
        caller = await env.client("caller")
        await caller.rpc(dev.node_id, "screen", "show", {"scene": {"background": "white", "elements": []}})
        self.assertTrue(env.trace.find("perm", subject="caller", category="control", decision="allow"))
        env.hub.policy.set("control", DENY)
        with self.assertRaises(RpcError) as cm:
            await caller.rpc(dev.node_id, "screen", "show", {"scene": {"background": "white", "elements": []}})
        self.assertIn("permission_denied", str(cm.exception))
        self.assertTrue(env.trace.find("perm", subject="caller", category="control", decision="deny"))

    @asynctest
    async def test_ask_is_not_approval_for_a_device(self, env):              # the owner's tool and approved apps: tests/test_permission_modes.py
        dev = await env.client("dev", [screen_decl()])
        caller = await env.client("caller", [temp_decl()])
        env.hub.policy.set("control", "ask")
        with self.assertRaises(RpcError) as cm:
            await caller.rpc(dev.node_id, "screen", "show", {"scene": {"background": "white", "elements": []}})
        self.assertIn("permission_denied", str(cm.exception))
        self.assertTrue(env.trace.find("perm", mode="ask", decision="deny"))


class RpcTests(unittest.TestCase):
    async def _setup(self, env, handler):
        dev = await env.client("dev", [screen_decl(), temp_decl()])
        dev.rpc_handler = handler
        caller = await env.client("caller")
        return dev, caller

    @asynctest
    async def test_round_trip_source_is_filled_by_hub(self, env):
        seen = []

        def h(src, req):
            seen.append((src, req))
            return {"ok": True}
        dev, caller = await self._setup(env, h)
        r = await caller.rpc(dev.node_id, "screen", "show", {"scene": {"background": "white", "elements": []}})
        self.assertEqual(r, {"ok": True})
        self.assertEqual(seen[0][0], caller.node_id)                    # 來源是驗證過的呼叫端
        self.assertNotEqual(seen[0][1]["id"], 0)

    @asynctest
    async def test_error_replies(self, env):
        dev, caller = await self._setup(env, lambda s, r: {"ok": True})
        scene = {"background": "white", "elements": []}
        cases = [
            ((0xBEEF, "screen", "show", {"scene": scene}), "offline"),
            ((dev.node_id, "nope", "show", {"scene": scene}), "no_such_capability"),
            ((dev.node_id, "screen", "explode", {}), "no_such_method"),
            ((dev.node_id, "screen", "show", {}), "bad_args"),
            ((dev.node_id, "screen", "show", {"scene": {"background": "pink", "elements": []}}), "bad_args"),
            ((dev.node_id, "screen", "show", {"scene": scene, "extra": 1}), "bad_args"),
            ((caller.node_id, "screen", "show", {"scene": scene}), "no_such_capability"),   # 工具節點沒有能力
        ]
        for args, word in cases:
            with self.subTest(word=word, args=args[1:3]):
                with self.assertRaises(RpcError) as cm:
                    await caller.rpc(*args)
                self.assertIn(word, str(cm.exception))
        self.assertTrue(env.trace.find("rpc_request", status="failed"))

    @asynctest
    async def test_node_error_and_bad_result(self, env):
        def h(src, req):
            if req["method"] == "show":
                raise RpcError("boom: 壞掉了")
            return {"width": "wide"}
        dev, caller = await self._setup(env, h)
        scene = {"background": "white", "elements": []}
        with self.assertRaises(RpcError) as cm:
            await caller.rpc(dev.node_id, "screen", "show", {"scene": scene})
        self.assertIn("boom", str(cm.exception))
        with self.assertRaises(RpcError) as cm:
            await caller.rpc(dev.node_id, "screen", "snapshot", {})
        self.assertIn("bad_result", str(cm.exception))

    @asynctest
    async def test_timeout(self, env):
        env.hub.rpc_timeout = 0.2

        async def slow(src, req):
            await asyncio.sleep(2)
            return {"ok": True}
        dev, caller = await self._setup(env, slow)
        with self.assertRaises(RpcError) as cm:
            await caller.rpc(dev.node_id, "screen", "show", {"scene": {"background": "white", "elements": []}})
        self.assertIn("timeout", str(cm.exception))
        self.assertEqual(env.hub.pending, {})

    @asynctest
    async def test_target_disconnects_mid_call(self, env):
        started = asyncio.Event()

        async def hang(src, req):
            started.set()
            await asyncio.sleep(5)
        dev, caller = await self._setup(env, hang)
        task = asyncio.ensure_future(caller.rpc(dev.node_id, "screen", "show",
                                                {"scene": {"background": "white", "elements": []}}))
        await started.wait()
        await dev.close()
        with self.assertRaises(RpcError) as cm:
            await asyncio.wait_for(task, 3)
        self.assertIn("offline", str(cm.exception))

    @asynctest
    async def test_only_the_target_can_answer(self, env):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(src, req):
            started.set()
            await release.wait()
            return {"ok": True}
        dev, caller = await self._setup(env, slow)
        intruder = await env.client("intruder")
        task = asyncio.ensure_future(caller.rpc(dev.node_id, "screen", "show",
                                                {"scene": {"background": "white", "elements": []}}))
        await started.wait()
        hid = next(iter(env.hub.pending))
        forged = cbor.dumps({"id": hid, "ok": True, "result": {"ok": True}})
        self.assertEqual(await intruder.publish(0x0003, forged), M.ACK_REJECTED)
        self.assertFalse(task.done())
        release.set()
        self.assertEqual(await asyncio.wait_for(task, 3), {"ok": True})

    @asynctest
    async def test_trace_records_request_and_reply_with_identity(self, env):
        dev, caller = await self._setup(env, lambda s, r: {"ok": False, "error": "元素 #0：out_of_bounds"})
        r = await caller.rpc(dev.node_id, "screen", "show", {"scene": {"background": "white", "elements": []}})
        self.assertFalse(r["ok"])
        req = env.trace.find("rpc_request", method="show")[0]
        rep = env.trace.find("rpc_reply", method="show")[0]
        self.assertEqual((req["caller"], req["target"], req["status"]), ("caller", "dev", "forwarded"))
        self.assertEqual(rep["result"], {"ok": False, "error": "元素 #0：out_of_bounds"})
        for e in env.trace.events:
            self.assertIn("node_id", e)
            self.assertTrue(e["node_id"].startswith("0x"))


if __name__ == "__main__":
    unittest.main()
