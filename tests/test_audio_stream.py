"""Audio streaming end to end (lite node without on-device blob storage).

A fake streaming node (deterministic scripted pcm) plus a driver that plays the Hub
orchestrator's part, the way the audio-test app runs it:
  record 5 s: mic/start -> 50x mic/read (3,200 bytes each) -> auto ended(max)
    -> mic/stop -> Hub stages the 160,000 bytes -> take -> the bytes are whole and in order.
  play 10 s: Hub takes a 320,000-byte blob -> speaker/play -> 100x speaker/chunk
    -> the speaker gets every byte in order -> speaker ended(done) after the stream goes quiet.
Busy paths both ways are covered too. The node side mirrors firmware/node_core's
streaming rules (no preemption in v1: chunk/play while recording is busy).
"""
import asyncio
import hashlib
import unittest
from types import SimpleNamespace

from contract import cbor
from hub import blob as B
from hub.client import RpcError
from hub.hub import Endpoint
from link import message as M
from tests.support_async import HubEnv, asynctest

CHUNK_SAMPLES = 1600
CHUNK_BYTES = CHUNK_SAMPLES * 2
SAMPLES_PER_SEC = 16000
REC_SECONDS = 5
REC_CHUNKS = REC_SECONDS * 10                        # Hub polls ~10 chunks/s
REC_SAMPLES = REC_CHUNKS * CHUNK_SAMPLES             # 80,000
REC_BYTES = REC_SAMPLES * 2                          # 160,000
PLAY_SECONDS = 10
PLAY_CHUNKS = PLAY_SECONDS * 10
PLAY_SAMPLES = PLAY_CHUNKS * CHUNK_SAMPLES           # 160,000
PLAY_BYTES = PLAY_SAMPLES * 2                        # 320,000

MIC_LEVEL_TOPIC = 0x110
MIC_ENDED_TOPIC = 0x111
SPK_ENDED_TOPIC = 0x112


def pattern(start, n):
    """Deterministic pcm: sample i is (i mod 32767) - 16383, little endian."""
    return b"".join((((start + i) & 0x7FFF) - 16383).to_bytes(2, "little", signed=True)
                     for i in range(n))


MIC_DECL = {"id": "mic", "kind": "audio.mic", "spec": {},
            "data": {"level": MIC_LEVEL_TOPIC, "ended": MIC_ENDED_TOPIC},
            "methods": ["start", "read", "stop"]}
SPK_DECL = {"id": "speaker", "kind": "audio.speaker", "spec": {},
            "data": {"ended": SPK_ENDED_TOPIC},
            "methods": ["play", "chunk", "stop", "set_volume"]}


class FakeStreamingNode:
    """A lite streaming node: scripted mic, collecting speaker, node_core's rules."""

    def __init__(self):
        self.recording = False
        self.rec_ended_sent = False
        self.rec_max = 0
        self.served = 0
        self.spk = bytearray()
        self.spk_seq = 0
        self.spk_armed = False
        self.spk_ended_sent = False
        self.spk_last = 0.0
        self.volume = 70
        self.client = None
        self._watcher = None

    def attach(self, client):
        self.client = client
        client.rpc_handler = self.on_rpc
        self._watcher = asyncio.get_event_loop().create_task(self.watch_speaker())

    async def watch_speaker(self):
        # Node-side idle rule (mirrors node_core): the stream goes quiet for a
        # while after chunks -> finish and report ended(done). stop() disarms.
        try:
            while True:
                await asyncio.sleep(0.1)
                now = asyncio.get_event_loop().time()
                if (self.spk_armed and not self.spk_ended_sent and self.spk
                        and now - self.spk_last > 0.5):
                    self.spk_ended_sent = True
                    await self.publish(SPK_ENDED_TOPIC, {"why": "done"})
        except asyncio.CancelledError:
            pass

    async def publish(self, topic, value):
        await self.client.publish(topic, cbor.dumps(value))

    async def on_rpc(self, source_id, req):
        cap, method, args = req["cap"], req["method"], req.get("args", {})
        if cap == "mic":
            return await self.mic(method, args)
        if cap == "speaker":
            return await self.speaker(method, args)
        raise RpcError("no_such_capability: %s" % cap)

    async def mic(self, method, args):
        if method == "start":
            max_s = args.get("max_seconds", 30)
            if not isinstance(max_s, int) or isinstance(max_s, bool) or not 1 <= max_s <= 3600:
                return {"ok": False, "error": "bad_args"}
            if self.recording:
                return {"ok": False, "error": "busy: a recording is going on"}
            self.recording = True
            self.rec_ended_sent = False
            self.rec_max = max_s
            self.served = 0
            return {"ok": True, "max_seconds": max_s}
        if method == "read":
            if not self.recording:
                if not self.rec_ended_sent:
                    return {"ok": False, "error": "not_recording: nothing was started"}
                return {"ok": False, "error": "not_recording: nothing was started"}
            if self.served >= self.rec_max * SAMPLES_PER_SEC:
                self.recording = False
                self.rec_ended_sent = True
                await self.publish(MIC_ENDED_TOPIC, {"why": "max"})
                return {"ok": False, "error": "not_recording: nothing was started"}
            data = pattern(self.served, CHUNK_SAMPLES)
            self.served += CHUNK_SAMPLES
            if (self.served // CHUNK_SAMPLES) % 10 == 0:
                secs = self.served // CHUNK_SAMPLES
                peak = max(abs(int.from_bytes(data[i:i + 2], "little", signed=True))
                           for i in range(0, len(data), 2))
                await self.publish(MIC_LEVEL_TOPIC,
                                   {"level": min(100, peak * 100 // 32768),
                                    "seconds": float(secs) / 10})
            if self.served >= self.rec_max * SAMPLES_PER_SEC:
                self.recording = False
                self.rec_ended_sent = True
                await self.publish(MIC_ENDED_TOPIC, {"why": "max"})
            return {"ok": True, "pcm": data}
        if method == "stop":
            if not self.recording and not self.rec_ended_sent:
                return {"ok": False, "error": "not_recording: nothing was started"}
            self.recording = False
            return {"ok": True}
        raise RpcError("no_such_method")

    async def speaker(self, method, args):
        if method == "play":
            if self.recording:
                return {"ok": False, "error": "busy: a recording is going on"}
            if "volume" in args:
                self.volume = args["volume"]
            self.spk_seq = 0
            self.spk_armed = True
            self.spk_ended_sent = False
            return {"ok": True}
        if method == "chunk":
            if self.recording:
                return {"ok": False, "error": "busy: a recording is going on"}
            seq, pcm = args.get("seq"), args.get("pcm", b"")
            if not isinstance(seq, int) or seq != self.spk_seq or not pcm or len(pcm) % 2:
                return {"ok": False, "error": "bad_seq" if seq != self.spk_seq else "bad_chunk"}
            self.spk += pcm
            self.spk_seq += 1
            self.spk_armed = True
            self.spk_ended_sent = False
            self.spk_last = asyncio.get_event_loop().time()
            return {"ok": True, "received": self.spk_seq}
        if method == "stop":
            self.spk_seq = 0
            self.spk_armed = False
            return {"ok": True}
        if method == "set_volume":
            self.volume = args.get("percent", self.volume)
            return {"ok": True}
        raise RpcError("no_such_method")


class AudioStream(unittest.TestCase):
    async def world(self, env):
        import shutil
        import tempfile
        from hub.control import HubControl
        self.hub = env.hub
        self.tmp = tempfile.mkdtemp(dir="/var/tmp")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        HubControl(env.hub, self.tmp)
        self.blobs = env.hub.control.extensions["blob"]
        self.fake = FakeStreamingNode()
        self.node = await env.client("node", [MIC_DECL, SPK_DECL])
        self.fake.attach(self.node)
        self.node_id = self.node.node_id
        self.driver = await env.client("driver")
        self.ep = SimpleNamespace(node_id=self.node_id)
        return self

    async def spoke(self, cap, method, **args):
        return await self.driver.rpc(self.node_id, cap, method, args)

    def stage(self, bid, data, typ="audio/pcm16"):
        b = self.blobs
        err, r = b.m_begin(self.ep, {"id": bid, "size": -1, "type": typ})
        assert err is None, err
        for off in range(0, len(data), 3200):
            err, r = b.m_chunk(self.ep, {"id": bid, "offset": off, "data": data[off:off + 3200]})
            assert err is None, err
        err, r = b.m_commit(self.ep, {"id": bid, "sha256": hashlib.sha256(data).hexdigest()})
        assert err is None, err

    @asynctest
    async def test_record_five_seconds_up_in_order(self, env):
        await self.world(env)
        levels, endeds = [], []
        await self.driver.subscribe(self.node_id, MIC_LEVEL_TOPIC, levels.append)
        await self.driver.subscribe(self.node_id, MIC_ENDED_TOPIC, endeds.append)
        r = await self.spoke("mic", "start", max_seconds=REC_SECONDS)
        self.assertEqual(r, {"ok": True, "max_seconds": REC_SECONDS})
        got = bytearray()
        for _ in range(REC_CHUNKS):
            r = await self.spoke("mic", "read", timeout_ms=2000)
            self.assertEqual(r.get("ok"), True)
            got += r["pcm"]
        self.assertEqual(bytes(got), pattern(0, REC_SAMPLES))
        self.assertTrue(levels, "a level datapoint about once a second")
        self.assertEqual(endeds, [{"why": "max"}])
        r = await self.spoke("mic", "stop")
        self.assertEqual(r.get("ok"), True)
        self.stage(11, bytes(got))
        taken = self.blobs.take(self.node_id, {"blob": {"$blob": 11}})
        self.assertEqual(taken, {"blob": pattern(0, REC_SAMPLES)})

    @asynctest
    async def test_play_ten_seconds_down_in_order(self, env):
        await self.world(env)
        endeds = []
        await self.driver.subscribe(self.node_id, SPK_ENDED_TOPIC, endeds.append)
        want = pattern(1000000, PLAY_SAMPLES)
        self.stage(12, want)
        taken = self.blobs.take(self.node_id, {"blob": {"$blob": 12}})
        self.assertEqual(taken, {"blob": want})
        data = taken["blob"]
        r = await self.spoke("speaker", "play", volume=80)
        self.assertEqual(r.get("ok"), True)
        for seq in range(PLAY_CHUNKS):
            part = data[seq * CHUNK_BYTES:(seq + 1) * CHUNK_BYTES]
            r = await self.spoke("speaker", "chunk", seq=seq, pcm=part)
            self.assertEqual(r, {"ok": True, "received": seq + 1})
        self.assertEqual(bytes(self.fake.spk), want)
        await asyncio.sleep(0.7)   # the stream goes quiet; the node finishes and reports done
        self.assertEqual(endeds, [{"why": "done"}])
        r = await self.spoke("speaker", "stop")
        self.assertEqual(r.get("ok"), True)

    @asynctest
    async def test_busy_both_ways(self, env):
        await self.world(env)
        r = await self.spoke("mic", "start", max_seconds=30)
        self.assertEqual(r.get("ok"), True)
        r = await self.spoke("speaker", "chunk", seq=0, pcm=pattern(0, 10))
        self.assertIn("busy", r.get("error", ""))
        r = await self.spoke("speaker", "play")
        self.assertIn("busy", r.get("error", ""))
        r = await self.spoke("mic", "stop")
        self.assertEqual(r.get("ok"), True)
        r = await self.spoke("speaker", "chunk", seq=0, pcm=pattern(0, 10))
        self.assertEqual(r.get("ok"), True)


if __name__ == "__main__":
    unittest.main()
