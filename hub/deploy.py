"""hub.deploy：正式場的上線管理（SPEC-DEPLOY「小專案上線」）。

正式場是一個獨立的 Hub（weave hub --production），只跑「已上線」的版本：版本＝git commit，從 commit 取出
apps/<name>/ 放進狀態目錄（hub/deploystate.py）再跑，之後工作目錄怎麼改都不影響線上。這個類別做：

- 上線前檢查：裝置符不符合（不符合說原因）、必要能力齊不齊、同規格模擬節點上跑過沒（沒跑過就自動跑一次）、
  會佔用哪些能力（一台裝置的同一個能力同時只給一個小專案）、權限類別（之後的版本多用一類要再確認）。
- 上線、回到上一版、停止、重試、設定覆寫、線上狀態；全部狀態持久化，Hub 重啟後自動接回。
- 小專案隔離：每個小專案一個 AppHost（一個行程）；連續出錯就停掉並標為故障，保留裝置上最後一張正確畫面，
  不自動重啟，不影響別的小專案。
- 會睡覺的節點：上線時它在睡 → waiting_wake；它醒來、小專案畫好第一張 → running，並記下下次預計醒來的時間。
- 證據：上線後從節點即時讀回畫面（node id、boot id、像素雜湊）。模擬節點與 Linux 版 C 節點的證據不是真機證據。

對外介面是契約的 hub.deploy（RPC 的 to＝Hub、cap＝deploy），由 hub.control 的 extensions 轉進來。
"""
import asyncio
import base64
import json
import shutil
import time
from collections import deque
from pathlib import Path

import contract
import plugins
from contract import cbor
from hub import deployplan as P
from hub import deploysrc as SRC
from plugins import sources as plugin_sources
from hub import ids, simcheck
from hub.apphost import RT_PATH, AppError, AppHost, load_app
from hub.deployschedule import PREFIX as SCHEDULE_PREFIX
from hub.deployschedule import Scheduler
from hub.deploystate import StateDir
from hub.hub import Endpoint
from link import message as M

ROOT = Path(__file__).resolve().parent.parent
FAULT_THRESHOLD = 3          # 連續幾次出錯就停掉
KEEP_VERSIONS = 5            # 每個小專案保留最近幾個上線過的版本
HOLD_SECONDS = 30            # 會深睡的節點第一次醒來時，請它多醒著幾秒好讓我們讀回畫面
DEFAULT_WAIT = 15.0
DEBOUNCE = 0.6
HISTORY_MAX = 50
NODE_KINDS = ("fw-host", "device", "unknown")
READ_ONLY = {"nodes", "versions", "check", "status", "evidence", "schedule_get"}


def _clean(v):
    """回覆只放 JSON 看得懂的東西（也就是 CBOR 編得了的）。"""
    return json.loads(json.dumps(v, ensure_ascii=False, default=str))


class _Caller(Endpoint):
    """Hub 內部的端點：代 Deployer 對節點發 RPC（讀回畫面、請節點多醒一會兒），走和 app 一樣的檢查點。"""
    kind = "app"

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
            raise RuntimeError("Hub 拒絕了請求（%s）" % M.ACK_NAMES[st])
        try:
            rep = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.futs.pop(rid, None)
            raise RuntimeError("節點在 %.0f 秒內沒有回覆" % timeout) from None
        if not rep.get("ok"):
            raise RuntimeError(str(rep.get("error", "unknown")).split(": ", 1)[-1])
        return rep.get("result") or {}


class Run:
    """一個在跑的上線（執行期的東西；持久的部分在 state.json 的 deployments[app]）。"""

    def __init__(self, app, sha, targets):
        self.app, self.sha, self.targets = app, sha, list(targets)
        self.host = None
        self.lock = asyncio.Lock()
        self.stopping = False          # 這個 Run 已經結束（停止、故障、被取代）：之後的事件都不理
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
                 sim_timeout=40.0, debounce=DEBOUNCE, prune_min_age=600, tz_offset_minutes=None, schedule_kw=None):
        """sim_check＝False 只給不在乎模擬檢查的單元測試用（結果會寫明「略過」）。virtual_clock 是測試用：app 用虛擬時鐘。
        tz_offset_minutes：螢幕排程的本地時間偏移（分鐘；預設用這台機器的本地時間，測試給固定值）。
        sources：app 的來源清單（plugins.sources.app_sources()：工作區、範例；每個 app 取自己 repo 的 commit）；沒給就用設定裡的工作區與範例。"""
        self.hub = hub
        self.state = state_dir if isinstance(state_dir, StateDir) else StateDir(state_dir)
        self.sources = list(sources) if sources else plugin_sources.app_sources()
        self.clock, self.rt_path, self.virtual_clock = clock, Path(rt_path), virtual_clock
        self.fault_threshold, self.keep_versions, self.hold_seconds = fault_threshold, keep_versions, hold_seconds
        self.sim_check, self.sim_timeout, self.debounce, self.prune_min_age = sim_check, sim_timeout, debounce, prune_min_age
        self.c = contract.load()
        self.ck = contract.checker()
        self.data = None
        self.runs = {}
        self.caller = _Caller(hub)
        self._mut = asyncio.Lock()
        self._specs = {}
        self._tasks = set()
        self._started = False
        self.sched = Scheduler(self, tz_offset_minutes=tz_offset_minutes, **(schedule_kw or {}))

    # ================================================================ 啟動／結束

    async def start(self):
        """讀狀態、掛上 Hub、把狀態裡「應該在跑」的小專案接回來。"""
        self.data = self.state.load()
        self.hub.register_app(self.caller)
        self.hub.trace.listeners.append(self._on_trace)
        self.hub.listeners.append(self._on_directory)
        self._started = True
        self.sched.start()
        self._on_directory()
        for app, rec in sorted(self.data["deployments"].items()):
            if rec["state"] == "active":
                self.hub.trace.emit("deploy_resume", app=app, version=rec["short"])
                await self._launch(app)

    async def shutdown(self):
        """Hub 要結束：停掉所有小專案的行程，但狀態不動（下次啟動會接回來）。"""
        self._started = False
        self.sched.stop()
        if self._on_trace in self.hub.trace.listeners:
            self.hub.trace.listeners.remove(self._on_trace)
        if self._on_directory in self.hub.listeners:
            self.hub.listeners.remove(self._on_directory)
        for t in list(self._tasks):
            t.cancel()
        for run in list(self.runs.values()):
            await self._halt(run)
        if self.caller.online:
            self.hub.unregister_app(self.caller)

    def _spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    def save(self):
        self.state.save(self.data)

    # ================================================================ 知道哪些裝置

    def _online(self):
        return {n["name"]: nid for nid, n in self.hub.directory.nodes.items()}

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

    def _known_names(self, caps=None):
        return sorted({c.node_name for c in (caps or self._known())})

    def _kind_of(self, name, caps=None):
        caps = self._known() if caps is None else caps
        if any(c.node_name == name and c.kind == "sim.control" for c in caps):
            return "sim"
        k = self.data["nodes"].get(name, {}).get("kind")
        return k if k in NODE_KINDS else "unknown"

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

    def _cap_id(self, name, kind):
        n = next((x for x in self.hub.directory.nodes.values() if x["name"] == name), None)
        d = next((d for d in (n["caps"] if n else []) if d["kind"] == kind), None)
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
                run.errors.append("%s：%s" % (rec.get("where") or "app", rec.get("msg")))
                if rec.get("where") == "load":
                    self._spawn(self._fault(run, "小專案載入就出錯：%s" % rec.get("msg")))
                else:
                    self._count(run, "執行時出錯：%s" % rec.get("msg"))
            elif ev == "app_exit":
                p = run.host.proc
                if not run.quiet and p is not None and p.returncode is not None:
                    tail = rec.get("stderr") or []
                    self._spawn(self._fault(run, "行程結束了（結束碼 %s）%s" % (rec.get("code"), "：" + tail[-1] if tail else "")))
            elif rec.get("method") == "show":
                res = rec.get("result") or {}
                if rec.get("ok") and res.get("ok") is not False:
                    run.streak = 0
                    self._shown(run, rec.get("target"))
                else:
                    err = res.get("error") or rec.get("error") or "被拒絕"
                    run.errors.append("畫面被拒絕：%s" % err)
                    self._count(run, "畫面被拒絕：%s" % err)
        except Exception as e:  # noqa: BLE001
            self.hub.trace.emit("deploy_error", where="trace", msg="%s: %s" % (type(e).__name__, e))

    def _count(self, run, why):
        run.streak += 1
        if run.streak >= self.fault_threshold:
            self._spawn(self._fault(run, "連續出錯 %d 次，最後一次：%s" % (run.streak, why)))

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

    # ================================================================ 讀回畫面

    async def _capture(self, run, node, attempts=3):
        """從節點即時讀回畫面當證據（display.scene.snapshot）：存 PNG、記 node id／boot id／sha256。"""
        rec = self.data["deployments"].get(run.app)
        if rec is None:
            return None
        ev, last = None, ""
        for i in range(attempts):
            nid = self._online().get(node)
            cap = self._cap_id(node, "display.scene")
            if nid is None or cap is None:
                last = "節點現在不在線上（睡覺中或離線），讀不到畫面"
                break
            try:
                s = await self.caller.call(nid, cap, "snapshot", {})
            except RuntimeError as e:
                last = str(e)
                await asyncio.sleep(0.2)
                continue
            ev = self._evidence(rec, node, nid, s)
            break
        if ev is None:
            ev = {"readback": "unavailable", "reason": last or "讀不到", "node": node, "at": self.clock()}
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
        imaging.save_png(png, s["width"], s["height"], s["palette"], s["pixels"])
        kind = self._kind_of(node)
        return {"source": "節點即時讀回（display.scene.snapshot）", "node": node, "node_id": "0x%016x" % s["node_id"],
                "boot_id": s["boot_id"], "sha256": s["sha256"], "sha256_verified": verified, "identity_matches_pool": identity_ok,
                "width": s["width"], "height": s["height"], "png": str(png.relative_to(self.state.path)), "at": self.clock(),
                "node_kind": kind, "real_device": kind in P.REAL_KINDS,
                "note": "" if kind in P.REAL_KINDS else "這是%s讀回的畫面，不是真機的結果" % P.KIND_LABELS[kind]}

    async def _wait_pictures(self, run, timeout):
        """等在線的（不深睡的）裝置各畫出第一張並讀回；睡覺中的不等。"""
        end = time.monotonic() + timeout
        rec = self.data["deployments"][run.app]
        while time.monotonic() < end and not run.stopping:
            online = self._online()
            want = [t for t in run.targets if t in online and not self._sleepy(t)]
            if not want or (all(t in rec["evidence"] for t in want) and run.host is not None):
                return
            await asyncio.sleep(0.05)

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
        return host

    async def _launch(self, app):
        rec = self.data["deployments"][app]
        run = Run(app, rec["version"], rec["targets"])
        self.runs[app] = run
        try:       # 版本是 git commit，內容不會變：狀態目錄裡的資料夾不見了就從 git 再取一次
            await asyncio.to_thread(SRC.extract, self._repo(app), rec["version"], self.state.version_dir(app, rec["version"]))
        except SRC.SourceError as e:
            async with run.lock:
                await self._fault_locked(run, "版本 %s 的檔案不見了，而且從 git 取不回來：%s" % (rec["short"], e))
            return run
        await self._reconcile(run)
        return run

    def _kick(self, run):
        if run.stopping:
            return
        if run.timer is not None:
            run.timer.cancel()
        run.timer = asyncio.get_running_loop().call_later(self.debounce, lambda: self._spawn(self._reconcile(run)))

    async def _reconcile(self, run):
        """讓執行中的狀態追上「該有的樣子」：能力到齊就啟動；有新的上線裝置出現（例如剛醒來的節點）就重綁。"""
        async with run.lock:
            rec = self.data["deployments"].get(run.app)
            if run.stopping or rec is None or rec["state"] != "active" or self.runs.get(run.app) is not run:
                return
            present = set(self._online()) & set(run.targets)
            if run.host is None:
                if not present:
                    return
                try:
                    host = self._make_host(rec, run)
                    if not host.needs_met():
                        return
                    await host.start()
                except AppError as e:
                    await self._fault_locked(run, "啟動失敗：%s" % e)
                    return
                run.host, run.seen = host, present
                self.hub.trace.emit("deploy_up", app=run.app, version=rec["short"], targets=run.targets)
            elif present - run.seen:
                run.quiet = True
                try:
                    old, run.host = run.host, None
                    await old.stop()
                    host = self._make_host(rec, run)
                    await host.start()
                except AppError as e:
                    await self._fault_locked(run, "重新綁定失敗：%s" % e)
                    return
                finally:
                    run.quiet = False
                run.host, run.seen = host, present
                self.hub.trace.emit("deploy_rebind", app=run.app, version=rec["short"], nodes=sorted(present))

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
        if run.stopping or rec is None or self.runs.get(run.app) is not run:
            return
        run.stopping = True
        if run.timer is not None:
            run.timer.cancel()
        host, run.host = run.host, None
        if host is not None:
            run.quiet = True
            try:
                await host.stop()
            except Exception:  # noqa: BLE001
                pass
        rec["state"] = "faulted"
        rec["fault"] = {"reason": reason, "at": self.clock(), "consecutive": run.streak, "errors": list(run.errors)}
        self.save()
        self.hub.trace.emit("deploy_fault", app=run.app, version=rec["short"], reason=reason, consecutive=run.streak)

    # ================================================================ 規劃：檢查

    def _claims_map(self, exclude=None):
        """{(節點, 能力 id): app}：目前被哪個小專案佔著（停止的不算；故障的還算，畫面還是它的）。"""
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
        v = {"name": name, "node_id": "0x%016x" % ids.node_id_for(name), "board": info.get("board") or (mine[0].board if mine else ""),
             "kind": kind, "kind_label": P.KIND_LABELS[kind], "real_device": kind in P.REAL_KINDS,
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

    def _validate_settings(self, spec, values):
        base, bad = spec["settings"], []
        for k, v in (values or {}).items():
            if k not in base:
                bad.append("這一版沒有設定「%s」（有：%s）" % (k, "、".join(sorted(base)) or "沒有可調的設定"))
                continue
            d = base[k]
            ok = (isinstance(d, bool) and isinstance(v, bool)) or \
                 (isinstance(d, (int, float)) and not isinstance(d, bool) and isinstance(v, (int, float)) and not isinstance(v, bool)) or \
                 (isinstance(d, str) and isinstance(v, str))
            if not ok:
                bad.append("設定「%s」的型別不對（預設值 %r）" % (k, d))
        return bad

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
                out["warnings"].append("%s 有還沒 commit 的改動，它們不會上線（上線的是 commit %s）" % (self._repo(app).path or app, sha[:8]))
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
            hard.append("app.toml 有問題：%s" % e)
            out["message"] = hard[-1]
            return out
        if spec["id"] != app:
            out["code"], out["_hard"] = "blocked", True
            hard.append("app.toml 的 id（%s）和資料夾名稱（%s）不一樣" % (spec["id"], app))
            out["message"] = hard[-1]
            return out
        overrides = dict((rec or {}).get("settings", {}))
        bad = self._validate_settings(spec, settings)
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
            out["nodes"].append(self._node_view(name, caps, P.node_fit(spec, name, caps), claims))
        view = {n["name"]: n for n in out["nodes"]}
        targets = []
        for t in nodes:
            if t not in view:
                hard.append("正式場沒有看過「%s」這台（它還沒連上過正式場；現在知道的：%s）" % (t, "、".join(names) or "沒有"))
            elif not view[t]["fits"]:
                for r in view[t]["reasons"]:
                    hard.append("%s：%s" % (t, r))
            else:
                targets.append(t)
        out["targets"] = list(nodes)
        if not nodes:
            hard.append("還沒指定要裝在哪些裝置上")
        pl = P.plan(spec, targets, caps)
        out["missing"] = P.missing_needs(pl)
        for m in out["missing"]:
            hard.append("缺少必要的%s：%s" % (m["label"], m["reason"]))
        out["bindings"] = [{"need": i["name"], "kind": i["kind"], "label": P.label(i["kind"]), "count": i["count"],
                            "optional": i["optional"], "bound": [P.cap_name(c) for c in i["bound"]],
                            "borrowed": [P.cap_name(c) for c in i["borrowed"]]} for i in pl]
        # ---- 佔用
        for node, cap, kind in P.claims(pl):
            owner = claims.get((node, cap))
            if owner:
                out["conflicts"].append({"node": node, "cap": cap, "kind": kind, "label": P.label(kind), "used_by": owner,
                                         "text": "%s 的%s現在是 %s 在用" % (node, P.label(kind), owner)})
                if owner.startswith(SCHEDULE_PREFIX):
                    out["conflicts"][-1]["schedule"] = owner[len(SCHEDULE_PREFIX):]
        # ---- 權限
        uses = P.perms_used(spec)
        approved = list((rec or {}).get("approved_permissions", []))
        new = [u for u in uses if u not in approved] if rec else []
        out["needs_confirm"] = new
        out["permissions"] = {"uses": uses, "approved": approved, "new": new, "labels": P.perm_labels(),
                              "first_time": rec is None}
        # ---- 模擬檢查
        if hard:
            out["sim_check"] = {"state": "not_run", "why": "前面的條件還沒過，先不跑"}
        elif not sim:
            out["sim_check"] = {"state": "skipped", "why": why_sim_skipped or "沒有要求"}
        elif not self.sim_check:
            out["sim_check"] = {"state": "skipped", "why": "這個 Hub 沒有開模擬檢查（只有測試用）"}
        else:
            out["sim_check"] = await self._sim(app, sha, vdir, targets, caps, pl, out["settings"]["effective"], recheck)
            sc = out["sim_check"]
            if not sc.get("ok"):
                out["code"] = "sim_failed"
                for r in (sc.get("reasons") or []) + ["模擬時出錯：" + e for e in sc.get("errors", [])] + \
                         ["模擬時畫面被拒絕：" + e for e in sc.get("rejected", [])]:
                    hard.append(r)
                if not hard:
                    hard.append("模擬檢查沒有通過")
            out["warnings"].extend(sc.get("warnings", []))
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
            return "可以上線：%s 的版本 %s → %s" % (c["app"], c["short"], "、".join(c["targets"]))
        if c["reasons"]:
            return "現在不能上線：" + c["reasons"][0] + ("（還有 %d 項）" % (len(c["reasons"]) - 1) if len(c["reasons"]) > 1 else "")
        if c["conflicts"]:
            return "要換掉別的小專案才能上線：" + "；".join(x["text"] for x in c["conflicts"]) + "（確定的話加 replace）"
        if c["needs_confirm"]:
            labels = c["permissions"]["labels"]
            return "這一版多用了新的權限類別：%s（確定的話加 confirm）" % "、".join(labels[p] for p in c["needs_confirm"])
        return "不能上線"

    async def _sim(self, app, sha, vdir, targets, caps, pl, settings, recheck):
        profiles = []
        for t in targets:
            mine = [c for c in caps if c.node_name == t]
            profiles.append(simcheck.profile_of(mine[0].board, self._sleepy(t, caps),
                                                [c.spec for c in mine if c.kind == "display.scene"]))
        uniq = [dict(p) for p in {json.dumps(p, sort_keys=True): p for p in profiles}.values()]
        borrowed = sorted({c.kind for item in pl for c in item["borrowed"]})
        key = simcheck.cache_key(app, sha, uniq, settings)
        f = self.state.check_file(key)
        if not recheck and f.exists():
            try:
                res = json.loads(f.read_text(encoding="utf-8"))
                res.update(state="cached", cached=True, key=key)
                return res
            except (OSError, ValueError):
                pass
        res = await simcheck.run(vdir, app, settings, uniq, borrowed, rt_path=self.rt_path, timeout=self.sim_timeout, clock=self.clock)
        res.update(state="ran", cached=False, key=key)
        try:
            f.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        return res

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
            return await self._deploy_locked(app, version, nodes, replace, confirm, settings, recheck, wait, action)

    async def _deploy_locked(self, app, version, nodes, replace, confirm, settings, recheck, wait, action):
        """上線的本體（呼叫端已經拿著 _mut；螢幕排程一次上好幾頁時也走這裡）。"""
        rec = self.data["deployments"].get(app)
        if nodes is None:
            nodes = list(rec["targets"]) if rec else []
        nodes = list(dict.fromkeys(nodes))
        c = await self._check_core(app, version, nodes, rec, settings, recheck, sim=(action == "deploy"),
                                   why_sim_skipped="回到上一版不重跑模擬檢查（這一版上線時已經檢查過）")
        pub = {k: v for k, v in c.items() if k != "_hard"}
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
        old = self.runs.pop(app, None)
        if old is not None:
            await self._halt(old)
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
        self._prune(app, rec)
        self.save()
        self.hub.trace.emit("deploy_" + action, app=app, version=sha[:8], targets=nodes)
        run = await self._launch(app)
        if wait and wait > 0:
            await self._wait_pictures(run, wait)
        what = "回到" if action == "rollback" else "已上線"
        return {"ok": True, "message": "%s %s 的版本 %s（%s）" % (what, app, sha[:8], c["subject"] or "無說明"),
                "reasons": [], "conflicts": [], "needs_confirm": [], "check": pub, "deployment": self._describe(app)}

    async def _displace(self, app, nodes, by):
        """被別的小專案取代：這些裝置從它的上線清單拿掉；清單空了就停掉它。"""
        rec = self.data["deployments"].get(app)
        if rec is None:
            return
        rec["targets"] = [t for t in rec["targets"] if t not in nodes]
        note = {"version": rec["version"], "short": rec["short"], "subject": "被 %s 取代：%s" % (by, "、".join(sorted(nodes))),
                "at": self.clock(), "action": "displaced", "targets": list(rec["targets"])}
        rec["history"].insert(0, note)
        old = self.runs.pop(app, None)
        if old is not None:
            await self._halt(old)
        if rec["targets"]:
            rec["evidence"] = {k: v for k, v in rec["evidence"].items() if k in rec["targets"]}
            self.save()
            await self._launch(app)
        else:
            rec["state"] = "stopped"
            self.save()
        self.hub.trace.emit("deploy_displaced", app=app, nodes=sorted(nodes), by=by)

    def _prune(self, app, rec):
        """只留最近 keep_versions 個上線過的版本；其他的版本資料夾刪掉（剛取出、還沒用的也一起；prune_min_age 秒內才取出的不動）。"""
        keep = {h["version"] for h in self._distinct_versions(rec)[:self.keep_versions]} | {rec["version"]}
        base = self.state.path / "versions" / app
        if not base.is_dir():
            return
        for d in base.iterdir():
            if d.name not in keep and d.is_dir() and time.time() - d.stat().st_mtime >= self.prune_min_age:
                shutil.rmtree(d, ignore_errors=True)
                self._specs.pop((app, d.name), None)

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
        out = {"ok": True, "message": "%s 有 %d 個可上線的版本" % (app, len(rows)), "versions": rows, "dirty": dirty,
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
        return c

    async def m_deploy(self, a):
        return await self._deploy(a["app"], a.get("version"), a.get("nodes"), bool(a.get("replace")), a.get("confirm") or [],
                                  a.get("settings"), bool(a.get("recheck")), a.get("wait", DEFAULT_WAIT), "deploy")

    async def m_rollback(self, a):
        app = a["app"]
        rec = self.data["deployments"].get(app)
        if rec is None:
            return self._fail("not_deployed", "%s 還沒有上線過，沒有上一版可以回去" % app)
        past = [h for h in self._distinct_versions(rec)[:self.keep_versions]
                if h["version"] != rec["version"] and self.state.version_dir(app, h["version"]).exists()]
        if a.get("to"):
            want = str(a["to"])
            hit = [h for h in self._distinct_versions(rec)[:self.keep_versions] if h["version"].startswith(want)]
            if not hit:
                names = "、".join(h["short"] for h in self._distinct_versions(rec)[:self.keep_versions])
                return self._fail("no_previous", "「%s」不是最近上線過的版本（有：%s）" % (want, names or "沒有"))
            target = hit[0]["version"]
        else:
            if not past:
                return self._fail("no_previous", "%s 沒有更早的版本可以回去（只上線過一個版本）" % app)
            target = past[0]["version"]
        return await self._deploy(app, target, list(rec["targets"]), bool(a.get("replace")), [], None, False,
                                  a.get("wait", DEFAULT_WAIT), "rollback")

    async def m_stop(self, a):
        async with self._mut:
            app = a["app"]
            rec = self.data["deployments"].get(app)
            if rec is None:
                return self._fail("not_deployed", "%s 沒有上線" % app)
            run = self.runs.pop(app, None)
            if run is not None:
                await self._halt(run)
            rec["state"], rec["fault"] = "stopped", None
            self.save()
            self.hub.trace.emit("deploy_stop", app=app, version=rec["short"])
            return {"ok": True, "message": "已停止 %s（裝置保留最後一張畫面；要再上線用 retry 或 deploy）" % app, "reasons": [],
                    "conflicts": [], "needs_confirm": [], "deployment": self._describe(app)}

    async def m_retry(self, a):
        async with self._mut:
            app = a["app"]
            rec = self.data["deployments"].get(app)
            if rec is None:
                return self._fail("not_deployed", "%s 沒有上線過" % app)
            caps, claims = self._known(), self._claims_map(exclude=app)
            pl = P.plan(self._spec(app, rec["version"]), rec["targets"], caps)
            conflicts = [{"node": n, "cap": c, "kind": k, "label": P.label(k), "used_by": claims[(n, c)],
                          "text": "%s 的%s現在是 %s 在用" % (n, P.label(k), claims[(n, c)])} for n, c, k in P.claims(pl) if (n, c) in claims]
            if conflicts:
                return self._fail("conflict", "不能重試：" + "；".join(x["text"] for x in conflicts), [x["text"] for x in conflicts],
                                  conflicts=conflicts)
            old = self.runs.pop(app, None)
            if old is not None:
                await self._halt(old)
            rec["state"], rec["fault"], rec["evidence"], rec["last_update"] = "active", None, {}, {}
            self.save()
            self.hub.trace.emit("deploy_retry", app=app, version=rec["short"])
            run = await self._launch(app)
            if a.get("wait", DEFAULT_WAIT) > 0:
                await self._wait_pictures(run, a.get("wait", DEFAULT_WAIT))
            return {"ok": True, "message": "已重新啟動 %s（版本 %s）" % (app, rec["short"]), "reasons": [], "conflicts": [],
                    "needs_confirm": [], "deployment": self._describe(app)}

    async def m_set_settings(self, a):
        async with self._mut:
            app = a["app"]
            rec = self.data["deployments"].get(app)
            if rec is None:
                return self._fail("not_deployed", "%s 沒有上線，沒有設定可以覆寫" % app)
            spec = self._spec(app, rec["version"])
            bad = self._validate_settings(spec, a.get("values"))
            unknown = [k for k in (a.get("reset") or []) if k not in spec["settings"]]
            bad += ["這一版沒有設定「%s」" % k for k in unknown]
            if bad:
                return self._fail("bad_settings", bad[0], bad)
            for k in a.get("reset") or []:
                rec["settings"].pop(k, None)
            rec["settings"].update(a.get("values") or {})
            rec["evidence"], rec["last_update"] = {}, {}          # 設定一改畫面可能就不同：舊證據不能冒充新的
            self.save()
            if rec["state"] == "active":
                old = self.runs.pop(app, None)
                if old is not None:
                    await self._halt(old)
                await self._launch(app)
            self.hub.trace.emit("deploy_settings", app=app, settings=rec["settings"])
            return {"ok": True, "message": "已更新 %s 的設定（沒有產生新版本）" % app, "reasons": [], "conflicts": [],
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
            return self._fail("bad_node", "種類只能是 %s" % "、".join(NODE_KINDS))
        if self._kind_of(name) == "sim":
            return self._fail("bad_node", "%s 是模擬節點（宣告了 sim.control），種類是自動認的，不能改" % name)
        info = self.data["nodes"].setdefault(name, {})
        if kind == "unknown":
            info.pop("kind", None)
        else:
            info["kind"] = kind
        self.save()
        return {"ok": True, "message": "已把 %s 登記為：%s" % (name, P.KIND_LABELS[kind]), "reasons": [], "conflicts": [],
                "needs_confirm": []}

    async def m_evidence(self, a):
        """某個上線的小專案在某台裝置上最後一次讀回的畫面（PNG，base64）。讓工作台不必讀狀態目錄的檔案就能顯示讀回的圖。"""
        app, node = a["app"], a["node"]
        rec = self.data["deployments"].get(app)
        ev = ((rec or {}).get("evidence") or {}).get(node)
        if rec is None:
            return self._fail("not_deployed", "%s 沒有上線" % app)
        if not ev or not ev.get("png"):
            why = (ev or {}).get("reason") or "還沒有從這台裝置讀回過畫面"
            return self._fail("no_evidence", why, [why])
        base = (self.state.path / "evidence").resolve()
        path = (self.state.path / ev["png"]).resolve()
        if base not in path.parents or not path.is_file():
            return self._fail("no_evidence", "讀回的畫面檔不見了", ["讀回的畫面檔不見了"])
        return {"ok": True, "message": "%s 在 %s 上最後一次讀回的畫面" % (app, node), "reasons": [], "conflicts": [], "needs_confirm": [],
                "app": app, "node": node, "sha256": ev.get("sha256"), "at": ev.get("at"), "width": ev.get("width"),
                "height": ev.get("height"), "real_device": bool(ev.get("real_device")), "node_kind": ev.get("node_kind"),
                "note": ev.get("note") or "", "png_base64": base64.b64encode(path.read_bytes()).decode("ascii")}

    def _repo(self, app):
        """The AppLoc (git repo + where the app lies in it) of `app`: the first source that has it; the workspace's (missing) location when none does."""
        for src in self.sources:
            loc = src.locate(app)
            if loc is not None:
                return loc
        first = self.sources[0] if self.sources else plugin_sources.AppSource(plugin_sources.WORKSPACE, plugins.workspace_dir())
        return first.loc_for(first.dir / app)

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
        except Exception:  # noqa: BLE001 — repo 讀不到時狀態照回，未安裝區留空
            listed = []
        deployed = set(self.data["deployments"])
        available = [x for x in listed if x["id"] not in deployed]
        if a.get("app"):
            available = [x for x in available if x["id"] == a["app"]]
        return {"deployments": [self._describe(x) for x in apps if x in self.data["deployments"]], "available": available,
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
        targets = []
        for t in rec["targets"]:
            nv = self._node_view(t, caps, None, {})
            shown = run.last_show.get(t) if run else None
            if rec["state"] in ("faulted", "stopped"):
                st = rec["state"]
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
                            "evidence": rec["evidence"].get(t)})
        states = [t["state"] for t in targets]
        if rec["state"] in ("faulted", "stopped"):
            state = rec["state"]
        elif states and all(s == "running" for s in states):
            state = "running"
        elif "waiting_wake" in states:
            state = "waiting_wake"
        else:
            state = "applying"
        out = {"app": app, "summary": rec.get("summary", ""), "app_version": spec["version"] if spec else None,
               "version": rec["version"], "short": rec["short"],
               "subject": rec["subject"], "deployed_at": rec["deployed_at"], "state": state,
               "headline": self._headline(rec, state, targets, now), "targets": targets,
               "permissions": {"uses": rec["permissions"], "approved": rec["approved_permissions"], "labels": P.perm_labels()},
               "settings": {"defaults": spec["settings"] if spec else {}, "overrides": rec["settings"],
                            "effective": self._effective_settings(rec, spec) if spec else rec["settings"]},
               "history": rec["history"][:10], "sim_check": rec.get("sim_check"),
               "previous": next((h["short"] for h in self._distinct_versions(rec) if h["version"] != rec["version"]), None),
               "schedules": self.sched.keys_for_app(app), "source": self._repo(app).describe()}
        if rec.get("fault"):
            out["fault"] = rec["fault"]
        return _clean(out)

    def _headline(self, rec, state, targets, now):
        name = rec["app"]
        if state == "faulted":
            return "%s 已被停掉（故障）：%s。裝置保留最後一張正確的畫面。" % (name, rec["fault"]["reason"])
        if state == "stopped":
            return "%s 已停止，裝置保留最後一張畫面。" % name
        if state == "running":
            return "%s 在 %d 台裝置上線上運作（版本 %s）。" % (name, len(targets), rec["short"])
        if state == "waiting_wake":
            w = [t for t in targets if t["state"] == "waiting_wake"]
            parts = []
            for t in w:
                if t["next_wake_at"]:
                    parts.append("%s（預計 %s 醒來）" % (t["node"], time.strftime("%H:%M", time.localtime(t["next_wake_at"]))))
                else:
                    parts.append("%s（醒來時間還不知道）" % t["node"])
            return "%s 已排好；%s 醒來後才會換上（版本 %s）。" % (name, "、".join(parts), rec["short"])
        wait = [t["node"] for t in targets if t["state"] in ("applying", "offline")]
        return "%s 已啟動，等 %s 畫出第一張畫面（版本 %s）。" % (name, "、".join(wait) or "裝置", rec["short"])

    # ================================================================ RPC 入口（hub.control 的 extensions 轉進來）

    def handle_rpc(self, ep, req):
        h = self.hub
        mdef = self.c["capabilities"]["hub.deploy"]["methods"].get(req["method"])
        err, args = None, {}
        if self.data is None:
            err = "unavailable: 上線管理還沒啟動"
        elif mdef is None:
            err = "no_such_method: hub.deploy 沒有方法 %s" % req["method"]
        else:
            try:
                args = self.ck.fields(mdef["args"], req["args"], "args")
            except ValueError as e:
                err = "bad_args: %s" % e
        if err is None:
            if req["method"] in READ_ONLY:
                allowed = h.policy.decide("control")[0] == "allow"
            else:
                allowed = h._permit(ep.name, "control", "hub.deploy", req["method"], "hub")
            if not allowed:
                err = "permission_denied: 權限類別「%s」目前不允許" % self.c["permissions"]["control"]
        if err is not None:
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error=err)
            return M.ACK_ACCEPTED
        self._spawn(self._run(ep, req, args))
        return M.ACK_ACCEPTED

    async def _run(self, ep, req, args):
        h = self.hub
        try:
            result = _clean(await getattr(self, "m_" + req["method"])(args))
            h._send_reply(ep.node_id, req["id"], h.hub_id, True, result=result)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            h._send_reply(ep.node_id, req["id"], h.hub_id, False, error="internal: %s: %s" % (type(e).__name__, e))
