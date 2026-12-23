"""hub.apps: the apps on devices (SPEC-METALIO 4.1-3, 4.1-8, 11-12): the catalogue of what a device can take, and install, update, roll back and remove through `sys.install`.

Who owns what (one thing, one owner):
- The catalogue and the install are the Hub's. A device (the store app, `weave app install`, the personal assistant later) sends a request; the Hub picks the files out of its app
  sources (the workspace, `examples/`, a plugin's source), packs them (hub/apppack.py, the same packer `weave app pack` uses) and pushes the package. The device never decides
  what is newer, and there is no second install path: everything that puts an app on a device goes through `m_install` here.
- Which version of which app is on which device is recorded here, once (`data["device_apps"][node]` in the state file). The record is written only from what the device reports
  (`sys.install.list` read back after every action, when someone asks `installed` and before an install decides what to ask), never from "the push was sent". The owner can also remove an app or go back to its previous version on the device itself; the Hub is not asked and finds out at the next read-back. An app a person copied to the card by hand shows up
  in the first read-back and is recorded with source `device`; an app that is gone from the device is gone from the record. The record of a device that is offline is the last
  read-back, and the replies say `stale`.
- The device owns the files and the swap (firmware/ew_system/install.c): it verifies every file, keeps the old version as `.prev`, and says what happened in `status`.

A push: begin, chunks, commit, wait for `status` to say done, read the list back, check the device now has the revision that was sent. Any step that fails aborts the staging on the
device; the app that was installed before is not touched (the device only swaps after everything arrived and verified). An install needs the device online: a device that sleeps
is not woken for it (a sleeping device would also have no one to look at the result).

While an install is running the Hub keeps one record of it per device (`progress`: which app, which step, bytes sent of the total); another call (`progress`, `cancel`) can read or stop it, because the
install call itself only answers at the end. The record lives only in memory and only for the length of the push: it is not state, the device's own report is.

Wire interface: contract capability `hub.apps` (RPC to the Hub, cap `apps`). Replies carry a stable `code` and an English `message`.
"""
import asyncio
import json
import re
import time

from sdk_path import SDK_ROOT
from hub import apppack, deploysrc as SRC
from hub import binding, msg
from hub import deployplan as P
from hub.apphost import AppError
from link import message as M

CHUNK = 4096                    # bytes per push chunk (the device may ask for less); small chunks keep the device's input responsive while it writes the card
STATUS_TIMEOUT = 30.0           # seconds to wait for the device to swap the app in (it does it between two screen turns: normally a fraction of a second)
STATUS_POLL = 0.2
CALL_TIMEOUT = 20.0
READ_ONLY = {"catalog", "installed", "progress"}


def _device_permission_classes():
    """The classes of the device, in the order of their numbers: read once from the pinned SDK's firmware/ew_system/ew_sys_priv.h (EW_PERM_*), the one owner."""
    header = SDK_ROOT / "firmware" / "ew_system" / "ew_sys_priv.h"
    found = re.findall(r"^#define\s+EW_PERM_([A-Z]+)\s+(\d+)", header.read_text(encoding="utf-8"), re.M)
    classes = tuple(n.lower() for n, v in sorted(found, key=lambda x: int(x[1])) if n not in ("AUTO", "ASK", "DENY", "COUNT"))
    if not classes:
        raise ImportError("no EW_PERM_* permission class in %s" % header)
    return classes


PERMISSION_CLASSES = _device_permission_classes()
CHOICES = ("auto", "ask", "deny")
TARGETS = ("sd", "internal")


def _reply(ok, code=None, message="", reasons=None, **extra):
    out = {"ok": ok, "code": code, "message": message, "reasons": list(reasons or [])}
    out.update(extra)
    return out


async def read_list(call):
    """Everything the device says it has: ([app rows], sd present)."""
    rows, sd, offset = [], False, 0
    while True:
        r = await call("list", {"offset": offset})
        if not r.get("ok"):
            raise msg.Failure(r.get("error", "list failed"))
        sd = bool(r.get("sd"))
        page = r.get("apps") or []
        rows += page
        offset += len(page)
        if not page or offset >= r.get("total", 0):
            return rows, sd


async def wait_done(call):
    """What the device says (`status`) when it is through with what it was asked to do."""
    end = time.monotonic() + STATUS_TIMEOUT
    while True:
        st = await call("status")
        if st.get("state") in ("done", "failed"):
            return st
        if time.monotonic() > end:
            return {"state": "failed", "error": "timeout: the device did not finish in %d seconds" % STATUS_TIMEOUT}
        await asyncio.sleep(STATUS_POLL)


async def push(call, name, app, rev, files, target, permissions=None, run=None, chunk=CHUNK):
    """The files of a package (hub/apppack.py) onto a device: begin, chunks, commit, wait until they are in place. The one way there is, for an install (AppInstaller) and for an app that is only
    tried out (plugins/tryout.py). `call(method, args, timeout)` asks the device's `sys.install`; `run`: where the progress is kept and a cancel is asked for (AppInstaller._running);
    `chunk`: bytes per piece, never more than the device takes.
    Returns None when the device has the app, else the reply that says why not; then the app that was there before is still there."""
    run = run if run is not None else {"cancel": False}
    cancelled = _reply(False, "cancelled", "the install of %s on %s was cancelled; nothing changed" % (app, name))

    async def abort():
        try:
            await call("abort", {}, 5.0)
        except (RuntimeError, asyncio.TimeoutError):
            pass

    order = list(files)
    args = {"id": app, "rev": rev, "target": target, "files": [{"p": p, "n": len(files[p]), "h": _sha(files[p])} for p in order]}
    if permissions:
        args["perms"] = permissions
    try:
        b = await call("begin", args)
        if not b.get("ok"):
            return _reply(False, "device_refused", "%s refused the install: %s" % (name, b.get("error")), [str(b.get("error"))])
        stream = b"".join(files[p] for p in order)
        step = max(512, min(chunk, int(b.get("chunk_max") or CHUNK)))
        for off in range(0, len(stream), step):
            if run["cancel"]:
                await abort()
                return cancelled
            r = await call("chunk", {"offset": off, "data": stream[off:off + step]})
            if not r.get("ok"):
                return _reply(False, "transfer_failed", "the transfer to %s failed: %s" % (name, r.get("error")), [str(r.get("error"))])
            run["sent"] = min(off + step, len(stream))
        if run["cancel"]:
            await abort()
            return cancelled
        run["step"] = "check"                          # from here the device owns it: the commit is the point of no return
        c = await call("commit")
        if not c.get("ok"):
            return _reply(False, "device_refused", "%s refused the package: %s" % (name, c.get("error")), [str(c.get("error"))])
        run["step"] = "swap"
        st = await wait_done(call)
        if st.get("state") != "done":
            return _reply(False, "install_failed", "%s could not put the app in place: %s" % (name, st.get("error")), [str(st.get("error"))])
    except (RuntimeError, asyncio.TimeoutError) as e:
        await abort()
        return _reply(False, "transfer_failed", "the install on %s stopped: %s" % (name, e), [str(e)])
    return None


class AppInstaller:
    kind = "hub.apps"
    bindable = True                               # the Hub lends it to apps (the store app needs it): hub/devbind.py binds it like any capability

    def __init__(self, deployer):
        self.d = deployer                         # the Deployer: its `data` is the state, `save()` writes it, `caller` talks to devices
        self.c = deployer.c
        self.ck = deployer.ck
        binder = getattr(self.hub, "devbind", None)
        if binder is not None:
            binder.own_hooks.append(self._note_own)
        self._locks = {}                          # node name -> the lock of the one action running on it
        self._dicts = {}                          # (app, version) -> app dictionary (hub/apppack.py load_app_dict)
        self._meta = {}                           # (app, version) -> {"at": commit time, "bytes": size of the package}: facts of a version, they never change
        self._running = {}                        # node name -> the push in progress: {app, op, step, sent, total, cancel}

    # ------------------------------------------------------------------ the record (one owner)

    @property
    def hub(self):
        return self.d.hub

    @property
    def record(self):
        return self.d.data.setdefault("device_apps", {})

    def now(self):
        return self.d.clock()

    def _store(self, node, listing, sd, by_rev=None):
        """Write what a device reported as the record of that device. `by_rev`: {app: rev} the Hub just pushed (their source is `hub`)."""
        old = self.record.get(node, {}).get("apps", {})
        apps, builtin = {}, []
        for a in listing:
            if a["store"] == "builtin":
                builtin.append(a["id"])
                continue
            prev = old.get(a["id"])
            hub_pushed = bool(by_rev and by_rev.get(a["id"]) == a["rev"]) or (prev is not None and prev.get("rev") == a["rev"] and prev.get("source") == "hub")
            apps[a["id"]] = {"version": a["version"], "rev": a["rev"], "store": a["store"], "prev": bool(a["prev"]),
                             "source": "hub" if (hub_pushed and a["rev"]) else "device",
                             "at": prev["at"] if prev and prev.get("rev") == a["rev"] and prev.get("store") == a["store"] else self.now()}
        approved = {k: v for k, v in self.record.get(node, {}).get("approved", {}).items() if k in apps}      # what was said about permissions goes with the app
        self.record[node] = {"at": self.now(), "sd": bool(sd), "apps": apps, "builtin": sorted(builtin), "approved": approved,
                             "storage": self.record.get(node, {}).get("storage")}
        self.d.save()
        return apps

    def _note_own(self, name, own):
        """What the system layer of a device provides to its own apps, as the device said when it last bound one (hub/devbind.py). Kept, because the store asks when no app is bound."""
        own = sorted(own, key=lambda c: c["id"])
        if self.d.data is None:                   # the state file cannot be read: nothing is recorded (hub/deploy.py says so)
            return
        info = self.d.data["nodes"].setdefault(name, {})
        if info.get("own") != own:
            info["own"] = own
            self.d.save()

    def _own(self, name, caps):
        """The entries of that list the device does not declare to the Hub, for the rule."""
        declared = {c.id for c in caps if c.node_name == name}
        rows = [c for c in self.d.data["nodes"].get(name, {}).get("own", []) if c["id"] not in declared]
        nid = next((c.node_id for c in caps if c.node_name == name), 0)
        return [P.known_of(c) for c in binding.own_refs(nid, name, "", rows)]

    # ------------------------------------------------------------------ the device

    def _node(self, name):
        """(node id when online, the id of its sys.install capability, known) for a device name."""
        online = self.d._online()
        nid = online.get(name)
        known = name in self.d._known_names()
        cap = self.d._cap_id(name, "sys.install") if nid else next((c.id for c in self.d._known() if c.node_name == name and c.kind == "sys.install"), None)
        return nid, cap, known

    async def _call(self, nid, cap, method, args=None, timeout=CALL_TIMEOUT):
        return await self.d.caller.call(nid, cap, method, args or {}, timeout=timeout)

    async def _read_list(self, nid, cap):
        return await read_list(lambda method, args: self._call(nid, cap, method, args))

    async def _read_storage(self, nid, name):
        """The free room the device reports (`sys.status.storage`), kept in the record of that device for the rule's room check. A device that does not declare sys.status to the Hub, or does not
        answer, leaves the record as it was: the rule then does not judge the room and the device's own check in sys.install.begin is the last word."""
        cap = self.d._cap_id(name, "sys.status")
        if cap is None or name not in self.record:
            return
        try:
            r = await self._call(nid, cap, "storage")
        except (RuntimeError, asyncio.TimeoutError):
            return
        if isinstance(r, dict) and "ready" in r:
            self.record[name]["storage"] = {"ready": bool(r["ready"]), "sd": r.get("sd"), "internal": r.get("internal")}
            self.d.save()

    async def _size_of(self, app, sha, vdir):
        """The size of the package of a version in bytes; None when it cannot be packed (the install says why)."""
        try:
            return (await self._meta_of(app, sha, vdir))["bytes"]
        except (SRC.SourceError, apppack.PackError, AppError, OSError):
            return None

    async def _refresh(self, nid, cap, name):
        """Read the device's list back into the record before a decision that rests on it: the owner can remove an app (or go back to its previous version) on the device itself, without the Hub,
        and the record is only what the device last reported. A device that does not answer leaves the record as it was."""
        try:
            rows, sd = await self._read_list(nid, cap)
        except (RuntimeError, asyncio.TimeoutError):
            return
        self._store(name, rows, sd)

    # ------------------------------------------------------------------ what an app is, for this device

    async def _source_dict(self, app, version=None):
        """(sha, app dictionary, folder) of a version of an app of the Hub's sources; the files are taken out of the source once (the state folder caches them by version)."""
        SRC.check_app_name(app)
        loc = self.d._repo(app)
        sha = await asyncio.to_thread(SRC.resolve, loc, version)
        vdir = await asyncio.to_thread(SRC.extract, loc, sha, self.d.state.version_dir(app, sha))
        key = (app, sha)
        if key not in self._dicts:
            self._dicts[key] = await asyncio.to_thread(apppack.load_app_dict, vdir, None, app)
        return sha, self._dicts[key], vdir

    def _node_kinds(self, name):
        return {c.kind for c in self.d._known() if c.node_name == name}

    def _local_kinds(self):
        return {k for k, cap in self.c["capabilities"].items() if cap.get("local")}

    def fit(self, spec, name, package_bytes=None):
        """Can this device take the app? A dry run of the one rule (hub/deployplan.py `verdict`): the same answer the workbench and the launch give. The world it is asked in is everything the Hub
        knows, what the device told of its own system layer, and what the Hub itself lends to apps (hub.apps: the store app needs it); the device's free room is what it reported last (`storage` of its record)."""
        binder = getattr(self.hub, "devbind", None)
        lent = [P.known_of(p) for p in binder.provided()] if binder is not None else []
        caps = self.d._known()
        return P.verdict(spec, name, caps, self._own(name, caps) + lent, self.record.get(name, {}).get("storage"), package_bytes, self.d.contract_of(name))

    def permissions_used(self, spec, name):
        """The permission classes the app will use on this device (derived from its needs, like the Hub's own permission rule: the app never lists them twice)."""
        own, local = self._node_kinds(name), self._local_kinds()
        kinds = {n["kind"] for n in spec["needs"].values()}
        out = []
        if "net.http" in kinds:
            out.append("net")
        if "sys.notify" in kinds:
            out.append("notify")
        if any(k not in own and k not in local and self.c["capabilities"].get(k, {}).get("permission") == "control" for k in kinds):
            out.append("control")
        for cls in PERMISSION_CLASSES:               # every other device class: a kind whose contract permission is that class (firmware ew_perm_of_kind: network is net, else the same name)
            if cls in ("net", "notify", "control"):
                continue
            if any(self.c["capabilities"].get(k, {}).get("permission") == cls for k in kinds):
                out.append(cls)
        return out

    async def _meta_of(self, app, sha, vdir):
        """When this version was made and how large its package is (what the store shows on a detail page); computed once per version."""
        key = (app, sha)
        if key not in self._meta:
            def work():
                files = apppack.pack(vdir, sha, app)
                try:
                    at = int(SRC.commit_time(self.d._repo(app), sha))
                except (SRC.SourceError, OSError, ValueError, TypeError):
                    at = 0
                return {"at": at, "bytes": sum(len(b) for b in files.values())}
            self._meta[key] = await asyncio.to_thread(work)
        return self._meta[key]

    def _row(self, app, sha, d, src_row, name, installed, builtin, stale, v):
        spec = d["spec"]
        state = "none"
        if app in builtin and not installed:
            state = "system"
        elif installed:
            same = installed["rev"] == sha or (not installed["rev"] and installed["version"] == (spec.get("version") or ""))
            state = "installed" if same else "update"
        row = {"id": app, "name": d["name"], "mark": d["mark"], "summary": spec["summary"], "tags": spec["tags"], "version": spec.get("version") or "",
               "rev": sha, "short": sha[:8], "source": src_row.get("source", {}).get("tag", "other"), "permissions": self.permissions_used(spec, name),
               "state": state, "installed": installed, "fits": v["fits"], "reasons": v["reasons"], "room": v["room"], "stale": stale}
        if d.get("icon"):
            row["icon"] = d["icon"].hex()                  # the 288 bytes of the 48 x 48 picture, as hex text (the answer travels as JSON)
        return row

    async def m_catalog(self, a):
        name = a["node"]
        nid, cap, known = self._node(name)
        if not known:
            return _reply(False, "no_such_device", "no such device: %s" % name)
        if cap is None:
            return _reply(False, "not_supported", "%s cannot take apps (it has no sys.install)" % name)
        stale = nid is None
        if nid is not None:
            try:
                rows, sd = await self._read_list(nid, cap)
                self._store(name, rows, sd)
                await self._read_storage(nid, name)
            except RuntimeError:
                stale = True
        rec = self.record.get(name, {"apps": {}, "builtin": []})
        listed = await asyncio.to_thread(self.d._list_apps)
        apps = []
        for src_row in listed:
            try:
                sha, d, vdir = await self._source_dict(src_row["id"])
            except (SRC.SourceError, apppack.PackError, AppError, OSError) as e:
                self.hub.trace.emit("catalog_skip", app=src_row["id"], why=str(e)[:200])
                continue
            size = await self._size_of(src_row["id"], sha, vdir) if rec.get("storage") else None      # the size only matters when the device told how much room it has
            v = self.fit(d["spec"], name, size)
            row = self._row(src_row["id"], sha, d, src_row, name, rec["apps"].get(src_row["id"]), set(rec["builtin"]), stale, v)
            if not v["lacks"] and row["state"] != "system":          # an app the device cannot take at all is not listed; one that only lacks room is, with `room` saying where
                apps.append(row)
        apps.sort(key=lambda r: (r["state"] != "update", r["name"]))
        total = len(apps)
        offset = max(0, a.get("offset") or 0)
        if a.get("limit") is not None:
            apps = apps[offset:offset + max(0, a["limit"])]
        elif offset:
            apps = apps[offset:]
        for row in apps:                                # the facts of a version only for the rows that are sent (a page, not the whole catalogue)
            try:
                _, _, vdir = await self._source_dict(row["id"], row["rev"])
                row.update(await self._meta_of(row["id"], row["rev"], vdir))
            except (SRC.SourceError, apppack.PackError, AppError, OSError):
                row.update({"at": 0, "bytes": 0})
        return _reply(True, None, "%d apps" % total, online=nid is not None, stale=stale, apps=apps, total=total)

    async def m_installed(self, a):
        name = a["node"]
        nid, cap, known = self._node(name)
        if not known:
            return _reply(False, "no_such_device", "no such device: %s" % name)
        if cap is None:
            return _reply(False, "not_supported", "%s cannot take apps (it has no sys.install)" % name)
        rec = self.record.get(name)
        if nid is not None:
            try:
                rows, sd = await self._read_list(nid, cap)
                apps = self._store(name, rows, sd)
                return _reply(True, None, "%d apps on %s" % (len(apps), name), online=True, stale=False, sd=bool(sd), apps=self._view(apps), builtin=sorted(r["id"] for r in rows if r["store"] == "builtin"))
            except RuntimeError as e:
                return _reply(False, "device_error", "%s did not answer: %s" % (name, e), online=True, stale=True, apps=self._view(rec["apps"] if rec else {}))
        return _reply(True, None, "%s is offline; this is what it reported last" % name, online=False, stale=True, sd=bool(rec and rec.get("sd")),
                      apps=self._view(rec["apps"] if rec else {}), builtin=(rec or {}).get("builtin", []))

    @staticmethod
    def _view(apps):
        return [dict(v, id=k) for k, v in sorted(apps.items())]

    # ------------------------------------------------------------------ the actions

    def _lock(self, name):
        return self._locks.setdefault(name, asyncio.Lock())

    def _gate(self, a):
        """Common checks for an action on a device: returns (nid, cap, None) or (None, None, reply)."""
        name = a["node"]
        nid, cap, known = self._node(name)
        if not known:
            return None, None, _reply(False, "no_such_device", "no such device: %s" % name)
        if cap is None:
            return None, None, _reply(False, "not_supported", "%s cannot take apps (it has no sys.install)" % name)
        if nid is None:
            return None, None, _reply(False, "offline", "%s is not connected right now; it is not woken for an install" % name)
        return nid, cap, None

    def _confirmed(self, name, app, used, permissions, confirm):
        """The classes the app uses that nobody said anything about yet (not chosen, not confirmed now, not confirmed on an earlier install of this app on this device)."""
        earlier = set(self.record.get(name, {}).get("approved", {}).get(app, []))
        said = set(permissions) | set(confirm) | earlier
        return [c for c in used if c not in said]

    def _clean_permissions(self, perms):
        out = {}
        for k, v in (perms or {}).items():
            if k not in PERMISSION_CLASSES or v not in CHOICES:
                raise ValueError("permissions: %s must be one of %s, set to %s" % (k, "/".join(CHOICES), "/".join(PERMISSION_CLASSES)))
            out[k] = v
        return out

    async def m_install(self, a):
        r = await self._install(a)
        r.setdefault("needs_confirm", [])
        return r

    async def _install(self, a):
        name, app = a["node"], a["app"]
        nid, cap, bad = self._gate(a)
        if bad:
            return bad
        target = a.get("target") or "sd"
        if target not in TARGETS:
            return _reply(False, "bad_target", "target is sd or internal")
        try:
            permissions = self._clean_permissions(a.get("permissions"))
        except ValueError as e:
            return _reply(False, "bad_permissions", str(e))
        if name in self._running:
            return _reply(False, "busy", "another install is running on %s" % name)
        run = self._running[name] = {"app": app, "op": "install", "step": "prepare", "sent": 0, "total": 0, "cancel": False}      # from here `progress` and `cancel` can see it
        try:
            return await self._install_run(a, name, app, nid, cap, target, permissions, run)
        finally:
            self._running.pop(name, None)

    async def _install_run(self, a, name, app, nid, cap, target, permissions, run):
        try:
            sha, d, vdir = await self._source_dict(app, a.get("version"))
        except SRC.SourceError as e:
            return _reply(False, "bad_version" if a.get("version") else "no_such_app", str(e))
        except (apppack.PackError, AppError) as e:
            return _reply(False, "blocked", "the app cannot be installed: %s" % e)
        spec = d["spec"]
        await self._read_storage(nid, name)             # the room the device has now, for the rule below
        v = self.fit(spec, name)
        if v["lacks"]:
            return _reply(False, "does_not_fit", "%s cannot take %s" % (name, app), v["reasons"])
        try:
            files = await asyncio.to_thread(apppack.pack, vdir, sha, app)
        except apppack.PackError as e:
            return _reply(False, "blocked", "the app cannot be packed: %s" % e)
        run["total"] = sum(len(b) for b in files.values())
        v = self.fit(spec, name, run["total"])          # the same rule again, now that the size is known
        if not v["fits"]:
            return _reply(False, "does_not_fit", "%s cannot take %s" % (name, app), v["reasons"])
        if run["cancel"]:
            return _reply(False, "cancelled", "the install of %s on %s was cancelled; nothing changed" % (app, name))
        used = self.permissions_used(spec, name)
        confirm = [c for c in (a.get("confirm") or []) if c in PERMISSION_CLASSES]
        await self._refresh(nid, cap, name)             # an app the owner removed on the device is not "asked once" any more
        need = self._confirmed(name, app, used, permissions, confirm)
        if need:
            return _reply(False, "needs_confirm", "%s uses %s: choose automatic, ask or deny for each (permissions), or confirm the default (ask)" % (app, ", ".join(need)),
                          ["permission %s needs an answer" % c for c in need], needs_confirm=need)
        async with self._lock(name):
            run["step"] = "download"
            return await self._push(name, nid, cap, app, sha, files, target, permissions, used, confirm, run)

    async def _push(self, name, nid, cap, app, sha, files, target, permissions, used, confirm, run):
        async def call(method, args=None, timeout=CALL_TIMEOUT):
            return await self._call(nid, cap, method, args, timeout)
        bad = await push(call, name, app, sha, files, target, permissions, run)
        if bad is not None:
            return bad
        try:
            rows, sd = await self._read_list(nid, cap)
        except (RuntimeError, asyncio.TimeoutError) as e:
            return _reply(False, "transfer_failed", "the install on %s stopped: %s" % (name, e), [str(e)])
        apps = self._store(name, rows, sd, {app: sha})
        got = apps.get(app)
        if got is None or got["rev"] != sha:
            return _reply(False, "readback_failed", "%s does not report %s at the revision that was sent" % (name, app), [json.dumps(got)])
        approved = self.record[name].setdefault("approved", {})
        approved[app] = sorted(set(approved.get(app, [])) | set(permissions) | set(confirm) | set(used))      # asked once for this app on this device
        self.d.save()
        where = got["store"] + (" (the card is not there: the internal storage was used)" if target == "sd" and got["store"] == "internal" else "")
        self.hub.trace.emit("app_installed", node=name, app=app, short=sha[:8], store=got["store"])
        return _reply(True, None, "%s is on %s (%s)" % (app, name, where), installed=dict(got, id=app, short=sha[:8], fallback=target == "sd" and got["store"] == "internal"))

    async def m_progress(self, a):
        name = a["node"]
        _, _, known = self._node(name)
        if not known:
            return _reply(False, "no_such_device", "no such device: %s" % name)
        run = self._running.get(name)
        if run is None:
            return _reply(True, None, "no install is running on %s" % name, active=False)
        return _reply(True, None, "%s is being installed on %s" % (run["app"], name), active=True,
                      **{k: run[k] for k in ("app", "op", "step", "sent", "total")})

    async def m_cancel(self, a):
        name = a["node"]
        _, _, known = self._node(name)
        if not known:
            return _reply(False, "no_such_device", "no such device: %s" % name)
        run = self._running.get(name)
        if run is None:
            return _reply(False, "not_active", "no install is running on %s" % name)
        if run["step"] not in ("prepare", "download"):
            return _reply(False, "too_late", "%s is already being put in place on %s; it cannot be cancelled now" % (run["app"], name))
        run["cancel"] = True
        return _reply(True, None, "the install of %s on %s is being cancelled" % (run["app"], name))

    async def m_remove(self, a):
        name, app = a["node"], a["app"]
        nid, cap, bad = self._gate(a)
        if bad:
            return bad
        async with self._lock(name):
            return await self._simple(name, nid, cap, app, "remove")

    async def m_rollback(self, a):
        name, app = a["node"], a["app"]
        nid, cap, bad = self._gate(a)
        if bad:
            return bad
        async with self._lock(name):
            return await self._simple(name, nid, cap, app, "rollback")

    async def _simple(self, name, nid, cap, app, method):
        try:
            before, sd = await self._read_list(nid, cap)
            self._store(name, before, sd)
            was = next((r for r in before if r["id"] == app), None)
            r = await self._call(nid, cap, method, {"id": app})
            if not r.get("ok"):
                err = str(r.get("error"))
                code = err.split(":")[0] if ":" in err else "device_refused"
                return _reply(False, code if code in ("no_previous", "not_installed", "system", "busy") else "device_refused", "%s: %s" % (name, err), [err])
            st = await wait_done(lambda m: self._call(nid, cap, m))
            if st.get("state") != "done":
                return _reply(False, "%s_failed" % method, "%s could not %s %s: %s" % (name, method, app, st.get("error")), [str(st.get("error"))])
            rows, sd = await self._read_list(nid, cap)
        except (RuntimeError, asyncio.TimeoutError) as e:
            return _reply(False, "transfer_failed", "the %s on %s stopped: %s" % (method, name, e), [str(e)])
        apps = self._store(name, rows, sd)
        got = apps.get(app)
        if method == "remove":
            if got is not None:
                return _reply(False, "readback_failed", "%s still reports %s after the removal" % (name, app), [json.dumps(got)])
            self.record[name].get("approved", {}).pop(app, None)
            self.d.save()
            self.hub.trace.emit("app_removed", node=name, app=app)
            return _reply(True, None, "%s was removed from %s" % (app, name))
        if got is None or (was and got["rev"] == was["rev"] and got["version"] == was["version"]):
            return _reply(False, "readback_failed", "%s did not go back to another version on %s" % (app, name))
        self.hub.trace.emit("app_rolled_back", node=name, app=app, rev=got["rev"][:8])
        return _reply(True, None, "%s is back to %s on %s" % (app, got["version"] or got["rev"][:8], name), installed=dict(got, id=app, short=got["rev"][:8]))

    # ------------------------------------------------------------------ RPC entry (hub.control's extensions hand requests here)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.apps"]["methods"].get(req["method"])
        err, args = None, {}
        if self.d.data is None:
            err = "unavailable: the Hub's state is not started yet"
        elif mdef is None:
            err = "no_such_method: hub.apps has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:
            read = req["method"] in READ_ONLY
            err = h.permission_error(ep, "control", "hub.apps", req["method"], app=req.get("app"), quiet=read)
        if err is not None:
            h._send_reply(ep, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        self.d._spawn(self._run(ep, req, args))
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            result = json.loads(json.dumps(await self.d.state.kept(getattr(self, "m_" + req["method"])(args), reads=req["method"] in READ_ONLY), ensure_ascii=False, default=str))
            h._send_reply(ep, req["id"], h.hub_id, True, result=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep, req["id"], h.hub_id, False, error=msg.internal(e))


def _sha(data):
    from runtime import app_manifest
    return app_manifest.sha256_hex(data)
