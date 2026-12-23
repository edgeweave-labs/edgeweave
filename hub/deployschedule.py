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
  In a single-page slot a press is still felt: on a button wake (once per boot) the lent pair answers with the page sound and the current app's hint is
  swapped for its last show in full, so the press visibly redraws the page — a timer wake stays a plain hint, and a frozen slot does neither.
- **next_wake_seconds** is clamped to the next slot boundary (one slot = no boundary = no clamping).
- **Freeze slots** (a slot with freeze = true has no pages): no app may show (all held, as above) and the screen stays on its last picture. When a
  sleeping device wakes, any show/hint of an app in the schedule is replaced by a "sleep until the end of this slot" hint (node.sleep.hint), so the
  device sleeps straight to the boundary instead of waking every interval for nothing. A device that does not sleep needs nothing.
- **No silent missed wakes**: when a sleeping screen wakes and a non-current page's show/hint is held while the current page's app has not answered
  during this wake and there is no last picture of the current page to replay (or the screen already shows that page), then after the wake grace
  (``wake_replay_delay``) the platform answers the node itself with an explicit ``node.sleep.hint`` instead of letting it wait out its timeout and
  silently add one to ``missed``. Every held answer records a queryable ``held_reason`` and the schedule keeps wake-health counters (answered /
  missed / consecutive missed / last successful show); consecutive missed at or over ``MISSED_WARN_N`` raises a warning naming the current page's app.
  An app that is still **starting** is not a missing one (hub/starting.py knows which are): while the current page's app is on its way up the platform answers nothing and keeps the
  node awake (``hold``), and what ends that is what became of the start. Up: the app is given time like any app that runs. Not up (it failed, crashed, was stopped): the platform decides at
  once, for the page that is current then.
  The grace is the platform's patience, not the node's answer window (20 s in the contract): if the grace expires while the current app's process is
  still alive, its answer may simply be slow, so the platform first asks the node to ``hold`` and checks again instead of answering for it.
  Further holds are granted only while the app still has work in flight (an rpc it sent is still awaiting its reply — e.g. a photo
  decode on the Hub side), and only until the node's own answer window is used up; an app that is alive but idle is substituted for
  at once, and an app that is neither there nor starting never gets a hold. A replay of the last picture is a platform answer too: it never counts as the app answering, so a
  stale picture cannot reset the consecutive-missed streak and hide an app that has stopped answering.
- **Page-change sound**: when a key changes the page (really to another page), a short tone goes to the same device's audio.tone first (lower for
  previous, higher for next) and then the new page's show, so even a 20-second refresh gives an immediate "I felt that". The schedule's
  page_sound (--page-sound on|off) decides; unset = the device sounds if it has audio.tone. A device without audio.tone skips it without an error;
  freeze slots never change page and never sound. In a single-page slot the lent pair sounds the same way on a press (once per boot, page_sound
  permitting) without changing page; keys the platform did not lend (e.g. GREEN) are answered by the device itself before it connects, so the platform
  stays silent for them and nobody sounds twice for one press.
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
APP_QUIET_SECONDS = 1.0          # an app whose last call was answered less than this ago is still at work: between two calls there is a moment without one
WAKE_ANSWER_WINDOW = 20.0        # 節點自己的回答窗（契約 20 秒，sim 的 WAKE_WAIT_SECONDS）：平台 hold 續延的總上限，不越過它
HOLD_ON_SWITCH = 40              # 會深睡的節點被按鍵換頁後，請它多醒這麼久讓新頁畫完
# 換頁提示音（audio.tone.play 的 hz、ms；契約範圍 hz 20–20000、ms 1–2000）：上一頁低、下一頁高，短短一聲
TONE_PREV_HZ, TONE_NEXT_HZ, TONE_MS = 1000, 1800, 70
MISSED_WARN_N = 3                # 連續 missed（當頁 app 沒回答、平台代送 sleep.hint）達這個次數就警示，點名當頁 app
DEFAULT_HINT_SECONDS = 900       # 代替回答時手邊沒有任何間隔可用時的最後退路（和 node_core／sim 的預設喚醒間隔相同）


def fresh_health():
    """一個排程的醒來健康計數（存在排程紀錄的 health 裡，給 schedule view 與 `weave device health` 讀）。"""
    return {"answered": 0, "missed": 0, "consecutive_missed": 0, "streak_app": None,
            "last_show_at": None, "last_show_app": None, "last_show_text": None,
            "last_answered_at": None, "last_replay_at": None, "last_substitute_at": None, "last_held_reason": None}


def scene_text(args):
    """一次 show 的畫面內容摘要（給健康紀錄指出面板凍在哪一張）：scene 的文字元素接起來、截短；沒有文字回 None。"""
    scene = (args or {}).get("scene") if isinstance(args, dict) else None
    if not isinstance(scene, dict):
        return None
    texts = [str(e["text"]) for e in scene.get("elements") or [] if isinstance(e, dict) and e.get("kind") == "text" and e.get("text")]
    text = " ".join(texts).strip()
    return text[:80] if text else None


def wake_warning(health):
    """連續 missed 超過門檻 → 警示 dict（點名當頁 app）；沒超過回 None。純函式：schedule view 與 cli/health 用同一份。"""
    h = health or {}
    if int(h.get("consecutive_missed") or 0) < MISSED_WARN_N:
        return None
    return {"app": h.get("streak_app"), "consecutive_missed": h.get("consecutive_missed"), "missed": h.get("missed", 0),
            "answered": h.get("answered", 0), "last_show_at": h.get("last_show_at"), "last_show_app": h.get("last_show_app"),
            "last_show_text": h.get("last_show_text"),
            "last_substitute_at": h.get("last_substitute_at"), "last_replay_at": h.get("last_replay_at"),
            "held_reason": h.get("last_held_reason")}


def key_of(node, cap):
    return "%s/%s" % (node, cap)


def _text(v):
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


class Scheduler:
    def __init__(self, deployer, tz_offset_minutes=None, wake_grace=WAKE_GRACE, wake_replay_delay=WAKE_REPLAY_DELAY,
                 hold_on_switch=HOLD_ON_SWITCH, tone_prev_hz=TONE_PREV_HZ, tone_next_hz=TONE_NEXT_HZ, tone_ms=TONE_MS,
                 wake_answer_window=WAKE_ANSWER_WINDOW):
        self.d = deployer
        self.hub = deployer.hub
        self.tz = tz_offset_minutes
        self.wake_grace, self.wake_replay_delay, self.hold_on_switch = wake_grace, wake_replay_delay, hold_on_switch
        self.wake_answer_window = wake_answer_window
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
        self._wake = {}              # 排程 key -> {"boot": 這次醒來的 boot_id, "answered": 本次醒來送達過回答的 app, "replayed": 平台重畫過最後一張的 app, "extensions": 已 hold 續延的次數, "substituted": 已代送過 hint, "awaiting": the grace ran out while this app was starting, "pending_seconds": 被擋下那次的 next_wake_seconds}

    # ================================================================ 資料

    @property
    def table(self):
        return self.d.data["schedules"]

    def start(self):
        self._started = True
        self.hub.rpc_gates.append(self.gate)
        self.hub.deliver_filters.append(self.drop_for_app)
        self.d.caller.on_data = self.on_data
        self.d.starts.listeners.append(self.on_start_over)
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
        if self.on_start_over in self.d.starts.listeners:
            self.d.starts.listeners.remove(self.on_start_over)
        for _, t in self._replay_timers.values():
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

    def not_its_turn(self, app, node):
        """The app is on this node only as a page of screen schedules, and another page is on now."""
        keys = [k for k in self.keys_for_app(app) if self.table[k]["node"] == node]
        return bool(keys) and all(self.current(k)[2] != app for k in keys)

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

    # ---- 醒來回答追蹤與健康計數（gate 與重畫共用；boot_id 每醒一次換一個，換了就重新開始數這一次醒來）

    def _health(self, key):
        return self.table[key].setdefault("health", fresh_health())

    def _wake_of(self, key, boot):
        w = self._wake.get(key)
        if w is None or w.get("boot") != boot:
            w = self._wake[key] = {"boot": boot, "answered": set(), "replayed": None, "extensions": 0,
                                   "substituted": False, "awaiting": None, "pending_seconds": None}
        return w

    def _answered_this_wake(self, key, app, boot):
        """當頁 app 本人在這次醒來送達過回答（show／hint 通過 gate）。平台重畫舊圖不算。"""
        w = self._wake.get(key)
        return bool(w is not None and w.get("boot") == boot and app in w["answered"])

    def _replayed_this_wake(self, key, app, boot):
        """平台在這次醒來已把這頁的最後一張重畫上屏（節點已被答到，本次醒來不用再代答）。"""
        w = self._wake.get(key)
        return bool(w is not None and w.get("boot") == boot and w.get("replayed") == app)

    def _settled_this_wake(self, key, app, boot):
        """這次醒來已經有回答落地（app 自己答的，或平台重畫的）——不用再排檢查、不用再代答。"""
        return self._answered_this_wake(key, app, boot) or self._replayed_this_wake(key, app, boot)

    def _boot_of(self, node):
        n = next((x for x in self.hub.directory.nodes.values() if x["name"] == node), None)
        return n.get("boot_id") if n else None

    def _note_answered(self, key, app, method, boot, args=None):
        """當頁 app 在這次醒來真的送達了回答（show／hint 通過 gate）：計一筆 answered、連續 missed 歸零，
        並記下最後一次成功 show 的時間與內容（面板之後凍在哪一張，健康畫面要能指出來）。"""
        if app is None or key not in self.table:
            return
        w = self._wake_of(key, boot)
        now = self.d.clock()
        h = self._health(key)
        changed = False

        def note_show():
            nonlocal changed
            text = scene_text(args)
            if h.get("last_show_at") != now or h.get("last_show_app") != app or (text is not None and h.get("last_show_text") != text):
                h["last_show_at"], h["last_show_app"] = now, app
                if text is not None:
                    h["last_show_text"] = text
                changed = True

        if app in w["answered"]:
            if method == "show":
                note_show()
        else:
            w["answered"].add(app)
            h["answered"] = int(h.get("answered") or 0) + 1
            h["last_answered_at"] = now
            if method == "show":
                note_show()
            h["consecutive_missed"], h["streak_app"] = 0, app
            changed = True
        if changed:
            self.d.save()

    def _note_replay(self, key, app, boot, node):
        """醒來時是平台把當頁最後一張重畫上屏（app 本人沒回答）：這是平台代答不是 app 回答——
        記 last_replay_at、連續未答 +1（達門檻點名警示），但不計 answered、不歸零連續計數、不冒充新的成功 show。
        陳舊圖只要存在就永遠「有回答」的假象，正是這條要拆掉的。"""
        if app is None or key not in self.table:
            return
        w = self._wake_of(key, boot)
        if w.get("replayed") is not None:
            return
        w["replayed"] = app
        h = self._health(key)
        if h.get("streak_app") != app:
            h["consecutive_missed"] = 0
        h["streak_app"] = app
        h["consecutive_missed"] = int(h.get("consecutive_missed") or 0) + 1
        h["last_replay_at"] = self.d.clock()
        self.d.save()
        self._maybe_warn(key, app, node, "last_picture_replayed")

    def _maybe_warn(self, key, app, node, reason):
        """連續未答恰達門檻的那一次發一筆 schedule_wake_warning（view／CLI 在 ≥ 門檻時持續顯示，不重複發 trace）。"""
        h = self._health(key)
        warn = wake_warning(h)
        if warn is not None and h["consecutive_missed"] == MISSED_WARN_N:
            self.hub.trace.emit("schedule_wake_warning", schedule=key, app=app, node=node,
                                consecutive_missed=h["consecutive_missed"], missed=h["missed"], answered=h.get("answered", 0),
                                last_show_at=h.get("last_show_at"), last_show_app=h.get("last_show_app"),
                                last_show_text=h.get("last_show_text"), held_reason=reason)

    def _arm_replay(self, key, now=False):
        """In wake_replay_delay the platform looks whether somebody has answered this wake (`now`: at once). The delay runs from the first reason to look in this wake; one that is
        left from an earlier wake of the node (it dropped out meanwhile) does not count."""
        if not self._started or key not in self.table:
            return
        boot = self._boot_of(self.table[key]["node"])
        armed = self._replay_timers.get(key)
        if armed is not None:
            if armed[0] == boot and not now:
                return
            armed[1].cancel()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._replay_timers[key] = (boot, loop.call_later(0 if now else self.wake_replay_delay, lambda k=key: self._replay_due(k)))

    def on_start_over(self, app, up):
        """A start that a node is being kept awake for is over (hub/starting.py). Up: the app is about to answer; the next look comes before the last hold ends, and then a slow app gets its
        extensions from the beginning (it is a fresh process). A hold right now would only keep the node awake after the answer. Not up: nobody is to be waited for, so look at once."""
        for key in self.keys_for_app(app):
            w = self._wake.get(key)
            if w is not None and w["awaiting"] == app:
                w["awaiting"] = None
                if up:
                    w["extensions"] = 0
                else:
                    self._arm_replay(key, now=True)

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
        boot = getattr(rec, "boot_id", None)
        caller = ep.name[4:] if ep.name.startswith("app:") else None
        mine = [k for k in keys if caller in self.pages_of(k)] if caller else []
        if method == "show" and mine:
            self.last[(caller, rec.name, decl["id"])] = {"args": dict(args), "at": self.d.clock()}
        for key in mine:                            # 這個 app 是排程裡的一頁
            si, _, app = self.current(key)
            if app != caller:
                self._note_held(caller, rec.name)
                freeze = bool(self.slots(key)[si].get("freeze"))
                wake = self._wake_of(key, boot)
                if freeze:
                    reason = "freeze_slot"
                elif app is None:
                    reason = "no_live_current_page"
                elif self._answered_this_wake(key, app, boot):
                    reason = "current_already_answered"
                elif (app, rec.name, self.table[key]["cap"]) in self.last:
                    reason = "current_last_picture_replayable"
                else:
                    reason = "current_unanswered_no_replay"
                held = {"at": self.d.clock(), "by": caller, "method": method, "current_app": app, "reason": reason,
                        "next_wake_seconds": args.get("next_wake_seconds") if isinstance(args, dict) else None}
                h = self._health(key)
                prev = h.get("last_held_reason") or {}
                h["last_held_reason"] = held
                if isinstance(held["next_wake_seconds"], int) and not isinstance(held["next_wake_seconds"], bool):
                    wake["pending_seconds"] = held["next_wake_seconds"]
                # 當頁這次醒來還沒回答：排一個 wake_replay_delay 後的決定——屆時仍沒回答就由平台代送 sleep.hint（見 _switch），
                # 不讓節點等滿逾時、無聲 missed++。深睡節點才需要這步；不會睡的節點還醒著，沒有逾時這回事。
                if not freeze and self._sleepy(rec.name) and app is not None and not self._settled_this_wake(key, app, boot):
                    self._arm_replay(key)
                elif not freeze and self._sleepy(rec.name) and app is None:
                    self._arm_replay(key)
                if prev.get("reason") != reason:
                    self.d.save()
                self.hub.trace.emit("schedule_held", app=caller, node=rec.name, method=method, schedule=key,
                                    held_reason=reason, current_app=app)
                if freeze:                            # 凍結：不讓任何 app 畫，但會睡的節點要睡到時段結束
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
            self._note_answered(key, caller, "show", boot, out)
            return {"forward": (decl["id"], "show", out)} if out != args else None
        # hint：目前這頁的 app 說「沒變」，但螢幕上不是它的畫面 → 換成它最後一張 show
        mem = self.last.get((caller, rec.name, cap_id))
        if self.owner.get(key) != caller and mem is not None:
            show = {**mem["args"], **self.page_change_args}
            if out.get("next_wake_seconds") is not None:
                show["next_wake_seconds"] = out["next_wake_seconds"]
            self.owner[key] = caller
            self._note_answered(key, caller, "show", boot, show)
            return {"forward": (cap_id, "show", show)}
        # hint：螢幕上已經是這頁的畫面，但這次醒來是按鍵喚來的（單頁時段；記號來自 woke 的 reason=button 或這 boot 的 click——
        # click 三連可能晚於 app 的 hint 到達，所以資格以 woke 為準、click 只決定提示音）→
        # 換成當頁最後一張整頁刷一次，讓按的人看見回應（E1002 2026-12-20：三次按鍵喚醒只收到單頁 hint、無畫面變更）。
        # 每 boot 只換一次；定時喚醒沒有記號，照常放行 hint；凍結時段沒有頁面，走不到這裡。
        w = self._wake_of(key, boot)
        if (w.get("button_key") is not None or w.get("button_wake")) and not w.get("button_swapped") and len(self.slots(key)[self.current(key)[0]]["pages"]) == 1 and mem is not None:
            w["button_swapped"] = True
            show = {**mem["args"], **self.page_change_args}
            if out.get("next_wake_seconds") is not None:
                show["next_wake_seconds"] = out["next_wake_seconds"]
            self.owner[key] = caller
            self._note_answered(key, caller, "show", boot, show)
            return {"forward": (cap_id, "show", show)}
        self._note_answered(key, caller, "hint", boot)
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

    def _woke_node(self, source_id, topic):
        """是 node.sleep 的 woke topic 就回（節點名）；不是回 None。"""
        r = self.hub.registry.get(source_id)
        if r is None or r.kind != "node":
            return None
        for d in r.caps:
            if d["kind"] == "node.sleep" and d["data"].get("woke") == topic:
                return r.name
        return None

    def on_data(self, source_id, topic, payload):
        """平台自己訂閱的按鍵與 woke：click ＝換頁（借來的鍵）或單頁時段的一次按壓回饋；woke 的 reason=button ＝這次醒來是按鍵喚來的。"""
        hit = self._button_of(source_id, topic)
        if hit is None:
            node = self._woke_node(source_id, topic)
            if node is None:
                return
            try:
                v = cbor.loads(payload)
            except cbor.CborError:
                return
            if isinstance(v, dict) and v.get("reason") == "button":
                for key in self.keys_for_node(node):
                    self._wake_of(key, self._boot_of(node))["button_wake"] = True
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
            if self.lent(key):
                delta = {rec["keys"].get("prev"): -1, rec["keys"].get("next"): 1}.get(cap)
                if delta is not None:
                    self.turn(key, delta, "key %s" % cap)
                continue
            self._single_page_press(key, rec, node, cap)

    def _single_page_press(self, key, rec, node, cap):
        """單頁時段按了一次鍵（每 boot 一次）：記下「這次醒來是按鍵喚來的」（gate 收到 hint 時據此換全刷 show）；
        若按的是借來的換頁鍵（prev／next），照 page_sound 先響一聲（不換頁）。沒借來的鍵（例如 GREEN）不由 Hub 響——
        裝置端在連線前自己響過了，Hub 再響就是同一次按壓兩聲。凍結時段（沒有頁面）什麼都不做。"""
        si, _, app = self.current(key)
        if app is None or len(self.slots(key)[si]["pages"]) != 1:
            return
        w = self._wake_of(key, self._boot_of(node))
        if w.get("button_key") is None:
            w["button_key"] = cap
        keys = rec.get("keys") or self.default_keys(node) or {}   # 單頁排程建立時不填借鍵（只有兩頁以上才填）：用板子宣告的第一組左右鍵當借鍵對
        if cap in keys.values() and not w.get("button_tone_done"):
            w["button_tone_done"] = True
            if self.page_sound(key):
                nid = self.d._online().get(node)
                if nid is not None:
                    hz = self.tone_prev_hz if cap == keys.get("prev") else self.tone_next_hz
                    self.d._spawn(self._beep(node, nid, hz))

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
            for decl in n["caps"]:                    # 訂閱這顆螢幕節點的全部按鍵（借來的鍵換頁、其餘鍵在單頁時段當按壓回饋）＋ woke（這次醒來是不是按鍵喚來的）
                if decl["kind"] == "input.button":
                    topic = (decl.get("data") or {}).get("event")
                elif decl["kind"] == "node.sleep":
                    topic = (decl.get("data") or {}).get("woke")
                else:
                    continue
                if topic is None:
                    continue
                mark = (node_id, topic, n["boot_id"])
                if mark not in self.subscribed:
                    self.subscribed.add(mark)
                    self.hub.subscribe(self.d.caller, node_id, topic, 0, M.QUEUE_ONLINE_ONLY)
            cur = self.current(key)[2]
            # 螢幕上不是當頁畫面、或當頁這次醒來還沒回答過：等 wake_replay_delay 後由 _switch 重畫／代送 hint
            if cur is not None and (self.owner.get(key) != cur or not self._settled_this_wake(key, cur, n["boot_id"])):
                self._arm_replay(key)

    def _replay_due(self, key):
        self._replay_timers.pop(key, None)
        if not self._started or key not in self.table:
            return
        cur = self.current(key)[2]
        if cur is None or self.owner.get(key) != cur or not self._settled_this_wake(key, cur, self._boot_of(self.table[key]["node"])):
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
            if why == "device online":              # 這個時段的頁面全都不在線上：醒著的深睡節點一樣要有人答它
                nid0 = self.d._online().get(rec["node"])
                if nid0 is not None and self._sleepy(rec["node"]):
                    await self._substitute_hint(key, rec["node"], nid0, None)
            return
        node, cap = rec["node"], rec["cap"]
        nid = self.d._online().get(node)
        if tone is not None and nid is not None:
            await self._beep(node, nid, tone)
        mem = self.last.get((app, node, cap))
        if nid is None:
            return
        boot = self._boot_of(node)
        if why == "device online" and self._sleepy(node) and not self._settled_this_wake(key, app, boot):
            if app in self.d.starts:                           # it is on its way up: not there is something else (hub/starting.py)
                await self._await_start(key, node, nid, app)
                return
            if await self._extend_wake(key, node, nid, app):   # app 還活著又沒答：先 hold 留住它慢慢答完，別先代答把這次更新睡死
                return
        if mem is None or (self.owner.get(key) == app and not why.startswith("key")):
            # 沒有最後一張可重畫（或螢幕上已經是這頁的畫面）：這次醒來若當頁 app 仍沒回答、節點在等，就由平台代送明確的 sleep.hint，
            # 不讓它等滿逾時無聲 missed++。只在「醒來」這條路（why="device online"）做，換時段／換頁不偷送。
            if why == "device online" and self._sleepy(node):
                await self._substitute_hint(key, node, nid, app)
            return
        args = {**mem["args"], **self.page_change_args}
        try:
            await self.d.caller.call(nid, cap, "show", args)
        except RuntimeError as e:
            self.hub.trace.emit("schedule_error", schedule=key, app=app, msg=str(e))
            return
        self.owner[key] = app
        if why == "device online":
            self._note_replay(key, app, boot, node)   # 醒來路徑的重畫是平台代答：不冒充 app 的回答（見 _note_replay）
        else:
            self._note_answered(key, app, "show", boot, args)
        self.hub.trace.emit("schedule_redraw", schedule=key, app=app, why=why)
        if self._sleepy(node) and why.startswith("key"):
            nid_cap = self.d._cap_id(node, "node.sleep")
            if nid_cap:
                try:
                    await self.d.caller.call(nid, nid_cap, "hold", {"seconds": self.hold_on_switch})
                except RuntimeError:
                    pass

    def _app_busy(self, app):
        """當頁 app 手邊還有在途的 rpc（請求已送出、答覆未到），或上一個答覆才剛到（APP_QUIET_SECONDS 內，兩個請求之間的空檔）：它不是「行程活著但已閒下」，是真的還在這輪醒來裡工作。
        app 發出的請求 Hub 都記在 pending（caller 是它的 AppEndpoint）——只看行程在不在，分不出慢 app 和真靜默。"""
        run = self.d.runs.get(app) if app else None
        host = run.host if run else None
        nid = getattr(getattr(host, "ep", None), "node_id", None)
        if nid is None:
            return False
        pending = getattr(self.hub, "pending", None) or {}
        if any(p.caller.node_id == nid for p in pending.values()):
            return True
        done = self.hub.rpc_done.get(nid)
        return done is not None and self.hub.clock() - done < APP_QUIET_SECONDS

    async def _extend_wake(self, key, node, nid, app):
        """寬限（wake_replay_delay）到時當頁 app 還沒回答、但它的行程還活著：回答可能只是在路上（慢 app）。

        用既有契約的 node.sleep.hold 留住節點；延幾次看 app 是不是真的還在工作，不看次數到沒到：
        第一次行程活著就延（回答可能慢、也可能只是還沒開始，先不搶）；之後只有 app 手邊還有在途 rpc
        （_app_busy，如照片解碼那種慢請求）才再延，行程活著但已閒下來（真靜默）立刻照舊重畫／代答，
        不讓節點白等。一直忙也封頂：累計延遲不越過節點自己的回答窗（wake_answer_window），到頂就照舊處理。
        行程已不在（沒有 host／正被停）不延：沒有人會回答。純本地計算、手邊沒有在途 rpc 的慢 app 平台
        分不出來（和真靜默一樣），這種 app 要在計算途中保留 rpc 往來才等得到。回傳 True＝已延、本次先不動。"""
        boot = self._boot_of(node)
        wake = self._wake_of(key, boot)
        if wake.get("replayed") is not None or self._answered_this_wake(key, app, boot):
            return False
        run = self.d.runs.get(app) if app else None
        if run is None or run.host is None or run.stopping:
            return False
        n = wake.get("extensions", 0)
        if n and not self._app_busy(app):
            return False          # 延過一次、app 手邊也沒在途工作了：真靜默，照舊代答
        if n * self.wake_replay_delay >= self.wake_answer_window:
            return False          # 回答窗用完：封頂，照舊重畫／代答
        wake["extensions"] = n + 1
        seconds = await self._hold_a_grace(node, nid)
        self.hub.trace.emit("schedule_wake_extended", schedule=key, app=app, node=node, seconds=seconds,
                            extensions=n + 1)
        self._arm_replay(key)
        return True

    async def _await_start(self, key, node, nid, app):
        """The grace ran out and the app of the current page is still starting: the node stays awake for one more grace, then the platform looks again. When the start is over it looks at once (on_start_over)."""
        self._wake_of(key, self._boot_of(node))["awaiting"] = app
        self._arm_replay(key)                        # before the hold: its answer may take its time, and the start may be over meanwhile
        self.hub.trace.emit("schedule_wake_waiting", schedule=key, app=app, node=node, reason="app_starting")
        await self._hold_a_grace(node, nid)

    async def _hold_a_grace(self, node, nid):
        """Ask the node to stay awake until the platform has looked again. Returns for how many seconds."""
        seconds = max(1, int(self.wake_replay_delay) + 1)
        cap = self.d._cap_id(node, "node.sleep")
        if cap is not None:
            try:
                await self.d.caller.call(nid, cap, "hold", {"seconds": seconds})
            except RuntimeError:
                pass            # 節點已經走了（下次重查時 nid is None 就收手），或舊韌體沒有 hold（它照自己的回答窗等）
        return seconds

    async def _substitute_hint(self, key, node, nid, app):
        """平台代答：節點這次醒來等不到當頁 app 的回答（也沒有最後一張可重畫），替它送一個明確的 node.sleep.hint，
        讓它照間隔睡回去（missed 不累積），並把這次代答記進健康計數：missed +1、連續 missed +1，達門檻就發警示 trace。
        間隔取被擋下那次回答帶的 next_wake_seconds（夾到時段交界），沒有就用節點上次的提示間隔，再沒有就用預設值。同一醒來只代答一次。"""
        boot = self._boot_of(node)
        wake = self._wake_of(key, boot)
        if wake["substituted"] or (app is not None and self._settled_this_wake(key, app, boot)):
            return
        wake["substituted"] = True
        now = self.d.clock()
        h = self._health(key)
        cap = self.d._cap_id(node, "node.sleep")
        seconds = wake.get("pending_seconds")
        if not (isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0):
            last_hint = (self.d.data["nodes"].get(node) or {}).get("hint_seconds")
            seconds = last_hint if isinstance(last_hint, int) and last_hint > 0 else DEFAULT_HINT_SECONDS
        bound = self.to_boundary(key)
        if bound is not None:
            seconds = S.clamp_wake(seconds, bound)
        ok, err = False, None
        if cap is None:
            err = "node declares no node.sleep capability"
        else:
            try:
                await self.d.caller.call(nid, cap, "hint", {"next_wake_seconds": seconds})
                ok = True
            except RuntimeError as e:
                err = str(e)
        if h.get("streak_app") != app:
            h["consecutive_missed"] = 0
        h["streak_app"] = app
        h["missed"] = int(h.get("missed") or 0) + 1
        h["consecutive_missed"] = int(h.get("consecutive_missed") or 0) + 1
        h["last_substitute_at"] = now
        reason = "sleep_hint_substituted" if ok else "sleep_hint_failed"
        h["last_held_reason"] = {"at": now, "by": "platform", "method": "hint", "current_app": app, "reason": reason,
                                 "next_wake_seconds": seconds, "error": err}
        self.d.save()
        self.hub.trace.emit("schedule_sleep_hint", schedule=key, app=app, node=node, seconds=seconds, ok=ok,
                            error=err, held_reason=reason, consecutive_missed=h["consecutive_missed"])
        self._maybe_warn(key, app, node, reason)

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
               "wake_health": dict(self._health(key)), "wake_warning": wake_warning(self._health(key)),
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
        self._wake.pop(key, None)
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
            if d.tryout.owner_of(node):
                return d._fail("bad_target", msg.M("check.trial_device", app=d.tryout.owner_of(node)))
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
                r = await d._deploy_locked(app, None, targets, bool(a.get("replace")), a.get("confirm") or [], None, False, "deploy")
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
