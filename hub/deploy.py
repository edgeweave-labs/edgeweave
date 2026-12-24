"""hub.deploy: install management of the Live Hub (what `weave deploy` and the workbench's "Install on device" talk to).

The Live Hub is a Hub of its own (`weave hub --production`) and runs only installed versions. A version is a git commit: its
`apps/<name>/` is taken out of the commit into the state folder (hub/deploystate.py) and run from there, so whatever happens to the
working folder afterwards does not touch what is live. This class does:

- Checks before installing: do the devices fit (and if not, why), are the required capabilities there, has this version run on a simulated
  device of the same specification (if not, it is run once automatically), which capabilities it takes over (one device capability belongs to
  one app at a time) and which permission categories it uses (a later version that uses one more asks again).
- Install, roll back, stop, retry, setting overrides, live status. All state is persisted; a restarted Hub picks everything up again.
- App isolation: every app has its own AppHost (a process). Repeated errors stop it and mark it faulted, the last good picture stays on the
  device, nothing restarts by itself and no other app is affected.
- Sleeping devices: while the device sleeps the install is `waiting_wake`; when it wakes and the app has drawn its first picture it is
  `running`, and the expected next wake is remembered.
- Evidence: after installing, the picture is read back from the device right now (node id, boot id, pixel hash). The evidence of a simulated
  device or of the Linux build of the node firmware is not evidence of a physical device.

The wire interface is the contract's hub.deploy (RPC to the Hub, cap = deploy), forwarded by hub.control's extensions. Every method takes an
optional `lang`; the texts of the reply (message, reasons, headline) are in that language (English by default, see hub/msg.py).
"""
import asyncio
import base64
import contextlib
import json
import time
from collections import deque
from pathlib import Path

import contract
import plugins
from contract import cbor
from hub import deployplan as P
from hub import deploysrc as SRC
from plugins import library, sources as plugin_sources, tryout
from hub import appicons, apptext, ids, msg, perms, settingsdecl
from hub.apphost import RT_PATH, AppHost
from hub.appspec import AppError, ContractTooOld, load_app
from hub.deployschedule import PREFIX as SCHEDULE_PREFIX
from hub.deployschedule import Scheduler
from hub.deploystate import StateDir
from hub.hub import Endpoint
from hub.scope import TryOutScope
from hub.storage import remove_folder, write_file
from hub.starting import Starts
from link import message as M

ROOT = Path(__file__).resolve().parent.parent
FAULT_THRESHOLD = 3          # how many errors in a row stop an app
KEEP_VERSIONS = 5            # how many installed versions of an app are kept
HOLD_SECONDS = 30            # a deep-sleeping device is asked to stay awake this long on its first wake, so the picture can be read back
WAKE_READ_SECONDS = 5.0      # on every other wake the read-back must be done within this (the device is not held; it sleeps again on its own)
DEFAULT_WAIT = 15.0
MAX_WAIT = 120.0             # nobody waits longer for a first picture; what they asked for goes on without them
DEBOUNCE = 0.6
HISTORY_MAX = 50
NODE_KINDS = ("fw-host", "device", "unknown")
READ_ONLY = {"nodes", "versions", "check", "status", "evidence", "schedule_get", "drafts"}


def _clean(v):
    """Only things JSON understands (that is, what CBOR can encode) go into a reply."""
    return json.loads(json.dumps(v, ensure_ascii=False, default=str))


def store_picture(path, s):
    """In the thread of hub/storage.py. s: what a device answered to `snapshot`."""
    from cli import imaging
    write_file(path, imaging.png_bytes(s["width"], s["height"], s["palette"], s["pixels"]))


def _read_file(path):
    return path.read_bytes() if path.is_file() else None


class _Caller(Endpoint):
    """An endpoint inside the Hub: sends RPCs to devices for the Deployer (read back a picture, ask a device to stay awake) through the same checkpoints as an app."""
    kind = "app"
    role = perms.HUB

    def __init__(self, hub):
        super().__init__(ids.node_id_for("hub-deploy"), "hub-deploy")
        self.hub = hub
        self.futs = {}
        self._seq = 0
        self.on_data = None            # 訂閱來的數據點（螢幕排程借用的換頁鍵）：on_data(source_id, topic, payload)

    def send_deliver(self, did, source_id, topic, payload):
        self.hub.ack(self, did)
        if topic != self.hub.T["rpc_reply"]:
            if self.on_data is not None:
                self.on_data(source_id, topic, payload)
            return
        try:
            rep = cbor.loads(payload)
        except cbor.CborError:
            return
        f = self.futs.pop(rep.get("id"), None)
        if f is not None and not f.done():
            f.set_result(rep)

    async def call(self, node_id, cap, method, args=None, timeout=8.0):
        rec = self.hub.registry.get(node_id)
        if rec is not None and self.hub.has_slow_sleepy_panel(rec):
            # 會睡的慢面板：請求可能碰上整頁刷新（約 20 秒，節點不回請求）。這裡比 Hub 的逾時多等 2 秒，才讀得到 Hub 回的原因
            timeout = max(timeout, self.hub.rpc_timeout_for(rec, "display.scene") + 2.0)
        self._seq += 1
        rid = self._seq
        fut = asyncio.get_running_loop().create_future()
        self.futs[rid] = fut
        req = {"id": rid, "to": node_id, "cap": cap, "method": method, "args": args or {}}
        st = self.hub.publish(self, self.hub.T["rpc_request"], cbor.dumps(req))
        if st != M.ACK_ACCEPTED:
            self.futs.pop(rid, None)
            raise msg.Failure(msg.M("rpc.refused", status=M.ACK_NAMES[st]))
        try:
            rep = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.futs.pop(rid, None)
            raise msg.Failure(msg.M("rpc.silent", seconds="%.0f" % timeout)) from None
        except BaseException:
            self.futs.pop(rid, None)           # cancelled by the caller (for example a read that ran out of time)
            raise
        if not rep.get("ok"):
            raise msg.Failure(str(rep.get("error", "unknown")).split(": ", 1)[-1])
        return rep.get("result") or {}


class Run:
    """One running install (the run-time part; what persists is in state.json under deployments[app])."""

    def __init__(self, app, sha, targets):
        self.app, self.sha, self.targets = app, sha, list(targets)
        self.host = None
        self.newest = None             # the process this Run is starting or has started last (it is made before it becomes `host`)
        self.lock = asyncio.Lock()
        self.stopping = False          # 這個 Run 已經結束（停止、故障、被取代）：之後的事件都不理
        self.settled = asyncio.Event()     # set when what ended this Run has written the record as well (it stands a moment after `stopping`: the process takes time to end)
        self.quiet = False             # 我們自己正在重啟 host：舊行程的結束不算故障
        self.streak = 0
        self.errors = deque(maxlen=5)
        self.last_show = {}            # 節點名 -> 最近一次成功畫出的時間
        self.evidence_pending = set(targets)
        self.seen = set()              # 上次（重）啟動時在池子裡的上線裝置：有新的出現就要重綁
        self.timer = None


class Deployer:
    def __init__(self, hub, state_dir=None, sources=None, clock=time.time, rt_path=RT_PATH, virtual_clock=False,
                 fault_threshold=FAULT_THRESHOLD, keep_versions=KEEP_VERSIONS, hold_seconds=HOLD_SECONDS, sim_check=True,
                 wake_read_seconds=WAKE_READ_SECONDS, sim_timeout=40.0, debounce=DEBOUNCE, prune_min_age=600, tz_offset_minutes=None, schedule_kw=None, asked_to_end=lambda: False):
        """sim_check = False is for unit tests that do not care about the simulation check (the result says "skipped"). virtual_clock is for tests: apps use a virtual clock.
        tz_offset_minutes: the local-time offset of screen schedules (minutes; default: this machine's local time, tests give a fixed value).
        sources: where apps come from (plugins.sources.app_sources(): the workspace and the examples; each app is taken from its own repository's commit); default: the configured ones.
        asked_to_end(): the Hub was told to end, also when nothing here knows of it yet (`shutdown` comes later)."""
        self.hub = hub
        self.state = state_dir if isinstance(state_dir, StateDir) else StateDir(state_dir)
        self.state.storage = hub.storage
        self.sources = list(sources) if sources else plugin_sources.app_sources()
        self.clock, self.rt_path, self.virtual_clock = clock, Path(rt_path), virtual_clock
        self.fault_threshold, self.keep_versions, self.hold_seconds = fault_threshold, keep_versions, hold_seconds
        self.sim_check, self.sim_timeout, self.debounce, self.prune_min_age = sim_check, sim_timeout, debounce, prune_min_age
        self.wake_read_seconds = wake_read_seconds
        self._waking = {}                      # node name -> True when its picture changed again while a wake-up read-back was running
        self.c = contract.load()
        self.ck = contract.checker()
        self.data = None
        self.runs = {}
        self.starts = Starts()                 # which apps are starting right now (hub/starting.py)
        self.caller = _Caller(hub)
        self._mut = asyncio.Lock()
        self._specs = {}
        self._tasks = set()
        self._started = self._over = False
        self._asked_to_end = asked_to_end
        self.sched = Scheduler(self, tz_offset_minutes=tz_offset_minutes, **(schedule_kw or {}))
        self.tryout = tryout.attach(self)       # devices a plugin adds to try apps on (plugins/tryout.py); the platform has none
        hub.scope_of_device = self._scope_of_device

    def _scope_of_device(self, name):
        """What a device may ask of the pool: a try-out device runs an app nobody has installed, so it reads and changes nothing but itself (hub/scope.py). None: like every node."""
        owner = self.tryout.owner_of(name) if self.data is not None else None
        return TryOutScope(name, owner, lambda: {name}) if owner else None

    # ================================================================ 啟動／結束

    async def start(self):
        """讀狀態、掛上 Hub、把狀態裡「應該在跑」的小專案接回來。"""
        self.data = self.state.load()
        self.state.sweep()
        self.hub.register_app(self.caller)
        self.hub.trace.listeners.append(self._on_trace)
        self.hub.listeners.append(self._on_directory)
        self._started = True
        for app, rec in self.data["deployments"].items():      # one after the other below: until its turn comes an app is starting, not missing
            if rec["state"] == "active":
                self.starts.begin(app)
        self.sched.start()
        self._on_directory()
        await self.tryout.start_devices()                # before the apps: an installed app may have a simulated device as its target
        for app, rec in sorted(self.data["deployments"].items()):
            if rec["state"] == "active":
                self.hub.trace.emit("deploy_resume", app=app, version=rec["short"])
                await self._launch(app)
                # 恢復部署不算數：行程真的起來（app_start）才算在跑。起不來就明說「未運行」寫進狀態，
                # 不是只留一筆 deploy_resume 紀錄讓人以為它在線上（深睡裝置醒來後 _reconcile 會把它啟動並清掉這筆）。
                run = self.runs.get(app)
                rec = self.data["deployments"].get(app)
                if rec is not None and rec["state"] == "active" and (run is None or run.host is None) and not rec.get("not_running"):
                    self._note_not_running(app, msg.T("fault.resume_not_started", app=app),
                                           sorted(set(rec["targets"]) & set(self._online())) or sorted(rec["targets"]))
        await self.tryout.start_apps()

    def ending(self):
        """The Hub ends. What stops now (an app, a git that fetches its files) was stopped and did not fail: the record of an app stays as it is, and the next start brings the app back."""
        return self._over or self._asked_to_end()

    async def shutdown(self):
        """Hub 要結束：停掉所有小專案的行程，但狀態不動（下次啟動會接回來）。"""
        self._started, self._over = False, True
        self.sched.stop()
        if self._on_trace in self.hub.trace.listeners:
            self.hub.trace.listeners.remove(self._on_trace)
        if self._on_directory in self.hub.listeners:
            self.hub.listeners.remove(self._on_directory)
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*(self._end(app) for app in list(self.runs)))       # together: an app that does not want to end takes AppHost.stop seconds, and the next one does not wait for it
        await self.tryout.stop_apps()
        await self.tryout.stop_devices()
        if self.caller.online:
            self.hub.unregister_app(self.caller)

    def _spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    def save(self):
        """The state as it is now goes to the disk; awaiting what this returns waits until it is there (hub/storage.py)."""
        return self.state.save(self.data)

    # ================================================================ 知道哪些裝置

    def _online(self):
        return {n["name"]: nid for nid, n in self.hub.directory.nodes.items()}

    def _declared_contract(self, nid):
        rec = self.hub.registry.get(nid)
        return (getattr(rec.ep, "contract_version", None) if rec is not None else None) or 0

    def contract_of(self, name):
        """The contract_version this device declared (its last connection when it is asleep or offline). A device that declared nothing is version 0: firmware of version 0 omits the field."""
        nid = self._online().get(name)
        return self._declared_contract(nid) if nid is not None else self.data["nodes"].get(name, {}).get("contract_version") or 0

    def _known(self):
        """所有已知能力：在線的用目錄裡的，離線（睡覺中）的用狀態檔記住的上一次宣告。"""
        out, online = [], self._online()
        for nid, n in self.hub.directory.nodes.items():
            for decl in n["caps"]:
                out.append(P.Known(nid, n["name"], n["board"], decl, True))
        for name, info in self.data["nodes"].items():
            if name in online or not info.get("caps"):
                continue
            for decl in info["caps"]:
                out.append(P.Known(ids.node_id_for(name), name, info.get("board", ""), decl, False))
        return out

    def starting_on(self, name):
        """Is an app of this device still starting? Then more is coming for it. A page of a screen schedule whose turn it is not draws nothing, so nobody waits for it."""
        return any(app in self.starts and name in rec["targets"] and not self.sched.not_its_turn(app, name) for app, rec in self.data["deployments"].items())

    def _known_names(self, caps=None):
        return sorted({c.node_name for c in (caps or self._known())})

    def _kind_of(self, name, caps=None):
        caps = self._known() if caps is None else caps
        if any(c.node_name == name and c.kind == "sim.control" for c in caps):
            return "sim"
        k = self.data["nodes"].get(name, {}).get("kind")
        if k in NODE_KINDS and k != "unknown":
            return k
        board = next((c.board for c in caps if c.node_name == name), None)
        return "service" if library.is_service(board) else "unknown"

    def _sleepy(self, name, caps=None):
        caps = self._known() if caps is None else caps
        return any(c.node_name == name and c.kind == "node.sleep" and c.spec.get("deep") for c in caps)

    def _on_directory(self):
        """目錄有變（節點上線、換宣告、下線）：記住宣告與開機編號；有新的上線裝置出現就讓小專案重綁。"""
        if not self._started:
            return
        try:
            now, changed = self.clock(), False
            for nid, n in self.hub.directory.nodes.items():
                if not n["caps"]:
                    continue
                info = self.data["nodes"].setdefault(n["name"], {})
                info["contract_version"] = self._declared_contract(nid)
                if info.get("board") != n["board"] or info.get("caps") != n["caps"]:
                    info["board"], info["caps"] = n["board"], _clean(n["caps"])
                prev = info.get("boot_id")
                info["boot_id"], info["last_seen"] = n["boot_id"], now
                changed = True
                if prev != n["boot_id"]:
                    self._boot_changed(n["name"])
            if changed:
                self.save()
            self.sched.on_directory()
            for run in list(self.runs.values()):
                self._kick(run)
        except Exception as e:  # noqa: BLE001  這是 Hub 的回呼，不能讓它丟例外
            self.hub.trace.emit("deploy_error", where="directory", msg="%s: %s" % (type(e).__name__, e))

    def _boot_changed(self, name):
        """會深睡的節點醒來了。第一次醒來（還沒讀回過這一版的畫面）就請它多醒著幾秒，等一下才讀得到畫面。"""
        for run in self.runs.values():
            if name in run.evidence_pending and name in run.targets and self._sleepy(name):
                self._spawn(self._hold(name))

    async def _hold(self, name):
        nid = self._online().get(name)
        cap = self._cap_id(name, "node.sleep")
        if nid is None or cap is None:
            return
        try:
            await self.caller.call(nid, cap, "hold", {"seconds": self.hold_seconds})
        except RuntimeError:
            pass

    def _cap(self, name, kind):
        """What an online device declares for its first capability of this kind (None: offline, or it has none)."""
        n = next((x for x in self.hub.directory.nodes.values() if x["name"] == name), None)
        return next((d for d in (n["caps"] if n else []) if d["kind"] == kind), None)

    def _cap_id(self, name, kind):
        d = self._cap(name, kind)
        return d["id"] if d else None

    def _note_hint(self, name, seconds):
        info = self.data["nodes"].setdefault(name, {})
        now = self.clock()
        info["hint_at"], info["hint_seconds"], info["next_wake_at"] = now, seconds, now + seconds
        self.save()

    # ================================================================ trace：故障判斷、睡眠提示、第一張畫面

    def _on_trace(self, rec):
        try:
            ev = rec["ev"]
            if ev == "rpc_request" and rec.get("status") == "forwarded" and rec.get("method") in ("show", "hint"):
                s = (rec.get("args") or {}).get("next_wake_seconds")
                if isinstance(s, int) and not isinstance(s, bool) and s > 0 and self._sleepy(rec.get("target")):
                    self._note_hint(rec.get("target"), s)
                return
            if ev in ("app_error", "app_exit"):
                app = rec.get("app")
            elif ev == "rpc_reply" and str(rec.get("caller", "")).startswith("app:"):
                app = rec["caller"][4:]
            else:
                return
            run = self.runs.get(app)
            if run is None or run.stopping or run.host is None:
                return
            if ev == "app_error":
                run.errors.append("%s: %s" % (rec.get("where") or "app", rec.get("msg")))
                if rec.get("where") == "load":
                    self._spawn(self._fault(run, msg.T("fault.load_error", msg=rec.get("msg"))))
                else:
                    self._count(run, msg.T("fault.runtime_error", msg=rec.get("msg")))
            elif ev == "app_exit":
                p = run.host.proc
                if not run.quiet and p is not None and p.returncode is not None:
                    tail = rec.get("stderr") or []
                    self._spawn(self._fault(run, msg.T("fault.process_exit", code=rec.get("code"), tail=": " + tail[-1] if tail else "")))
            elif rec.get("method") == "show":
                res = rec.get("result") or {}
                if rec.get("ok") and res.get("ok") is not False:
                    run.streak = 0
                    self._shown(run, rec.get("target"))
                else:
                    err = res.get("error") or rec.get("error") or "refused"
                    run.errors.append("picture refused: %s" % err)
                    self._count(run, msg.T("fault.rejected", err=err))
        except Exception as e:  # noqa: BLE001
            self.hub.trace.emit("deploy_error", where="trace", msg="%s: %s" % (type(e).__name__, e))

    def _count(self, run, why):
        run.streak += 1
        if run.streak >= self.fault_threshold:
            self._spawn(self._fault(run, msg.T("fault.streak", n=run.streak, why=why)))

    def _shown(self, run, node):
        rec = self.data["deployments"].get(run.app)
        if rec is None or node not in run.targets:
            return
        now = self.clock()
        run.last_show[node] = now
        rec["last_update"][node] = now
        self.save()
        if node in run.evidence_pending:
            run.evidence_pending.discard(node)
            self._spawn(self._capture(run, node))
        elif self._sleepy(node):
            self._spawn(self._capture_wake(run, node))

    async def _capture_wake(self, run, node):
        """A device that sleeps between wake-ups was just given a picture by its app (this is only called for a show that the device accepted:
        a show held back by a screen schedule never gets here). Read the screen back once, now, while the device is still awake, and keep it as
        the evidence (the same PNG and facts as the read-back after an install). One try, no hold and no retry: the device is not kept awake
        for it and goes back to sleep on its own time. When the read does not work out in time it is skipped without a word."""
        if node in self._waking:
            self._waking[node] = True          # the picture changed again during the read: read once more at the end
            return
        self._waking[node] = False
        try:
            while True:
                await self._read_wake(run, node)
                if not self._waking[node]:
                    return
                self._waking[node] = False
        except Exception as e:  # noqa: BLE001  a read-back that fails must never become an error of the app or the Hub
            self.hub.trace.emit("deploy_error", where="wake_read", msg="%s: %s" % (type(e).__name__, e))
        finally:
            self._waking.pop(node, None)

    def _current(self, run):
        """The record of the app while `run` is what runs of it. None once it was stopped, removed or replaced (another version, other settings): what was read of a screen for it is not
        evidence of what runs now, and the record is the same one."""
        rec = self.data["deployments"].get(run.app)
        return rec if rec is not None and not run.stopping and self.runs.get(run.app) is run else None

    async def _read_wake(self, run, node):
        def live():
            rec = self._current(run)
            return rec if rec is not None and rec["state"] == "active" else None
        nid, screen = self._online().get(node), self._cap(node, "display.scene")
        if live() is None or nid is None or screen is None or "snapshot" not in screen["methods"]:        # not readable: _capture has noted it
            return
        try:
            s = await asyncio.wait_for(self.caller.call(nid, screen["id"], "snapshot", {}), self.wake_read_seconds)
        except (RuntimeError, asyncio.TimeoutError):
            return
        rec = live()
        if rec is None or self._online().get(node) != nid:
            return
        rec["evidence"][node] = self._evidence(rec, node, nid, s)
        self.save()

    # ================================================================ 讀回畫面

    async def _capture(self, run, node, attempts=3):
        """從節點即時讀回畫面當證據（display.scene.snapshot）：存 PNG、記 node id／boot id／sha256。"""
        rec = self._current(run)
        if rec is None:
            return None
        ev, last, code = None, "", None
        for i in range(attempts):
            nid = self._online().get(node)
            screen = self._cap(node, "display.scene")
            if nid is None or screen is None:
                last, code = msg.T("evidence.offline"), "offline"
                break
            if "snapshot" not in screen["methods"]:
                last, code = msg.T("evidence.no_snapshot"), "no_snapshot"
                break
            try:
                s = await self.caller.call(nid, screen["id"], "snapshot", {})
            except RuntimeError as e:
                last, code = str(e), None
                await asyncio.sleep(0.2)
                continue
            if self._current(run) is None:
                return None
            ev = self._evidence(rec, node, nid, s)
            break
        if self._current(run) is None:
            return None
        if ev is None:
            ev = {"readback": "unavailable", "reason": msg.say(last or msg.T("evidence.none"), "en"), "reason_code": code or ("none" if not last else None),
                  "node": node, "at": self.clock()}
        cur = rec["evidence"].get(node)
        if ev.get("readback") != "unavailable" or cur is None or cur.get("readback") == "unavailable":
            rec["evidence"][node] = ev          # 讀不到時不蓋掉之前讀回過的好證據
            self.save()
        return ev

    def _evidence(self, rec, node, nid, s):
        from cli import imaging
        d = self.hub.directory.nodes.get(nid, {})
        verified = imaging.sha256(s["pixels"]) == s["sha256"]
        identity_ok = s["node_id"] == nid and s["boot_id"] == d.get("boot_id")
        png = self.state.evidence_dir(rec["app"]) / ("%s-%s.png" % (rec["short"], node))
        self.state.storage.run(store_picture, png, s)      # before the state that names it, which is saved after this
        kind = self._kind_of(node)
        return {"node": node, "node_id": "0x%016x" % s["node_id"],
                "boot_id": s["boot_id"], "sha256": s["sha256"], "sha256_verified": verified, "identity_matches_pool": identity_ok,
                "width": s["width"], "height": s["height"], "png": str(png.relative_to(self.state.path)), "at": self.clock(),
                "node_kind": kind, "real_device": kind in P.REAL_KINDS}

    @staticmethod
    def _ev_view(ev, lang=None):
        """The evidence as it is shown: the words are put in the asker's language here (the state keeps only codes and facts)."""
        if not ev:
            return ev
        out = dict(ev)
        if ev.get("readback") == "unavailable":
            if ev.get("reason_code") in ("offline", "none", "no_snapshot"):
                out["reason"] = msg.say(msg.T("evidence." + ev["reason_code"]), lang)
            return out
        out["source"] = msg.say(msg.T("evidence.source"), lang)
        kind = ev.get("node_kind")
        out["note"] = "" if ev.get("real_device") or kind not in P.DEVICE_KINDS else msg.say(msg.T("evidence.not_physical", kind=msg.T("kindlabel." + kind)), lang)
        return out

    async def _wait_pictures(self, run, timeout):
        """等在線的（不深睡的）裝置各畫出第一張並讀回；睡覺中的不等。
        Only the one who asked waits: call this without `_mut`. The app may be stopped, replaced or removed meanwhile, and that ends the wait, once it is done: before that the record
        still tells the state from before."""
        if not timeout > 0:                     # also when it is no number
            return
        end = time.monotonic() + min(timeout, MAX_WAIT)
        while time.monotonic() < end and not run.stopping:
            rec = self.data["deployments"].get(run.app)
            if rec is None:
                return
            online = self._online()
            want = [t for t in run.targets if t in online and not self._sleepy(t)]
            if not want or (all(t in rec["evidence"] for t in want) and run.host is not None):
                return
            await asyncio.sleep(0.05)
        if run.stopping:
            await run.settled.wait()

    # ================================================================ 啟動、重啟、停止、故障

    def _spec(self, app, sha):
        key = (app, sha)
        if key not in self._specs:
            self._specs[key] = load_app(self.state.version_dir(app, sha))
        return self._specs[key]

    def _effective_settings(self, rec, spec):
        base = dict(spec["settings"])
        for k, v in rec.get("settings", {}).items():
            if k in base:
                base[k] = v
        return base

    def _make_host(self, rec, run):
        spec = self._spec(rec["app"], rec["version"])
        targets = set(run.targets)
        host = AppHost(self.hub, self.state.version_dir(rec["app"], rec["version"]), self.rt_path,
                       virtual_clock=self.virtual_clock, store_dir=self.state.path / "appdata",
                       select=lambda name, need, found: P.select_caps(need, found, targets))
        host.spec["settings"] = self._effective_settings(rec, spec)
        host.ep.approved = frozenset(rec["approved_permissions"])       # what the owner said yes to goes with this installed copy, not with the app's id
        host.on_first_word = lambda: self._is_up(run, host)
        return host

    async def _launch(self, app):
        rec = self.data["deployments"][app]
        run = Run(app, rec["version"], rec["targets"])
        self.runs[app] = run
        self.starts.begin(app)
        try:       # 版本是 git commit，內容不會變：狀態目錄裡的資料夾不見了就從 git 再取一次
            await asyncio.to_thread(SRC.extract, self._repo(app), rec["version"], self.state.version_dir(app, rec["version"]))
        except SRC.SourceError as e:
            async with run.lock:
                await self._fault_locked(run, msg.T("fault.files_missing", short=rec["short"], err=e))
            return run
        await self._reconcile(run)
        return run

    def _due(self, run):
        """The devices for which this Run has to start its process (again): it has none and a device is there, or one is there that the process does not know. None: nothing to start."""
        present = set(self._online()) & set(run.targets)
        return present if present and (run.host is None or present - run.seen) else None

    def _is_up(self, run, host):
        if run.newest is host and not run.stopping:        # not the last words of a process that is being replaced
            self.starts.over(run.app, True)

    def _kick(self, run):
        if run.stopping:
            return
        if self._due(run):
            self.starts.go_on(run.app)
        if run.timer is not None:
            run.timer.cancel()
        run.timer = asyncio.get_running_loop().call_later(self.debounce, lambda: self._spawn(self._reconcile(run)))

    async def _reconcile(self, run):
        """讓執行中的狀態追上「該有的樣子」：能力到齊就啟動；有新的上線裝置出現（例如剛醒來的節點）就重綁。"""
        async with run.lock:
            rec = self.data["deployments"].get(run.app)
            if run.stopping or rec is None or rec["state"] != "active" or self.runs.get(run.app) is not run:
                return
            present = self._due(run)
            if present is None:                      # the devices are asleep, or the process knows them all
                if run.host is None or run.host.spoke:
                    self.starts.over(run.app, run.host is not None)
                return
            self.starts.go_on(run.app)               # not a new start: a device that wakes does not give an app that says nothing another START_LIMIT
            if run.host is None:
                try:
                    host = run.newest = self._make_host(rec, run)
                except AppError as e:
                    await self._fault_locked(run, msg.T("fault.start_failed", err=e))
                    return
                except Exception as e:  # noqa: BLE001 綁定時的意外不能無聲消失（部署會看起來「在跑」卻沒有行程）
                    await self._fault_locked(run, msg.T("fault.start_failed", err="%s: %s" % (type(e).__name__, e)))
                    return
                if not host.needs_met():
                    # 裝置已經在線卻起不來：明說未運行（原因＋trace），不要默默等下一次目錄變化。
                    # 名單要列「不在線上、害它起不來的」裝置（targets 減在線的），不是在線的那幾台。
                    missing = sorted(set(run.targets) - present)
                    self._note_not_running(run.app, msg.T("fault.needs_unmet", app=run.app, list=", ".join(missing)), missing)
                    self.starts.over(run.app, False)
                    return
                try:
                    await host.start()
                except AppError as e:
                    await self._fault_locked(run, msg.T("fault.start_failed", err=e))
                    return
                except Exception as e:  # noqa: BLE001
                    await self._fault_locked(run, msg.T("fault.start_failed", err="%s: %s" % (type(e).__name__, e)))
                    return
                run.host, run.seen = host, present
                self._clear_not_running(rec)
                self.hub.trace.emit("deploy_up", app=run.app, version=rec["short"], targets=run.targets)
            else:
                run.quiet = True
                try:
                    old, run.host, run.newest = run.host, None, None
                    await old.stop()
                    host = run.newest = self._make_host(rec, run)
                    await host.start()
                except AppError as e:
                    await self._fault_locked(run, msg.T("fault.rebind_failed", err=e))
                    return
                except Exception as e:  # noqa: BLE001
                    await self._fault_locked(run, msg.T("fault.rebind_failed", err="%s: %s" % (type(e).__name__, e)))
                    return
                finally:
                    run.quiet = False
                run.host, run.seen = host, present
                self._clear_not_running(rec)
                self.hub.trace.emit("deploy_rebind", app=run.app, version=rec["short"], nodes=sorted(present))

    def _note_not_running(self, app, reason, targets):
        """部署明說「未運行」：原因（訊息碼，可翻譯）寫進部署紀錄、trace 一筆 deploy_not_running。
        同理由＋同目標重複發生只記一次（目錄變化會反覆叫 _reconcile）。真的起來時 _clear_not_running 清掉。"""
        rec = self.data["deployments"].get(app)
        if rec is None or rec["state"] != "active" or self.ending():
            return
        entry = {"reason": msg.say(reason, "en"), "reason_tr": msg.dump(reason), "at": self.clock(), "targets": sorted(targets)}
        cur = rec.get("not_running")
        if cur is not None and cur.get("reason") == entry["reason"] and cur.get("targets") == entry["targets"]:
            return
        rec["not_running"] = entry
        self.save()
        self.hub.trace.emit("deploy_not_running", app=app, reason=entry["reason"], targets=entry["targets"])

    def _clear_not_running(self, rec):
        if rec.pop("not_running", None) is not None:
            self.save()

    @contextlib.asynccontextmanager
    async def _ending(self, app, again=False):
        """The one way to end the Run of an app from outside (stop, remove, replace, try again, close the Hub): its process is ended, then the body writes the record, and only then
        those who wait for this Run's pictures go on. Gives the Run, or None when there is none.
        `again`: the caller launches the app again right after this, so from here on it is starting; without it nobody has to wait for the app any more."""
        run = self.runs.pop(app, None)
        if again:
            self.starts.begin(app)
        try:
            if run is not None:
                await self._halt(run)
            yield run
        except BaseException:
            again = False
            raise
        finally:
            if run is not None:
                run.settled.set()
            if not again:
                self.starts.over(app, False)

    async def _end(self, app):
        async with self._ending(app):
            pass

    async def _halt(self, run):
        """結束一個 Run（停止、被取代、Hub 關閉）：停掉行程，不動裝置上的畫面。"""
        run.stopping = True
        if run.timer is not None:
            run.timer.cancel()
        async with run.lock:
            host, run.host = run.host, None
            if host is not None:
                run.quiet = True
                try:
                    await host.stop()
                except Exception as e:  # noqa: BLE001
                    self.hub.trace.emit("deploy_error", where="stop", app=run.app, msg="%s: %s" % (type(e).__name__, e))

    async def _fault(self, run, reason):
        async with run.lock:
            await self._fault_locked(run, reason)

    async def _fault_locked(self, run, reason):
        """連續出錯或行程掛掉：停掉這個小專案、標為故障、不自動重啟。裝置保留最後一張正確的畫面，其他小專案完全不受影響。"""
        rec = self.data["deployments"].get(run.app)
        if run.stopping or rec is None or self.runs.get(run.app) is not run or self.ending():
            return
        run.stopping = True
        try:
            if run.timer is not None:
                run.timer.cancel()
            host, run.host = run.host, None
            if host is not None:
                run.quiet = True
                try:
                    await host.stop()
                except Exception:  # noqa: BLE001
                    pass
            if self.ending():                          # the process went first, the word that the Hub is to end came right after it
                return
            rec["state"] = "faulted"
            rec.pop("not_running", None)               # 故障已是更強的狀態，未運行說明不再重複
            # the state keeps the reason as a message code (put into words when somebody asks), plus its English text for people who read the file
            rec["fault"] = {"reason": msg.say(reason, "en"), "reason_tr": msg.dump(reason), "at": self.clock(), "consecutive": run.streak, "errors": list(run.errors)}
            self.save()
        finally:
            run.settled.set()
            self.starts.over(run.app, False)
        self.hub.trace.emit("deploy_fault", app=run.app, version=rec["short"], reason=rec["fault"]["reason"], consecutive=run.streak)

    # ================================================================ 規劃：檢查

    def _claims_map(self, exclude=None):
        """{(節點, 能力 id): app}：目前被哪個小專案佔著（停止的不算；故障的還算，畫面還是它的）。草稿不在這裡：它只跑在自己 App 的試跑複製品上，不會和誰搶螢幕。"""
        caps, out = self._known(), {}
        for app, rec in self.data["deployments"].items():
            if app == exclude or rec["state"] == "stopped":
                continue
            try:
                pl = P.plan(self._spec(app, rec["version"]), rec["targets"], caps)
            except (AppError, KeyError, OSError):
                continue
            for node, cap, _ in P.claims(pl):
                skip, name = self.sched.claim_name(node, cap, app, exclude)       # 同一個螢幕排程的頁面互相不算衝突
                if not skip:
                    out.setdefault((node, cap), name)
        return out

    def _node_view(self, name, caps, fit=None, claims=None):
        info = self.data["nodes"].get(name, {})
        online = name in self._online()
        sleepy = self._sleepy(name, caps)
        kind = self._kind_of(name, caps)
        claims = claims if claims is not None else self._claims_map()
        mine = [c for c in caps if c.node_name == name]
        now = self.clock()
        sim = next((c for c in mine if c.kind == "sim.control"), None)
        v = {"name": name, "node_id": "0x%016x" % ids.node_id_for(name), "board": info.get("board") or (mine[0].board if mine else ""),
             "kind": kind, "kind_label": P.kind_label(kind), "real_device": kind in P.REAL_KINDS, "fleet": self.tryout.has(name),
             "owner": self.tryout.owner_of(name), "source": self.tryout.source_of(name),
             "engine": (sim.spec.get("engine") or "scene") if sim else None,         # what runs in a simulated device; known while it sleeps too
             "online": online, "sleepy": sleepy, "asleep": sleepy and not online, "boot_id": info.get("boot_id"),
             "last_seen_at": info.get("last_seen"), "next_wake_at": info.get("next_wake_at"),
             "wake_in_seconds": max(0, int(info["next_wake_at"] - now)) if info.get("next_wake_at") else None,
             "link": self._link(info, online, sleepy, now),
             "caps": [{"id": c.id, "kind": c.kind, "label": P.label(c.kind), "used_by": claims.get((name, c.id))} for c in mine],
             "used_by": sorted({a for (n, _), a in claims.items() if n == name})}
        if fit is not None:
            v["fits"], v["reasons"] = fit
        return v

    @staticmethod
    def _link(info, online, sleepy, now):
        """online／sleeping（睡覺中，還沒過預期醒來的時間）／overdue（過了預期時間還沒醒）／lost（超過預期的兩倍）／offline。"""
        if online:
            return "online"
        if not sleepy:
            return "offline"
        at, secs = info.get("next_wake_at"), info.get("hint_seconds")
        if not at or not secs:
            return "sleeping"
        if now <= at:
            return "sleeping"
        return "overdue" if now - info["hint_at"] <= 2 * secs else "lost"

    def _validate_settings(self, spec, values, stored=None):
        """weave deploy set 與上線檢查用的設定值驗證：有宣告的照宣告（hub/settingsdecl.py，裝置端同一份規則），舊寫法只比型別。`stored`: the overrides it already has."""
        return settingsdecl.check_values(spec, values, stored)

    async def _check_core(self, app, version, nodes, rec, settings=None, recheck=False, sim=True, why_sim_skipped=None):
        """上線前檢查的完整結果。ok＝照這個條件現在上線會成功（有人佔用或要確認權限也算不成功，deploy 再依 replace／confirm 放行）。"""
        out = {"ok": False, "app": app, "version": None, "short": None, "subject": None, "dirty": False, "message": "",
               "reasons": [], "warnings": [], "nodes": [], "targets": [], "missing": [], "conflicts": [], "permissions": {},
               "needs_confirm": [], "sim_check": {"state": "not_run"}, "settings": {}, "bindings": [], "_hard": False}
        hard = out["reasons"]
        try:
            SRC.check_app_name(app)
            sha = await asyncio.to_thread(SRC.resolve, self._repo(app), version)
            out["version"], out["short"] = sha, sha[:8]
            out["subject"] = await asyncio.to_thread(SRC.subject, self._repo(app), sha)
            out["dirty"] = await asyncio.to_thread(SRC.dirty, self._repo(app))
            if out["dirty"]:
                out["warnings"].append(msg.M("check.dirty", where=self._repo(app).path or app, short=sha[:8]))
            vdir = await asyncio.to_thread(SRC.extract, self._repo(app), sha, self.state.version_dir(app, sha))
            spec = self._spec(app, sha) if (app, sha) in self._specs else load_app(vdir)
            self._specs[(app, sha)] = spec
        except SRC.SourceError as e:
            out["code"], out["_hard"] = ("bad_version" if version else "no_such_app"), True
            hard.append(str(e))
            out["message"] = str(e)
            return out
        except AppError as e:
            out["code"], out["_hard"] = "blocked", True
            hard.append(str(e) if isinstance(e, ContractTooOld) else msg.M("check.bad_app_toml", err=e))
            out["message"] = hard[-1]
            return out
        if spec["id"] != app:
            out["code"], out["_hard"] = "blocked", True
            hard.append(msg.M("check.id_mismatch", id=spec["id"], folder=app))
            out["message"] = hard[-1]
            return out
        overrides = dict((rec or {}).get("settings", {}))
        bad = self._validate_settings(spec, settings, overrides)
        if bad:
            out["code"], out["_hard"] = "bad_settings", True
            hard.extend(bad)
            out["message"] = bad[0]
            return out
        overrides.update(settings or {})
        overrides = {k: v for k, v in overrides.items() if k in spec["settings"]}
        out["settings"] = {"defaults": spec["settings"], "overrides": overrides, "effective": {**spec["settings"], **overrides}}
        # ---- 裝置
        caps = self._known()
        names = self._known_names(caps)
        claims = self._claims_map(exclude=app)
        for name in names:
            fit = P.node_fit(spec, name, caps)
            if self.tryout.owner_of(name):                   # a trial device belongs to its app's draft: nothing is installed on it
                fit = (False, [msg.M("check.trial_device", app=self.tryout.owner_of(name))])
            out["nodes"].append(self._node_view(name, caps, fit, claims))
        view = {n["name"]: n for n in out["nodes"]}
        targets = []
        for t in nodes:
            if t not in view:
                hard.append(msg.M("check.unknown_device", name=t, known=names or msg.M("settings.none")))
            elif not view[t]["fits"]:
                for r in view[t]["reasons"]:
                    hard.append("%s: %s" % (t, r))
            else:
                targets.append(t)
        out["targets"] = list(nodes)
        if not nodes:
            hard.append(msg.M("check.no_targets"))
        pl = P.plan(spec, targets, caps)
        out["missing"] = P.missing_needs(pl)
        for m in out["missing"]:
            hard.append(msg.M("check.missing", what=m["label"], why=m["reason"]))
        out["bindings"] = [{"need": i["name"], "kind": i["kind"], "label": P.label(i["kind"]), "count": i["count"],
                            "optional": i["optional"], "bound": [P.cap_name(c) for c in i["bound"]],
                            "borrowed": [P.cap_name(c) for c in i["borrowed"]]} for i in pl]
        # ---- 佔用
        for node, cap, kind in P.claims(pl):
            owner = claims.get((node, cap))
            if owner:
                out["conflicts"].append({"node": node, "cap": cap, "kind": kind, "label": P.label(kind), "used_by": owner,
                                         "text": msg.M("check.in_use", node=node, what=P.label(kind), owner=owner)})
                if owner.startswith(SCHEDULE_PREFIX):
                    out["conflicts"][-1]["schedule"] = owner[len(SCHEDULE_PREFIX):]
        # ---- 權限
        uses = P.perms_used(spec)
        approved = list((rec or {}).get("approved_permissions", []))
        new = [u for u in uses if u not in approved] if rec else []
        waiting = self.hub.policy.needs_yes(uses, approved)             # classes in mode ask (hub/perms.py), on a first install too
        out["needs_confirm"] = [u for u in uses if u in new or u in waiting]
        out["permissions"] = {"uses": uses, "approved": approved, "new": new, "labels": P.perm_labels(),
                              "first_time": rec is None}
        # ---- 模擬檢查
        if hard:
            out["sim_check"] = {"state": "not_run", "why": msg.M("sim.not_run")}
        elif not sim:
            out["sim_check"] = {"state": "skipped", "why": why_sim_skipped or msg.M("sim.not_requested")}
        elif not self.sim_check:
            out["sim_check"] = {"state": "skipped", "why": msg.M("sim.disabled")}
        else:
            sc = await self.tryout.check(app, sha, vdir, targets, caps, pl, out["settings"]["effective"], recheck)
            out["sim_check"] = sc = sc or {"state": "skipped", "ok": True, "why": msg.M("sim.not_here")}
            if not sc.get("ok"):
                out["code"] = "sim_failed"
                for r in (sc.get("reasons") or []) + [msg.M("sim.error", err=e) for e in sc.get("errors", [])] + \
                         [msg.M("sim.rejected", err=e) for e in sc.get("rejected", [])]:
                    hard.append(r)
                if not hard:
                    hard.append(msg.M("sim.failed"))
            out["warnings"].extend(sc.get("warnings", []))
        if not hard and P.system_needs(spec, targets, caps, library.service_kinds()):       # it fits and it works, but not as a process of the Hub: this kind of install would leave it waiting for ever
            out["code"] = "on_device"
            hard.append(msg.M("check.on_device", app=app, node=targets[0]))
        out["_hard"] = bool(hard)
        if hard and "code" not in out:
            out["code"] = "blocked"
        if out["conflicts"] and "code" not in out:
            out["code"] = "conflict"
        elif out["needs_confirm"] and "code" not in out:
            out["code"] = "needs_confirm"
        out["ok"] = not hard and not out["conflicts"] and not out["needs_confirm"]
        out["message"] = self._check_message(out)
        return out

    def _check_message(self, c):
        if c["ok"]:
            return msg.M("check.ok", app=c["app"], short=c["short"], targets=c["targets"])
        if c["reasons"]:
            return msg.M("check.blocked", first=c["reasons"][0], more=msg.M("check.more", n=len(c["reasons"]) - 1) if len(c["reasons"]) > 1 else "")
        if c["conflicts"]:
            return msg.M("check.conflict", list=[x["text"] for x in c["conflicts"]])
        if c["needs_confirm"]:
            labels = c["permissions"]["labels"]
            return msg.M("check.needs_confirm", list=[labels[p] for p in c["needs_confirm"]])
        return msg.M("check.cannot")

    # ================================================================ 上線／回到上一版

    def _fail(self, code, message, reasons=None, **extra):
        r = {"ok": False, "code": code, "message": message, "reasons": reasons or [], "conflicts": [], "needs_confirm": []}
        r.update(extra)
        return r

    def _distinct_versions(self, rec):
        seen, out = set(), []
        for h in rec["history"]:
            if h["version"] not in seen:
                seen.add(h["version"])
                out.append(h)
        return out

    async def _deploy(self, app, version, nodes, replace, confirm, settings, recheck, wait, action):
        async with self._mut:
            r = await self._deploy_locked(app, version, nodes, replace, confirm, settings, recheck, action)
            run = self.runs.get(app) if r["ok"] else None
        return await self._with_pictures(r, run, wait)

    async def _with_pictures(self, r, run, wait):
        """The answer `r` of an install that has begun, once its first pictures are there or the wait is over. Everybody's installs share `_mut`, so it is not held here."""
        if run is not None:
            await self._wait_pictures(run, wait)
            r["deployment"] = self._describe(run.app) if run.app in self.data["deployments"] else None
        return r

    async def _deploy_locked(self, app, version, nodes, replace, confirm, settings, recheck, action):
        """上線的本體（呼叫端已經拿著 _mut；螢幕排程一次上好幾頁時也走這裡）。Waits for no picture."""
        rec = self.data["deployments"].get(app)
        if nodes is None:
            nodes = list(rec["targets"]) if rec else []
        nodes = list(dict.fromkeys(nodes))
        c = await self._check_core(app, version, nodes, rec, settings, recheck, sim=(action == "deploy"),
                                   why_sim_skipped=msg.M("sim.rollback"))
        pub = {**{k: v for k, v in c.items() if k != "_hard"}, "settings": settingsdecl.shown(c["settings"])}
        if c["_hard"]:
            return self._fail(c.get("code", "blocked"), c["message"], c["reasons"], check=pub)
        if c["conflicts"] and not replace:
            return self._fail("conflict", self._check_message(c), [x["text"] for x in c["conflicts"]],
                              conflicts=c["conflicts"], check=pub)
        missing_confirm = [p for p in c["needs_confirm"] if p not in (confirm or [])]
        if missing_confirm:
            return self._fail("needs_confirm", self._check_message({**c, "needs_confirm": missing_confirm}),
                              needs_confirm=missing_confirm, check=pub)
        sha, spec = c["version"], self._spec(app, c["version"])
        # ---- 放行：開始換
        for conflict_app in sorted({x["used_by"] for x in c["conflicts"]}):
            if conflict_app.startswith(SCHEDULE_PREFIX):           # 佔著的是螢幕排程：整個排程拆掉（裡面的頁面撤下）
                await self.sched.drop(conflict_app[len(SCHEDULE_PREFIX):], by=app)
                continue
            await self._displace(conflict_app, {x["node"] for x in c["conflicts"] if x["used_by"] == conflict_app}, app)
        async with self._ending(app, again=True):
            now = self.clock()
            if rec is None:
                rec = {"app": app, "targets": [], "approved_permissions": [], "settings": {}, "history": []}
                self.data["deployments"][app] = rec
            overrides = c["settings"]["overrides"]
            rec.update(version=sha, short=sha[:8], subject=c["subject"], targets=nodes, state="active", fault=None,
                       deployed_at=now, permissions=c["permissions"]["uses"], settings=overrides, evidence={}, last_update={},
                       summary=spec["summary"], sim_check={k: c["sim_check"].get(k) for k in ("state", "ok", "at", "key", "boards", "pictures", "seconds")})
            rec["approved_permissions"] = [p for p in self.c["permissions"] if p in set(rec["approved_permissions"]) | set(c["permissions"]["uses"])]
            rec["history"].insert(0, {"version": sha, "short": sha[:8], "subject": c["subject"], "at": now, "action": action, "targets": nodes})
            del rec["history"][HISTORY_MAX:]
            self.save()
        await self._prune(app, rec)
        self.hub.trace.emit("deploy_" + action, app=app, version=sha[:8], targets=nodes)
        await self._launch(app)
        return {"ok": True, "message": msg.M("deploy.rolled_back" if action == "rollback" else "deploy.done", app=app, short=sha[:8], subject=c["subject"] or msg.M("deploy.no_subject")),
                "reasons": [], "conflicts": [], "needs_confirm": [], "check": pub, "deployment": self._describe(app)}

    async def _displace(self, app, nodes, by):
        """被別的小專案取代：這些裝置從它的上線清單拿掉；清單空了就停掉它。"""
        await self._take_off(app, nodes, "displaced", msg.T("deploy.displaced", by=by, nodes=sorted(nodes)))
        self.hub.trace.emit("deploy_displaced", app=app, nodes=sorted(nodes), by=by)

    async def _take_off(self, app, nodes, action, why, keep_empty=True, relaunch=True, keep_shown=False):
        """Take these devices out of an app's install list (the caller holds `_mut`). The others are not reinstalled: the app's process is started again on the
        devices that are left (it binds "all screens" when it starts), the devices keep their last picture. Without any left the app is stopped and its record stays
        (`keep_empty`) or its record goes. `why` is the history note (text, or a message that is written in English into the record).
        keep_shown: the devices that are left keep what is known of them (they show the app's picture and have their read-back), so they stay "running" while the process starts again."""
        rec = self.data["deployments"].get(app)
        if rec is None:
            return
        subject = why if isinstance(why, str) else msg.say(why, "en")
        rec["targets"] = [t for t in rec["targets"] if t not in nodes]
        rec["history"].insert(0, {"version": rec["version"], "short": rec["short"], "subject": subject, "at": self.clock(), "action": action, "targets": list(rec["targets"])})
        del rec["history"][HISTORY_MAX:]
        again = bool(rec["targets"]) and relaunch and rec["state"] == "active"
        async with self._ending(app, again=again) as old:
            if rec["targets"]:
                rec["evidence"] = {k: v for k, v in rec["evidence"].items() if k in rec["targets"]}
                rec["last_update"] = {k: v for k, v in rec["last_update"].items() if k in rec["targets"]}
            elif keep_empty:
                rec["state"], rec["fault"] = "stopped", None
            else:
                del self.data["deployments"][app]
            self.save()
        if again:
            run = await self._launch(app)
            if keep_shown and old is not None:
                run.last_show.update({n: t for n, t in old.last_show.items() if n in rec["targets"]})
                run.evidence_pending -= {n for n in rec["targets"] if n in rec["evidence"]}

    async def _prune(self, app, rec):
        """只留最近 keep_versions 個上線過的版本；其他的版本資料夾刪掉（剛取出、還沒用的也一起；prune_min_age 秒內才取出的不動）。"""
        keep = {h["version"] for h in self._distinct_versions(rec)[:self.keep_versions]} | {rec["version"]}
        base = self.state.path / "versions" / app
        if not base.is_dir():
            return
        for d in base.iterdir():
            if d.name not in keep and d.is_dir() and time.time() - d.stat().st_mtime >= self.prune_min_age:
                self._specs.pop((app, d.name), None)
                await self.state.storage.run(remove_folder, d)

    # ================================================================ 對外的方法（契約 hub.deploy）

    async def m_nodes(self, a):
        caps, claims = self._known(), self._claims_map()
        return {"nodes": [self._node_view(n, caps, None, claims) for n in self._known_names(caps)]}

    async def m_versions(self, a):
        app = a["app"]
        rec = self.data["deployments"].get(app)
        try:
            SRC.check_app_name(app)
            rows = await asyncio.to_thread(SRC.log, self._repo(app), a.get("limit") or 20)
            dirty = await asyncio.to_thread(SRC.dirty, self._repo(app))
        except SRC.SourceError as e:
            return {"ok": False, "message": str(e), "versions": [], "current": None, "history": [], "dirty": False}
        live = rec["version"] if rec else None
        cids = await asyncio.to_thread(SRC.content_ids, self._repo(app), [r["version"] for r in rows] + ([live] if live else []))
        for r in rows:
            r["online"] = r["version"] == live
            r["deployed_before"] = bool(rec) and any(h["version"] == r["version"] for h in rec["history"])
            r["same_content"] = bool(live) and cids.get(r["version"]) is not None and cids.get(r["version"]) == cids.get(live)
        out = {"ok": True, "message": msg.M("versions.count", app=app, n=len(rows)), "versions": rows, "dirty": dirty,
               "history": self._distinct_versions(rec)[:self.keep_versions] if rec else []}
        if live:
            out["current"] = live
        return out

    async def m_check(self, a):
        rec = self.data["deployments"].get(a["app"])
        nodes = a.get("nodes")
        if nodes is None:
            nodes = list(rec["targets"]) if rec else []
        c = await self._check_core(a["app"], a.get("version"), list(dict.fromkeys(nodes)), rec, None, bool(a.get("recheck")),
                                   sim=a.get("sim") is not False)
        c.pop("_hard", None)
        c.pop("code", None)
        return {**c, "settings": settingsdecl.shown(c["settings"])}

    async def m_deploy(self, a):
        return await self._deploy(a["app"], a.get("version"), a.get("nodes"), bool(a.get("replace")), a.get("confirm") or [],
                                  a.get("settings"), bool(a.get("recheck")), a.get("wait", DEFAULT_WAIT), "deploy")

    async def m_rollback(self, a):
        app = a["app"]
        rec = self.data["deployments"].get(app)
        if rec is None:
            return self._fail("not_deployed", msg.M("rollback.never", app=app))
        past = [h for h in self._distinct_versions(rec)[:self.keep_versions]
                if h["version"] != rec["version"] and self.state.version_dir(app, h["version"]).exists()]
        if a.get("to"):
            want = str(a["to"])
            hit = [h for h in self._distinct_versions(rec)[:self.keep_versions] if h["version"].startswith(want)]
            if not hit:
                names = [h["short"] for h in self._distinct_versions(rec)[:self.keep_versions]]
                return self._fail("no_previous", msg.M("rollback.not_recent", want=want, have=names or msg.M("settings.none")))
            target = hit[0]["version"]
        else:
            if not past:
                return self._fail("no_previous", msg.M("rollback.only_one", app=app))
            target = past[0]["version"]
        return await self._deploy(app, target, list(rec["targets"]), bool(a.get("replace")), [], None, False,
                                  a.get("wait", DEFAULT_WAIT), "rollback")

    async def m_stop(self, a):
        """Stop an app. `nodes`: only on those devices (they are taken off the install list, the others keep running it; no devices left = stopped as a whole);
        omitted: on every device."""
        async with self._mut:
            app = a["app"]
            rec = self.data["deployments"].get(app)
            if rec is None:
                return self._fail("not_deployed", msg.M("not_installed", app=app))
            nodes = list(dict.fromkeys(a.get("nodes") or []))
            if a.get("nodes") is not None and not nodes:
                return self._fail("no_targets", msg.M("stop.no_devices"))
            rest, unknown = P.without(rec["targets"], nodes) if nodes else (None, [])
            if unknown:
                return self._fail("not_there", msg.M("stop.not_there", app=app, nodes=unknown), [msg.M("stop.not_there", app=app, nodes=unknown)])
            if rest:                                   # some devices stay: the others are not touched
                await self._take_off(app, nodes, "stopped_on", msg.T("deploy.stopped_on", nodes=sorted(nodes)), relaunch=rec["state"] == "active", keep_shown=True)
                self.hub.trace.emit("deploy_stop_nodes", app=app, nodes=sorted(nodes))
                return {"ok": True, "message": msg.M("stop.done_on", app=app, nodes=sorted(nodes)), "reasons": [],
                        "conflicts": [], "needs_confirm": [], "deployment": self._describe(app)}
            async with self._ending(app):
                rec["state"], rec["fault"] = "stopped", None
                self.save()
            self.hub.trace.emit("deploy_stop", app=app, version=rec["short"])
            return {"ok": True, "message": msg.M("stop.done", app=app), "reasons": [],
                    "conflicts": [], "needs_confirm": [], "deployment": self._describe(app)}

    async def m_remove(self, a):
        """Take an app off devices. When no device is left, nothing of the install stays (record, versions, evidence; the app's data only when asked)."""
        async with self._mut:
            app = a["app"]
            rec = self.data["deployments"].get(app)
            if rec is None:
                return self._fail("not_deployed", msg.M("not_installed", app=app))
            nodes = list(rec["targets"]) if a.get("nodes") is None else list(dict.fromkeys(a["nodes"]))
            strange = [n for n in nodes if n not in rec["targets"]]
            if strange or (not nodes and rec["targets"]):
                return self._fail("bad_node", msg.M("remove.not_there", app=app, nodes=strange) if strange else msg.M("remove.no_nodes"))
            keys = [k for k in self.sched.keys_for_app(app) if self.sched.table[k]["node"] in nodes]
            if keys:
                return self._fail("scheduled", msg.M("remove.scheduled", app=app, screens=keys))
            left = [t for t in rec["targets"] if t not in nodes]
            if left and a.get("delete_data"):
                return self._fail("data_in_use", msg.M("remove.data_in_use", app=app, nodes=left))
            await self._take_off(app, nodes, "removed", rec["subject"], keep_empty=False)
            if not left:
                store = self.state.path / "appdata" / (app + ".json")
                for d in (self.state.path / "versions" / app, self.state.evidence_dir(app)):
                    await self.state.storage.run(remove_folder, d)       # in its turn: after a picture that is still on its way into it
                for key in [k for k in self._specs if k[0] == app]:
                    del self._specs[key]
                if a.get("delete_data"):
                    await self.state.storage.remove(store)
            self.hub.trace.emit("deploy_removed", app=app, nodes=nodes, data=bool(a.get("delete_data")))
            return {"ok": True, "message": msg.M("remove.done", app=app, nodes=nodes), "reasons": [], "conflicts": [], "needs_confirm": [],
                    "deployment": self._describe(app) if left else None}
    async def m_retry(self, a):
        async with self._mut:
            app = a["app"]
            rec = self.data["deployments"].get(app)
            if rec is None:
                return self._fail("not_deployed", msg.M("retry.never", app=app))
            caps, claims = self._known(), self._claims_map(exclude=app)
            pl = P.plan(self._spec(app, rec["version"]), rec["targets"], caps)
            conflicts = [{"node": n, "cap": c, "kind": k, "label": P.label(k), "used_by": claims[(n, c)],
                          "text": msg.M("check.in_use", node=n, what=P.label(k), owner=claims[(n, c)])} for n, c, k in P.claims(pl) if (n, c) in claims]
            if conflicts:
                return self._fail("conflict", msg.M("retry.conflict", list=[x["text"] for x in conflicts]), [x["text"] for x in conflicts],
                                  conflicts=conflicts)
            async with self._ending(app, again=True):
                rec["state"], rec["fault"], rec["evidence"], rec["last_update"] = "active", None, {}, {}
                self.save()
            self.hub.trace.emit("deploy_retry", app=app, version=rec["short"])
            run = await self._launch(app)
            r = {"ok": True, "message": msg.M("retry.done", app=app, short=rec["short"]), "reasons": [], "conflicts": [],
                 "needs_confirm": [], "deployment": self._describe(app)}
        return await self._with_pictures(r, run, a.get("wait", DEFAULT_WAIT))

    async def m_set_settings(self, a):
        async with self._mut:
            app = a["app"]
            rec = self.data["deployments"].get(app)
            if rec is None:
                return self._fail("not_deployed", msg.M("settings.not_installed", app=app))
            spec = self._spec(app, rec["version"])
            bad = self._validate_settings(spec, a.get("values"), {k: v for k, v in rec["settings"].items() if k not in (a.get("reset") or [])})
            unknown = [k for k in (a.get("reset") or []) if k not in spec["settings"]]
            bad += [msg.M("settings.unknown_short", key=k) for k in unknown]
            if bad:
                return self._fail("bad_settings", bad[0], bad)
            for k in a.get("reset") or []:
                rec["settings"].pop(k, None)
            rec["settings"].update(a.get("values") or {})
            rec["evidence"], rec["last_update"] = {}, {}          # 設定一改畫面可能就不同：舊證據不能冒充新的
            self.save()
            if rec["state"] == "active":
                async with self._ending(app, again=True):
                    pass                                          # the record has the new settings already
                await self._launch(app)
            self.hub.trace.emit("deploy_settings", app=app, settings=settingsdecl.masked(rec["settings"]))
            return {"ok": True, "message": msg.M("settings.done", app=app), "reasons": [], "conflicts": [],
                    "needs_confirm": [], "deployment": self._describe(app)}

    async def m_schedule_get(self, a):
        return await self.sched.m_schedule_get(a)

    async def m_schedule_set(self, a):
        return await self.sched.m_schedule_set(a)

    async def m_schedule_clear(self, a):
        return await self.sched.m_schedule_clear(a)

    async def m_register_node(self, a):
        name, kind = a["node"], a["kind"]
        if kind not in NODE_KINDS:
            return self._fail("bad_node", msg.M("node.bad_kind", kinds=list(NODE_KINDS)))
        if self._kind_of(name) == "sim":
            return self._fail("bad_node", msg.M("node.is_sim", name=name))
        if self._kind_of(name) == "service":
            return self._fail("bad_node", msg.M("node.is_service", name=name))
        info = self.data["nodes"].setdefault(name, {})
        if kind == "unknown":
            info.pop("kind", None)
        else:
            info["kind"] = kind
        self.save()
        return {"ok": True, "message": msg.M("node.registered", name=name, kind=P.kind_label(kind)), "reasons": [], "conflicts": [],
                "needs_confirm": []}

    async def m_evidence(self, a):
        """The last picture read back from one device for one installed app (PNG, base64), so the workbench need not read the state folder."""
        app, node = a["app"], a["node"]
        rec = self.data["deployments"].get(app)
        ev = ((rec or {}).get("evidence") or {}).get(node)
        if rec is None:
            return self._fail("not_deployed", msg.M("not_installed", app=app))
        if not ev or not ev.get("png"):
            why = self._ev_view(ev or {}).get("reason") or msg.M("evidence.never")
            return self._fail("no_evidence", why, [why])
        base = (self.state.path / "evidence").resolve()
        path = (self.state.path / ev["png"]).resolve()
        png = await self.state.storage.run(_read_file, path) if base in path.parents else None      # in its turn: the picture may still be on its way to the disk
        if png is None:
            return self._fail("no_evidence", msg.M("evidence.file_gone"), [msg.M("evidence.file_gone")])
        ev = self._ev_view(ev)
        return {"ok": True, "message": msg.M("evidence.last", app=app, node=node), "reasons": [], "conflicts": [], "needs_confirm": [],
                "app": app, "node": node, "sha256": ev.get("sha256"), "at": ev.get("at"), "width": ev.get("width"),
                "height": ev.get("height"), "real_device": bool(ev.get("real_device")), "node_kind": ev.get("node_kind"),
                "note": ev.get("note") or "", "png_base64": base64.b64encode(png).decode("ascii")}

    def _repo(self, app):
        """The AppLoc (git repo + where the app lies in it) of `app`: the first source that has it; the workspace's (missing) location when none does."""
        for src in self.sources:
            loc = src.locate(app)
            if loc is not None:
                return loc
        first = self.sources[0] if self.sources else plugin_sources.workspace_source(plugins.workspace_dir())
        return first.missing(app)

    def _list_apps(self):
        out, seen = [], set()
        for src in self.sources:
            for row in SRC.list_apps(src):
                if row["id"] not in seen:
                    seen.add(row["id"])
                    row["source"] = src.describe()
                    out.append(row)
        return out

    async def m_status(self, a):
        apps = [a["app"]] if a.get("app") else sorted(self.data["deployments"])
        if a.get("readback"):
            for app in apps:
                run = self.runs.get(app)
                if run is not None and not run.stopping:
                    online = self._online()
                    await asyncio.gather(*[self._capture(run, t) for t in run.targets if t in online and not self._sleepy(t)])
        try:
            listed = await asyncio.to_thread(self._list_apps)
        except Exception:  # noqa: BLE001 - when the repository cannot be read the state is still returned, with an empty "not installed" list
            listed = []
        deployed = set(self.data["deployments"])
        available = [x for x in listed if x["id"] not in deployed]
        rows = {x["id"]: x for x in listed}
        if a.get("app"):
            available = [x for x in available if x["id"] == a["app"]]
        deps = [self._describe(x) for x in apps if x in self.data["deployments"]]
        for d in deps:                              # an app's title, sentence and icon are what its source says today, so a better wording needs no new install
            row = rows.get(d["app"], {})
            d.update(apptext.filled(d, row), icon=row.get("icon") or d["icon"])
        return {"deployments": deps, "available": available,
                "now": self.clock(), "state_dir": str(self.state.path)}

    # ================================================================ 線上狀態

    def _describe(self, app):
        rec = self.data["deployments"][app]
        run = self.runs.get(app)
        caps = self._known()
        online = self._online()
        now = self.clock()
        spec = None
        try:
            spec = self._spec(app, rec["version"])
        except (AppError, OSError):
            pass
        host_running = run is not None and run.host is not None and not run.stopping
        not_running = rec.get("not_running") if rec["state"] == "active" and not host_running else None
        targets = []
        for t in rec["targets"]:
            nv = self._node_view(t, caps, None, {})
            shown = run.last_show.get(t) if run else None
            if rec["state"] in ("faulted", "stopped"):
                st = rec["state"]
            elif not_running is not None and nv["online"]:
                st = "not_running"            # 裝置在線卻沒有行程在跑：不是「等畫面」，是沒起來
            elif shown:
                st = "running"
            elif t in online:
                st = "applying"
            elif nv["sleepy"]:
                st = "waiting_wake"
            else:
                st = "offline"
            targets.append({"node": t, "kind": nv["kind"], "kind_label": nv["kind_label"], "real_device": nv["real_device"],
                            "board": nv["board"], "state": st, "online": nv["online"], "sleepy": nv["sleepy"],
                            "asleep": nv["asleep"], "link": nv["link"], "next_wake_at": nv["next_wake_at"],
                            "wake_in_seconds": nv["wake_in_seconds"], "last_update": rec["last_update"].get(t),
                            "evidence": self._ev_view(rec["evidence"].get(t))})
        states = [t["state"] for t in targets]
        if rec["state"] in ("faulted", "stopped"):
            state = rec["state"]
        elif not_running is not None:
            state = "not_running"            # 裝置睡著時也不能用 waiting_wake 蓋掉「未運行」——標題要把原因說出來（每台的狀態仍各自誠實）
        elif states and all(s == "running" for s in states):
            state = "running"
        elif "waiting_wake" in states:
            state = "waiting_wake"
        else:
            state = "applying"
        out = {"app": app, **apptext.filled({"summary": rec.get("summary", "")}, spec or {}), "icon": appicons.describe(spec["dir"], spec) if spec else None, "app_version": spec["version"] if spec else None,
               "version": rec["version"], "short": rec["short"],
               "subject": rec["subject"], "deployed_at": rec["deployed_at"], "state": state,
               "headline": self._headline(rec, state, targets, now), "targets": targets,
               "permissions": {"uses": rec["permissions"], "approved": rec["approved_permissions"], "labels": P.perm_labels()},
               "settings": settingsdecl.shown({"defaults": spec["settings"] if spec else {}, "overrides": rec["settings"],
                                               "effective": self._effective_settings(rec, spec) if spec else rec["settings"], "decls": spec["decls"] if spec else {}}),
               "history": rec["history"][:10], "sim_check": rec.get("sim_check"),
               "previous": next((h["short"] for h in self._distinct_versions(rec) if h["version"] != rec["version"]), None),
               "schedules": self.sched.keys_for_app(app), "source": self._repo(app).describe()}
        if rec.get("fault"):
            out["fault"] = dict(rec["fault"], reason=self._fault_text(rec["fault"]))
        out["host_running"] = host_running
        out["not_running"] = dict(not_running, reason=self._fault_text(not_running)) if not_running else None
        return _clean(out)

    @staticmethod
    def _fault_text(fault, lang=None):
        """Why the app was stopped, in the asker's language (the state keeps the message code; an old state file only has the text)."""
        tr = fault.get("reason_tr")
        return msg.say(msg.load(tr), lang) if tr else fault.get("reason", "")

    def _headline(self, rec, state, targets, now):
        name = rec["app"]
        if state == "faulted":
            return msg.M("headline.faulted", app=name, why=self._fault_text(rec["fault"]))
        if state == "stopped":
            return msg.M("headline.stopped", app=name)
        if state == "not_running":
            return msg.M("headline.not_running", app=name, why=self._fault_text(rec["not_running"]) if rec.get("not_running") else "")
        if state == "running":
            return msg.M("headline.running", app=name, n=len(targets), short=rec["short"])
        if state == "waiting_wake":
            w = [t for t in targets if t["state"] == "waiting_wake"]
            parts = []
            for t in w:
                if t["next_wake_at"]:
                    parts.append(msg.M("headline.wake_at", node=t["node"], time=time.strftime("%H:%M", time.localtime(t["next_wake_at"]))))
                else:
                    parts.append(msg.M("headline.wake_unknown", node=t["node"]))
            return msg.M("headline.waiting", app=name, list=parts, short=rec["short"])
        wait = [t["node"] for t in targets if t["state"] in ("applying", "offline")]
        return msg.M("headline.starting", app=name, list=wait or msg.M("headline.devices"), short=rec["short"])

    # ================================================================ RPC 入口（hub.control 的 extensions 轉進來）

    def devices_of(self, app):
        """The devices an app is installed on: what a call that names only the app (stop, rollback, retry, set_settings) acts on (hub/opslog.py)."""
        rec = self.data["deployments"].get(app) if self.data is not None and isinstance(app, str) else None
        return list(rec["targets"]) if rec else []

    def _method(self, name):
        """What answers a method of this capability: this object, or the try-out devices a plugin added (plugins/tryout.py). None: nobody here."""
        return self.tryout.methods.get(("deploy", name)) or getattr(self, "m_" + name, None)

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.deploy"]["methods"].get(req["method"])
        err, args = None, {}
        if self.data is None:
            err = "unavailable: " + msg.say(msg.T("rpc.unavailable"), "en")
        elif mdef is None or self._method(req["method"]) is None:
            err = "no_such_method: hub.deploy has no method %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:
            read = req["method"] in READ_ONLY
            err = h.permission_error(ep, "control", "hub.deploy", req["method"], app=req.get("app"), quiet=read)
        if err is not None:
            h._send_reply(ep, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        msg.use(args.get("lang"))          # the context of the task spawned below inherits the language of this RPC
        self._spawn(self._run(ep, req, args))
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            result = _clean(await self.state.kept(self._method(req["method"])(args), reads=req["method"] in READ_ONLY))
            h._send_reply(ep, req["id"], h.hub_id, True, result=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep, req["id"], h.hub_id, False, error=msg.internal(e))
