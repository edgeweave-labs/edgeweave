"""weave device reboot DEVICE: restart a device through the Hub (contract sys.firmware.restart) and prove that it really restarted.

"Accepted" is not evidence, and neither is a new boot id alone: the firmware makes a new boot id for every connection round, so a device that only lost its link comes back with
a new one too. What does change only at a real boot is
  - the boot count and the reset reason the device publishes when it connects (`node.sleep`, data point `woke`: boot, reset), and
  - the epoch of its log buffer (`sys.log`, tail).
Both are read before the restart and compared afterwards. Only for a device that offers neither is the new boot id all there is to show, and the answer says so.
"""
import asyncio
import time

from cli.lang import T

WAIT_S = 120.0               # default of --wait
POLL_S = 0.2
CALL_TIMEOUT = 15.0
GRACE_S = 3.0                # the log epoch already proves the reboot: how long to wait for the boot count that comes with the same connection, only to be able to show it


class RebootError(Exception):
    """The device was not restarted, or nothing shows that it was. `data` goes into --json; `code` is the exit code."""

    def __init__(self, message, code=1, **data):
        super().__init__(message)
        self.code, self.data = code, data


def _cap(node, kind, method=None):
    return next((c for c in node.get("caps", []) if c["kind"] == kind and (method is None or method in c.get("methods", ()))), None)


async def why_absent(c, ref):
    """A device that is not connected: (sentence, exit code). The Live Hub knows whether it sleeps, is offline or does not exist; another Hub only knows who is connected."""
    from cli import mydevices
    from hub.client import RpcError
    try:
        listing = await c.rpc(c.hub_id, "devices", "list", {}, timeout=CALL_TIMEOUT)
    except RpcError as e:
        if not str(e).startswith(("no_such_capability", "no_such_method")):
            raise
        return T("cli.reboot.not_connected", ref=ref), 1
    d = mydevices.find(listing, ref)
    if d is None:
        return T("cli.reboot.unknown", ref=ref), 2
    return T("cli.reboot.absent", name=mydevices.shown_name(d), state=mydevices.state_text(d, listing["now"])), 1


async def find(c, ref):
    """The connected device called `ref` (id, or the name shown to people on a Live Hub)."""
    node = c.find_node(ref)
    if node is not None:
        return node
    from cli import mydevices
    from hub.client import RpcError
    try:
        d = mydevices.find(await c.rpc(c.hub_id, "devices", "list", {}, timeout=CALL_TIMEOUT), ref)
    except RpcError:                         # not a Live Hub: there are no other names than the ids
        d = None
    return c.find_node(d["name"]) if d is not None else None


class Watch:
    """What the device says about its boot: the last `woke` it published, and its log epoch when asked."""

    def __init__(self, client, node):
        self.c, self.nid, self.name = client, node["node_id"], node["name"]
        self.woke = None

    async def start(self, node):
        cap = _cap(node, "node.sleep")
        topic = (cap or {}).get("data", {}).get("woke")
        if topic is not None:
            await self.c.subscribe(self.nid, topic, self._on_woke)      # the Hub hands over the last one at once

    def _on_woke(self, value):
        self.woke = value

    def forget(self):
        self.woke = None

    async def epoch(self, node):
        from hub.client import RpcError
        cap = _cap(node, "sys.log", "tail")
        if cap is None:
            return None
        try:
            return (await self.c.rpc(self.nid, cap["id"], "tail", {"after": -1, "epoch": 0, "lines": 1}, timeout=CALL_TIMEOUT)).get("epoch")
        except (RpcError, asyncio.TimeoutError):
            return None                      # it went away again (asleep): the boot count can still tell

    def fields(self, boot_id, epoch):
        w = self.woke or {}
        return {"boot_id": boot_id, "boot": w.get("boot"), "reset": w.get("reset"), "log_epoch": epoch}


def compare(before, after):
    """What before / after say: (True rebooted | False the same boot | None they cannot tell, the names of the facts that say so)."""
    facts = [k for k in ("boot", "log_epoch") if before.get(k) is not None and after.get(k) is not None]
    changed = [k for k in facts if before[k] != after[k]]
    if changed:
        return True, changed
    return (False, facts) if facts else (None, [])


async def reboot(c, ref, wait_s=WAIT_S, note=lambda text: None):
    """Restart the device over the connected tool client `c`; returns the evidence, raises RebootError."""
    from hub.client import RpcError
    node = await find(c, ref)
    if node is None:
        text, code = await why_absent(c, ref)
        raise RebootError(text, code)
    name = node["name"]
    fw = _cap(node, "sys.firmware", "restart")
    if fw is None:
        raise RebootError(T("cli.reboot.not_declared", name=name), node=name)
    watch = Watch(c, node)
    await watch.start(node)
    epoch = await watch.epoch(node)
    before = watch.fields(node["boot_id"], epoch)
    can_tell = before["boot"] is not None or before["log_epoch"] is not None
    out = {"node": name, "node_id": "0x%016x" % node["node_id"], "before": before}
    watch.forget()
    t0 = time.monotonic()
    try:
        r = await c.rpc(node["node_id"], fw["id"], "restart", {}, timeout=CALL_TIMEOUT)
    except RpcError as e:
        if not str(e).startswith("offline"):
            raise RebootError(T("cli.reboot.failed", name=name, err=e), **out) from None
        note(T("cli.reboot.no_answer", name=name))      # the link ended before the answer: it may be rebooting, the evidence below decides
    except asyncio.TimeoutError:
        raise RebootError(T("cli.reboot.silent", name=name, s=int(CALL_TIMEOUT)), **out) from None
    else:
        if not r.get("ok"):
            raise RebootError(T("cli.reboot.refused", name=name), **out)
    if wait_s <= 0:
        return dict(out, rebooted=None, proof=[])
    note(T("cli.reboot.waiting", name=name, s=int(wait_s)))
    deadline, seen, epoch_of, back_at = t0 + wait_s, None, {}, None
    while time.monotonic() < deadline:
        if c.closed.is_set():
            raise RebootError(T("cli.reboot.hub_gone", name=name), **out)
        cur = c.find_node(name)
        if cur is not None and cur["boot_id"] != before["boot_id"]:
            back_at = back_at or time.monotonic()
            if epoch_of.get(cur["boot_id"]) is None:
                epoch_of[cur["boot_id"]] = await watch.epoch(cur)
            seen = watch.fields(cur["boot_id"], epoch_of[cur["boot_id"]])
        elif watch.woke is not None:         # it came, said so and is asleep already
            seen = watch.fields((seen or {}).get("boot_id"), (seen or {}).get("log_epoch"))
        if seen is not None:
            rebooted, proof = compare(before, seen)
            waited = time.monotonic() - (back_at or t0)
            if rebooted and (watch.woke is not None or before["boot"] is None or waited > GRACE_S):
                return dict(out, after=seen, rebooted=True, proof=proof, seconds=round(time.monotonic() - t0, 1))
            if not can_tell and seen["boot_id"]:
                return dict(out, after=seen, rebooted=True, proof=["boot_id"], seconds=round(time.monotonic() - t0, 1))
        await asyncio.sleep(POLL_S)
    if seen is None:
        raise RebootError(T("cli.reboot.not_back", name=name, s=int(wait_s)), rebooted=None, **out)
    rebooted, proof = compare(before, seen)
    if rebooted:
        return dict(out, after=seen, rebooted=True, proof=proof, seconds=round(time.monotonic() - t0, 1))
    raise RebootError(T("cli.reboot.same_boot" if rebooted is False else "cli.reboot.no_proof", name=name, s=int(wait_s)), rebooted=rebooted, after=seen, **out)


def lines(r):
    """The evidence in words."""
    if r["rebooted"] is None:
        return [T("cli.reboot.sent", name=r["node"])]
    b, a = r["before"], r["after"]
    out = [T("cli.reboot.done", name=r["node"], s=r["seconds"])]
    if a["boot"] is not None:
        out.append(T("cli.reboot.ev.boot", before="?" if b["boot"] is None else b["boot"], after=a["boot"], reset=a["reset"] or "?"))
    if a["log_epoch"] is not None and b["log_epoch"] is not None:
        out.append(T("cli.reboot.ev.epoch", before="%08x" % b["log_epoch"], after="%08x" % a["log_epoch"]))
    if a["boot_id"]:
        out.append(T("cli.reboot.ev.boot_id", before=b["boot_id"], after=a["boot_id"], nid=r["node_id"]))
    if r["proof"] == ["boot_id"]:
        out.append(T("cli.reboot.ev.weak"))
    return out


def add_arguments(q):
    import argparse
    q.add_argument("node", metavar="device", help=T("cli.device.h26"))
    q.add_argument("--wait", type=float, default=WAIT_S, metavar=T("cli.device.h31"), help=T("cli.reboot.h_wait", s=int(WAIT_S)))
    q.add_argument("--hub-file", default=argparse.SUPPRESS, help=T("cli.device.h12"))
    q.add_argument("--state-dir", default=None, help=T("cli.device.h22"))


def run(a):
    import sys
    from cli import hubfile
    from cli.device import hub_file_of
    from cli.report import Report, die
    as_json = getattr(a, "json", False)
    if a.wait < 0:
        return die(T("cli.reboot.bad_wait"), as_json, 2)

    async def go():
        c = await hubfile.tool_client(hubfile.read(hub_file_of(a)))
        try:
            return await reboot(c, a.node, a.wait, lambda t: print("# " + t, file=sys.stderr, flush=True))
        finally:
            await c.close()
    rep = Report("device-reboot", as_json)
    try:
        r = asyncio.run(go())
    except RebootError as e:
        rep.fail(str(e))
        rep.data.update(e.data, error=str(e))
        rep.finish()
        return e.code
    except (hubfile.NoHub, ConnectionError, OSError, asyncio.TimeoutError) as e:
        return die(str(e) or type(e).__name__, as_json, 1)
    for t in lines(r):
        rep.say(t)
    rep.data.update(r)
    return rep.finish()
