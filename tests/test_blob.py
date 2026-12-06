"""hub.blob (hub/blob.py): the big data of a device's system layer reaches a provider as plain bytes. The device side is the SDK's system layer (firmware/ew_system/blob.c; the product's tests drive it);
here a node plays the device: it sends a blob in chunks with begin, chunk and commit, and then calls a provider with the handle `{ "$blob": id }` where the provider takes bytes."""
import hashlib
import shutil
import tempfile
import unittest

from hub import blob as B
from hub.client import RpcError
from hub.control import HubControl
from tests.support_async import HubEnv, asynctest

HTTP = {"id": "http", "kind": "net.http", "spec": {}, "data": {}, "methods": ["request", "get"]}      # a kind whose request has a `body` of bytes


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    async def world(self, env):
        HubControl(env.hub, self.tmp)
        self.got = []

        def handler(src, req):
            self.got.append(req["args"])
            return {"ok": True, "status": 200}
        self.provider = await env.client("provider", [HTTP])
        self.provider.rpc_handler = handler
        self.dev = await env.client("pda")
        self.hub_id = self.dev.hub_id
        return self

    async def send(self, bid, data, chunk=1000, typ="audio/pcm16", sha=True, order=None):
        r = await self.dev.rpc(self.hub_id, "blob", "begin", {"id": bid, "size": len(data), "type": typ})
        self.assertEqual((r["ok"], r["chunk_max"] >= chunk), (True, True))
        offsets = order or range(0, len(data), chunk)
        for off in offsets:
            await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": bid, "offset": off, "data": data[off:off + chunk]})
        args = {"id": bid}
        if sha:
            args["sha256"] = hashlib.sha256(data).hexdigest()
        await self.dev.rpc(self.hub_id, "blob", "commit", args)

    def call(self, ref):
        return self.dev.rpc(self.provider.node_id, "http", "request", {"method": "POST", "url": "http://x.test/", "body": ref})


class Transfer(Case):
    @asynctest
    async def test_the_provider_gets_the_bytes_in_the_field_the_handle_stood_in(self, env):
        await self.world(env)
        data = bytes(range(256)) * 400                                   # 102,400 bytes: far more than one request carries
        await self.send(7, data)
        r = await self.call({"$blob": 7, "size": len(data), "type": "audio/pcm16"})
        self.assertEqual(r["ok"], True)
        (args,) = self.got
        self.assertEqual(args["body"], data)
        self.assertEqual(args["method"], "POST")

    @asynctest
    async def test_a_handle_deep_inside_the_arguments_is_replaced_and_the_rest_is_left_alone(self, env):
        await self.world(env)
        await self.send(1, b"abc")
        await self.send(2, b"defgh")
        self.assertEqual(B.find_refs({"a": [{"$blob": 1}], "b": {"c": {"$blob": 2, "size": 5}}, "d": 3}), [1, 2])
        taken = env.hub.control.extensions["blob"].take(self.dev.node_id, {"a": [{"$blob": 1}], "b": {"c": {"$blob": 2, "size": 5}}, "d": 3})
        self.assertEqual(taken, {"a": [b"abc"], "b": {"c": b"defgh"}, "d": 3})

    @asynctest
    async def test_a_handle_is_used_once(self, env):
        await self.world(env)
        await self.send(7, b"x" * 5000)
        await self.call({"$blob": 7})
        with self.assertRaises(RpcError) as cm:
            await self.call({"$blob": 7})
        self.assertIn("no_such_blob", str(cm.exception))
        self.assertEqual(len(self.got), 1)

    @asynctest
    async def test_a_blob_of_another_node_is_not_reachable(self, env):
        await self.world(env)
        await self.send(7, b"secret" * 100)
        other = await env.client("other")
        with self.assertRaises(RpcError) as cm:
            await other.rpc(self.provider.node_id, "http", "request", {"method": "POST", "url": "http://x.test/", "body": {"$blob": 7}})
        self.assertIn("no_such_blob", str(cm.exception))
        self.assertEqual(self.got, [])


class Refusals(Case):
    @asynctest
    async def test_a_blob_that_was_not_committed_cannot_be_used(self, env):
        await self.world(env)
        await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 3, "size": 10})
        await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": 3, "offset": 0, "data": b"12345"})
        with self.assertRaises(RpcError) as cm:
            await self.call({"$blob": 3})
        self.assertIn("no_such_blob", str(cm.exception))

    @asynctest
    async def test_a_chunk_out_of_order_drops_the_blob(self, env):
        await self.world(env)
        await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 3, "size": 10})
        with self.assertRaises(RpcError) as cm:
            await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": 3, "offset": 5, "data": b"12345"})
        self.assertIn("bad_chunk", str(cm.exception))
        with self.assertRaises(RpcError):
            await self.dev.rpc(self.hub_id, "blob", "commit", {"id": 3})

    @asynctest
    async def test_a_short_blob_or_a_wrong_hash_is_dropped_at_commit(self, env):
        await self.world(env)
        await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 4, "size": 10})
        await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": 4, "offset": 0, "data": b"12345"})
        with self.assertRaises(RpcError) as cm:
            await self.dev.rpc(self.hub_id, "blob", "commit", {"id": 4})
        self.assertIn("bad_blob", str(cm.exception))
        await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 5, "size": 3})
        await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": 5, "offset": 0, "data": b"abc"})
        with self.assertRaises(RpcError) as cm:
            await self.dev.rpc(self.hub_id, "blob", "commit", {"id": 5, "sha256": "0" * 64})
        self.assertIn("bad_blob", str(cm.exception))

    @asynctest
    async def test_the_limits(self, env):
        await self.world(env)
        with self.assertRaises(RpcError) as cm:
            await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 1, "size": B.MAX_BLOB + 1})
        self.assertIn("too_large", str(cm.exception))
        for i in range(2):
            await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 10 + i, "size": B.MAX_BLOB})
        with self.assertRaises(RpcError) as cm:
            await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 20, "size": B.MAX_BLOB})
        self.assertIn("busy", str(cm.exception))

    @asynctest
    async def test_abort_and_going_offline_free_the_bytes(self, env):
        await self.world(env)
        store = env.hub.control.extensions["blob"]
        await self.send(1, b"a" * 100)
        await self.dev.rpc(self.hub_id, "blob", "abort", {"id": 1})
        self.assertEqual(store.held(self.dev.node_id), 0)
        await self.send(2, b"b" * 100)
        await self.dev.close()
        for _ in range(50):
            if not store.items:
                break
            await __import__("asyncio").sleep(0.05)
        self.assertEqual(store.items, {})

    @asynctest
    async def test_an_unused_blob_expires(self, env):
        await self.world(env)
        store = env.hub.control.extensions["blob"]
        await self.send(1, b"a" * 100)
        for v in store.items.values():
            v["t"] -= B.TTL + 1
        await self.dev.rpc(self.hub_id, "blob", "abort", {"id": 99})          # any call sweeps the old ones
        self.assertEqual(store.items, {})


class Streaming(Case):
    """Streaming open (begin with size -1: the total is not known yet, e.g. a recording
    whose length is decided by stop). The blob grows with the chunks; commit takes
    what actually arrived."""

    async def stream(self, bid, chunks, typ="audio/pcm16", sha=True):
        data = b"".join(chunks)
        r = await self.dev.rpc(self.hub_id, "blob", "begin", {"id": bid, "size": -1, "type": typ})
        self.assertEqual((r["ok"], r["max_bytes"] >= B.MAX_BLOB), (True, True))
        off = 0
        for c in chunks:
            r = await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": bid, "offset": off, "data": c})
            self.assertEqual(r["ok"], True)
            off += len(c)
        args = {"id": bid}
        if sha:
            args["sha256"] = hashlib.sha256(data).hexdigest()
        await self.dev.rpc(self.hub_id, "blob", "commit", args)
        return data

    @asynctest
    async def test_open_ended_stream_commits_what_arrived(self, env):
        await self.world(env)
        chunks = [bytes([i % 256]) * 1000 for i in range(5)]
        data = await self.stream(7, chunks)
        r = await self.call({"$blob": 7})
        self.assertEqual(r["ok"], True)
        (args,) = self.got
        self.assertEqual(args["body"], data)

    @asynctest
    async def test_open_ended_stream_checks_the_hash(self, env):
        await self.world(env)
        data = await self.stream(7, [b"abc", b"def"])
        self.assertEqual(data, b"abcdef")
        await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 8, "size": -1})
        await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": 8, "offset": 0, "data": b"abc"})
        with self.assertRaises(RpcError) as cm:
            await self.dev.rpc(self.hub_id, "blob", "commit", {"id": 8, "sha256": "0" * 64})
        self.assertIn("bad_blob", str(cm.exception))

    @asynctest
    async def test_open_ended_out_of_order_chunk_drops(self, env):
        await self.world(env)
        await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 9, "size": -1})
        with self.assertRaises(RpcError) as cm:
            await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": 9, "offset": 4, "data": b"12345"})
        self.assertIn("bad_chunk", str(cm.exception))
        with self.assertRaises(RpcError):
            await self.dev.rpc(self.hub_id, "blob", "commit", {"id": 9})

    @asynctest
    async def test_open_ended_stream_capped_at_max_blob(self, env):
        await self.world(env)
        store = env.hub.control.extensions["blob"]
        old_max, B.MAX_BLOB = B.MAX_BLOB, 3000
        try:
            await self.dev.rpc(self.hub_id, "blob", "begin", {"id": 10, "size": -1})
            for off in (0, 1000, 2000):
                r = await self.dev.rpc(self.hub_id, "blob", "chunk",
                                       {"id": 10, "offset": off, "data": b"x" * 1000})
                self.assertEqual(r["ok"], True)
            with self.assertRaises(RpcError) as cm:
                await self.dev.rpc(self.hub_id, "blob", "chunk", {"id": 10, "offset": 3000, "data": b"y"})
            self.assertIn("too_large", str(cm.exception))
            self.assertNotIn((self.dev.node_id, 10), store.items)
        finally:
            B.MAX_BLOB = old_max


class Contract(unittest.TestCase):
    def test_the_kind_is_the_hubs_and_the_reserved_key_is_in_the_contract(self):
        import contract
        c = contract.load()
        self.assertEqual(sorted(c["capabilities"]["hub.blob"]["methods"]), ["abort", "begin", "chunk", "commit"])
        self.assertIn("$blob", c["types"]["Blob"])
        self.assertEqual(B.KEY, "$blob")


if __name__ == "__main__":
    unittest.main()
