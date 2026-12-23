"""A device made from a board profile (boards/<id>.toml): it offers what the profile declares and connects to the Hub over real TCP and BorrowLink."""
import asyncio
import hashlib
import socket
import time

from tests.fake_device import launcher as launcher_mod
from tests.fake_device import refresh as refresh_mod
from tests.fake_device import touchcal
from tests.fake_device.touchstream import drag_events
from hostnode import widget as widget_mod
from hostnode.node import HostNode, system_layer_kinds  # noqa: F401
from hub.client import RpcError
from plugins.library import board_path, load_board  # noqa: F401
from plugins.provider import Provider
from scene.binding import lib as scene_lib


class DisplayScene(Provider):
    """display.scene：畫面在記憶體裡（snapshot 讀回）。電子紙的刷新決策（沒變就不刷新、局部刷新、refresh 參數）和 C 節點一樣：
    規則在 firmware/node_core/node_refresh.c（經 refresh.py），每次處理面板的結果記在 present_log（模式、外框、連續局部次數、原因）。
    會睡覺的節點（FakeDevice.cycle）一輪結束時才處理面板（C 節點的 present_cycle）；沒在跑循環的節點（一直醒著）show 完馬上處理。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.fb = bytes(self.spec["width"] * self.spec["height"])   # 開機時全是 palette[0]
        self.shown = False
        self.panel = None               # 面板上現在的畫面（C 節點存在 fbstore 的那份，比對的舊畫面）；None＝還沒存過，不能比
        self.dirty = False              # 這一輪有新場景還沒處理面板
        self.refresh_req = "auto"       # the refresh of this round's shows (the strongest wins: full > partial > ambient > auto)
        self.present_log = []           # 每次處理面板一筆：{"mode": full|partial|skip, "rect": (x, y, w, h), "ghost_max": 這次之後全螢幕最大的格子債, "why": 原因, "marker": 是不是離線標記}；count 世代另有 partial_n
        if self._gen() == "ghost" and (self.spec.get("ghost_hard") or 0) > 0 and not self.spec.get("emissive"):    # 殘影債的帳本（韌體放 NVS，跨深睡）：和 C 節點同一份純函式
            self.node.persist.setdefault("ghost", refresh_mod.Ghost.new(self.spec["width"], self.spec["height"]))

    def m_show(self, args):
        refresh = args.get("refresh") or "auto"
        if refresh not in refresh_mod.REFRESH:
            return {"ok": False, "error": "bad_refresh: refresh must be auto, full, partial or ambient"}
        L = scene_lib()
        r, fb = L.render(self.spec, args["scene"])
        if not r.ok:
            return {"ok": False, "error": r.message}
        self.fb, self.shown = fb, True
        self.dirty = True
        if refresh_mod.STRENGTH[refresh] > refresh_mod.STRENGTH[self.refresh_req]:
            self.refresh_req = refresh
        self.node.mark_answered()
        if not self.node.in_cycle:
            self.flush()
        return {"ok": True}

    def _gen(self):
        return self.node.generations.get(self.cap_id) or refresh_mod.generation(self.spec)

    def _count_state(self):
        # partial_n / area_acc / last_full：舊世代連續局部次數制的跨輪狀態（舊韌體放 NVS，跨深睡）
        return self.node.persist.setdefault("partial", {"n": 0, "area_acc": 0, "last_full": None})

    def _ghost(self):
        return self.node.persist.get("ghost")

    def _plan(self, req, have_baseline, changed):
        s = self.spec
        if self._gen() == "count":
            st = self._count_state()
            since = self.node.clock() - st["last_full"] if st["last_full"] is not None else 0
            return refresh_mod.decide_count(req, have_baseline, changed, s["width"], s["height"], s.get("partial_max") or 0,
                                            st["n"], bool(s.get("partial_clean")), s.get("partial_area_pct") or 0,
                                            s.get("partial_budget_pct") or 0, st["area_acc"], s.get("full_after_s") or 0,
                                            int(since), bool(s.get("clean_fast")))
        g = self._ghost()
        mx, touched = g.summary(changed) if g is not None else (0, 0)
        return refresh_mod.decide(req, have_baseline, changed, s["width"], s["height"], (s.get("ghost_hard") or 0) if g is not None else 0,
                                  s.get("ghost_low") or 0, mx, touched, 0, bool(s.get("partial_clean")), s.get("partial_area_pct") or 0, bool(s.get("clean_fast")))

    def _record(self, plan, marker=False):
        g = self._ghost()
        if g is not None and plan["mode"] == "full":
            g.clear_rect(plan["rect"])                                # 整頁（含快速整頁）覆蓋的區域，債歸零；局部的債在交出去之前已經記了
        if self._gen() == "count":
            st = self._count_state()
            st["n"] = plan["partial_n"]
            if plan["mode"] == "full":
                st["area_acc"] = 0
                st["last_full"] = self.node.clock()
            elif plan["mode"] == "partial":
                st["area_acc"] += plan["rect"][2] * plan["rect"][3]
        rec = dict(plan, marker=marker, ghost_max=g.max() if g is not None else 0)
        self.present_log.append(rec)
        x, y, w, h = plan["rect"]
        self.node.log("epd plan mode=%s why=%s rect=%d,%d,%d,%d area=%d%% debt=%d%s" % (plan["mode"], plan["why"], x, y, w, h, plan["area_pct"], plan["ghost_max"],
                                                                                        " fast" if plan["mode"] == "full" and plan["fast"] else ""))
        return rec

    def flush(self):
        """一輪結束時決定面板要不要動、怎麼動（C 節點的 present_cycle）：新舊畫面完全一樣就不刷新、也不重存。回傳這次的紀錄，沒事做回 None。"""
        p, s, g = self.node.persist, self.spec, self._ghost()
        clean_due = False                       # partial_clean：沒有新場景也要走決策，債到了低門檻就整頁洗掉殘色
        if bool(s.get("partial_clean")) and g is not None:
            clean_due = g.max() >= max(1, s.get("ghost_low") or 0)
        elif bool(s.get("partial_clean")) and self._gen() == "count":
            clean_due = self._count_state()["n"] > 0   # 舊世代：上次是局部（partial_n > 0）這次就整頁洗一次
        if not self.dirty and not p["offline"] and not clean_due:
            return None
        changed, have, old = (0, 0, 0, 0), False, None
        if not s.get("emissive"):
            if not self.dirty:
                have = True                     # 沒有新場景（只是回來上線）：記憶體裡的畫面就是面板上的
            elif self.panel is not None:
                have, old = True, self.panel
                _, changed = refresh_mod.diff(self.panel, self.fb, s["width"], s["height"])
        marker = refresh_mod.marker_rect(s["width"], s["height"])
        if p["offline"]:                        # 面板上還留著離線標記：這一次一起擦掉
            changed = refresh_mod.union(changed, marker)
        plan = self._plan(self.refresh_req if self.dirty else "auto", have, changed)
        if plan["mode"] == "skip":
            self.node.log("epd skip unchanged debt=%d" % plan["ghost_max"])
        else:
            if plan["mode"] == "partial" and g is not None:
                if old is not None:
                    g.add_diff(old, self.fb, changed)                 # 只看改變的外框：外框外沒變
                if p["offline"]:
                    g.add_rect(marker)                                # 擦掉標記也是改變
            if self.dirty:
                self.panel = self.fb            # fb_save：存檔就是之後比對的舊畫面
        rec = self._record(plan)
        self.dirty, self.refresh_req = False, "auto"
        return rec

    def present_marker(self):
        """連續連不上到門檻：在右上角畫離線標記。畫面沒變，所以只驅動標記那一小塊（支援局部刷新、舊畫面可信的話）。"""
        s = self.spec
        have = not s.get("emissive") and not self.dirty
        marker = refresh_mod.marker_rect(s["width"], s["height"])
        plan = self._plan("auto", have, marker)
        if plan["mode"] != "skip":
            if plan["mode"] == "partial" and self._ghost() is not None:
                self._ghost().add_rect(marker)          # 沒有舊畫面可比：標記那一塊每個像素都算改變
            self._record(plan, marker=True)

    def m_snapshot(self, args):
        return {"width": self.spec["width"], "height": self.spec["height"], "format": "idx8",
                "palette": list(self.spec["palette"]), "pixels": self.fb,
                "node_id": self.node.client.node_id, "boot_id": self.node.client.boot_id,
                "sha256": hashlib.sha256(self.fb).hexdigest()}


MAX_BACKLIGHT = 100                 # display.backlight 的 level 上限；韌體用同一個數字（firmware/node_core）
MAX_SCREEN_IDLE = 86400             # display.backlight.idle 的 seconds 上限；韌體用同一個數字（firmware/node_core）
DEFAULT_SCREEN_IDLE = 60            # 沒設過的閒置關屏秒數（firmware/idf/lcd349 board_display.hpp kIdleTimeoutMs）
BATTERY_IDLE_CAP = 300              # 電池上 display.backlight.idle＝0（永不）封頂的秒數（firmware/node_core 的 NODE_BATTERY_IDLE_CAP_S）


class DisplayBacklight(Provider):
    """display.backlight：記下亮度（這裡沒有背光，只回讀），加上螢幕的亮滅（和真機韌體同一套規則）：
    off 馬上關；idle 秒數沒有接觸就自己關；關著時下一次接觸只叫醒（觸控那邊吃掉整段接觸，見 InputTouch）；亮滅都發布 state。
    閒置要有人去問才會到時：測試撥完節點的時鐘後呼叫 FakeDevice.check_idle()，接觸進來時也會先檢查一次。
    亮度範圍 spec.min_level 到 100，超出是錯誤、不夾限、現值不變。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.level = MAX_BACKLIGHT          # 冷開機是最亮
        self.on = True                      # 開機點亮
        self.idle_s = DEFAULT_SCREEN_IDLE
        self.active_at = self.node.clock()  # 最後一次接觸（或螢幕亮起）的時間
        self.pending = (True, "boot")       # 還沒發布出去的亮滅變化（只留最新的一則；沒連線時留著，連上後補發）

    def m_set(self, args):
        v, lo = args.get("level"), self.spec["min_level"]
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= MAX_BACKLIGHT:
            return {"ok": False, "error": "bad_level: level 要是 %d 到 %d 的整數（收到 %r）" % (lo, MAX_BACKLIGHT, v)}
        self.level = v
        return {"ok": True}

    def m_get(self, args):
        return {"level": self.level}

    async def m_off(self, args):
        await self.set_screen(False, "off")
        return {"ok": True}

    async def m_wake(self, args):
        await self.set_screen(True, "app")
        return {"ok": True}

    def m_idle(self, args):
        v = args.get("seconds")
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_SCREEN_IDLE:
            return {"ok": False, "error": "bad_seconds: seconds 要是 0 到 %d 的整數（收到 %r）" % (MAX_SCREEN_IDLE, v)}
        self.idle_s = v
        return {"ok": True}

    def effective_idle(self):
        """實際用的閒置秒數：app 要的 idle_s，電池模式下沒有外部供電時，0（永不）封頂 BATTERY_IDLE_CAP（node_idle_effective_s 同一條規則）。"""
        if self.idle_s == 0 and self.node.battery_mode and self.node.on_battery:
            return BATTERY_IDLE_CAP
        return self.idle_s

    def mark_active(self):
        self.active_at = self.node.clock()

    async def set_screen(self, on, why):
        """螢幕亮或滅；狀態沒變就什麼都不做。亮起算一次活動（閒置從現在重新數）。"""
        if on == self.on:
            return
        self.on = on
        if on:
            self.mark_active()
        self.pending = (on, why)
        await self.flush()

    async def flush(self):
        """把還沒發布的亮滅變化發布出去（沒連線就留著）。"""
        if self.pending is not None and self.node.client is not None:
            on, why = self.pending
            self.pending = None
            await self.publish("state", {"on": on, "why": why})

    async def check_idle(self):
        eff = self.effective_idle()
        if self.on and eff and self.node.clock() - self.active_at >= eff:
            await self.set_screen(False, "idle")


class InputButton(Provider):
    async def inject(self, value):
        bl = self.node.backlight_provider()
        if bl is not None:
            await bl.set_screen(True, "button")      # 關著的螢幕按 BOOT 也亮（事件照常發布；亮著就什麼都不做）
        events = {"click": ["down", "up", "click"], "long": ["down", "long", "up"]}.get(value, [value])
        for ev in events:
            await self.publish("event", ev)


class InputTouch(Provider):
    """觸控。有 display.backlight 的節點照真機的規則：螢幕關著時，下一次接觸（down 或單獨的 tap）只叫醒，
    整段（move、up、之後的 tap）都不發布；螢幕亮起並發布 state（why＝touch）。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.swallow = self.swallow_tap = False
        # 觸控校準（calibration_get／set／reset，規則見 touchcal.py）：cal＝節點現在用的轉換、stored＝有沒有人存過。
        # hw＝這塊「硬體」真正的轉換（測試用，預設等於板子的預設）：注入的座標是手指真的所在的螢幕位置，
        # 晶片回報的原始座標是 hw 的反方向，節點再套 cal 才發布——cal 不等於 hw 時 app 看到的座標就是錯的，要靠校準修好。
        self.cal, self.stored, self.hw = dict(touchcal.DEFAULT), False, dict(touchcal.DEFAULT)

    def m_calibration_get(self, args):
        return dict(self.cal, stored=self.stored)

    def m_calibration_set(self, args):
        flags = {k: args.get(k) for k in touchcal.KEYS}
        if not touchcal.valid(flags):
            return {"ok": False, "error": "bad_calibration: swap、flip_x、flip_y 都要是布林"}
        self.cal, self.stored = flags, True
        return {"ok": True}

    def m_calibration_reset(self, args):
        self.cal, self.stored = dict(touchcal.DEFAULT), False
        return {"ok": True}

    def through_calibration(self, ev):
        """真實的手指位置 → 節點發布的座標（hw 反方向得到原始座標，再套 cal）；cal 等於 hw 時原樣不動。"""
        if not isinstance(ev, dict) or "x" not in ev or "y" not in ev or self.cal == self.hw:
            return ev
        w, h = self.spec["width"], self.spec["height"]
        x, y = touchcal.apply(self.cal, *touchcal.invert(self.hw, ev["x"], ev["y"], w, h), w, h)
        return dict(ev, x=x, y=y)

    async def inject(self, value):
        if isinstance(value, dict) and "hardware" in value:   # {"hardware": {swap, flip_x, flip_y}}：測試設定這塊硬體真正的轉換
            if not touchcal.valid(value["hardware"]):
                raise RpcError("bad_inject: hardware 要有 swap、flip_x、flip_y 三個布林")
            self.hw = dict(value["hardware"])
            return
        if isinstance(value, dict) and "drag" in value:   # {"drag": [[x, y], ...], "interval_ms": 20}
            await self.drag(value["drag"], value.get("interval_ms", 20))
            return
        await self.emit([value])

    async def drag(self, points, interval_ms=20):
        """一次接觸：發布和真機同樣的 down、move（節流）、up、tap 序列（規則見 touchstream.py）。回傳發布的事件。"""
        events = drag_events([(int(x), int(y)) for x, y in points], int(interval_ms))
        await self.emit(events)
        return events

    async def emit(self, events):
        bl = self.node.backlight_provider()
        if bl is not None:
            await bl.check_idle()
        for ev in events:
            if bl is None or await self.passes(bl, ev):
                await self.publish("event", self.through_calibration(ev))

    async def passes(self, bl, ev):
        """這個事件要不要發布給 app（false＝被「關屏後第一下只喚醒」吃掉）。"""
        kind = ev.get("kind") if isinstance(ev, dict) else None
        bl.mark_active()
        if self.swallow:
            if kind == "up":
                self.swallow, self.swallow_tap = False, True
            return False
        if self.swallow_tap and kind == "tap":
            self.swallow_tap = False
            return False
        self.swallow_tap = False
        if not bl.on and kind in ("down", "tap"):
            await bl.set_screen(True, "touch")
            self.swallow = kind == "down"
            return False
        return True


class Sensor(Provider):
    async def inject(self, value):
        if isinstance(value, dict):
            # {"value": .., "voltage": ..}：一次寫多個數據點（例如電池的百分比和毫伏數）
            for k, v in value.items():
                if k not in self.topics:
                    raise RpcError("bad_inject: 沒有這個數據點：%s" % k)
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise RpcError("bad_inject: 感測值要是數字")
            for k, v in value.items():
                await self.publish(k, float(v))
            return
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise RpcError("bad_inject: 感測值要是數字")
        await self.publish("value", float(value))


MAX_NEXT_WAKE = 30 * 86400
MAX_HOLD = 600                      # node.sleep.hold 的上限（秒）；韌體用同一個數字（firmware/node_core）
# 睡眠循環的預設（韌體 firmware/node_core 用同一組數字；docs/reference/sleep-cycle.md）
WAKE_WAIT_SECONDS = 20.0            # 醒來後等 app 回 show／hint 的時間
DEFAULT_INTERVAL = 900              # 沒有人給過間隔時睡多久
BACKOFF_BASE, BACKOFF_MAX = 60, 3600
OFFLINE_AFTER = 3                   # 連續連不上幾次之後才在畫面角落畫離線標記
FAIL_LOG_MAX = 8                      # woke.fail_log 最多幾筆（firmware/node_core 的 NODE_FAIL_LOG）


def check_next_wake(v):
    """next_wake_seconds 的合法範圍：1 秒到 30 天的整數。回傳錯誤文字或 None。"""
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= MAX_NEXT_WAKE:
        return "bad_next_wake: next_wake_seconds 要是 1 到 %d 秒的整數（收到 %r）" % (MAX_NEXT_WAKE, v)
    return None


class NodeSleep(Provider):
    """node.sleep：記下「呼叫方下次什麼時候再來」，可讀回。這裡不會真的睡，只記錄；真機韌體照這個值設定喚醒計時。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.hint = None            # (秒數, 記下時的節點時鐘)

    def note(self, seconds):
        self.hint = (seconds, self.node.clock())

    def m_hint(self, args):
        err = check_next_wake(args["next_wake_seconds"])
        if err:
            return {"ok": False, "error": err}
        self.note(args["next_wake_seconds"])
        self.node.mark_answered()
        return {"ok": True}

    def m_hold(self, args):
        s = args["seconds"]
        if isinstance(s, bool) or not isinstance(s, int) or not 1 <= s <= MAX_HOLD:
            return {"ok": False, "error": "bad_hold: seconds 要是 1 到 %d 的整數（收到 %r）" % (MAX_HOLD, s)}
        self.node.hold_until = self.node.clock() + s
        self.node.hold_ends = time.monotonic() + s
        return {"ok": True}

    def m_settled(self, args):
        """Hub 說這次同步沒有更多東西要送：這裡只記下（真機的電源迴圈用它提早睡）。"""
        self.node.hub_settled = True
        return {"ok": True}

    def m_status(self, args):
        if self.hint is None:
            return {}
        seconds, at = self.hint
        age = max(0, int(self.node.clock() - at))
        return {"next_wake_seconds": seconds, "hint_age_seconds": age, "remaining_seconds": max(0, seconds - age)}


class SysFirmware(Provider):
    """sys.firmware：這裡只回報版本，不真的寫 flash（OTA 寫入由 C 節點與真機驗）。
    當機證據（last_crash／ack_crash）：node.crash 是「還沒被 ack 的 core dump」，測試把它設成 {"id": int, "lines": [...], "same_image": bool 或省略}；
    規則和裝置一樣：讀不清除、ack 只清 id 對得上的那一份、新的一次當機直接換掉舊的（直接設 node.crash）。"""

    def m_status(self, args):
        return {"version": "sim-0", "slot": "sim", "pending": False, "image": "sim-image", "rejected": False}

    def m_last_crash(self, args):
        c = self.node.crash
        if c is None:
            return {"present": False}
        out = {"present": True, "id": c["id"], "lines": list(c["lines"])}
        if c.get("same_image") is not None:
            out["same_image"] = c["same_image"]
        return out

    def m_ack_crash(self, args):
        c = self.node.crash
        cleared = c is not None and c["id"] == args["id"]
        if cleared:
            self.node.crash = None
        return {"ok": True, "cleared": cleared}

    def m_trial_log(self, args):
        """試開機的 log（新版試用沒通過、重開機退回舊版之後，舊版讀得到）：node.trial 是 {"id": int, "version", "app", "reset", "lines": [...]}，測試設定；None＝沒有。
        規則和裝置一樣：讀不清除、一頁最多 node.trial_page 位元組（預設 2400）、整行、offset 是整份 log 的位元組位置，ack_trial_log 只清 id 對得上的那一份。"""
        t = self.node.trial
        if t is None:
            return {"present": False}
        data = "".join(x + "\n" for x in t["lines"]).encode("utf-8")
        off = int(args.get("offset") or 0)
        cap = self.node.trial_page
        chunk, used = [], 0
        pos = 0
        for x in t["lines"]:
            n = len(x.encode("utf-8")) + 1
            if pos >= off:
                if chunk and used + n > cap:
                    break
                chunk.append(x)
                used += n
            pos += n
        nxt = min(len(data), off + used)
        return {"present": True, "id": t["id"], "version": t.get("version", ""), "app": t.get("app", ""), "reset": t.get("reset", ""), "size": len(data), "omitted": 0,
                "next": nxt, "more": nxt < len(data), "lines": chunk}

    def m_ack_trial_log(self, args):
        t = self.node.trial
        cleared = t is not None and t["id"] == args["id"]
        if cleared:
            self.node.trial = None
        return {"ok": True, "cleared": cleared}


class SysDebug(Provider):
    """sys.debug：裝置除錯模式（規則同 firmware/ew_system/ew_debugmode.c 的簡化版）：enable 開一段（記下 logring 的
    游標），disable（或額度到期）時把這段期間的行凍結成 flash 段落，log 分頁讀、ack_log 清；開著的時候 log 回 present=false
    （還在寫，同真機）。接電源與否看 sim.control 注入的 `debug_power`（沒注入當用電池），額度用 wall 時間差扣（接電源暫停）。
    真機的 flash 格式／節流在 C 節點那條路測（tests/test_debug_mode.py）。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.enabled = False
        self.left_s = 0
        self.by, self.from_, self.at = "", "", None
        self.on_power = False
        self._seg_id = 0
        self._seg_boot = 0
        self._seg_after = 0
        self._lines = None                     # None＝還在寫（或沒有段落）；list＝已凍結、等 Hub 收
        self._last_wall = None

    def _freeze(self):
        lines, after = [], self._seg_after
        while True:
            r = self.node.logring.read(after, 40)
            lines += [t for _, t in r["lines"]]
            if not r["more"] or not r["lines"]:
                break
            after = r["next"]
        self._lines = lines

    def _tick(self):
        now = self.node.wall()
        if self.enabled and self._last_wall is not None and not self.on_power:
            self.left_s -= int(now - self._last_wall)
            if self.left_s <= 0:
                self.enabled = False
                self.left_s = 0
                if self._lines is None:
                    self._freeze()
        self._last_wall = now

    def _status(self):
        self._tick()
        r = {"enabled": self.enabled, "on_power": self.on_power, "budget_left_min": (self.left_s + 59) // 60 if self.enabled else 0}
        if self.at is not None:
            r.update(by=self.by, **{"from": self.from_}, at=int(self.at))
        return r

    def m_status(self, args):
        return self._status()

    def m_enable(self, args):
        self._tick()
        minutes = args.get("minutes") or 30
        minutes = max(1, min(int(minutes), 240))
        if self._lines is None and not self.enabled:
            self._seg_id += 1
            self._seg_boot += 1
            self._seg_after = self.node.logring.read(-1, 1)["next"]
        self.enabled = True
        self.left_s = minutes * 60
        self.by, self.from_ = str(args.get("by") or ""), str(args.get("from") or "")
        self.at = self.node.wall()
        self._last_wall = self.at
        return {"ok": True, "budget_left_min": minutes}

    def m_disable(self, args):
        self._tick()
        if self.enabled:
            self.enabled = False
            self.left_s = 0
            self._freeze()
        return {"ok": True}

    def m_log(self, args):
        self._tick()
        if not self._seg_id or self._lines is None:
            return {"present": False}
        text = "".join(x + "\n" for x in self._lines)
        raw = text.encode("utf-8")
        offset = int(args.get("offset") or 0)
        lines, used = [], 0
        for chunk in raw[offset:].decode("utf-8", "ignore").splitlines():
            n = len(chunk.encode("utf-8")) + 1
            if lines and used + n > 2400:
                break
            lines.append(chunk)
            used += n
        nxt = offset + used
        return {"present": True, "id": self._seg_id, "boot": self._seg_boot, "size": len(raw),
                "omitted": 0, "next": nxt, "more": nxt < len(raw), "lines": lines}

    def m_ack_log(self, args):
        if self._seg_id and int(args.get("id") or 0) == self._seg_id:
            self._seg_id = 0
            self._lines = None
            return {"ok": True, "cleared": True}
        return {"ok": True, "cleared": False}


class SysLauncher(Provider):
    """sys.launcher：啟動器型裝置的 app 註冊表（狀態機在 launcher.py，和玩具啟動器同一套語意：8 格、first-fit、切換只改選擇）。
    這裡沒有真的下載：install 進去就是已就緒並作用中（相當於玩具下載完、重啟進去之後的狀態）。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.registry = launcher_mod.LauncherRegistry()

    def m_list(self, args):
        return {"ok": True, **self.registry.list_apps()}

    def m_install(self, args):
        return self.registry.install(args.get("size"), args.get("sha256", ""), args.get("name") or "",
                                     args.get("version") or "", args.get("source") or "")

    def m_switch(self, args):
        return self.registry.switch(args.get("id"))

    def m_remove(self, args):
        return self.registry.remove(args.get("id"))


class UiWidget(Provider):
    """ui.widget：首頁的小工具快照（Hub 上的 app 發布，這裡記下最新的一張；規則在 hostnode/widget.py，和裝置的 prov_widget.c 一致）。
    裝置自己的系統 app 才用得到的 list／get／place／reset 不提供。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.snapshots = {}         # app -> {"size", "h", "name", "scene"}

    def m_publish(self, args):
        app = args.get("app")
        if not app:
            return {"ok": False, "error": "bad_args: Hub 上的 app 發布時要帶 app（自己的名稱）"}
        err = widget_mod.check(args.get("size"), args.get("scene"), args.get("h"))
        if err:
            return {"ok": False, "error": err}
        self.snapshots[app] = {"size": args["size"], "h": args.get("h"), "name": args.get("name") or app, "scene": args["scene"]}
        return {"ok": True}

    def m_clear(self, args):
        self.snapshots.pop(args.get("app"), None)
        return {"ok": True}


class SysInstall(Provider):
    """sys.install: the device's app installer (firmware/ew_system/install.c). This one has no storage and no second implementation of the installer: every method
    goes to the source injected with FakeDevice(sources={"sys.install": obj}); obj.call(method, args) is async and returns the result dict. Tests inject a bridge to the
    firmware's own C code (tests/support_install.py), so the Hub's push is checked against the real installer. Without a source the node answers not_supported."""

    async def _forward(self, method, args):
        src = self.source
        if src is None:
            raise RpcError("not_supported: this node has no storage to install to")
        return await src.call(method, args)

    async def m_list(self, args):
        return await self._forward("list", args)

    async def m_status(self, args):
        return await self._forward("status", args)

    async def m_begin(self, args):
        return await self._forward("begin", args)

    async def m_chunk(self, args):
        return await self._forward("chunk", args)

    async def m_commit(self, args):
        return await self._forward("commit", args)

    async def m_abort(self, args):
        return await self._forward("abort", args)

    async def m_remove(self, args):
        return await self._forward("remove", args)

    async def m_rollback(self, args):
        return await self._forward("rollback", args)


class SimControl(Provider):
    async def m_inject(self, args):
        return await self.node.inject_rpc(args["cap"], args["value"])


LED_COLOR_MAX_LEN = 23              # 韌體（node_core）的 LED 色名長度上限是 23
TONE_HZ_MIN, TONE_HZ_MAX, TONE_MS_MAX = 20, 20000, 2000     # 和韌體（node_core.h 的 NODE_TONE_*）同一組範圍


class ActuatorLed(Provider):
    """actuator.led：記下現在的狀態（on／color）和每一次 set 的紀錄（history），也寫進 sys.log。
    色名要是能力 spec.colors 裡的一個，不是就是錯誤回覆（契約的結果只有 ok，沒有 error 欄位；和韌體同一條規則）。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.on, self.color = False, None
        self.history = []

    def m_set(self, args):
        color, on = args.get("color"), args.get("on")
        if not isinstance(color, str) or not isinstance(on, bool):
            raise RpcError("bad_args: color 要是文字、on 要是布林")
        if len(color) > LED_COLOR_MAX_LEN or color not in self.spec["colors"]:
            raise RpcError("bad_color: this LED has no color \"%s\"" % color[:20])
        self.on, self.color = on, color
        self.history.append({"color": color, "on": on})
        self.node.log("led: %s %s" % (color, "on" if on else "off"))
        return {"ok": True}


class AudioTone(Provider):
    """audio.tone：不真的出聲，把每一次 play 記在 played（hz、ms），也寫進 sys.log。範圍和韌體一樣：hz 20 到 20000、ms 1 到 2000，超出是錯誤回覆。"""

    def __init__(self, *a):
        super().__init__(*a)
        self.played = []

    def m_play(self, args):
        hz, ms = args.get("hz"), args.get("ms")
        if (isinstance(hz, bool) or not isinstance(hz, int) or isinstance(ms, bool) or not isinstance(ms, int)
                or not TONE_HZ_MIN <= hz <= TONE_HZ_MAX or not 1 <= ms <= TONE_MS_MAX):
            raise RpcError("bad_tone: hz must be %d to %d and ms 1 to %d (got hz %r, ms %r)" % (TONE_HZ_MIN, TONE_HZ_MAX, TONE_MS_MAX, hz, ms))
        self.played.append({"hz": hz, "ms": ms})
        self.node.log("tone: %d Hz %d ms" % (hz, ms))
        return {"ok": True}


CORE_PROVIDERS = {
    "display.scene": DisplayScene, "display.backlight": DisplayBacklight, "input.button": InputButton, "input.touch": InputTouch,
    "sense.temperature": Sensor, "sense.humidity": Sensor, "sense.battery": Sensor, "actuator.led": ActuatorLed, "audio.tone": AudioTone,
    "sim.control": SimControl, "node.sleep": NodeSleep,
    "sys.firmware": SysFirmware,
    "ui.widget": UiWidget, "sys.install": SysInstall, "sys.launcher": SysLauncher, "sys.debug": SysDebug,
}


class FakeDevice(HostNode):
    def __init__(self, board, name=None, token="", clock=time.monotonic, raster=None, deep=None, key=None,
                 host_actions=None, host_status=None, battery=None, wall=None,
                 photos=None, ha=None, sources=None, sandbox=False, options=None, display_specs=None):
        """clock：節點自己的時鐘（秒；node.sleep 用），測試可換成假時鐘。
        sources：{能力種類: 來源物件}，給外掛的提供者用（測試放假的來源）；沒給的種類由提供者的 make_source 在需要時建立。
        sandbox：True＝不碰主機的場合（試用、安裝前的檢查、示範）：外掛的提供者用 make_source(node, sandbox=True) 的假資料來源，不碰主機。
        options：外掛的提供者自己的選項（例如輪詢間隔），提供者用 self.node.options.get(...) 讀；本體不認識裡面的鍵。
        host_actions：hostactions_mod.Catalog（測試與試用放假的動作目錄、假的命令執行）；不給就在需要時讀主機設定檔、真的執行命令。
        host_status：hoststatus_mod 的來源（測試與試用放假的、固定的數字）；不給就在需要時讀主機（/proc）。
        ha：ha_mod.HaSource（測試放接到假 HA 的、試用放 ha_mod.sandbox_source()）；不給就在需要時讀 ha.toml 與憑證檔、真的連 HA。
        photos：photos_mod.PhotoLibrary（測試放指到暫存資料夾的）；不給就在需要時用主機的照片資料夾（EDGEWEAVE_PHOTOS_DIR，預設 ~/Pictures/edgeweave-frame/）。
        raster：RasterText（測試可放「找不到字型」的版本）。
        deep：True 時 node.sleep 宣告 deep＝true（板子描述裡的值被蓋掉）：這個節點由「醒了」驅動，要用 cycle() 一輪一輪跑。
        battery：電池模式（firmware/node_core 的 cfg.battery_mode）。None＝不啟用（舊行為）；True／False＝啟用，值是現在有沒有靠電池（沒有外部供電）。
        啟用後不管供電來源：螢幕亮著，cycle() 結束後連線不關、這一輪一直開著（held），螢幕滅了（閒置到時或 off）才關線；只有靠電池時閒置永不（0）封頂 BATTERY_IDLE_CAP 秒。
        節點時鐘撥完呼叫 check_idle()才會看到閒置到時；一輪結束之後 client 是 None。
        display_specs：以裝置實際宣告的螢幕規格覆寫板子描述裡的 display.scene 規格（依序配對），安裝前的檢查用——
        裝置韌體可能比板子描述舊（刷新政策世代不同），必須照裝置宣告的規格跑，契約欄位檢查照常做。"""
        self.clock = clock
        self._display_specs = [dict(x) for x in display_specs] if display_specs else []
        self.generations = {}                   # screen id -> the refresh policy its spec was declared with (refresh.py)
        self.deep = deep
        self.battery_mode = battery is not None
        self.on_battery = bool(battery)
        self._held = False                      # cycle() 結束時螢幕亮著、靠電池：這一輪還開著，螢幕滅了才關
        self.crash = None                   # sys.firmware.last_crash 的證據（見 SysFirmware）；None＝沒有
        self.trial = None                   # sys.firmware.trial_log 的證據（見 SysFirmware）；None＝沒有
        self.trial_page = 2400              # trial_log 一頁的位元組上限（測試調小來逼出多頁）
        self.on_inject = None                   # callback(cap id, value) after a value was injected through sim.control (the fleet keeps it)
        self.hub_settled = False                # node.sleep.settled 收到了（每次連上 Hub 時歸零）
        self.hold_until = None                  # node.sleep.hold 設定的「醒著到什麼時候」（節點時鐘）
        self.hold_ends = 0.0                    # the same moment in real time: cycle() waits in real time
        self._answered = None                   # cycle() 在等的事件：app 回了 show 或 hint
        self.boot_info = {}                     # 想讓 woke 帶 reset／boot（契約 Wake 的選用欄位）就填 {"reset": "deep_sleep", "boot": 7}；空＝不帶（舊韌體）
        self.persist = {"failures": 0, "missed": 0, "last_interval": DEFAULT_INTERVAL, "offline": False}
        self.fail_log = []                      # 最近幾輪沒連上的原因（契約 FailEntry：code、ms）：RAM，成功送出 woke 之後清掉（和 firmware/node_core 一樣，最多 FAIL_LOG_MAX 筆）
        # 殘影債的帳本（persist["ghost"]）由螢幕 provider 放進來（韌體放 NVS，跨深睡）
        self.in_cycle = False                   # cycle() 進行中：面板留到這一輪結束才處理
        super().__init__(board, name, token, raster=raster, key=key, host_actions=host_actions, host_status=host_status, wall=wall, photos=photos, ha=ha,
                         sources=sources, sandbox=sandbox, options=options)

    def provider_class(self, kind):
        return CORE_PROVIDERS.get(kind) or super().provider_class(kind)

    def declarations(self):
        return super().declarations() + [{"id": "sim", "kind": "sim.control"}]

    def prepare_spec(self, decl, spec):
        if decl["kind"] == "node.sleep" and self.deep is not None:
            spec["deep"] = bool(self.deep)
        if decl["kind"] == "display.scene":
            if self._display_specs:
                spec = dict(self._display_specs.pop(0))
            gen = self.generations[decl["id"]] = refresh_mod.generation(spec)
            if gen == "mixed":
                raise ValueError("板子 %s 的螢幕規格同時宣告 ghost_hard 與 partial_max，刷新政策世代不明，不猜測" % decl["id"])
        return spec

    def sleep_provider(self):
        return next((p for p in self.providers.values() if isinstance(p, NodeSleep)), None)

    def display_provider(self):
        return next((p for p in self.providers.values() if isinstance(p, DisplayScene)), None)

    def backlight_provider(self):
        return next((p for p in self.providers.values() if isinstance(p, DisplayBacklight)), None)

    def touch_provider(self):
        return next((p for p in self.providers.values() if isinstance(p, InputTouch)), None)

    async def check_idle(self):
        """節點時鐘往前走之後呼叫：閒置關屏到時了就關（並發布 state）。"""
        bl = self.backlight_provider()
        if bl is not None:
            await bl.check_idle()
        await self._end_held_round_if_dark()

    def holds_round(self):
        """電池模式（R10）：螢幕亮著＝這一輪不收尾、不深睡（node_core 的 screen_hold_active）；和供電來源無關，USB 的 SOF 時有時無不能決定這件事。"""
        bl = self.backlight_provider()
        return bool(self.battery_mode and bl is not None and bl.on)

    async def _end_held_round_if_dark(self):
        """被留開的那一輪：螢幕滅了就收尾（斷線，之後節點在睡）。"""
        if self._held and not self.holds_round():
            self._held = False
            if self.client is not None:
                await self.client.close()
                self.client = None

    async def connect(self, host, port, wake=None, **wake_info):
        """連上 Hub。wake 給原因（first_boot／timer／button／other）就在宣告之後發布「醒了」（node.sleep 的 woke）。"""
        self.hub_settled = False
        await super().connect(host, port)
        bl = self.backlight_provider()
        if bl is not None:
            await bl.flush()                      # 沒連線時發生的亮滅變化（和開機點亮）補發最新的一則
        if wake is not None:
            await self.announce_wake(wake, **wake_info)
        return self

    # ---- 會睡覺的節點：一次醒來的循環

    def mark_answered(self):
        if self._answered is not None:
            self._answered.set()

    async def announce_wake(self, reason, missed=None, failures=None, offline=None):
        sl = self.sleep_provider()
        if sl is None:
            raise RpcError("no_sleep: 這個節點沒有 node.sleep，不能發布醒了")
        p = self.persist
        value = {"reason": reason, "missed": p["missed"] if missed is None else missed,
                 "failures": p["failures"] if failures is None else failures,
                 "offline": p["offline"] if offline is None else offline, **self.boot_info}
        if self.fail_log:
            value["fail_log"] = [dict(e) for e in self.fail_log]
        await sl.publish("woke", value)
        self.fail_log = []                      # the Hub has them now

    async def cycle(self, host, port, reason="timer", wait=WAKE_WAIT_SECONDS, linger=0.0):
        """一次完整的醒來（說明在 _cycle）。另外回報這一輪面板怎麼處理：present＝none（沒動）／skip（畫面沒變，沒刷新）／full／partial，
        rect＝局部時驅動的外框、整頁時是整頁、其他是 [0, 0, 0, 0]，ghost_max＝這次之後全螢幕最大的格子殘影債（和 C 節點的 cycle 那一行同樣的欄位）。"""
        disp = self.display_provider()
        mark = len(disp.present_log) if disp is not None else 0
        self.in_cycle = True
        try:
            res = await self._cycle(host, port, reason, wait, linger)
        finally:
            self.in_cycle = False
        last = disp.present_log[-1] if disp is not None and len(disp.present_log) > mark else None
        res["present"] = last["mode"] if last else "none"
        res["rect"] = list(last["rect"]) if last else [0, 0, 0, 0]
        res["ghost_max"] = last["ghost_max"] if last else 0
        return res

    async def _cycle(self, host, port, reason, wait, linger=0.0):
        """一次完整的醒來：舊連線視為睡著時已斷、重新連線（新的 boot_id）、發宣告與「醒了」，
        等 app 回 show 或 hint（最多 wait 秒真實時間），然後斷線並回報該睡多久。規則和 firmware/node_core 一樣（docs/reference/sleep-cycle.md）：

        - 連不上：連續失敗次數 +1，睡 min(60·2^(失敗-1), 3600) 秒；連續失敗 ≥ 3 次才標記離線。
        - 等到 show 或 hint：missed 歸零、失敗歸零，睡「它給的 next_wake_seconds」（show 沒帶就睡預設 900 秒）。
        - 逾時沒人理：missed +1，睡上次的間隔。A hold that is still running keeps the round open past `wait` (node_core: holding()).
        - linger：答覆之後連線再開著的秒數（韌體的 node_config.linger_ms；預設 0＝答覆後立刻收線），讓 Hub 在睡回去之前還能對它呼叫（例如讀回畫面）。
        回傳 {connected, answered, sleep_seconds, missed, failures, offline, boot_id}。
        """
        p = self.persist
        self._held = False
        if self.client is not None:
            await self.client.close()
            self.client = None
        self.hint_reset()
        self.hold_ends = 0.0
        started = time.monotonic()
        try:
            await self.connect(host, port)
        except (ConnectionError, OSError) as e:
            self.note_fail(e, started)
            p["failures"] += 1
            if p["failures"] >= OFFLINE_AFTER and not p["offline"]:
                p["offline"] = True
                disp = self.display_provider()
                if disp is not None:
                    disp.present_marker()           # 第一次到門檻：右上角畫離線標記
            return {"connected": False, "answered": False, "error": str(e), "failures": p["failures"],
                    "missed": p["missed"], "offline": p["offline"], "boot_id": None,
                    "sleep_seconds": min(BACKOFF_BASE * 2 ** (p["failures"] - 1), BACKOFF_MAX)}
        self._answered = asyncio.Event()
        failures = p["failures"]
        await self.announce_wake(reason)
        if reason == "button":                     # 真韌體在宣告之後立刻發布喚醒按鍵的 down／up／click 三連（node_core publish_wake_button）
            btn = next((cid for cid, p in self.providers.items() if p.kind == "input.button"), None)
            if btn is not None:
                for ev in ("down", "up", "click"):
                    await self.publish_data(btn, "event", ev)
        p["failures"] = 0
        window = time.monotonic() + wait
        while not self._answered.is_set() and (left := max(window, self.hold_ends) - time.monotonic()) > 0:
            try:
                await asyncio.wait_for(self._answered.wait(), left)
            except asyncio.TimeoutError:
                pass                            # a hold that came meanwhile moved the end
        answered = self._answered.is_set()
        sl = self.sleep_provider()
        if answered:
            disp = self.display_provider()
            if disp is not None:
                disp.flush()                    # 面板留到這一輪結束才處理：和存的舊畫面比，沒變就不刷新（要在清掉 offline 之前：標記要一起擦）
            p["missed"], p["offline"] = 0, False
            sleep_s = sl.hint[0] if sl.hint else DEFAULT_INTERVAL
            p["last_interval"] = sleep_s
        else:
            p["missed"] += 1
            sleep_s = p["last_interval"]
        if answered and linger > 0:
            await asyncio.sleep(linger)
        boot_id = self.client.boot_id
        held = self.holds_round()
        if held:
            self._held = True                  # 電池上螢幕還亮著：連線不關，這一輪一直開著（下一次 cycle() 才會把它當成睡過一覺斷掉）
        else:
            await self.client.close()
        return {"connected": True, "answered": answered, "sleep_seconds": sleep_s, "missed": p["missed"],
                "failures": failures, "offline": p["offline"], "boot_id": boot_id, "held": held}

    def note_fail(self, error, started):
        """A round that did not connect: why (contract FailCode; what a TCP connect says is refused, a timeout or an address that does not resolve) and how many ms it ran."""
        if isinstance(error, ConnectionRefusedError):
            code = "hub_refused"
        elif isinstance(error, (TimeoutError, asyncio.TimeoutError)):
            code = "hub_timeout"
        elif isinstance(error, socket.gaierror):
            code = "hub_dns"
        else:
            code = "other"
        self.fail_log = (self.fail_log + [{"code": code, "ms": int((time.monotonic() - started) * 1000)}])[-FAIL_LOG_MAX:]

    def hint_reset(self):
        sl = self.sleep_provider()
        if sl is not None:
            sl.hint = None

    # ---- RPC 進來

    def _on_rpc(self, source_id, req):
        prov = self.providers.get(req["cap"])
        hint = req["args"].get("next_wake_seconds")
        if hint is None or isinstance(prov, NodeSleep):
            return super()._on_rpc(source_id, req)
        # 通用的「下次什麼時候再來」：任何能力的任何方法都可以帶；方法成功之後才記下
        err = check_next_wake(hint)
        if err:
            raise RpcError(err)
        return self._with_wake_hint(super()._on_rpc(source_id, req), hint)

    def _with_wake_hint(self, result, hint):
        def note(res):
            sl = self.sleep_provider()
            if sl is not None and not (isinstance(res, dict) and res.get("ok") is False):
                sl.note(hint)
            return res
        if asyncio.iscoroutine(result):
            async def waiter():
                return note(await result)
            return waiter()
        return note(result)

    # ---- 注入

    async def inject_rpc(self, cap_id, value):
        """sim.control.inject 的實作：發布完成（Hub 已 ACK）才回覆。"""
        prov = self.providers.get(cap_id)
        if prov is None or cap_id == "sim":
            return {"ok": False, "error": "沒有這個能力：%s" % cap_id}
        if type(prov).inject is Provider.inject:
            return {"ok": False, "error": "%s 不能注入" % prov.kind}
        try:
            await prov.inject(value)
        except RpcError as e:
            return {"ok": False, "error": str(e)}
        if self.on_inject is not None:
            self.on_inject(cap_id, value)            # whoever keeps this node (the Hub's fleet) remembers the value
        return {"ok": True}

    async def inject(self, cap_id, value):
        """測試／demo 直接呼叫：等發布完成才返回。"""
        prov = self.providers[cap_id]
        await prov.inject(value)

    async def drag(self, cap_id, points, interval_ms=20):
        """在觸控能力上做一次拖曳（points：[(x, y), ...]，每 interval_ms 一點），回傳發布的事件。"""
        return await self.providers[cap_id].drag(points, interval_ms)
