"""The operations record: what the owner's tools (the `weave` command line, the workbench) did to a device.

    <state>/nodes/<device>/ops.jsonl     one JSON object per line, oldest first; read by `weave device ops` and `weave device diagnose`

The Hub writes it, not the tools: every call passes the Hub, so there is one writer, one rule for what counts and one rule for what may be written down.

What counts. A call that changes something, made by a tool. A tool is a client that proved the Hub's local token and declares itself as one (`board` cli or workbench, no capabilities:
hub.py `_first_message`). Two ways lead to a device: straight to one of its capabilities (`sys.firmware.restart`), and through the Hub's own interfaces that name a device
(`hub.apps.install`, `hub.devices.rename`, `hub.deploy.deploy`); the calls the Hub then makes itself are part of that one operation and are not listed again. Calls of apps are not operations,
whether they run on the Hub or on a device. A method is taken for a change unless it is listed as reading only: a method nobody thought of is recorded, not missed. The pieces of a transfer are left out (PARTS).

What is written. Time, who as far as the Hub knows (`from` cli or workbench, `client` the connection's name, `by` when the call itself says so), capability, method, result and duration, and
of the arguments only their names plus the values listed in SHOWN. Everything else (texts, scenes, settings, keys, passwords, bytes) is never written, and an error message is cleared of
the values that came in as arguments before it is kept.

One line is written when the call is answered; `ok` is null when the answer is not known (the tool went away, the Hub stopped).
"""
import json
import os
import re
import time
from pathlib import Path

from hub.nodehealth import node_dir
from hub.storage import write_file

FILE = "ops.jsonl"
MAX_BYTES = 256 * 1024         # over this the oldest half goes (about a thousand operations stay)
TEXT_MAX = 64                  # characters of a shown value
ERROR_MAX = 200
TOOL_BOARDS = ("cli", "workbench")

# Methods that only read, by capability kind. A kind that is not here is recorded unless its permission class is `read`; a kind of that class that can also change something has to be here.
READ_ONLY = {
    "display.scene": {"snapshot"}, "display.backlight": {"get"}, "input.touch": {"calibration_get"}, "node.sleep": {"status"}, "host.actions": {"list"},
    "sys.firmware": {"status", "last_crash", "trial_log"}, "sys.install": {"list", "status"}, "sys.debug": {"status", "log"}, "ui.widget": {"list", "get"},
    "ai.llm": {"complete"}, "net.http": {"request", "get"}, "net.wifi": {"scan", "saved"}, "sys.apps": {"list"}, "sys.settings": {"system", "app", "info"},
    "sys.notify": {"list", "count"}, "sys.update": {"state"}, "ui.chrome": {"get"}, "sys.app": {"get"}, "sys.inspect": {"at"}, "sys.capture": {"screen"}, "camera.still": {"get"},
    "hub.firmware": {"offer"},
}
NOT_LAST = {"node.sleep"}      # keeping a device awake serves another operation: `last` does not call it the last thing that was done
PARTS = ("chunk",)             # the pieces of a transfer: thousands of calls that say nothing its `begin` and `finish` / `commit` do not say
# The argument values that may be written down (single values that say what was done). Everything not listed appears by name only.
SHOWN = {
    "display.scene": {"next_wake_seconds", "refresh"}, "display.backlight": {"level", "seconds"}, "actuator.led": {"color", "on"}, "audio.tone": {"hz", "ms"},
    "node.sleep": {"next_wake_seconds", "seconds"}, "host.actions": {"id"}, "ha.control": {"domain", "service", "entity_id"},
    "sys.firmware": {"version", "size", "confirmed", "id"}, "sys.install": {"id", "rev", "target", "offset"}, "sys.debug": {"minutes", "id"},
    "ui.widget": {"app", "size", "delta", "shown"}, "sim.control": {"cap"},
    "hub.deploy": {"app", "version", "to", "replace", "node", "kind", "cap", "keep", "delete_data", "page_sound"},
    "hub.devices": {"name"}, "hub.apps": {"app", "version", "target"},
}
PERMISSION_CHOICES = ("auto", "ask", "deny")
HUB_CAPS = {"deploy": "hub.deploy", "devices": "hub.devices", "apps": "hub.apps", "firmware": "hub.firmware"}      # the Hub's interfaces whose calls name a device


def path_of(state_dir, name):
    """The record of a device. For a removed one it waits with the device's other records (hub/devices.py), until the device is restored or its time is over."""
    live = node_dir(state_dir, name)
    stash = Path(state_dir) / "nodes-removed" / live.name
    return (stash if stash.is_dir() and not live.is_dir() else live) / FILE


def read(state_dir, name):
    """The operations on a device, oldest first. A missing file is an empty record; a broken line is left out."""
    out = []
    try:
        with open(path_of(state_dir, name), encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("method"):
                    out.append(d)
    except FileNotFoundError:
        pass
    return out


def _text(v, limit=TEXT_MAX):
    v = " ".join(str(v).split())
    return v if len(v) <= limit else v[:limit - 1] + "…"


def summarize(kind, spec, args):
    """The arguments of a call as they may be written down: {"names": [...], "shown": {name: value}}. `spec` is the method's argument table of the contract; a name that is not in it is
    counted, not repeated."""
    args = args if isinstance(args, dict) else {}
    names = sorted(k for k in args if k in spec)
    shown = {}
    for k in names:
        v = args[k]
        if k in SHOWN.get(kind, ()) and isinstance(v, (bool, int, float, str)):
            shown[k] = _text(v) if isinstance(v, str) else v
        elif kind == "hub.apps" and k == "permissions" and isinstance(v, dict):         # what the owner answered for each class: a fixed set of words
            shown.update(("permissions.%s" % c, m) for c, m in sorted(v.items()) if re.fullmatch(r"[a-z]{1,16}", str(c)) and m in PERMISSION_CHOICES)
    out = {"names": names, "shown": shown}
    if len(names) < len(args):
        out["unknown"] = len(args) - len(names)
    return out


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, (bytes, bytearray)):
        yield bytes(v).decode("utf-8", "ignore")
        yield bytes(v).hex()
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x)


def clean_error(error, args, shown, names=()):
    """An error message without the argument values that are not shown; `names` are the devices, which may be named. A validator and a device may both quote what they were given."""
    error = str(error)
    if error.startswith("bad_args"):
        return _text(error.split("：", 1)[0], ERROR_MAX)                  # `bad_args: args.x`: which argument; the rest quotes it
    keep = {str(v) for v in shown.values()} | set(names)
    for s in sorted({x for x in _strings(args) if len(x) >= 3} - keep, key=len, reverse=True):
        error = error.replace(s, "[...]")
    return _text(error, ERROR_MAX)


def _summary(e):
    shown = (e.get("args") or {}).get("shown") or {}
    return {"at": e.get("at"), "cap": e.get("cap"), "method": e["method"], "app": shown.get("app") or (shown.get("id") if e.get("cap") == "sys.install" else None)}


class OpsLog:
    """Attached to the production Hub (cli/deploy.py): the Hub calls begin() for every request of a tool and finish() for every answer."""

    def __init__(self, hub, state_dir, clock=time.time, max_bytes=MAX_BYTES):
        from hub import appinstall, deploy, devices
        self.hub, self.dir, self.clock, self.max_bytes = hub, Path(state_dir), clock, max_bytes
        self.read_only = {**READ_ONLY, "hub.deploy": deploy.READ_ONLY, "hub.devices": devices.READ_ONLY, "hub.apps": appinstall.READ_ONLY}      # each interface owns its list
        self._last = {}                  # device -> (what the file looked like, its last operation)
        self._fresh = {}                 # device -> (ticket, its last operation) while that is on its way to the file
        self.open = {}                   # (caller node id, its rpc id) -> (monotonic start, devices, arguments, the entry)
        hub.ops = self

    def changes(self, kind, method):
        if method in PARTS:
            return False
        ro = self.read_only.get(kind)
        return method not in ro if ro is not None else self.hub.c["capabilities"][kind]["permission"] != "read"

    def _target(self, req):
        """(capability kind, [device names]) of a request, or (None, [])."""
        h, args = self.hub, req["args"] if isinstance(req["args"], dict) else {}
        if req["to"] != h.hub_id:
            rec = h.registry.get(req["to"])
            decl = next((d for d in rec.caps if d["id"] == req["cap"]), None) if rec is not None and rec.kind == "node" else None
            return (decl["kind"], [rec.name]) if decl else (None, [])
        kind = HUB_CAPS.get(req["cap"])
        ext = h.control.extensions.get(req["cap"]) if h.control is not None else None
        if kind is None or ext is None:
            return None, []
        names = [args.get("node")] + list(args["nodes"] if isinstance(args.get("nodes"), list) else [])
        names = [n for n in names if isinstance(n, str) and n]
        if not names and hasattr(ext, "devices_of"):
            names = ext.devices_of(args.get("app"))                      # `stop APP`, `rollback APP`: the devices the app is installed on
        return kind, sorted(set(names))

    def begin(self, ep, req):
        kind, names = self._target(req)
        mdef = self.hub.c["capabilities"][kind]["methods"].get(req["method"]) if kind else None
        if mdef is None or not names or not self.changes(kind, req["method"]):
            return
        args = req["args"] if isinstance(req["args"], dict) else {}
        by = args.get("by") if kind == "sys.debug" else None
        self.finish(ep.node_id, req["id"], None, error="no answer")       # a tool that connected again starts its numbers over: the old call will not be answered any more
        self.open[(ep.node_id, req["id"])] = (time.monotonic(), names, args, {
            "at": round(self.clock(), 3), "from": ep.tool, "client": ep.name, "by": _text(by) if isinstance(by, str) and by else None,
            "cap": kind, "method": req["method"], "args": summarize(kind, mdef.get("args") or {}, args)})

    def finish(self, caller_id, rpc_id, ok, result=None, error=None):
        got = self.open.pop((caller_id, rpc_id), None)
        if got is None:
            return
        t0, names, args, entry = got
        if ok and isinstance(result, dict) and result.get("ok") is False:   # the call arrived and was refused
            ok, error = False, result.get("error") or ": ".join(str(x) for x in (result.get("code"), result.get("message")) if x) or "refused"
        entry.update(ok=ok, error=None if ok or error is None else clean_error(error, args, entry["args"]["shown"], names), ms=int((time.monotonic() - t0) * 1000))
        for name in names:
            if ok or self._known(name):                                    # a mistyped name leaves no folder behind
                ticket = self.hub.storage.run(self._append, name, entry)       # the answer to the tool does not wait for it; what goes wrong is reported by the Hub (storage_error)
                if ok and entry["cap"] not in NOT_LAST:
                    self._fresh[name] = (ticket, _summary(entry))

    def last(self, name):
        """The latest operation on a device that worked: {"at", "cap", "method", "app"}, or None. `app` is the app that the call named. Read again only when the record has changed."""
        ticket, summary = self._fresh.get(name, (None, None))
        if ticket is not None:
            if not ticket.done():
                return summary                                             # on its way to the file
            del self._fresh[name]
        p = path_of(self.dir, name)
        try:
            st = p.stat()
        except OSError:
            return None
        sig = (str(p), st.st_mtime_ns, st.st_size)
        if self._last.get(name, (None,))[0] != sig:
            e = next((e for e in reversed(read(self.dir, name)) if e.get("ok") is True and e.get("cap") not in NOT_LAST), None)
            self._last[name] = (sig, _summary(e) if e else None)
        return self._last[name][1]

    def close(self):
        for key in list(self.open):
            self.finish(*key, None, error="the Hub stopped before the answer")

    def _known(self, name):
        return path_of(self.dir, name).parent.is_dir() or any(r.name == name and r.kind == "node" for r in self.hub.registry.values())

    def _append(self, name, entry):
        """In the thread of hub/storage.py: a device that is being removed or restored has its folder moved in the same order."""
        p = path_of(self.dir, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            size = f.tell()
        if size > self.max_bytes:
            keep, room = [], self.max_bytes // 2
            for line in reversed(p.read_bytes().splitlines(keepends=True)):
                room -= len(line)
                if room < 0:
                    break
                keep.append(line)
            write_file(p, b"".join(reversed(keep)))
