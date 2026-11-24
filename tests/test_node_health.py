"""weave device health ＋ Hub 的 nodehealth：重開機次數（以 boot 序號算）、異常原因、異常前的 log。

CLI 的部分用假 trace 檔（格式同 tests/test_timeline.py）；Hub 記錄的部分用假 RPC（不連網），最後一個測試接真的 Hub＋模擬節點。
"""
import asyncio
import io
import json
import shutil
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from cli import health
from hub import nodehealth
from hub.hub import Hub
from hub.trace import Trace
from sim.node import SimNode
from tests.test_timeline import Fixture, at, checkin

NODE = "metalio-1"
NID = 0x1234


def wake(t, boot, reset="deep_sleep", reason="timer", node=NODE, **kw):
    return checkin(t, reason, node=node, reset=reset, boot=boot, **kw)


def still_online(events):
    """把這次 check-in 的結尾（link_down、node_down）拿掉：節點現在還連著。"""
    return [e for e in events if e[1] not in ("link_down", "node_down")]


def ev_woke(name, boot, reset, node_id="0x%016x" % NID):
    """Hub 的 trace 事件：節點發布 woke（nodehealth 聽的就是這個）。"""
    value = {"reason": "timer", "missed": 0, "failures": 0, "offline": False}
    if reset is not None:
        value["reset"] = reset
    if boot is not None:
        value["boot"] = boot
    return {"ev": "publish", "node_id": node_id, "name": name, "data": "woke", "value": value, "status": "ACCEPTED"}


class HealthCli(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)

    def run_health(self, since="23:00:00", now="23:59:59", **kw):
        return health.build(self.fx.dir, NODE, at(since), now=at(now), **kw)

    def test_reconnect_with_same_boot_is_not_a_reboot(self):
        # light sleep 醒來、Hub 重連：boot 序號沒變，不算重開機
        ev = wake(at("10:00:00"), 5) + wake(at("10:05:00"), 5) + wake(at("10:10:00"), 5, reason="button")
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertEqual(r["reboots"]["total"], 0)
        self.assertEqual(r["checkins"], 3)
        self.assertIsNone(r["last_abnormal"])

    def test_boot_gap_counts_missed_reboots(self):
        # 5 → 6 → 9：看到 2 次新的開機，中間漏看 2 次
        ev = wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic") + wake(at("10:10:00"), 9, "power_on")
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertEqual(r["reboots"], {"total": 4, "seen": 2, "missed": 2, "by_reason": {"panic": 1, "power_on": 1}})
        self.assertEqual(r["last_abnormal"]["reset"], "panic")

    def test_counter_going_backwards_is_one_reboot_after_power_loss(self):
        ev = wake(at("10:00:00"), 40) + wake(at("10:05:00"), 1, "power_on")
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertEqual((r["reboots"]["total"], r["reboots"]["missed"]), (1, 0))

    def test_firmware_without_boot_numbers_says_it_cannot_count(self):
        ev = checkin(at("10:00:00"), "timer", node=NODE) + checkin(at("10:05:00"), "timer", node=NODE)
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00")
        self.assertFalse(r["boot_reported"])
        self.assertIsNone(r["reboots"])
        self.assertIn("沒有回報開機序號", "\n".join(health.render(r)))

    def test_since_window_spans_rotated_trace_files(self):
        # 兩個 Hub 檔：第一個檔裡 boot 4、5，第二個檔裡 boot 6（panic）。視窗跨兩個檔；視窗前最後一次是比較的基準
        self.fx.trace("09:00:00", wake(at("09:10:00"), 4) + wake(at("09:20:00"), 5))
        self.fx.trace("10:00:00", wake(at("10:10:00"), 6, "panic") + wake(at("10:20:00"), 6))
        r = self.run_health(since="09:25:00", now="10:30:00")
        self.assertEqual(r["checkins"], 2)                       # 10:10、10:20
        self.assertEqual(r["reboots"]["total"], 1)               # 基準是視窗前最後一次（09:20、boot 5）：5 → 6；更早的 4 → 5 不算
        self.assertEqual(r["reboots"]["by_reason"], {"panic": 1})
        wide = self.run_health(since="08:00:00", now="10:30:00")
        self.assertEqual(wide["reboots"]["total"], 2)

    def test_uptime_while_still_connected_runs_to_now(self):
        ev = wake(at("08:00:00"), 5) + wake(at("10:00:00"), 6, "power_on") + wake(at("11:00:00"), 6) \
            + still_online(wake(at("12:00:00"), 6))
        self.fx.trace("07:59:00", ev, hub_stop=False)
        r = self.run_health(since="07:00:00", now="12:30:00")
        self.assertTrue(r["uptime_online"])
        self.assertAlmostEqual(r["uptime_s"], 2.5 * 3600 - 0.07, places=1)       # 10:00:00.07 第一次看到 boot 6，到現在
        self.assertIn("目前已連續開機至少 2 小時 30 分", "\n".join(health.render(r)))

    def test_uptime_of_a_node_that_went_quiet_ends_at_the_last_time_it_was_seen(self):
        ev = wake(at("10:00:00"), 6, "power_on") + wake(at("11:00:00"), 6)
        self.fx.trace("09:59:00", ev)
        r = self.run_health(since="09:00:00", now="23:00:00")
        self.assertFalse(r["uptime_online"])
        self.assertAlmostEqual(r["uptime_s"], 3600 + 10, places=0)               # 到 11:00:10 它離線為止
        self.assertIn("最後一次看到", "\n".join(health.render(r)))

    def test_uptime_is_not_online_when_the_hub_was_killed_without_writing_hub_stop(self):
        import subprocess
        dead = subprocess.Popen(["true"])
        dead.wait()
        (self.fx.dir / "hub.json").write_text(json.dumps({"pid": dead.pid}))
        ev = wake(at("10:00:00"), 6, "power_on") + still_online(wake(at("11:00:00"), 6))
        self.fx.trace("09:59:00", ev, hub_stop=False)
        r = self.run_health(since="09:00:00", now="23:00:00")
        self.assertFalse(r["uptime_online"])
        self.assertLess(r["uptime_s"], 3700)                                     # 到 Hub 最後有記錄的時間為止，不是到現在

    def test_no_checkins_at_all_is_an_error_naming_known_nodes(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5, node="other-1"))
        with self.assertRaises(health.HealthError) as c:
            self.run_health(since="09:00:00")
        self.assertIn("other-1", str(c.exception))

    def test_json_output_shape(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "task_wdt"))
        d = health.as_json(self.run_health(since="09:00:00"))
        self.assertEqual(set(d), {"node", "since", "until", "boot_reported", "checkins", "reboots", "abnormal", "last_abnormal",
                                  "uptime_s", "uptime_online", "uptime_since", "power"})
        self.assertEqual(set(d["reboots"]), {"total", "seen", "missed", "by_reason"})
        self.assertEqual(set(d["last_abnormal"]), {"at", "reset", "boot", "version", "slot", "log_before_reboot", "log_note", "panic_record"})
        self.assertEqual(d["abnormal"], 1)
        json.dumps(d)

    def test_render_is_plain_chinese_without_ids_or_utc(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        text = "\n".join(health.render(self.run_health(since="09:00:00")))
        self.assertIn("程式當機", text)
        self.assertNotIn("UTC", text)
        self.assertNotIn("0x", text)

    def test_last_abnormal_shows_the_ten_lines_before_the_reboot_from_the_state_dir(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        lines = ["old %d" % i for i in range(25)] + ["=== boot #6 reset=panic kept=25 ===", "boot line 1", "boot line 2"]
        d = self.fx.dir / "nodes" / NODE
        d.mkdir(parents=True)
        (d / "resets.jsonl").write_text(json.dumps({"at": at("10:05:00"), "node": NODE, "reset": "panic", "boot": 6,
                                                   "version": "v0.2.0", "slot": "ota_0", "log": lines, "log_error": None}) + "\n")
        r = self.run_health(since="09:00:00")
        la = r["last_abnormal"]
        self.assertEqual((la["version"], la["slot"]), ("v0.2.0", "ota_0"))
        self.assertEqual(la["log_before_reboot"], ["old %d" % i for i in range(15, 25)])
        text = "\n".join(health.render(r))
        self.assertIn("old 24", text)
        self.assertNotIn("boot line 1", text)

    def test_last_abnormal_shows_the_panic_record_the_node_reported_after_the_reboot(self):
        """當機的輸出進不了遠端 log；節點開機第一件事把 core dump 的摘要寫進 log（tag lastpanic），Hub 讀走，health 顯示回溯位址。"""
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        d = self.fx.dir / "nodes" / NODE
        d.mkdir(parents=True)
        panic = ["W (812) lastpanic: task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d",
                 "W (815) lastpanic: bt 0x4200ab12 0x42001234 0x420099aa"]
        (d / "resets.jsonl").write_text(json.dumps({"at": at("10:05:00"), "node": NODE, "reset": "panic", "boot": 6, "version": "v0.2.12", "slot": "ota_0",
                                                   "log": ["old", "=== boot #6 reset=panic kept=1 ==="], "panic": panic, "log_error": None}) + "\n")
        r = self.run_health(since="09:00:00")
        self.assertEqual(r["last_abnormal"]["panic_record"], [
            "task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d", "bt 0x4200ab12 0x42001234 0x420099aa"])
        text = "\n".join(health.render(r))
        self.assertIn("當機紀錄", text)
        self.assertIn("bt 0x4200ab12 0x42001234 0x420099aa", text)
        self.assertIn("addr2line", text)
        self.assertNotIn("沒有當機紀錄", text)
        json.dumps(health.as_json(r))

    def test_a_panic_without_a_record_says_so(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "panic"))
        text = "\n".join(health.render(self.run_health(since="09:00:00")))
        self.assertIn("沒有當機紀錄", text)

    def test_abnormal_without_a_saved_log_says_so(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5) + wake(at("10:05:00"), 6, "brownout"))
        r = self.run_health(since="09:00:00")
        self.assertIn("沒有留下", r["last_abnormal"]["log_note"])
        self.assertEqual(r["last_abnormal"]["log_before_reboot"], [])

    def test_cli_entry_prints_and_returns_error_code(self):
        self.fx.trace("09:59:00", wake(at("10:00:00"), 5))
        a = types.SimpleNamespace(node=NODE, since="2d", json=True, state_dir=str(self.fx.dir))
        out = io.StringIO()
        with redirect_stdout(out):
            rc = health.run(a, self.fx.dir)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["node"], NODE)
        a.node = "nobody"
        self.assertEqual(health.run(a, self.fx.dir), 1)


class FakeNodeRpc:
    """代替 Hub 的 RPC：記下每次呼叫，回預先排好的答覆。"""

    def __init__(self, log_pages, fw=None, fail=None):
        self.calls = []
        self.log_pages = list(log_pages)
        self.fw = fw or {"version": "v0.2.0", "slot": "ota_1", "pending": False, "image": "x", "rejected": False}
        self.fail = fail

    async def call(self, node_id, cap, method, args=None, timeout=None):
        """代替 hub.firmware._Caller.call：能力 id log／fw 對到 sys.log／sys.firmware。"""
        kind = {"log": "sys.log", "fw": "sys.firmware"}[cap]
        args = args or {}
        self.calls.append((kind, method, dict(args)))
        if self.fail:
            raise RuntimeError(self.fail)
        if kind == "sys.firmware":
            return self.fw
        return self.log_pages.pop(0)

    def log_calls(self):
        return [c for c in self.calls if c[0] == "sys.log"]


def page(lines, first_seq=1, more=False, epoch=77):
    rows = [{"seq": first_seq + i, "text": t} for i, t in enumerate(lines)]
    return {"lines": rows, "epoch": epoch, "next": first_seq + len(rows) - 1, "dropped": 0, "more": more, "reset": False}


class Recorder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="edgeweave-nh-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        caps = [{"id": "log", "kind": "sys.log"}, {"id": "fw", "kind": "sys.firmware"}]
        self.hub = types.SimpleNamespace(trace=Trace(), registry={NID: types.SimpleNamespace(caps=caps, name=NODE, boot_id="b1")},
                                         register_app=lambda ep: None)

    def make(self, rpc, **kw):
        h = nodehealth.NodeHealth(self.hub, self.dir, **kw)
        h._caller = rpc
        return h

    def feed(self, h, boot, reset, name=NODE):
        h.on_event(ev_woke(name, boot, reset))

    def resets(self, name=NODE):
        return nodehealth.read_resets(self.dir, name)

    def run_loop(self, h, steps):
        async def go():
            steps()
            await h.idle()
        asyncio.run(go())

    def test_abnormal_reset_fetches_log_once_per_boot(self):
        rpc = FakeNodeRpc([page(["a", "b", "=== boot #7 reset=panic kept=2 ===", "c"])])
        h = self.make(rpc)

        def steps():
            self.feed(h, 7, "panic")
            self.feed(h, 7, "panic")           # 同一次開機的下一輪 check-in
        self.run_loop(h, steps)
        self.assertEqual(len(rpc.log_calls()), 1)
        rows = self.resets()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["reset"], rows[0]["boot"], rows[0]["version"], rows[0]["slot"]), ("panic", 7, "v0.2.0", "ota_1"))
        self.assertEqual(rows[0]["log"], ["a", "b", "=== boot #7 reset=panic kept=2 ==="])   # 到分隔行為止：之後是新一次開機的行
        # Hub 重啟（新物件、同一個狀態目錄）也不重讀
        rpc2 = FakeNodeRpc([page(["x"])])
        h2 = self.make(rpc2)
        self.run_loop(h2, lambda: self.feed(h2, 7, "panic"))
        self.assertEqual(rpc2.calls, [])
        self.assertEqual(len(self.resets()), 1)

    def test_the_panic_summary_after_the_boot_line_is_kept_apart_from_the_pre_crash_tail(self):
        after = ["W (812) lastpanic: task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d",
                 "W (815) lastpanic: bt 0x4200ab12 0x42001234", "I (900) wifi:something else"]
        rpc = FakeNodeRpc([page(["a", "b", "=== boot #7 reset=panic kept=2 ==="] + after)])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertEqual(row["log"], ["a", "b", "=== boot #7 reset=panic kept=2 ==="])           # 重開機前的尾巴不變
        self.assertEqual(row["panic"], after[:2])                                               # 只收 lastpanic 的行

    def test_the_panic_summary_is_found_when_the_boot_line_was_pushed_out_of_the_window(self):
        lines = ["old %d" % i for i in range(5)] + ["=== boot #7 reset=panic kept=5 ===", "W (1) lastpanic: task=ui cause=0 IllegalInstruction pc=0x42000000 vaddr=0x00000000 reset=panic app=ab",
                                                    "W (2) lastpanic: bt 0x42000000"] + ["boot %d" % i for i in range(60)]
        rpc = FakeNodeRpc([page(lines[-40:], first_seq=26, more=False), page(lines[:40], first_seq=1, more=True), page(lines[40:], first_seq=41)])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        row = self.resets()[0]
        self.assertTrue(row["boot_line_found"])
        self.assertEqual([t.split(" lastpanic: ")[1][:7] for t in row["panic"]], ["task=ui", "bt 0x42"])

    def test_no_panic_lines_means_an_empty_record(self):
        rpc = FakeNodeRpc([page(["a", "=== boot #7 reset=panic kept=1 ===", "boot line"])])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 7, "panic"))
        self.assertEqual(self.resets()[0]["panic"], [])

    def test_a_new_boot_with_abnormal_reset_fetches_again(self):
        rpc = FakeNodeRpc([page(["=== boot #7 reset=panic kept=0 ==="]), page(["=== boot #8 reset=int_wdt kept=1 ==="])])
        h = self.make(rpc)

        def steps():
            self.feed(h, 7, "panic")
            self.feed(h, 8, "int_wdt")
        self.run_loop(h, steps)
        self.assertEqual([r["boot"] for r in self.resets()], [7, 8])

    def test_normal_resets_do_not_fetch_logs(self):
        rpc = FakeNodeRpc([])
        h = self.make(rpc)

        def steps():
            for i, r in enumerate(["power_on", "software", "deep_sleep", "external", "usb", None]):
                self.feed(h, i + 1, r)
        self.run_loop(h, steps)
        self.assertEqual(rpc.calls, [])
        self.assertEqual(self.resets(), [])

    def test_every_abnormal_reset_name_is_a_contract_reset_reason(self):
        import contract
        self.assertTrue(set(nodehealth.ABNORMAL) <= set(contract.load()["enums"]["ResetReason"]))

    def test_other_events_are_ignored(self):
        rpc = FakeNodeRpc([])
        h = self.make(rpc)
        e = ev_woke(NODE, 3, "panic")
        self.run_loop(h, lambda: (h.on_event(dict(e, status="REJECTED")), h.on_event(dict(e, data="voltage")),
                                  h.on_event({"ev": "manifest", "name": NODE})))
        self.assertEqual(rpc.calls, [])

    def test_boot_line_beyond_the_first_40_lines_is_found_by_reading_from_the_oldest(self):
        # 新開機已經寫了 40 行以上：最後 40 行裡找不到本次的分隔行，就從最舊的往後讀，直到找到
        tail = page(["boot line %d" % i for i in range(40)], first_seq=61)
        old = [page(["old %d" % i for i in range(40)], first_seq=1, more=True),
               page(["old 40", "old 41", "=== boot #9 reset=task_wdt kept=42 ===", "boot line 0"], first_seq=41)]
        rpc = FakeNodeRpc([tail] + old)
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 9, "task_wdt"))
        row = self.resets()[0]
        log = row["log"]
        self.assertTrue(row["boot_line_found"])
        self.assertEqual(log[-1], "=== boot #9 reset=task_wdt kept=42 ===")
        self.assertEqual(len(log), 40)
        self.assertEqual(log[-2], "old 41")
        calls = rpc.log_calls()
        self.assertEqual(calls[0][2]["after"], -1)
        self.assertEqual(calls[1][2]["after"], 0)

    def test_giving_up_when_the_separator_never_shows_up_keeps_the_last_lines_with_a_note(self):
        pages = [page(["new %d" % i for i in range(40)], first_seq=1000)]
        pages += [page(["w %d" % i for i in range(40)], first_seq=1 + 40 * k, more=True) for k in range(nodehealth.MAX_PAGES)]
        rpc = FakeNodeRpc(pages)
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 9, "panic"))
        row = self.resets()[0]
        self.assertFalse(row["boot_line_found"])
        self.assertEqual(len(row["log"]), 40)
        self.assertLessEqual(len(rpc.log_calls()), 1 + nodehealth.MAX_PAGES)

    def test_rpc_failure_is_recorded_and_not_retried_for_the_same_boot(self):
        rpc = FakeNodeRpc([], fail="offline: 節點睡了")
        h = self.make(rpc)

        def steps():
            self.feed(h, 3, "brownout")
            self.feed(h, 3, "brownout")
        self.run_loop(h, steps)
        row = self.resets()[0]
        self.assertEqual((row["reset"], row["boot"], row["log"]), ("brownout", 3, []))
        self.assertIn("offline", row["log_error"])
        self.assertEqual(len(rpc.log_calls()), 1)

    def test_node_without_sys_log_still_records_the_reset(self):
        self.hub.registry[NID].caps = []
        rpc = FakeNodeRpc([])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 3, "panic"))
        self.assertEqual(rpc.calls, [])
        self.assertIn("sys.log", self.resets()[0]["log_error"])

    def test_resets_file_is_capped(self):
        rpc = FakeNodeRpc([page(["=== boot #%d reset=panic kept=0 ===" % b]) for b in range(1, 8)])
        h = self.make(rpc, max_entries=5)

        def steps():
            for b in range(1, 8):
                self.feed(h, b, "panic")
        self.run_loop(h, steps)
        self.assertEqual([r["boot"] for r in self.resets()], [3, 4, 5, 6, 7])

    def test_default_cap_is_200(self):
        self.assertEqual(nodehealth.MAX_ENTRIES, 200)

    def test_node_name_cannot_escape_the_state_dir(self):
        rpc = FakeNodeRpc([page(["=== boot #1 reset=panic kept=0 ==="])])
        h = self.make(rpc)
        self.run_loop(h, lambda: self.feed(h, 1, "panic", name="../../evil"))
        self.assertFalse((self.dir.parent / "evil").exists())
        self.assertEqual(len(list((self.dir / "nodes").iterdir())), 1)

    def test_a_broken_listener_never_breaks_the_hub_trace(self):
        h = self.make(FakeNodeRpc([]))
        self.hub.trace.listeners.append(lambda rec: None)
        h.on_event({"ev": "publish", "data": "woke", "status": "ACCEPTED", "value": "not-a-dict", "name": None, "node_id": "zz"})


class WithRealHub(unittest.TestCase):
    def test_a_node_that_wakes_after_a_panic_gets_its_pre_crash_log_saved(self):
        tmp = Path(tempfile.mkdtemp(prefix="edgeweave-nh-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)

        async def go():
            hub = Hub("tok")
            await hub.start()
            nodehealth.NodeHealth(hub, tmp)
            n = SimNode("waveshare-esp32-s3-epaper-1.54g", "crashy", "tok")
            try:
                for i in range(3):
                    n.log("before crash %d" % i)
                n.log("=== boot #4 reset=panic kept=3 ===")
                n.log("after boot")
                n.boot_info = {"reset": "panic", "boot": 4}
                await n.connect("127.0.0.1", hub.port, wake="timer")
                for _ in range(100):
                    if nodehealth.read_resets(tmp, "crashy"):
                        break
                    await asyncio.sleep(0.05)
            finally:
                await n.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 20))
        rows = nodehealth.read_resets(tmp, "crashy")
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["log"][-1], "=== boot #4 reset=panic kept=3 ===")
        self.assertIn("before crash 2", rows[0]["log"])
        self.assertEqual(rows[0]["version"], "sim-0")


if __name__ == "__main__":
    unittest.main()
