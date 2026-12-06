"""hub.blob: the big data of a device's system layer (a picture of its screen, a recording) on its way to a provider.

A request of a device carries at most about 3,600 bytes of arguments, so the system layer of the device sends a blob to the Hub in chunks (begin, chunk, commit; the same shape as the push of an app
to a device, hub/appinstall.py) and then makes the call itself with the handle `{ "$blob": id }` where the provider takes bytes. The Hub keeps what it received per node, and when the call comes
(hub/hub.py `_rpc_request`) `take` puts the bytes in place of every handle in its arguments: the provider sees plain `bytes` in the field it declared, exactly as if the caller had sent them.

One owner of each rule:
  - the staging area and its limits (this file): per blob and per node, and how long an unused blob stays;
  - what a handle looks like (contract/capabilities.toml, type Blob) and what the device does (SDK firmware/ew_system/blob.c).
A blob is used once: `take` removes every blob it names, whatever happens to the call afterwards. A blob that is not used is dropped when the node goes offline, on `abort`, and after `TTL` seconds without activity.
Nothing here knows which provider gets the bytes or what they are.
"""
import hashlib

from link import message as M

MAX_BLOB = 1_000_000          # bytes of one blob: a provider's request is one Message (1 MiB), 30 s of 16 kHz 16 bit mono sound is 960,000 bytes
MAX_NODE = 2_500_000          # bytes one node may hold at once (a recording and a picture, and room for the next)
CHUNK_MAX = 3072              # what the device sends in one chunk (its request has to fit about 3,600 bytes)
TTL = 120.0                   # seconds a blob may wait for the call that carries its handle (activity renews it)
KEY = "$blob"


class BlobError(Exception):
    """A call names a blob the Hub does not have (never sent, already used, dropped)."""


def find_refs(obj, out=None):
    """The ids of the blob handles inside call arguments (any depth)."""
    out = [] if out is None else out
    if isinstance(obj, dict):
        if KEY in obj and isinstance(obj[KEY], int) and not isinstance(obj[KEY], bool):
            if obj[KEY] not in out:
                out.append(obj[KEY])
            return out
        for v in obj.values():
            find_refs(v, out)
    elif isinstance(obj, list):
        for v in obj:
            find_refs(v, out)
    return out


class Blobs:
    kind = "hub.blob"
    bindable = False                                  # only the system layer of a device calls it

    def __init__(self, hub, control):
        self.hub = hub
        self.c = control.c
        self.ck = control.ck
        self.items = {}                               # (node_id, blob id) -> {"size", "data": bytearray, "type", "done", "t"}
        hub.node_down_hooks.append(self.node_down)

    # ------------------------------------------------------------------ the staging area

    def _now(self):
        return self.hub.clock()

    def _expire(self):
        now = self._now()
        for k in [k for k, v in self.items.items() if now - v["t"] > TTL]:
            del self.items[k]
            self.hub.trace.emit("blob_expired", node_id=k[0], blob=k[1])

    def held(self, node_id):
        return sum(v["size"] if v["size"] is not None else len(v["data"])
                   for k, v in self.items.items() if k[0] == node_id)

    def node_down(self, ep):
        for k in [k for k in self.items if k[0] == ep.node_id]:
            del self.items[k]

    # ------------------------------------------------------------------ RPC entry (hub.control's extensions hand requests here)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.blob"]["methods"].get(req["method"])
        err = None
        if req["cap"] != "blob":
            err = "no_such_capability: the Hub's capability for blobs is called blob, not %s" % req["cap"]
        elif mdef is None:
            err = "no_such_method: hub.blob has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None and h.policy.decide("read")[0] != "allow":
            err = "permission_denied: %s" % self.c["permissions"]["read"]
        if err is None:
            self._expire()
            err, result = getattr(self, "m_" + req["method"])(ep, args)
        if err is not None:
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error=err)
        else:
            h._send_reply(ep.node_id, req["id"], h.hub_id, True, result)
        return M.ACK_ACCEPTED

    # ------------------------------------------------------------------ methods: each returns (error or None, result)

    def m_begin(self, ep, a):
        key = (ep.node_id, a["id"])
        self.items.pop(key, None)
        if a["size"] > MAX_BLOB:
            return "too_large: a blob is at most %d bytes (this one is %d)" % (MAX_BLOB, a["size"]), None
        if a["size"] >= 0 and self.held(ep.node_id) + a["size"] > MAX_NODE:
            return "busy: this node already holds %d bytes of blobs" % self.held(ep.node_id), None
        # Streaming open (size -1: the total is not known yet, e.g. a recording whose length is decided by stop).
        # The blob grows with the chunks up to max_bytes; commit takes the bytes actually received.
        self.items[key] = {"size": None if a["size"] < 0 else a["size"], "data": bytearray(),
                            "type": a.get("type") or "", "done": False, "t": self._now()}
        return None, {"ok": True, "chunk_max": CHUNK_MAX, "max_bytes": MAX_BLOB}

    def m_chunk(self, ep, a):
        key = (ep.node_id, a["id"])
        it = self.items.get(key)
        if it is None or it["done"]:
            return "no_such_blob: begin first", None
        data = a["data"]
        if a["offset"] != len(it["data"]):
            del self.items[key]
            return "bad_chunk: offset %d does not match the %d bytes received" % (a["offset"], len(it["data"])), None
        if it["size"] is None:
            if len(it["data"]) + len(data) > MAX_BLOB:
                del self.items[key]
                return "too_large: a blob is at most %d bytes" % MAX_BLOB, None
            if self.held(ep.node_id) + len(data) > MAX_NODE:
                del self.items[key]
                return "busy: this node already holds %d bytes of blobs" % self.held(ep.node_id), None
        elif len(it["data"]) + len(data) > it["size"]:
            del self.items[key]
            return "bad_chunk: the blob would be longer than begin said", None
        it["data"] += data
        it["t"] = self._now()
        return None, {"ok": True, "received": len(it["data"])}

    def m_commit(self, ep, a):
        key = (ep.node_id, a["id"])
        it = self.items.get(key)
        if it is None or it["done"]:
            return "no_such_blob: begin first", None
        if it["size"] is None:
            it["size"] = len(it["data"])   # streaming open: the committed size is what arrived
        if len(it["data"]) != it["size"]:
            del self.items[key]
            return "bad_blob: %d of %d bytes arrived" % (len(it["data"]), it["size"]), None
        want = a.get("sha256")
        if want and hashlib.sha256(it["data"]).hexdigest() != want.lower():
            del self.items[key]
            return "bad_blob: the hash does not match", None
        it["done"] = True
        it["t"] = self._now()
        self.hub.trace.emit("blob_ready", node_id=ep.node_id, blob=a["id"], size=it["size"], type=it["type"])
        return None, {"ok": True}

    def m_abort(self, ep, a):
        self.items.pop((ep.node_id, a["id"]), None)
        return None, {"ok": True}

    # ------------------------------------------------------------------ the call that carries a handle

    def take(self, node_id, args):
        """`args` with every handle replaced by the bytes it stands for. The blobs it names are removed from the staging area whether or not all of them are there (a handle is single use).
        Raises BlobError (with the reason as the reply's error) when one is missing or not committed."""
        refs = find_refs(args)
        if not refs:
            return args
        self._expire()
        got, missing = {}, None
        for r in refs:
            it = self.items.pop((node_id, r), None)
            if it is None or not it["done"]:
                missing = missing if missing is not None else r
            else:
                got[r] = bytes(it["data"])
        if missing is not None:
            raise BlobError("no_such_blob: blob %d was not sent to the Hub (or was used already)" % missing)

        def put(o):
            if isinstance(o, dict):
                if KEY in o and isinstance(o[KEY], int) and not isinstance(o[KEY], bool):
                    return got[o[KEY]]
                return {k: put(v) for k, v in o.items()}
            if isinstance(o, list):
                return [put(v) for v in o]
            return o
        return put(args)
