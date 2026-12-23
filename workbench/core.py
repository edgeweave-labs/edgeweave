"""工作台的核心：Hub 的一個客戶端。

只用 Hub 的對外介面：以「工作台」身分連上去（和假節點、CLI 同一條路），
- 能力池：訂閱目錄；
- 畫面：呼叫節點的 display.scene.snapshot 讀回（不在這裡另外畫）；
- 事件：hub.control 的 trace_since（長輪詢）；
- app：hub.control 的 apps_list／app_start／app_stop／app_restart／watch／app_icon；
沒有讀 Hub 的任何內部物件。畫面、時間軸、被拒絕的畫面都存在這裡，由 server.py 轉成 HTTP／SSE。
"""
import asyncio
import base64
import io
import logging
import time
from collections import OrderedDict, deque

import contract
import i18n
import plugins.offers as offers
from cli import imaging
from hub import appicons, apptext, platformid
from hub.client import Client, RpcError, TooLarge
from hub.directory import view_only
from workbench import labels, narrate, outline
from workbench.deployview import DeployView
from workbench.devicesview import DevicesView
from workbench.launcherview import LauncherView
from workbench.narrate import Ctx

log = logging.getLogger("edgeweave.workbench")

FRAMES_MAX = 80
TIMELINE_MAX = 4000
REJECTED_MAX = 200
SHOWS_MAX = 100
SENSOR_RANGE = {"sense.temperature": (-20.0, 60.0, 0.5), "sense.humidity": (0.0, 100.0, 1.0),
                "sense.battery": (0.0, 100.0, 1.0)}
APP_EVENTS = {"app_start", "app_exit", "app_error", "bind", "bind_failed", "app_control", "app_reload", "watch",
              "app_cap_lost", "directory", "app_up", "app_down", "node_down", "manifest"}


class WorkbenchError(Exception):
    """message：語系檔的訊息代碼（srv.*）加參數，或原樣顯示的字；server.py 用請求的語言寫出來。"""

    def __init__(self, message, status=400, **params):
        super().__init__(message)
        self.status, self.params = status, params


def hub_failed(method, e):
    """The WorkbenchError for a call to the Hub that gave no result (RpcError, no answer in time, no connection)."""
    if isinstance(e, TooLarge):
        return WorkbenchError("srv.too_large", 413)
    return WorkbenchError("srv.live_silent", 503, method=method, why=e or "timeout")


def not_there(e):
    """Whether a failed call to the Hub itself says that this Hub does not have what was asked for (one that is not the Live Hub; a bare one says `offline`, for it answers no call itself). Any other
    failure is one of the moment."""
    return isinstance(e, RpcError) and str(e).startswith(("no_such_capability", "no_such_method", "offline"))


class Frame:
    __slots__ = ("i", "wall", "app", "sha", "png")

    def __init__(self, i, wall, app, sha, png):
        self.i, self.wall, self.app, self.sha, self.png = i, wall, app, sha, png


class Screen:
    def __init__(self, node, cap):
        self.node, self.cap = node, cap
        self.frames = []
        self.seq = 0
        self.boot = None            # 上一次讀回時節點的開機編號（重開機就重新讀回）
        self.checked = 0.0          # 最近一次從節點讀回的時間
        self.wrong = None           # what is wrong with the last read: "identity" (node_id, boot_id or the hash do not match), "picture" (it cannot be drawn); None = nothing

    def add(self, wall, app, sha, png):
        if self.frames and self.frames[-1].sha == sha:
            return None
        self.seq += 1
        f = Frame(self.seq, wall, app, sha, png)
        self.frames.append(f)
        del self.frames[:-FRAMES_MAX]
        return f

    @property
    def last(self):
        return self.frames[-1] if self.frames else None

    def find(self, i):
        for f in self.frames:
            if f.i == i:
                return f
        return None


class Workbench:
    RECONNECT_MIN = 1.0                       # seconds before the first attempt to connect back to the Hub
    RECONNECT_MAX = 30.0                      # the wait doubles after each failed attempt, up to this

    DIRECTORY_WAIT = 5.0                      # how long the first list of devices is waited for before the workbench goes on without it (it is shown when it comes)

    def __init__(self, info, boards_dir, hub_label="own"):
        self.info = info                      # {host, port, token, platform}
        self.platform = platformid.identity()  # what this workbench runs (the Hub says its own: they are two processes, one may be older)
        self.reload_info = None               # optional fn() -> info: a restarted Hub has a new token (and maybe port), so read where it wrote them
        self.boards_dir = boards_dir
        self.mode = hub_label                 # own＝自己起的 Hub；attached＝接上現有的
        self.c = contract.load()
        self.client = None
        self.has_control = False
        self.connected = False
        self.wall0 = time.time()
        self.watch = False
        self.nodes = OrderedDict()            # 名稱 -> {"board", "caps", "online", "node_id"}（離線也留著）
        self.screens = {}                     # (node, cap) -> Screen
        self.values = {}                      # (node, cap) -> 最近的感測值
        self.timeline = deque(maxlen=TIMELINE_MAX)
        self.rejected = OrderedDict()         # hub_rpc -> 記錄
        self.pending_shows = OrderedDict()
        self.shows = {}                       # 顯示者（app 名）-> deque
        self.apps = []
        self.streams = set()
        self._tasks = set()
        self._conn_tasks = set()              # the tasks that belong to one connection (the event pump); cancelled when it ends
        self._loops_started = set()           # the periodic fetchers of deploy / devices, started once and kept across connections
        self._snap_locks = {}
        self._changed = {}                    # (node, cap) being read because the device said its picture changed -> it changed again meanwhile
        self._notify_timer = None
        self._apps_timer = None
        self._apps_lock = asyncio.Lock()
        self.replaying = False
        self.board_names = {}
        self.deploy = DeployView(self)        # 接的是 Live Hub 才有用（hub.deploy）；見 workbench/deployview.py
        self.devices = DevicesView(self)      # 我的裝置（hub.devices）；見 workbench/devicesview.py
        self.launcher = LauncherView(self)    # 啟動器裝置的 app 管理（hub.launcher）；見 workbench/launcherview.py
        for b in self._boards():
            self.board_names[b["id"]] = b["name"]

    def _boards(self):
        from workbench import boardlist
        return boardlist.board_list(self.boards_dir)

    # ------------------------------------------------------------------ 啟動／結束

    async def start(self):
        await self._attach(self.info)
        self._spawn(self._resync_loop())
        self._spawn(self._supervise())

    async def _attach(self, info):
        """Connect to the Hub and fetch everything the workbench shows. Used for the first connection and every reconnection."""
        if self.mode == "attached":
            offers.check_hub(info)
        client = Client("workbench", "workbench", [], info["token"])
        await client.connect(info["host"], info["port"])
        try:
            await client.subscribe_directory()
            client.on_directory = lambda d: self._refresh_nodes() if client is self.client else None
            try:
                await asyncio.wait_for(client.dir_event.wait(), self.DIRECTORY_WAIT)
            except asyncio.TimeoutError:
                pass                             # the Hub sends the directory when it has it (on_directory): the devices come late, everything else is there
        except BaseException:
            await client.close()
            raise
        self.info, self.client = info, client
        self.connected = True
        self._schedule_hub_view()
        try:
            try:
                r = await self._hub("info")
                self.has_control, self.wall0, self.watch = True, r["wall0"], r["watch"]
            except RpcError:
                self.has_control = False
            for name, view in (("deploy", self.deploy), ("devices", self.devices)):
                await view.refresh()
                if not view.absent and name not in self._loops_started:       # also when this first look failed: the next one may not
                    self._loops_started.add(name)
                    self._spawn(view.loop())
            self._refresh_nodes()
            if self.has_control:
                await self._refresh_apps()
                self._spawn(self._pump(), conn=True)
        except BaseException:
            self.connected = False
            await client.close()
            raise

    def _schedule_hub_view(self):
        self._broadcast("hub", lambda lang: self.hub_view())

    async def _supervise(self):
        """Keep the connection to the Hub: when it ends, say so, then try again (waits grow up to RECONNECT_MAX; no busy loop)
        until it is back, and fetch everything again."""
        while True:
            await self.client.closed.wait()
            self.connected = False
            for t in list(self._conn_tasks):
                t.cancel()
            for n in self.nodes.values():            # nothing is known about the devices while the Hub is away
                n["online"] = False
            self._notify_nodes()
            self._schedule_hub_view()
            wait = self.RECONNECT_MIN
            while True:
                await asyncio.sleep(wait)
                wait = min(wait * 2, self.RECONNECT_MAX)
                try:
                    info = self.reload_info() if self.reload_info is not None else self.info
                    await self._attach(info)
                    break
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001  the Hub is not there yet (no file, stale file, refused, no answer): try again later
                    continue

    async def stop(self):
        for t in list(self._tasks):
            t.cancel()
        for t in list(self._tasks):
            try:
                await t
            except BaseException:  # noqa: BLE001
                pass
        if self.client is not None:
            try:
                await self.client.close()
            except Exception:  # noqa: BLE001
                pass
        for s in list(self.streams):
            s.close()

    def _spawn(self, coro, conn=False):
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        if conn:
            self._conn_tasks.add(t)
            t.add_done_callback(self._conn_tasks.discard)
        return t

    # ------------------------------------------------------------------ 對 Hub 的呼叫

    async def _hub(self, method, timeout=15.0, **args):
        return await self.client.rpc(self.client.hub_id, "hub", method, args, timeout=timeout)

    async def _ask(self, method, **args):
        """A call that somebody at the page is waiting for: a Hub that is away or silent is said as that, not as an error of the workbench."""
        try:
            return await self._hub(method, **args)
        except (RpcError, asyncio.TimeoutError, ConnectionError) as e:
            raise hub_failed(method, e) from None

    async def app_icon(self, key):
        """The PNG of an app icon: this process has it when it read the app itself (the projects of vibe mode), otherwise the Hub that listed the app does. None = nobody has it
        (also a Hub from before app icons)."""
        data = appicons.png(key)
        if data is None and self.has_control:
            try:
                r = await self._hub("app_icon", id=key)
            except (RpcError, asyncio.TimeoutError, ConnectionError):
                return None
            data = base64.b64decode(r["png_base64"]) if r["ok"] else None
        return data

    def node_id(self, name):
        n = self.client.find_node(name)
        return n["node_id"] if n else None

    async def app_action(self, app_id, action):
        if not self.has_control:
            raise WorkbenchError("srv.no_control", 409)
        method = {"start": "app_start", "stop": "app_stop", "restart": "app_restart"}.get(action)
        if method is None:
            raise WorkbenchError("srv.bad_action", action=action)
        r = await self._ask(method, id=app_id)
        if not r.get("ok"):
            raise WorkbenchError(r.get("error") or "srv.failed", 409)
        await self._refresh_apps()
        return r

    async def set_watch(self, on):
        if not self.has_control:
            raise WorkbenchError("srv.no_control_short", 409)
        r = await self._ask("watch", on=bool(on))
        self.watch = r["on"]
        self._broadcast("hub", lambda lang: self.hub_view())
        return r

    def forget(self, name):
        self.nodes.pop(name, None)
        for k in [k for k in self.screens if k[0] == name]:
            del self.screens[k]
        for k in [k for k in self.values if k[0] == name]:
            del self.values[k]
        self._notify_nodes()

    # ------------------------------------------------------------------ 能力池 → 節點

    def _refresh_nodes(self):
        d = (self.client.directory or {}).get("nodes", [])
        seen = set()
        for n in d:
            seen.add(n["name"])
            old = self.nodes.get(n["name"])
            self.nodes[n["name"]] = {"board": n["board"], "caps": n["caps"], "online": True, "node_id": n["node_id"],
                                     "boot_id": n["boot_id"], "since": (old or {}).get("since") or time.time()}
            for c in n["caps"]:
                if c["kind"] == "display.scene":
                    self.screens.setdefault((n["name"], c["id"]), Screen(n["name"], c["id"]))
        for name, info in self.nodes.items():
            if name not in seen:
                info["online"] = False
        self._notify_nodes()

    def cap_kind(self, node, cap):
        info = self.nodes.get(node)
        for c in (info or {}).get("caps", []):
            if c["id"] == cap:
                return c["kind"]
        return None

    def cap_label(self, node, cap):
        info = self.nodes.get(node)
        for c in (info or {}).get("caps", []):
            if c["id"] == cap:
                return c["spec"].get("label")
        return None

    def node_view(self, name):
        info = self.nodes[name]
        screens, buttons, touches, sensors, caps = [], [], [], [], []
        for c in info["caps"]:
            kind, spec = c["kind"], c["spec"]
            caps.append({"id": c["id"], "kind": kind, "spec": spec, "data": sorted(c["data"]), "methods": c["methods"]})
            if kind == "display.scene":
                sc = self.screens.get((name, c["id"]))
                last = sc.last if sc else None
                screens.append({"cap": c["id"], "width": spec["width"], "height": spec["height"],
                                "palette": spec["palette"], "refresh": spec["refresh"], "sleepy": spec["sleepy"],
                                "ver": last.i if last else 0,
                                "updated": last.wall if last else None, "app": last.app if last else None,
                                "frames": len(sc.frames) if sc else 0, "readback_ok": sc is None or sc.wrong is None, "readback_wrong": sc.wrong if sc else None,
                                "readable": self.readable(name, c["id"]), "draws": not view_only(kind, c["methods"])})
            elif kind == "input.button":
                buttons.append({"cap": c["id"], "label": spec.get("label", c["id"])})
            elif kind == "input.touch":
                touches.append({"cap": c["id"], "width": spec["width"], "height": spec["height"]})
            elif kind in SENSOR_RANGE:
                lo, hi, step = SENSOR_RANGE[kind]
                unit = self.c["capabilities"][kind]["data"]["value"]["unit"]
                sensors.append({"cap": c["id"], "kind": kind, "unit": unit,
                                "min": lo, "max": hi, "step": step, "value": self.values.get((name, c["id"]))})
        sim = self.sim_control(name)
        buttons += [{"cap": k, "label": v} for k, v in ((sim or {"spec": {}})["spec"].get("controls") or {}).items()]
        return {"name": name, "board": info["board"], "board_name": self.board_names.get(info["board"], info["board"]),
                "mode": "sim" if sim else "real", "engine": (sim["spec"].get("engine") or "scene") if sim else None, "online": info["online"], "since": info["since"],
                "removable": bool((self.deploy.node_info(name) or {}).get("fleet")), "screens": screens, "buttons": buttons, "touches": touches,
                "sensors": sensors, "caps": [c for c in caps if c["kind"] != "sim.control"], "wake": None, **self._deploy_fields(name)}

    def _deploy_fields(self, name):
        """Live Hub 對這台裝置的描述（種類、睡覺、上面裝著哪些 App）；接的不是 Live Hub 就是空的。"""
        d = self.deploy.node_info(name)
        if d is None:
            return {"deploy": None}
        return {"deploy": d, "kind": d["kind"], "real_device": d["real_device"]}

    def nodes_view(self):
        return [self.node_view(n) for n in self.nodes] + self.deploy.offline_nodes(self.nodes)

    def hub_view(self):
        return {"connected": self.connected, "control": self.has_control, "mode": self.mode, "watch": self.watch,
                "wall0": self.wall0, "deploy": self.deploy.enabled}

    def apps_view(self, lang):
        """App 清單；被螢幕拒絕的那種錯誤是 Tr，這裡用 lang 寫成字（Hub 自己寫的錯誤原樣放）。"""
        out = []
        for a in self.apps:
            le = a.get("last_error")
            if le is not None and not isinstance(le.get("msg"), str):
                a = dict(a, last_error=dict(le, msg=i18n.text(le["msg"], lang)))
            out.append(apptext.localised(a, a["id"], lang))
        return out

    def state_payload(self, lang=i18n.DEFAULT):
        return offers.told({"now": time.time(), "hub": self.hub_view(), "nodes": self.nodes_view(), "apps": self.apps_view(lang),
                            "platform": {"workbench": self.platform, "hub": self.info.get("platform")},
                            "deploy": self.deploy.payload(lang), "devices": self.devices.payload(), "lang": lang}, "platform")

    # ------------------------------------------------------------------ 廣播

    def _broadcast(self, event, obj):
        """obj：要送的東西，或「語言 → 要送的東西」的函式（文字依每個瀏覽器分頁的語言寫，同一語言只算一次）。"""
        made = {}
        for s in list(self.streams):
            if s.closed:
                self.streams.discard(s)
            elif callable(obj):
                if s.lang not in made:
                    made[s.lang] = obj(s.lang)
                s.send(made[s.lang], event)
            else:
                s.send(obj, event)

    def _notify_nodes(self):
        if self._notify_timer is not None:
            return
        loop = asyncio.get_event_loop()

        def fire():
            self._notify_timer = None
            self._broadcast("nodes", {"now": time.time(), "nodes": self.nodes_view()})
        self._notify_timer = loop.call_later(0.04, fire)

    # ------------------------------------------------------------------ 畫面讀回

    def readable(self, node, cap):
        """Whether this screen can be read back: its declaration lists `snapshot` (an image-only screen has just `show`)."""
        info = self.nodes.get(node)
        return any(c["id"] == cap and "snapshot" in c["methods"] for c in (info or {}).get("caps", []))

    def sim_control(self, node):
        """The declaration of `sim.control` of a simulated device; None for a physical one."""
        return next((c for c in (self.nodes.get(node) or {}).get("caps", []) if c["kind"] == "sim.control"), None)

    async def snapshot(self, node, cap, app=None, wall=None, show=None):
        """從節點讀回現在的畫面（display.scene.snapshot）。內容有變就多一格歷史。沒宣告 snapshot 的螢幕不問。"""
        if not self.readable(node, cap):
            return None
        lock = self._snap_locks.setdefault((node, cap), asyncio.Lock())
        async with lock:
            info = self.nodes.get(node)
            if info is None or not info["online"]:
                return None
            sc = self.screens.setdefault((node, cap), Screen(node, cap))
            try:
                s = await self.client.rpc(info["node_id"], cap, "snapshot", {})
            except (RpcError, asyncio.TimeoutError, ConnectionError):
                return None
            sc.checked = time.time()
            ok_hash = imaging.sha256(s["pixels"]) == s["sha256"]
            ok_id = s["node_id"] == info["node_id"] and s["boot_id"] == info["boot_id"]
            sc.wrong = None if ok_hash and ok_id else "identity"
            buf = io.BytesIO()
            try:
                imaging.to_image(s["width"], s["height"], s["palette"], s["pixels"]).save(buf, "PNG")
            except ValueError:                   # this device's answer is no picture: its page says so, and whoever reads the other screens goes on
                sc.wrong = "picture"
                self._notify_nodes()
                return None
            f = sc.add(wall or time.time(), app, s["sha256"], buf.getvalue())
            if f is None:
                f = sc.last
            if show is not None and f is not None:
                show["frame"] = f.i
            self._notify_nodes()
            return f

    def _read_changed(self, node, cap):
        """The device says that its picture changed. Changes that come while a read is on the way are one more read, not one each."""
        key = (node, cap)
        if key in self._changed:
            self._changed[key] = True
            return
        self._changed[key] = False

        async def go():
            try:
                while True:
                    await self.snapshot(node, cap)
                    if not self._changed[key]:
                        return
                    self._changed[key] = False
            finally:
                del self._changed[key]
        self._spawn(go())

    async def _initial_snapshots(self):
        for (node, cap) in list(self.screens):
            await self.snapshot(node, cap)

    async def _resync_loop(self):
        """保險：事件之外，定期把每個螢幕讀回一次（沒有管理介面時就靠它更新）。"""
        while True:
            await asyncio.sleep(12 if self.has_control else 1.5)
            await self.resync()

    def watched(self):
        """Somebody has a page open."""
        return any(not s.closed for s in self.streams)

    async def resync(self):
        """Read every screen back. A device whose engine draws by itself is an emulator that sleeps while nobody asks it for anything, so it is only asked while a page is open."""
        for (node, cap) in list(self.screens):
            if self.watched() or (self.sim_control(node) or {"spec": {}})["spec"].get("engine") != "firmware":
                await self.snapshot(node, cap)

    def add_stream(self, stream):
        """A page opened: pictures that changed while nobody looked are read now."""
        first = not self.watched()
        self.streams.add(stream)
        if first and self.connected:
            self._spawn(self.resync())

    # ------------------------------------------------------------------ 事件

    async def _pump(self):
        try:
            await self._pump_events()
        except (RpcError, asyncio.TimeoutError, ConnectionError):
            pass                  # the connection ended: _supervise connects again and starts a new pump

    async def _pump_events(self):
        info = await self._hub("info")
        live_from = info["last"]
        after, self.replaying = 0, info["last"] > 0
        if not self.replaying:
            await self._initial_snapshots()
        while True:
            try:
                r = await self._hub("trace_since", timeout=40.0, after=after, limit=500,
                                    wait=0.0 if self.replaying else 10.0)
            except (RpcError, asyncio.TimeoutError, ConnectionError):
                if self.client.closed.is_set():
                    return
                await asyncio.sleep(1)
                continue
            evs = r["events"]
            if not evs and r["first"] > after + 1:
                after = r["first"] - 1          # 中間的事件已經被丟掉了，從還留著的開始
                continue
            batch = []
            for ev in evs:
                item = self._take(ev, replay=ev["n"] <= live_from)
                if item is not None:
                    batch.append(item)
            if evs:
                after = evs[-1]["n"]
            if batch and not self.replaying:
                self._broadcast("timeline", lambda lang: {"items": [self.public(i, lang) for i in batch]})
            if self.replaying and after >= live_from:
                self.replaying = False
                self._schedule_apps()
                await self._initial_snapshots()
                self._broadcast("timeline", {"reset": True})

    def ctx(self):
        return Ctx(self.wall0, self.cap_kind, self.cap_label, lambda rid: (self.rejected.get(rid) or {}).get("error"))

    def _take(self, ev, replay=False):
        """One event of the Hub. Its fields come from devices, apps and callers; one that this code cannot make sense of is a plain line of the timeline and an entry in the log of this
        process, and the events behind it are read on."""
        try:
            return self._ingest(ev, replay)
        except Exception:  # noqa: BLE001
            log.exception("event %s (%s) of the Hub could not be read", ev["n"], ev["ev"])
            item = narrate.unread(ev, self.ctx())
            self.timeline.append(item)
            return item

    def _ingest(self, ev, replay=False):
        kind = ev["ev"]
        if kind.startswith(("deploy_", "draft_")) and not replay:
            self.deploy.poke()
        if kind in ("directory", "device_renamed", "device_removed", "device_restored") and not replay:
            self.devices.poke()
        if kind in ("device_removed", "sim_removed") and not replay:
            self.forget(ev["node"])                  # whoever removed it: a device that is gone is not "offline"
            self.deploy.poke()
        if kind == "directory" and not replay:
            self._sync_directory(ev)
            self.deploy.poke()
        if kind == "publish" and ev.get("status") in (None, "ACCEPTED") and ev.get("data") == "value" \
                and isinstance(ev.get("value"), (int, float)):
            self.values[(ev["name"], ev["cap"])] = ev["value"]
            self._notify_nodes()
        if kind == "publish" and not replay and ev.get("status") in (None, "ACCEPTED") and self.cap_kind(ev.get("name"), ev.get("cap")) == "sim.control" \
                and ev.get("data") == "frame" and (ev["name"], ev.get("value")) in self.screens and self.watched():
            self._read_changed(ev["name"], ev["value"])
        self._track_shows(ev, replay)
        item = narrate.narrate(ev, self.ctx())
        if item["rejected"] is not None and item["rejected"] not in self.rejected:
            item["rejected"] = None
        self.timeline.append(item)
        if kind in APP_EVENTS and self.has_control:
            self._schedule_apps()
        return item

    def _sync_directory(self, ev):
        """目錄事件和我們自己訂閱到的目錄是兩條路；等訂閱的那份跟上來再更新節點。"""
        async def go():
            for _ in range(100):
                if (self.client.directory or {}).get("rev", -1) >= ev.get("rev", 0):
                    break
                await asyncio.sleep(0.02)
            self._refresh_nodes()
            for (node, cap), sc in list(self.screens.items()):       # 新上線（或重開機）的節點：讀回它現在的畫面
                n = self.nodes.get(node)
                if n and n["online"] and (sc.last is None or sc.boot != n["boot_id"]):
                    sc.boot = n["boot_id"]
                    await self.snapshot(node, cap)
        self._spawn(go())

    def _track_shows(self, ev, replay):
        kind = ev["ev"]
        if ev.get("method") != "show":
            return
        if kind == "rpc_request" and ev.get("status") == "forwarded":
            self.pending_shows[ev["hub_rpc"]] = {"scene": (ev.get("args") or {}).get("scene") or {}, "t": ev["t"]}
            while len(self.pending_shows) > 300:
                self.pending_shows.popitem(last=False)
        elif kind == "rpc_dropped":                                  # the app is gone: no answer will come
            self.pending_shows.pop(ev.get("hub_rpc"), None)
        elif kind == "rpc_reply":
            p = self.pending_shows.pop(ev.get("hub_rpc"), None)
            who_name, app = narrate.who(ev.get("caller"))
            res = ev.get("result") or {}
            ok = bool(ev.get("ok") and res.get("ok"))
            wall = self.wall0 + ev["t"]
            node, cap = ev.get("target"), ev.get("cap")
            rec = {"wall": wall, "node": node, "cap": cap, "ok": ok, "frame": None, "rejected": None,
                   "error": None}
            if not ok:
                spec = self._spec_of(node, cap) if p is not None else None
                rec["error"] = narrate.reject_sentence(res.get("error") or ev.get("error"), p and p["scene"], spec)      # str 或 Tr；served with the request's language
                if spec is not None:
                    rid = ev["hub_rpc"]
                    self.rejected[rid] = {"id": rid, "node": node, "cap": cap, "app": app or who_name, "wall": wall,
                                          "error": rec["error"], "raw_error": res.get("error"), "scene": p["scene"],
                                          "spec": spec, "png": None, "info": None}
                    rec["rejected"] = rid
                    while len(self.rejected) > REJECTED_MAX:
                        self.rejected.popitem(last=False)
            if not ok and not replay and self.has_control:
                self._schedule_apps()
            dq = self.shows.setdefault(app or who_name, deque(maxlen=SHOWS_MAX))
            dq.append(rec)
            if ok and not replay:
                self._spawn(self.snapshot(node, cap, app=app or who_name, wall=wall, show=rec))

    def _spec_of(self, node, cap):
        info = self.nodes.get(node)
        for c in (info or {}).get("caps", []):
            if c["id"] == cap and c["kind"] == "display.scene":
                return c["spec"]
        return None

    # ------------------------------------------------------------------ 公開的資料形狀

    def public(self, item, lang=i18n.DEFAULT):
        """時間軸項目（不含原始事件和代碼；展開時另外要），text 用 lang 寫。"""
        out = {k: v for k, v in item.items() if k not in ("raw", "msg")}
        out["text"] = narrate.render(item, lang)
        return out

    def timeline_view(self, limit=500, lang=i18n.DEFAULT):
        items = list(self.timeline)[-limit:]
        return [self.public(i, lang) for i in items]

    def raw_event(self, n):
        for i in reversed(self.timeline):
            if i["n"] == n:
                return offers.told(i["raw"], "host", "port", "platform")
        return None

    def rejection(self, rid, lang=i18n.DEFAULT):
        r = self.rejected.get(rid)
        if r is None:
            return None
        if r["png"] is None:
            r["png"], r["info"] = outline.describe(r["spec"], r["scene"])
        info = r["info"] if lang == i18n.DEFAULT else outline.describe(r["spec"], r["scene"], lang)[1]
        return dict(r, info=info, error=i18n.text(r["error"], lang))

    def node_detail(self, name):
        if name not in self.nodes:
            return None
        v = self.node_view(name)
        frames = {}
        for s in v["screens"]:
            sc = self.screens.get((name, s["cap"]))
            frames[s["cap"]] = [{"i": f.i, "wall": f.wall, "app": f.app} for f in (sc.frames if sc else [])]
        return {"node": v, "frames": frames}

    def app_detail(self, app_id, lang=i18n.DEFAULT):
        item = next((a for a in self.apps_view(lang) if a["id"] == app_id), None)
        if item is None:
            return None
        logs = [self.public(i, lang) for i in self.timeline
                if i["app"] == app_id and (i["main"] or i["lvl"] == "error")][-200:]
        shows = [dict(s, error=i18n.text(s["error"], lang) if s["error"] is not None else None) for s in list(self.shows.get(app_id, []))[-60:]]
        return {"app": item, "logs": logs, "shows": shows}

    # ------------------------------------------------------------------ apps

    def _schedule_apps(self):
        if self._apps_timer is not None:
            return
        self._apps_timer = asyncio.get_event_loop().call_later(0.15, lambda: self._spawn(self._refresh_apps()))

    async def _refresh_apps(self):
        self._apps_timer = None
        async with self._apps_lock:
            try:
                r = await self._hub("apps_list")
            except (RpcError, asyncio.TimeoutError, ConnectionError):
                return
            apps = [self._decorate(a) for a in r["apps"]]
            if apps != self.apps:
                self.apps = apps
                self._broadcast("apps", lambda lang: {"apps": self.apps_view(lang)})

    def _decorate(self, a):
        """被螢幕拒絕的畫面也算這個 App 的錯誤：比 Hub 記的最近一次錯誤新，就用它。"""
        shows = self.shows.get(a["id"])
        bad = next((s for s in reversed(shows) if not s["ok"]), None) if shows else None
        if bad is not None:
            t = round(bad["wall"] - self.wall0, 3)
            le = a.get("last_error")
            if le is None or t > le["t"]:
                a = dict(a, last_error={"t": t, "where": "show", "msg": i18n.Tr("srv.app_rejected", node=bad["node"], why=bad["error"])})
        return a
