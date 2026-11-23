"""hub.devices: "my devices" — the list of devices the Hub knows, rename, remove (undoable for a while) and restore.

It does not keep a registry of its own: the production Hub's state (hub/deploystate.py, `data["nodes"]`, kept by the Deployer in
hub/deploy.py) already remembers every device it has seen (board, capabilities, last seen, wake hints). This module adds three things
on top of that record and nothing else:

- `label`     the name people see. The device's own id (the name it declares) never changes, because bindings, schedules and install
              targets use it. Renaming sets or clears the label only.
- removal     the device's record moves to `data["removed_nodes"][id]` and its stability records (`<state>/nodes/<id>/`) to
              `<state>/nodes-removed/<id>/`. They stay RETENTION_DAYS days and `restore` puts everything back; after that they are
              deleted for good (checked at start, on `list` and on every removal). A device that is online right now, is an install
              target of an app, or has a screen schedule cannot be removed: removing it would only make it come back as a device
              that is not added yet, or leave an app without its target.
- the view    one list for the workbench and `weave device list|show`: id, label, board, kind, online / asleep / offline, next wake,
              battery (the last `sense.battery` value the device published), firmware version (read from `sys.firmware.status`
              of online devices and remembered), the apps installed on it.

Wire interface: contract capability `hub.devices` (RPC to the Hub, cap `devices`). The Hub's replies carry a stable `code` and an
English `message`; each surface (workbench, CLI) translates from the code.
"""
import asyncio
import json
import shutil
import time
from pathlib import Path

from hub.nodehealth import node_dir
from link import message as M

RETENTION_DAYS = 30
LABEL_MAX = 40
FIRMWARE_TTL = 60.0          # seconds a remembered firmware version is trusted before an online device is asked again
FIRMWARE_TIMEOUT = 3.0
READ_ONLY = {"list"}
BATTERY_SAVE_EVERY = 300.0   # seconds between writes of a changed battery value to the state file


def _reply(ok, code=None, message="", reasons=None, **extra):
    out = {"ok": ok, "code": code, "message": message, "reasons": list(reasons or [])}
    out.update(extra)
    return out


class Devices:
    def __init__(self, deployer, retention_days=RETENTION_DAYS):
        self.d = deployer                    # the Deployer: its `data` is the state, `save()` writes it
        self.retention = retention_days * 86400.0
        self.c = deployer.c
        self.ck = deployer.ck
        self._battery_saved = 0.0
        deployer.hub.trace.listeners.append(self._on_trace)

    def _on_trace(self, rec):
        """Remember the last battery value each device published (kept in its record, written with the next state save)."""
        try:
            if rec.get("ev") != "publish" or rec.get("data") != "value" or rec.get("status") not in (None, "ACCEPTED"):
                return
            v, name = rec.get("value"), rec.get("name")
            if not isinstance(v, (int, float)) or isinstance(v, bool) or name not in self.d._online():
                return
            kind = next((c["kind"] for n in self.hub.directory.nodes.values() if n["name"] == name for c in n["caps"] if c["id"] == rec.get("cap")), None)
            if kind != "sense.battery":
                return
            info = self.d.data["nodes"].setdefault(name, {})
            info["battery"] = {"value": v, "at": self.now()}
            if self.now() - self._battery_saved >= BATTERY_SAVE_EVERY:
                self._battery_saved = self.now()
                self.d.save()
        except Exception:  # noqa: BLE001  a trace listener must never raise into the Hub
            pass

    # ------------------------------------------------------------------ state helpers

    @property
    def hub(self):
        return self.d.hub

    @property
    def removed(self):
        return self.d.data.setdefault("removed_nodes", {})

    def now(self):
        return self.d.clock()

    def _stash(self, name):
        """Where a removed device's stability records wait (inside the state directory)."""
        return Path(self.d.state.path) / "nodes-removed" / node_dir(self.d.state.path, name).name

    def expire(self):
        """Delete removed devices that are past their retention. Returns the names deleted."""
        now, gone = self.now(), []
        for name, rec in list(self.removed.items()):
            if rec.get("restorable_until", 0) <= now:
                del self.removed[name]
                shutil.rmtree(self._stash(name), ignore_errors=True)
                gone.append(name)
        if gone:
            self.d.save()
        return gone

    def _label(self, name):
        return (self.d.data["nodes"].get(name) or {}).get("label")

    def _used_by(self, name):
        apps = []
        for app, rec in self.d.data["deployments"].items():
            if name in rec.get("targets", []):
                apps.append(app)
        return sorted(apps)

    def _why_not(self, name, online):
        why = []
        if online:
            why.append("online")
        if self._used_by(name):
            why.append("in_use")
        if self.d.sched.keys_for_node(name):
            why.append("scheduled")
        return why

    # ------------------------------------------------------------------ the view

    async def _firmware(self, name, nid, caps):
        cap = next((c["id"] for c in caps if c["kind"] == "sys.firmware"), None)
        info = self.d.data["nodes"].setdefault(name, {})
        fw = info.get("firmware") or {}
        if cap is None or (fw.get("at") and self.now() - fw["at"] < FIRMWARE_TTL):
            return False
        try:
            st = await self.d.caller.call(nid, cap, "status", {}, timeout=FIRMWARE_TIMEOUT)
        except Exception:  # noqa: BLE001  a device that does not answer simply has no (new) version
            return False
        v = st.get("version")
        if isinstance(v, str) and v:
            info["firmware"] = {"version": v, "at": self.now()}
            return True
        return False

    def _device(self, name, caps, claims):
        nv = self.d._node_view(name, caps, None, claims)
        info = self.d.data["nodes"].get(name, {})
        apps = []
        for app in self._used_by(name):
            rec = self.d.data["deployments"][app]
            try:
                app_version = self.d._spec(app, rec["version"])["version"]
            except Exception:  # noqa: BLE001  the installed copy cannot be read: no version to show, nothing else breaks
                app_version = None
            apps.append({"app": app, "app_version": app_version, "deployed_at": rec.get("deployed_at"), "version": rec.get("version"),
                         "short": rec.get("short"), "state": rec.get("state")})
        why = self._why_not(name, nv["online"])
        return {"name": name, "label": info.get("label") or None, "board": nv["board"], "kind": nv["kind"],
                "added": nv["kind"] != "unknown", "online": nv["online"], "sleepy": nv["sleepy"], "asleep": nv["asleep"],
                "link": nv["link"], "last_seen_at": nv["last_seen_at"], "next_wake_at": nv["next_wake_at"],
                "battery": info.get("battery"), "firmware": info.get("firmware"), "caps": [{"id": c["id"], "kind": c["kind"]} for c in nv["caps"]],
                "apps": apps, "removable": not why, "why_not": why}

    async def m_list(self, a):
        self.expire()
        caps, claims = self.d._known(), self.d._claims_map()
        names = self.d._known_names(caps)
        online = self.d._online()
        changed = await asyncio.gather(*[self._firmware(n, online[n], [{"id": c.id, "kind": c.kind} for c in caps if c.node_name == n])
                                         for n in names if n in online])
        if any(changed):
            self.d.save()
        devices = [self._device(n, caps, claims) for n in names]
        removed = [{"name": n, "label": r["record"].get("label") or None, "board": r["record"].get("board", ""),
                    "removed_at": r["removed_at"], "restorable_until": r["restorable_until"]}
                   for n, r in sorted(self.removed.items(), key=lambda x: -x[1]["removed_at"])]
        return {"devices": devices, "removed": removed, "now": self.now(), "retention_days": int(self.retention // 86400)}

    # ------------------------------------------------------------------ changes

    def _exists(self, name):
        return name in self.d._known_names()

    def _taken(self, label, me):
        want = label.casefold()
        for n in self.d._known_names():
            if n == me:
                continue
            if n.casefold() == want or (self._label(n) or "").casefold() == want:
                return True
        return False

    async def m_rename(self, a):
        name, label = a["node"], (a["name"] or "").strip()
        if not self._exists(name):
            return _reply(False, "no_such_device", "no such device: %s" % name)
        if len(label) > LABEL_MAX or any(ord(ch) < 32 for ch in label):
            return _reply(False, "bad_name", "a name is 1-%d characters, without control characters" % LABEL_MAX)
        info = self.d.data["nodes"].setdefault(name, {})
        if not label or label == name:
            info.pop("label", None)
            self.d.save()
            self.hub.trace.emit("device_renamed", node=name, label=None)
            return _reply(True, None, "%s shows its own name again" % name, device=self._one(name))
        if self._taken(label, name):
            return _reply(False, "name_taken", "another device already has the name %s" % label)
        info["label"] = label
        self.d.save()
        self.hub.trace.emit("device_renamed", node=name, label=label)
        return _reply(True, None, "%s is now called %s" % (name, label), device=self._one(name))

    async def m_remove(self, a):
        name = a["node"]
        self.expire()
        if not self._exists(name):
            return _reply(False, "no_such_device", "no such device: %s" % name)
        online = name in self.d._online()
        why = self._why_not(name, online)
        if why:
            texts = {"online": "it is connected right now",
                     "in_use": "apps are installed on it: %s" % ", ".join(self._used_by(name)),
                     "scheduled": "it has a screen schedule"}
            return _reply(False, why[0], "%s cannot be removed: %s" % (name, "; ".join(texts[w] for w in why)),
                          [texts[w] for w in why], device=self._one(name))
        now = self.now()
        record = self.d.data["nodes"].pop(name, {})
        entry = {"record": record, "removed_at": now, "restorable_until": now + self.retention, "stash": False}
        src = node_dir(self.d.state.path, name)
        if src.is_dir():
            dst = self._stash(name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(dst, ignore_errors=True)
            shutil.move(str(src), str(dst))
            entry["stash"] = True
        self.removed[name] = entry
        self.d.save()
        self.hub.trace.emit("device_removed", node=name)
        return _reply(True, None, "%s was removed; it can be restored for %d days" % (name, self.retention // 86400),
                      restorable_until=entry["restorable_until"])

    async def m_restore(self, a):
        name = a["node"]
        self.expire()
        entry = self.removed.get(name)
        if entry is None:
            return _reply(False, "not_removed", "%s was not removed, or its restore time is over" % name)
        current = self.d.data["nodes"].get(name) or {}
        self.d.data["nodes"][name] = {**entry["record"], **current}       # what the device told us since wins; label and kind stay
        if entry.get("stash"):
            dst = node_dir(self.d.state.path, name)
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(self._stash(name)), str(dst))
        del self.removed[name]
        self.d.save()
        self.hub.trace.emit("device_restored", node=name)
        return _reply(True, None, "%s is back" % name, device=self._one(name))

    def _one(self, name):
        if not self._exists(name):
            return None
        return self._device(name, self.d._known(), self.d._claims_map())

    # ------------------------------------------------------------------ RPC entry (hub.control's extensions hand requests here)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.devices"]["methods"].get(req["method"])
        err, args = None, {}
        if self.d.data is None:
            err = "unavailable: the Hub's state is not started yet"
        elif mdef is None:
            err = "no_such_method: hub.devices has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:
            if req["method"] in READ_ONLY:
                allowed = h.policy.decide("control")[0] == "allow"
            else:
                allowed = h._permit(ep.name, "control", "hub.devices", req["method"], "hub")
            if not allowed:
                err = "permission_denied: %s" % self.c["permissions"]["control"]
        if err is not None:
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        self.d._spawn(self._run(ep, req, args))
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            result = json.loads(json.dumps(await getattr(self, "m_" + req["method"])(args), ensure_ascii=False, default=str))
            h._send_reply(ep.node_id, req["id"], h.hub_id, True, result=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error="internal: %s: %s" % (type(e).__name__, e))
