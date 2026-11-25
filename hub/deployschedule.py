"""The run-time of screen schedules: one screen changes app by time of day, and a slot with two or more pages changes page with two keys.

The pure logic (validating slots, which slot is it now, seconds to the next boundary, clamping next_wake) is in hub/schedule.py; this is
the part that hangs on the Live Hub:

- **Who draws** (the Hub's RPC gate rpc_gates): only the app of the current page of the current slot has its display.scene.show sent to the
  device. The apps of the other pages receive data and compute their pictures as usual, but their show is held back on the platform (the reply is
  {ok=true, held=true}: not an error, not sent) and the platform remembers its last one. On a page or slot change the platform redraws the
  newly current page's last picture (the app does not have to cooperate); when a sleeping screen wakes and the current page's app only answers
  with a hint (nothing changed) while the screen shows something else, the platform swaps the hint for that app's last show.
- **Page keys** (deliver_filters): the platform subscribes to two keys of the device (by default the first LEFT/RIGHT pair the board declares) and a
  click changes page. A lent key is not delivered to the page apps; other keys only go to the app of the current page. A slot with one page lends nothing.
- **next_wake_seconds** is clamped to the next slot boundary (one slot = no boundary = no clamping).
- **Freeze slots** (a slot with freeze = true has no pages): no app may show (all held, as above) and the screen stays on its last picture. When a
  sleeping device wakes, any show/hint of an app in the schedule is replaced by a "sleep until the end of this slot" hint (node.sleep.hint), so the
  device sleeps straight to the boundary instead of waking every interval for nothing. A device that does not sleep needs nothing.
- **Page-change sound**: when a key changes the page (really to another page), a short tone goes to the same device's audio.tone first (lower for
  previous, higher for next) and then the new page's show, so even a 20-second refresh gives an immediate "I felt that". The schedule's
  page_sound (--page-sound on|off) decides; unset = the device sounds if it has audio.tone. A device without audio.tone skips it without an error;
  single-page slots (no lent keys) and freeze slots never change page and so never sound.
- The **page number** is kept in the Live Hub's state (schedules[<device>/<capability>].page): it survives a restart and goes back to the first page on a slot change.

Schedules are stored in state.json of the state folder (schedules) and edited with `weave deploy schedule`, never by hand.
"""
import asyncio

from contract import cbor
from hub import msg
from hub import schedule as S
from link import message as M

PREFIX = "schedule "             # the name of the owner (used_by of claims/conflicts): "schedule e1002-1/screen"
WAKE_GRACE = 30                  # 會深睡的節點比交界早醒這麼多秒，仍算新時段（它的計時器不準）
WAKE_REPLAY_DELAY = 4.0          # 節點醒來後等 app 自己畫這麼久；還是沒畫目前這頁，平台把記住的最後一張重畫
HOLD_ON_SWITCH = 40              # 會深睡的節點被按鍵換頁後，請它多醒這麼久讓新頁畫完
# 換頁提示音（audio.tone.play 的 hz、ms；契約範圍 hz 20–20000、ms 1–2000）：上一頁低、下一頁高，短短一聲
TONE_PREV_HZ, TONE_NEXT_HZ, TONE_MS = 1000, 1800, 70


def key_of(node, cap):
    return "%s/%s" % (node, cap)


def _text(v):
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


class Scheduler:
    def __init__(self, deployer, tz_offset_minutes=None, wake_grace=WAKE_GRACE, wake_replay_delay=WAKE_REPLAY_DELAY,
                 hold_on_switch=HOLD_ON_SWITCH, tone_prev_hz=TONE_PREV_HZ, tone_next_hz=TONE_NEXT_HZ, tone_ms=TONE_MS):
        self.d = deployer
        self.hub = deployer.hub
        self.tz = tz_offset_minutes
        self.wake_grace, self.wake_replay_delay, self.hold_on_switch = wake_grace, wake_replay_delay, hold_on_switch
        self.tone_prev_hz, self.tone_next_hz, self.tone_ms = tone_prev_hz, tone_next_hz, tone_ms
        # 換頁重畫的 show 一律要整頁刷新（新頁和舊頁幾乎全不同）：契約的 show 有 refresh 參數（電子紙局部刷新那條線）才帶，沒有就什麼都不加
        show_args = deployer.c["capabilities"]["display.scene"]["methods"]["show"]["args"]
        self.page_change_args = {"refresh": "full"} if "refresh" in show_args else {}
        self.last = {}               # (app, 節點, 能力 id) -> {"args": 最後一次 show 的參數, "at": 時間}
        self.owner = {}              # 排程 key -> 螢幕上現在畫的是哪個 app（None＝不知道）
        self.applied = {}            # 排程 key -> (時段, app)：平台已經處理過的「現在是誰」
        self.subscribed = set()      # (節點 id, topic, boot_id)：已經訂閱的借用鍵
        self._norm = {}              # 排程 key -> (json, 整理過的時段)
        self._timer = None
        self._replay_timers = {}
        self._started = False

    # ================================================================ 資料

    @property
    def table(self):
        return self.d.data["schedules"]

    def start(self):
        self._started = True
        self.hub.rpc_gates.append(self.gate)
        self.hub.deliver_filters.append(self.drop_for_app)
        self.d.caller.on_data = self.on_data
        self.on_directory()
        self._arm()

    def stop(self):
        self._started = False
        for lst, f in ((self.hub.rpc_gates, self.gate), (self.hub.deliver_filters, self.drop_for_app)):
            if f in lst:
                lst.remove(f)
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        for t in self._replay_timers.values():
            t.cancel()
        self._replay_timers.clear()

    def slots(self, key):
        rec = self.table[key]
        sig = repr(rec["slots"])
        hit = self._norm.get(key)
        if hit is None or hit[0] != sig:
            hit = self._norm[key] = (sig, S.normalize(rec["slots"]))
        return hit[1]

    def pages_of(self, key):
        """這個排程用到的所有 app（依出現順序、不重複）。"""
        seen = []
        for sl in self.table[key]["slots"]:
            for p in sl["pages"]:
                if p not in seen:
                    seen.append(p)
        return seen

    def members(self, key):
        """佔著這個螢幕的 app：排程的頁面，加上換排程時還沒撤下的舊頁面（leaving）。"""
        return self.pages_of(key) + [p for p in self.table[key].get("leaving", []) if p not in self.pages_of(key)]

    def keys_for_app(self, app):
        return [k for k in self.table if app in self.pages_of(k)]

    def keys_for_node(self, node):
        return [k for k, r in self.table.items() if r["node"] == node]

    def _live(self, app):
        rec = self.d.data["deployments"].get(app)
        return rec is not None and rec["state"] == "active"

    def _now(self, sleepy=False):
        """(一天裡的第幾分鐘, 秒)。sleepy＝True：選頁用，會深睡的節點計時器不準，交界前一點點醒來也當新時段（往後算 wake_grace 秒）。"""
        minute, sec = S.local_now(self.d.clock(), self.tz)
        if sleepy:
            total = minute * 60 + sec + self.wake_grace
            minute, sec = (total // 60) % S.DAY, total % 60
        return minute, sec

    def _sleepy(self, node):
        return self.d._sleepy(node)

    # ================================================================ 現在是誰

    def current(self, key):
        """(時段編號, 頁碼, app)。時段變了頁碼回到第一頁；頁碼存進狀態。
        app 是 None＝這個時段的頁面都沒在線上（停了或故障）。"""
        rec = self.table[key]
        slots = self.slots(key)
        minute, _ = self._now(self._sleepy(rec["node"]))
        si = S.slot_index_at(slots, minute)
        pages = slots[si]["pages"]
        page = rec.get("page") or {}
        idx = page.get("index", 0) if page.get("slot") == si else 0
        if page.get("slot") != si or page.get("index") != idx:
            rec["page"] = {"slot": si, "index": idx}
            self.d.save()
        idx = idx if idx < len(pages) else 0
        for k in range(len(pages)):                 # 頁面停了或故障：跳到下一個還在線上的
            j = (idx + k) % len(pages)
            if self._live(pages[j]):
                return si, j, pages[j]
        return si, idx, None

    def to_boundary(self, key):
        """離下一個時段交界還有幾秒（真的時間，不加 wake_grace：夾 next_wake 用）。"""
        minute, sec = self._now(False)
        return S.seconds_to_boundary(self.slots(key), minute, sec)

    def to_slot_end(self, key, sleepy=False):
        """離目前時段結束還有幾秒（真的時間）。sleepy＝True 時「目前時段」照選頁的算法（交界前 wake_grace 秒內醒來算新時段），
        所以交界前一點點醒來、落在凍結時段的節點，睡到的是凍結時段的結束，不是前一個時段的。"""
        minute, sec = self._now(sleepy)
        left = S.seconds_to_boundary(self.slots(key), minute, sec)
        return None if left is None else left + (self.wake_grace if sleepy else 0)

    def frozen(self, key):
        """現在（選頁的算法）是不是凍結時段。"""
        si, _, _ = self.current(key)
        return bool(self.slots(key)[si].get("freeze"))

    def _freeze_hint(self, key, node_rec):
        """凍結時段裡，會睡的節點要睡到時段結束：回 (睡眠能力 id, 秒數)；node_rec 是 Hub 登記的節點。不會睡、算不出來回 None。"""
        if not self._sleepy(node_rec.name):
            return None
        cap = next((c["id"] for c in node_rec.caps if c["kind"] == "node.sleep"), None)
        left = self.to_slot_end(key, True)
        return None if cap is None or left is None else (cap, max(1, min(int(left), 30 * 86400)))

    def page_sound(self, key):
        """這個排程換頁時要不要響：設定值（True／False）；沒設（None）＝這個節點有 audio.tone 就響。"""
        rec = self.table[key]
        want = rec.get("page_sound")
        if want is not None:
            return bool(want)
        return any(c.node_name == rec["node"] and c.kind == "audio.tone" for c in self.d._known())       # 睡覺中的節點用上次宣告

    def lent(self, key):
        """目前這個時段有借鍵嗎（兩頁以上才借）。"""
        slots = self.slots(key)
        si, _, _ = self.current(key)
        return len(slots[si]["pages"]) >= 2 and bool(self.table[key].get("keys"))

    # ================================================================ 誰在畫：Hub 的 RPC 檢查點

    def gate(self, ep, rec, decl, method, args):
        """None＝照常；{"reply": 結果}＝在平台就回覆、不送節點；{"forward": (能力 id, 方法, 參數)}＝改成送這個。"""
        kind = decl["kind"]
        if kind == "display.scene" and method == "show":
            keys = [k for k in self.keys_for_node(rec.name) if self.table[k]["cap"] == decl["id"]]
        elif kind == "node.sleep" and method == "hint":
            keys = self.keys_for_node(rec.name)
        else:
            return None
        if not keys:
            return None
        caller = ep.name[4:] if ep.name.startswith("app:") else None
        mine = [k for k in keys if caller in self.pages_of(k)] if caller else []
        if method == "show" and mine:
            self.last[(caller, rec.name, decl["id"])] = {"args": dict(args), "at": self.d.clock()}
        for key in mine:                            # 這個 app 是排程裡的一頁
            si, _, app = self.current(key)
            if app != caller:
                self._note_held(caller, rec.name)
                self.hub.trace.emit("schedule_held", app=caller, node=rec.name, method=method, schedule=key)
                if self.slots(key)[si].get("freeze"):         # 凍結：不讓任何 app 畫，但會睡的節點要睡到時段結束
                    nap = self._freeze_hint(key, rec)
                    if nap is not None:
                        return {"forward": (nap[0], "hint", {"next_wake_seconds": nap[1]})}
                return {"reply": {"ok": True, "held": True}}
        out = dict(args)
        sec = out.get("next_wake_seconds")
        if sec is not None:
            bounds = [b for b in (self.to_boundary(k) for k in keys) if b is not None]
            if bounds:
                out["next_wake_seconds"] = S.clamp_wake(sec, min(bounds))
        if not mine:
            return {"forward": (decl["id"], method, out)} if out != args else None
        key = mine[0]
        cap_id = self.table[key]["cap"]
        if method == "show":
            self.owner[key] = caller
            return {"forward": (decl["id"], "show", out)} if out != args else None
        # hint：目前這頁的 app 說「沒變」，但螢幕上不是它的畫面 → 換成它最後一張 show
        mem = self.last.get((caller, rec.name, cap_id))
        if self.owner.get(key) != caller and mem is not None:
            show = {**mem["args"], **self.page_change_args}
            if out.get("next_wake_seconds") is not None:
                show["next_wake_seconds"] = out["next_wake_seconds"]
            self.owner[key] = caller
            return {"forward": (cap_id, "show", show)}
        return {"forward": (decl["id"], method, out)} if out != args else None

    def _note_held(self, app, node):
        """被擋下的畫面也算「畫過了」（狀態才不會一直停在啟動中）；不讀回畫面（螢幕上是別頁的）。"""
        run = self.d.runs.get(app)
        rec = self.d.data["deployments"].get(app)
        if run is None or rec is None or node not in run.targets:
            return
        first = node not in run.last_show
        now = self.d.clock()
        run.last_show[node] = now
        rec["last_update"][node] = now
        run.evidence_pending.discard(node)
        if first:
            self.d.save()

    # ================================================================ 換頁鍵

    def _button_of(self, source_id, topic):
        """(節點名, 按鍵的能力 id)；不是 input.button 的事件 topic 回 None。"""
        r = self.hub.registry.get(source_id)
        if r is None or r.kind != "node":
            return None
        for d in r.caps:
            if d["kind"] == "input.button" and d["data"].get("event") == topic:
                return r.name, d["id"]
        return None

    def drop_for_app(self, ep, source_id, topic):
        """app 收數據之前的過濾：借走的鍵不送；排程裡不是目前這頁的 app 也不收鍵。"""
        if not ep.name.startswith("app:"):
            return False
        hit = self._button_of(source_id, topic)
        if hit is None:
            return False
        node, cap = hit
        app = ep.name[4:]
        for key in self.keys_for_node(node):
            if app not in self.pages_of(key):
                continue
            if self.lent(key) and cap in self.table[key]["keys"].values():
                return True
            if self.current(key)[2] != app:
                return True
        return False

    def on_data(self, source_id, topic, payload):
        """平台自己訂閱的借用鍵：click ＝換頁。"""
        hit = self._button_of(source_id, topic)
        if hit is None:
            return
        node, cap = hit
        try:
            ev = _text(cbor.loads(payload))
        except cbor.CborError:
            return
        if ev != "click":
            return
        for key in self.keys_for_node(node):
            rec = self.table[key]
            if not self.lent(key):
                continue
            delta = {rec["keys"].get("prev"): -1, rec["keys"].get("next"): 1}.get(cap)
            if delta is None:
                continue
            self.turn(key, delta, "key %s" % cap)

    def turn(self, key, delta, why):
        """換頁（上一頁／下一頁，頭尾相接；跳過沒在線上的頁），然後把新頁最後一張重畫。回傳新的 app。"""
        rec = self.table[key]
        si, idx, _ = self.current(key)
        pages = self.slots(key)[si]["pages"]
        if not pages:
            return None                              # 凍結時段沒有頁面可換
        old = idx if idx < len(pages) else 0
        for _ in range(len(pages)):
            idx = S.step_page(idx, len(pages), delta)
            if self._live(pages[idx]):
                break
        rec["page"] = {"slot": si, "index": idx}
        self.d.save()
        self.hub.trace.emit("schedule_turn", schedule=key, slot=si, page=pages[idx], why=why)
        tone = None
        if why.startswith("key") and pages[idx] != pages[old] and self.page_sound(key):
            tone = self.tone_next_hz if delta > 0 else self.tone_prev_hz
        self.d._spawn(self._switch(key, why, tone))
        return pages[idx]

    # ================================================================ 換時段、重畫

    def on_directory(self):
        """目錄有變：節點上線就訂閱它的借用鍵；螢幕上不是目前這頁的畫面時，等一下沒人自己畫就替它重畫。"""
        if not self._started:
            return
        for key, rec in self.table.items():
            node_id, n = next(((i, x) for i, x in self.hub.directory.nodes.items() if x["name"] == rec["node"]), (None, None))
            if n is None:
                continue
            if rec.get("keys"):
                for cap in rec["keys"].values():
                    decl = next((c for c in n["caps"] if c["id"] == cap), None)
                    if decl is None:
                        continue
                    topic = decl["data"]["event"]
                    mark = (node_id, topic, n["boot_id"])
                    if mark not in self.subscribed:
                        self.subscribed.add(mark)
                        self.hub.subscribe(self.d.caller, node_id, topic, 0, M.QUEUE_ONLINE_ONLY)
            cur = self.current(key)[2]
            if cur is not None and self.owner.get(key) != cur and key not in self._replay_timers:
                self._replay_timers[key] = asyncio.get_running_loop().call_later(
                    self.wake_replay_delay, lambda k=key: self._replay_due(k))

    def _replay_due(self, key):
        self._replay_timers.pop(key, None)
        if self._started and key in self.table and self.owner.get(key) != self.current(key)[2]:
            self.d._spawn(self._switch(key, "device online"))

    def tick(self):
        """時間到了就看看有沒有換時段；換了就重畫。測試手動叫它（假時鐘不會自己走）；正式場由計時器叫。"""
        if not self._started:
            return
        for key in list(self.table):
            si, _, app = self.current(key)
            if self.applied.get(key) != (si, app):
                self.d._spawn(self._switch(key, "slot change"))
        self._arm()

    def _arm(self):
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if not self._started:
            return
        bounds = [b for b in (self.to_boundary(k) for k in self.table) if b is not None]
        if bounds:
            self._timer = asyncio.get_running_loop().call_later(max(1, min(bounds)) + 1, self._on_timer)

    def _on_timer(self):
        self._timer = None
        self.tick()

    async def _switch(self, key, why, tone=None):
        """把目前這頁最後一張畫面重畫到螢幕上（節點在線才畫；睡覺中的等它醒來，見 gate 與 on_directory）。
        tone（Hz）：按鍵換頁的提示音，在送 show 之前先響（整頁刷新要十幾秒，先讓人知道按到了）；節點沒有 audio.tone 就略過，失敗也不影響換頁。"""
        rec = self.table.get(key)
        if rec is None:
            return
        si, _, app = self.current(key)
        self.applied[key] = (si, app)
        if app is None:
            return
        node, cap = rec["node"], rec["cap"]
        nid = self.d._online().get(node)
        if tone is not None and nid is not None:
            await self._beep(node, nid, tone)
        mem = self.last.get((app, node, cap))
        if nid is None or mem is None or (self.owner.get(key) == app and not why.startswith("key")):
            return                                  # 螢幕上已經是這頁的畫面（按鍵換頁才一定重畫）
        args = {**mem["args"], **self.page_change_args}
        try:
            await self.d.caller.call(nid, cap, "show", args)
        except RuntimeError as e:
            self.hub.trace.emit("schedule_error", schedule=key, app=app, msg=str(e))
            return
        self.owner[key] = app
        self.hub.trace.emit("schedule_redraw", schedule=key, app=app, why=why)
        if self._sleepy(node) and why.startswith("key"):
            nid_cap = self.d._cap_id(node, "node.sleep")
            if nid_cap:
                try:
                    await self.d.caller.call(nid, nid_cap, "hold", {"seconds": self.hold_on_switch})
                except RuntimeError:
                    pass

    async def _beep(self, node, nid, hz):
        cap = self.d._cap_id(node, "audio.tone")
        if cap is None:
            return                                  # 節點沒有蜂鳴器：略過
        try:
            await self.d.caller.call(nid, cap, "play", {"hz": hz, "ms": self.tone_ms})
        except RuntimeError as e:
            self.hub.trace.emit("schedule_error", node=node, msg="page-change sound: %s" % e)

    # ================================================================ 認領（上線時的佔用判斷）

    def claim_name(self, node, cap, app, exclude):
        """(跳過, 名字)：app 是這個節點某個螢幕排程的一頁時，它佔用的能力（螢幕、睡眠控制…）都算「排程 …」的；
        要上線的 exclude 也是同一個排程的一頁就不算衝突（同一個螢幕上的頁面本來就要共用）。"""
        for key in self.keys_for_node(node):
            if app in self.members(key):
                if exclude is not None and exclude in self.members(key):
                    return True, None
                return False, PREFIX + key
        return False, app

    # ================================================================ 對外的方法

    def view(self, key):
        rec = self.table[key]
        slots = self.slots(key)
        si, idx, app = self.current(key)
        minute, _ = S.local_now(self.d.clock(), self.tz)
        out = {"key": key, "node": rec["node"], "cap": rec["cap"], "keys": dict(rec.get("keys") or {}),
               "slots": [{"start": s["start"], "end": s["end"], "pages": list(s["pages"]), "freeze": bool(s.get("freeze")), "current": i == si}
                         for i, s in enumerate(slots)],
               "now": {"time": S.fmt_clock(minute), "slot": si, "index": idx, "page": app, "pages": len(slots[si]["pages"]),
                       "keys_lent": self.lent(key)},
               "page_sound": {"setting": {None: "auto", True: "on", False: "off"}[rec.get("page_sound")], "active": self.page_sound(key)},
               "on_screen": self.owner.get(key), "to_boundary_seconds": self.to_boundary(key),
               "pages": [{"app": p, "live": self._live(p)} for p in self.pages_of(key)]}
        return out

    def default_keys(self, node):
        """板子宣告的第一組左右鍵：標籤含 LEFT／RIGHT 的 input.button。沒有就回 None。"""
        caps = [c for c in self.d._known() if c.node_name == node and c.kind == "input.button"]
        left = next((c.id for c in caps if "LEFT" in str(c.spec.get("label", "")).upper()), None)
        right = next((c.id for c in caps if "RIGHT" in str(c.spec.get("label", "")).upper()), None)
        return {"prev": left, "next": right} if left and right else None

    async def drop(self, key, by=None):
        """拿掉整個排程，裡面的頁面 app 從這個節點撤下（取代、清除時用）。"""
        rec = self.table.pop(key, None)
        if rec is None:
            return
        self._norm.pop(key, None)
        self.owner.pop(key, None)
        self.applied.pop(key, None)
        for app in self._pages_of_rec(rec):
            if app != by and app in self.d.data["deployments"]:
                await self.d._displace(app, {rec["node"]}, by or "schedule cleared")
        self.d.save()

    @staticmethod
    def _pages_of_rec(rec):
        seen = []
        for sl in rec["slots"]:
            for p in sl["pages"]:
                if p not in seen:
                    seen.append(p)
        return seen

    async def m_schedule_get(self, a):
        keys = sorted(self.table)
        if a.get("node"):
            keys = [k for k in keys if self.table[k]["node"] == a["node"] and (not a.get("cap") or self.table[k]["cap"] == a["cap"])]
        return {"ok": True, "message": msg.M("schedule.count", n=len(keys)), "schedules": [self.view(k) for k in keys],
                "now": self.d.clock()}

    async def m_schedule_set(self, a):
        d = self.d
        node, cap = a["node"], a.get("cap") or "screen"
        key = key_of(node, cap)
        async with d._mut:
            caps = d._known()
            if d.fleet.owner_of(node):
                return d._fail("bad_target", msg.M("check.trial_device", app=d.fleet.owner_of(node)))
            if not any(c.node_name == node and c.id == cap and c.kind == "display.scene" for c in caps):
                have = sorted("%s/%s" % (c.node_name, c.id) for c in caps if c.kind == "display.scene")
                return d._fail("bad_target", msg.M("schedule.no_screen", key=key, have=have or msg.M("settings.none")))
            try:
                slots = S.normalize(a["slots"])
            except S.ScheduleError as e:
                return d._fail("bad_schedule", msg.M("schedule.bad_slots", first=e.reasons[0], more=msg.M("check.more", n=len(e.reasons) - 1) if len(e.reasons) > 1 else ""),
                               e.reasons)
            keys = {}
            if any(len(s["pages"]) >= 2 for s in slots):
                keys = {"prev": a.get("prev_key"), "next": a.get("next_key")}
                if not (keys["prev"] and keys["next"]):
                    keys = {**(self.default_keys(node) or {}), **{k: v for k, v in keys.items() if v}}
                have = {c.id for c in caps if c.node_name == node and c.kind == "input.button"}
                bad = [x for x in ("prev", "next") if keys.get(x) not in have]
                if bad or keys["prev"] == keys["next"]:
                    why = (msg.M("schedule.no_default_keys", node=node, have=sorted(have) or msg.M("settings.none"))
                           if not self.default_keys(node) and not (a.get("prev_key") and a.get("next_key"))
                           else msg.M("schedule.bad_keys", node=node, have=sorted(have) or msg.M("settings.none")))
                    return d._fail("bad_keys", why, [why])
            old = self.table.get(key)
            sound = a.get("page_sound")
            if sound is not None and not isinstance(sound, bool):
                return d._fail("bad_schedule", msg.M("schedule.bad_sound"), [msg.M("schedule.bad_sound")])
            new = {"node": node, "cap": cap, "slots": S.public(slots), "keys": keys, "page": {"slot": 0, "index": 0},
                   "set_at": d.clock(), **({"page_sound": sound} if sound is not None else {})}
            if old is not None:                      # 舊頁面在換完之前還佔著螢幕：先算在這個排程裡，才不會和新頁面互相衝突
                new["leaving"] = [p for p in self._pages_of_rec(old) if p not in self._pages_of_rec(new)]
            self.table[key] = new
            self._norm.pop(key, None)
            applied = []
            for app in self.pages_of(key):
                rec = d.data["deployments"].get(app)
                if rec is not None and rec["state"] == "active" and node in rec["targets"]:
                    continue
                targets = list(dict.fromkeys(((rec or {}).get("targets") or []) + [node]))
                r = await d._deploy_locked(app, None, targets, bool(a.get("replace")), a.get("confirm") or [], None, False, 0, "deploy")
                if not r["ok"]:
                    if old is None:
                        self.table.pop(key, None)
                    else:
                        self.table[key] = old
                    self._norm.pop(key, None)
                    r = dict(r)
                    r["message"] = msg.M("schedule.page_failed", app=app, message=r["message"])
                    r["reasons"] = [msg.M("schedule.page_reason", app=app, why=x) for x in r.get("reasons") or []] or [r["message"]]
                    return r
                applied.append(app)
            for app in new.pop("leaving", []):        # 改排程：不再用到的舊頁面撤下（不然它們還佔著螢幕）
                if app in d.data["deployments"]:
                    await d._displace(app, {node}, "new schedule " + key)
            self.applied.pop(key, None)
            d.save()
            self.on_directory()                      # 節點已經在線：馬上訂閱換頁鍵
            d.hub.trace.emit("schedule_set", schedule=key, slots=new["slots"], keys=keys, deployed=applied)
            self.d._spawn(self._switch(key, "schedule set"))
            self._arm()
            return {"ok": True, "message": msg.M("schedule.set", key=key, slots=len(slots), pages=len(self.pages_of(key))),
                    "reasons": [], "conflicts": [], "needs_confirm": [], "schedule": self.view(key), "deployed": applied}

    async def m_schedule_clear(self, a):
        d = self.d
        node, cap = a["node"], a.get("cap") or "screen"
        key = key_of(node, cap)
        async with d._mut:
            rec = self.table.get(key)
            if rec is None:
                return d._fail("no_schedule", msg.M("schedule.none", key=key))
            pages = self.pages_of(key)
            keep = a.get("keep") or self.current(key)[2] or pages[0]
            if keep not in pages:
                return d._fail("bad_keep", msg.M("schedule.bad_keep", keep=keep, have=pages))
            old = self.table.pop(key)
            self._norm.pop(key, None)
            self.owner.pop(key, None)
            self.applied.pop(key, None)
            for app in self._pages_of_rec(old):
                if app != keep and app in d.data["deployments"]:
                    await d._displace(app, {node}, "schedule cleared " + key)
            d.save()
            d.hub.trace.emit("schedule_clear", schedule=key, keep=keep)
            self._arm()
            return {"ok": True, "message": msg.M("schedule.cleared", key=key, keep=keep), "reasons": [],
                    "conflicts": [], "needs_confirm": [], "keep": keep}
