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
- Bluetooth   `ble` records the Bluetooth address of a device that connects through the host's BLE bridge (docs/reference/ble-bridge.md); the bridge reads the
              devices that have one from `list` (the `ble` field), so the Hub's record is the one place that says which devices the bridge serves.
- pairing     `pair` makes the key of a device that is about to be connected over the network (HMAC, docs/reference/auth.md) and lets the running
              Hub accept it at once; the key is also written to `<state>/pairing.json` (mode 0600) so a restart still knows it
              (cli/deploy.py adds those keys to the Hub's key table when it starts). `unpair` withdraws a key that was never used.
- refused     a device whose declaration (or one capability of it) the Hub refused: its row has `refused` (hub/refusals.py: both contract versions, which side needs an update, the reason, when);
              one the Hub has never accepted has a row too, not added and not removable.
- the view    one list for the workbench and `weave device list|show`: id, label, board, kind, online / asleep / offline, next wake,
              battery (the last `sense.battery` value the device published), firmware version (read from `sys.firmware.status`
              of online devices and remembered), the apps installed on it, the last thing the owner's tools did to it (hub/opslog.py).

Which devices there are is the owner's to say: `pair`, `unpair`, `remove` and `restore` are for the owner's own tools (hub/perms.py OWNERS_CALLS), so no device can take away or take over another one.

Wire interface: contract capability `hub.devices` (RPC to the Hub, cap `devices`). The Hub's replies carry a stable `code` and an
English `message`; each surface (workbench, CLI) translates from the code.
"""
import asyncio
import json
import re
import secrets
import shutil
from pathlib import Path

from hub import ids, msg, private
from hub.deploystate import StateError
from hub.nodehealth import node_dir
from hub.storage import remove_folder
from link import message as M
from link.ble_bridge import norm_addr

RETENTION_DAYS = 30
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")      # a device id that is safe in file names, firmware config and the command line
PAIRING_FILE = "pairing.json"
LABEL_MAX = 40
FIRMWARE_TTL = 60.0          # seconds a remembered firmware version is trusted before an online device is asked again
FIRMWARE_TIMEOUT = 3.0
READ_ONLY = {"list"}
BATTERY_SAVE_EVERY = 300.0   # seconds between writes of a changed battery value to the state file


def load_pairing(state_path):
    """{device name: key bytes} of the devices paired through `pair` (empty when there is no file or it cannot be read)."""
    try:
        raw = json.loads((Path(state_path) / PAIRING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    for n, k in (raw.items() if isinstance(raw, dict) else []):
        try:
            if isinstance(n, str) and NAME_RE.match(n) and isinstance(k, str):
                out[n] = bytes.fromhex(k)
        except ValueError:
            continue                                  # one bad entry does not hide the others
    return out


def _stash_records(src, dst):
    """The records of a removed device wait in `dst`. In the thread of hub/storage.py, in turn with the records that are being written."""
    private.folder(dst.parent)
    remove_folder(dst)
    if src.is_dir():
        shutil.move(str(src), str(dst))
    else:
        private.folder(dst)                            # a device without records yet: this removal is its first one (hub/opslog.py)


def _bring_back_records(src, dst):
    if not dst.exists():
        private.folder(dst.parent)
        shutil.move(str(src), str(dst))


def ble_state(info):
    """What the list (and health, from a state.json device record) says about a device's Bluetooth address:
    ble, ble_source, ble_manual, ble_problem (a stored problem, else no_address when the device reported once and has none now)."""
    info = info if isinstance(info, dict) else {}
    ble = info.get("ble")
    problem = info.get("ble_problem")
    if not problem and not ble and info.get("ble_reported"):
        problem = {"code": "no_address"}
    return {"ble": ble, "ble_source": info.get("ble_source", "manual") if ble else None,
            "ble_manual": info.get("ble_manual"), "ble_problem": problem}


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
        self._pairing = asyncio.Lock()
        deployer.hub.trace.listeners.append(self._on_trace)
        deployer.hub.node_up_hooks.append(self._on_node_up)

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
                self.d.state.storage.run(remove_folder, self._stash(name))
                gone.append(name)
        if gone:
            self.d.save()
        return gone

    def settle_records(self):
        """At the start of a Hub: the state file says which devices are removed, and the folders follow it. A Hub that was killed in the middle of a removal or a restore had moved the records and
        not written that yet; without this they would be with neither the device nor its removal."""
        path, here = self.d.state.path, self.d.data["nodes"]
        for name in here:
            if name not in self.removed and self._stash(name).is_dir():
                self.d.state.storage.run(_bring_back_records, self._stash(name), node_dir(path, name))
        for name, entry in self.removed.items():
            if name not in here and entry.get("stash") and not self._stash(name).is_dir():
                self.d.state.storage.run(_stash_records, node_dir(path, name), self._stash(name))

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
        if not self._exists(name):           # only its refusal is known (a row of `list`): there is no record to remove
            why.append("refused")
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
                **ble_state(info), "battery": info.get("battery"), "firmware": info.get("firmware"), "caps": [{"id": c["id"], "kind": c["kind"]} for c in nv["caps"]],
                "apps": apps, "removable": not why, "why_not": why, "refused": self.hub.refusals.get(name),
                "fleet": nv.get("fleet", False), "owner": nv.get("owner"), "source": nv.get("source"),
                "last_op": self.hub.ops.last(name) if self.hub.ops is not None else None}

    async def m_list(self, a):
        self.expire()
        caps, claims = self.d._known(), self.d._claims_map()
        names = self.d._known_names(caps)
        online = self.d._online()
        changed = await asyncio.gather(*[self._firmware(n, online[n], [{"id": c.id, "kind": c.kind} for c in caps if c.node_name == n])
                                         for n in names if n in online])
        if any(changed):
            self.d.save()
        devices = [self._device(n, caps, claims) for n in sorted({*names, *self.hub.refusals.by_name})]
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

    async def m_ble(self, a):
        """Record (or clear) the Bluetooth address a device connects through the BLE bridge with; the bridge serves exactly the devices that have one."""
        name = a["node"]
        if not (self._exists(name) or name in self.hub.keys.by_name):
            return _reply(False, "no_such_device", "no such device: %s" % name)
        raw = (a.get("address") or "").strip()
        code, extra, addr = self._set_ble(name, raw, "manual")
        if code == "bad_address":
            return _reply(False, "bad_address", "a Bluetooth address looks like AA:BB:CC:DD:EE:FF")
        if code == "address_taken":
            return _reply(False, "address_taken", "%s already has that Bluetooth address" % extra["other"])
        if addr is None:
            return _reply(True, None, "%s is no longer served by the BLE bridge" % name, device=self._one(name))
        return _reply(True, None, "%s connects through the BLE bridge at %s" % (name, addr), device=self._one(name))

    def _set_ble(self, name, raw, source, record_problem=False):
        """The one place a device's Bluetooth address is written (typed by hand: source "manual", reported by the device: "device").
        record_problem: also store a refusal as ble_problem when source is "manual" (a restore). Returns (code, extra, addr): code None on success (addr None = cleared), else "bad_address" / "address_taken" (extra has other, address)."""
        info = self.d.data["nodes"].setdefault(name, {})
        before = json.dumps(info, sort_keys=True, default=str)
        code, extra, addr = None, {}, None
        if source == "device":
            info["ble_reported"] = True
        if not raw and source == "device":
            # declared without an address: drop a device-reported address, leave a typed one alone
            if info.get("ble_source", "manual") == "device":
                for k in ("ble", "ble_source", "ble_problem"):
                    info.pop(k, None)
            elif not info.get("ble"):
                info.pop("ble_problem", None)
        elif not raw:
            for k in ("ble", "ble_source", "ble_manual", "ble_problem"):
                info.pop(k, None)
        else:
            try:
                addr = norm_addr(raw)
            except ValueError:
                code, extra = "bad_address", {}
            if code is None:
                for other, rec in self.d.data["nodes"].items():
                    if other != name and rec.get("ble") == addr:
                        code, extra = "address_taken", {"other": other, "address": addr}
                        break
            if code is not None:
                if source == "device" or record_problem:
                    info["ble_problem"] = dict({"code": code}, **extra)
                addr = None
            else:
                cur = info.get("ble")
                if source == "device":
                    if cur and cur != addr and info.get("ble_source", "manual") == "manual":
                        info["ble_manual"] = cur
                else:
                    info.pop("ble_manual", None)
                info["ble"], info["ble_source"] = addr, source
                info.pop("ble_problem", None)
        if json.dumps(info, sort_keys=True, default=str) != before:
            self.d.save()
        old = json.loads(before)
        if code is None and (old.get("ble"), old.get("ble_source")) != (info.get("ble"), info.get("ble_source")):
            self.hub.trace.emit("device_ble", node=name, ble=addr, source=source)
        return code, extra, addr

    def _on_node_up(self, ep, manifest):
        """A device that reports its Bluetooth address in its manifest is recorded as served by the bridge (no report: nothing is touched)."""
        raw = manifest.get("ble")
        if raw is None:
            return
        name = ep.name
        self._set_ble(name, (raw if isinstance(raw, str) else str(raw)).strip(), "device")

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
        entry = {"record": record, "removed_at": now, "restorable_until": now + self.retention, "stash": True}
        moved = self.d.state.storage.run(_stash_records, node_dir(self.d.state.path, name), self._stash(name))
        self.removed[name] = entry
        self.hub.refusals.clear(name)
        self.d.save()
        await moved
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
        old = {k: v for k, v in entry["record"].items() if k not in ("ble", "ble_source", "ble_manual", "ble_problem")}
        self.d.data["nodes"][name] = {**old, **current}       # what the device told us since wins; label and kind stay
        was = entry["record"]
        if was.get("ble") and not current.get("ble") and not current.get("ble_problem"):
            # the old address goes through the one writer: free -> put back (same source), held by another device -> not written, problem recorded
            self._set_ble(name, was["ble"], was.get("ble_source", "manual"), record_problem=True)
        moved = self.d.state.storage.run(_bring_back_records, self._stash(name), node_dir(self.d.state.path, name)) if entry.get("stash") else None
        del self.removed[name]
        self.d.save()
        if moved is not None:
            await moved
        self.hub.trace.emit("device_restored", node=name)
        return _reply(True, None, "%s is back" % name, device=self._one(name))

    # ------------------------------------------------------------------ network pairing

    def _lan(self):
        h = self.hub
        return (h.lan[0], h.lan_port) if getattr(h, "lan", None) and getattr(h, "lan_port", None) else (None, None)

    async def m_pair(self, a):
        """Make a key for a device that will connect over the network under this id. The key is shown once (it is also in the state file)."""
        name = (a["node"] or "").strip()
        if not NAME_RE.match(name):
            return _reply(False, "bad_node_name", "a device id is 1-32 letters, digits, dot, dash or underscore, starting with a letter or digit")
        key = secrets.token_bytes(32)
        async with self._pairing:                     # one change of the file at a time: the next one starts from what is on the disk
            if self._exists(name) or name in self.removed or name in self.hub.keys.by_name:
                return _reply(False, "name_taken", "a device with the id %s already exists or has been paired" % name)
            await self._save_pairing({**load_pairing(self.d.state.path), name: key})
            self.hub.keys.by_name[name] = key
            self.hub.keys.by_id[ids.node_id_for(name)] = (name, key)
        host, port = self._lan()
        self.hub.trace.emit("device_paired", node=name)
        return _reply(True, None, "%s is paired: put this key in the device's settings" % name, node=name, key=key.hex(),
                      node_id="0x%016x" % ids.node_id_for(name), listening=host is not None, hub_host=host, hub_port=port)

    async def _save_pairing(self, keys):
        """Returns when the key file is on the disk. A key counts only then: a device that got one that is lost with the next start could never connect again."""
        path = Path(self.d.state.path) / PAIRING_FILE
        try:
            await self.d.state.storage.put(path, json.dumps({n: k.hex() for n, k in sorted(keys.items())}))
        except OSError as e:
            raise StateError(msg.M("state.keys_not_stored", path=path, err=e)) from e

    async def m_unpair(self, a):
        """Withdraw a key made by `pair` for a device that never connected."""
        name = a["node"]
        async with self._pairing:
            keys = load_pairing(self.d.state.path)
            if name not in keys:
                return _reply(False, "not_paired", "%s has no pairing key made here" % name)
            if name in self.d._online() or self._exists(name):
                return _reply(False, "paired_in_use", "%s has connected already, so its key stays" % name)
            del keys[name]
            await self._save_pairing(keys)
        self.hub.keys.by_name.pop(name, None)
        self.hub.keys.by_id.pop(ids.node_id_for(name), None)
        await self.d.state.storage.run(remove_folder, node_dir(self.d.state.path, name))      # the record of making the key: the device never was
        return _reply(True, None, "the key of %s was withdrawn" % name)

    def _one(self, name):
        if not self._exists(name):
            return None
        return self._device(name, self.d._known(), self.d._claims_map())

    # ------------------------------------------------------------------ RPC entry (hub.control's extensions hand requests here)

    def _method(self, name):
        """What answers a method of this capability: this object, or the try-out devices a plugin added (plugins/tryout.py). None: nobody here."""
        return self.d.tryout.methods.get(("devices", name)) or getattr(self, "m_" + name, None)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.devices"]["methods"].get(req["method"])
        err, args = None, {}
        if self.d.data is None:
            err = "unavailable: the Hub's state is not started yet"
        elif mdef is None or self._method(req["method"]) is None:
            err = "no_such_method: hub.devices has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:
            read = req["method"] in READ_ONLY
            err = h.permission_error(ep, "control", "hub.devices", req["method"], app=req.get("app"), quiet=read)
        if err is not None:
            h._send_reply(ep, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        self.d._spawn(self._run(ep, req, args))
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            result = json.loads(json.dumps(await self.d.state.kept(self._method(req["method"])(args), reads=req["method"] in READ_ONLY), ensure_ascii=False, default=str))
            h._send_reply(ep, req["id"], h.hub_id, True, result=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep, req["id"], h.hub_id, False, error=msg.internal(e))
