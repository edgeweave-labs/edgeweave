"""新版韌體試開機失敗、但沒有 panic 的證據（2026-11-27）：Hub 讀裝置另外存在 flash 的試開機 log（sys.firmware.trial_log）、存好才 ack_trial_log，rejected 的記錄用 key 連上它，CLI 根據它說原因。

Hub 與模擬節點是真的（hub/triallog.py、hub/nodehealth.py、hub/firmware.py、cli/health.py）；端到端的部分用真的 C 節點（firmware/node_core 的 Linux 版），試開機的 log 放在檔案裡（--trial-file，
像 flash 那一塊，守 NOR 的規則），行程結束之後還在。這裡驗的是 Hub 與 node_core 的程式，不是真機的 flash（ESP-IDF 在這裡編不了）。
每一項都在「沒有這個功能」的舊程式上會失敗：沒有 trial_log 的讀取（Hub 什麼都存不到）、沒有等存好才 ack（證據可能先被清掉）、標成有效之後還在寫、沒宣告方法的板子被問。
"""
import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from hub import nodehealth, triallog
from hub.firmware import FirmwareManager
from hub.hub import Hub
from sim.node import SimNode, SysFirmware
from hub.client import RpcError
from tests.support import ROOT, build
from tests.support_fw import EPD_BOARD, FwNode, fake_app_image, host_binary
from tests.test_firmware_update_ui import Fake, NODE, run, setup, status

LOG = ["=== boot #9 reset=software kept=0 ===", "I (812) wifi: connected to the access point", "W (4210) node: cycle: cannot reach the hub (failure 1)",
       "W (9210) node: cycle: cannot reach the hub (failure 2)", "E (14210) wifi: no IP address after 5 s"]


def tmpdir(case):
    d = Path(tempfile.mkdtemp(prefix="edgeweave-trial-", dir="/var/tmp"))
    case.addCleanup(shutil.rmtree, d, True)
    return d


async def wait_for(pred, seconds=10.0):
    for _ in range(int(seconds / 0.05)):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def trial(**kw):
    t = {"id": 4711, "version": "v0.2.31", "app": "1a2b3c4d", "reset": "power_on", "lines": list(LOG)}
    t.update(kw)
    return t


def trial_row(key="trial-00001267-1a2b3c4d", at=None, **kw):
    row = {"key": key, "at": at if at is not None else time.time(), "node": NODE, "id": 4711, "version": "v0.2.31", "app": "1a2b3c4d", "reset": "power_on", "size": 200, "omitted": 0,
           "lines": len(LOG), "truncated": False, "file": "trials/%s.log" % key, "tail": LOG[-3:], "acked": True, "running_version": "v0.2.26", "slot": "ota_0", "why": "node_up"}
    row.update(kw)
    return row


def write_trials(state, *rows, node=NODE):
    triallog._write_index(state, node, list(rows))


class Connected:
    """一個真的 Hub（有 NodeHealth）＋一個模擬節點，連上之後回呼叫者；結束時收乾淨。errors 是 Hub 記下的 nodehealth_error。"""

    def __init__(self, td, node_name="tnode", trial_state=None, **hub_kw):
        self.td, self.name, self.trial_state = td, node_name, trial_state
        self.errors, self.calls = [], []

    async def __aenter__(self):
        self.hub = Hub("tok")
        await self.hub.start()
        self.hub.trace.listeners.append(lambda rec: self.errors.append(rec) if rec.get("ev") == "nodehealth_error" else None)
        self.nh = nodehealth.NodeHealth(self.hub, self.td)
        real = self.nh.rpc

        async def rpc(node_id, kind, method, args):
            self.calls.append(method)
            return await real(node_id, kind, method, args)
        self.nh.rpc = rpc
        self.nh.triallogs.rpc = rpc
        self.node = SimNode("waveshare-esp32-s3-epaper-1.54g", self.name, "tok")
        self.node.trial = self.trial_state
        return self

    async def connect(self, **kw):
        await self.node.connect("127.0.0.1", self.hub.port, wake=kw.pop("wake", "timer"), **kw)

    async def __aexit__(self, *exc):
        await self.node.close()
        await self.hub.stop()


class HubReadsAndStores(unittest.TestCase):
    def setUp(self):
        self.td = tmpdir(self)

    def go(self, coro, seconds=30):
        return asyncio.run(asyncio.wait_for(coro, seconds))

    def test_a_trial_log_the_node_keeps_is_read_stored_and_only_then_acknowledged(self):
        seen = {}
        real = SysFirmware.m_ack_trial_log

        def ack(prov, args):
            rows = triallog.read_trials(self.td, "tnode")
            if "rows" not in seen:                                                                  # the first time the device is told to clear it...
                seen["rows"] = rows
                seen["file"] = triallog.read_log(self.td, "tnode", rows[0]["key"]) if rows else None       # ...the Hub already has it
            return real(prov, args)

        async def run_it():
            async with Connected(self.td, trial_state=trial()) as c:
                with mock.patch.object(SysFirmware, "m_ack_trial_log", ack):
                    await c.connect()
                    self.assertTrue(await wait_for(lambda: c.node.trial is None), "ack_trial_log never came")
                    await asyncio.wait_for(c.nh.idle(), 10)
                self.assertEqual(c.errors, [])
        self.go(run_it())
        self.assertEqual(seen["file"], LOG)
        row = triallog.read_trials(self.td, "tnode")[0]
        self.assertEqual((row["version"], row["app"], row["reset"], row["id"], row["acked"], row["lines"]), ("v0.2.31", "1a2b3c4d", "power_on", 4711, True, len(LOG)))
        self.assertEqual(row["tail"], LOG[-triallog.TAIL_LINES:])
        self.assertEqual(row["key"], "trial-00001267-1a2b3c4d")
        self.assertEqual(triallog.read_log(self.td, "tnode", row["key"]), LOG)
        self.assertEqual(row["file"], "trials/trial-00001267-1a2b3c4d.log")

    def test_a_long_log_is_read_page_by_page_and_stored_whole(self):
        long = ["I (%d) wifi: line %d of a long trial boot" % (1000 + i, i) for i in range(300)]

        async def run_it():
            async with Connected(self.td, trial_state=trial(lines=long)) as c:
                c.node.trial_page = 800
                await c.connect()
                self.assertTrue(await wait_for(lambda: c.node.trial is None))
                await asyncio.wait_for(c.nh.idle(), 10)
                self.assertGreater(c.calls.count("trial_log"), 5)
        self.go(run_it())
        self.assertEqual(triallog.read_log(self.td, "tnode", triallog.read_trials(self.td, "tnode")[0]["key"]), long)

    def test_nothing_is_acknowledged_when_the_hub_could_not_store_it(self):
        async def run_it():
            async with Connected(self.td, trial_state=trial()) as c:
                with mock.patch.object(triallog, "_store", side_effect=OSError("disk full")):
                    await c.connect()
                    await asyncio.wait_for(c.nh.idle(), 10)
                    await asyncio.sleep(0.3)
                self.assertNotIn("ack_trial_log", c.calls)
                self.assertIsNotNone(c.node.trial, "the device must keep the evidence")
                self.assertEqual(triallog.read_trials(self.td, "tnode"), [])
                self.assertTrue([e for e in c.errors if "disk full" in e.get("error", "")], c.errors)
                # the next time the node connects (disk fixed) it is read, stored and acknowledged
                await c.node.close()
                n2 = SimNode("waveshare-esp32-s3-epaper-1.54g", "tnode", "tok")
                n2.trial = c.node.trial
                try:
                    await n2.connect("127.0.0.1", c.hub.port, wake="timer")
                    self.assertTrue(await wait_for(lambda: n2.trial is None))
                    await asyncio.wait_for(c.nh.idle(), 10)
                finally:
                    await n2.close()
        self.go(run_it())
        self.assertEqual(len(triallog.read_trials(self.td, "tnode")), 1)

    def test_a_page_that_fails_halfway_stores_nothing_and_acknowledges_nothing(self):
        long = ["line %d" % i for i in range(200)]
        real = SysFirmware.m_trial_log

        def flaky(prov, args):
            if args.get("offset"):
                raise RpcError("flash_busy: try again")
            return real(prov, args)

        async def run_it():
            async with Connected(self.td, trial_state=trial(lines=long)) as c:
                c.node.trial_page = 200
                with mock.patch.object(SysFirmware, "m_trial_log", flaky):
                    await c.connect()
                    await asyncio.wait_for(c.nh.idle(), 10)
                self.assertNotIn("ack_trial_log", c.calls)
                self.assertIsNotNone(c.node.trial)
        self.go(run_it())
        self.assertEqual(triallog.read_trials(self.td, "tnode"), [])

    def test_the_same_evidence_twice_is_one_record_and_a_failed_ack_is_retried_without_storing_again(self):
        real = SysFirmware.m_ack_trial_log
        fail = {"left": 1}

        def ack(prov, args):
            if fail["left"]:
                fail["left"] -= 1
                raise RpcError("flash_write: could not clear")
            return real(prov, args)

        async def run_it():
            async with Connected(self.td, trial_state=trial()) as c:
                with mock.patch.object(SysFirmware, "m_ack_trial_log", ack):
                    await c.connect()
                    await asyncio.wait_for(c.nh.idle(), 10)
                    self.assertFalse(triallog.read_trials(self.td, "tnode")[0]["acked"])
                    self.assertIsNotNone(c.node.trial)
                    first = triallog.read_trials(self.td, "tnode")[0]
                    again = await c.nh.triallogs.capture("tnode", c.node.client.node_id, "node_up")
                    self.assertTrue(again["acked"])
                    self.assertEqual(again["at"], first["at"], "stored once")
                    self.assertIsNone(c.node.trial)
        self.go(run_it())
        self.assertEqual(len(triallog.read_trials(self.td, "tnode")), 1)

    def test_a_node_without_evidence_costs_one_small_question_and_no_record(self):
        async def run_it():
            async with Connected(self.td) as c:
                await c.connect()
                await asyncio.wait_for(c.nh.idle(), 10)
                self.assertEqual(c.calls.count("trial_log"), 1)
                self.assertNotIn("ack_trial_log", c.calls)
                self.assertEqual(c.errors, [])
        self.go(run_it())
        self.assertEqual(triallog.read_trials(self.td, "tnode"), [])

    def test_an_abnormal_boot_record_points_at_the_trial_log_by_key(self):
        async def run_it():
            async with Connected(self.td, trial_state=trial(reset="task_wdt")) as c:
                c.node.boot_info = {"reset": "task_wdt", "boot": 4}
                await c.connect()
                self.assertTrue(await wait_for(lambda: c.node.trial is None))
                await asyncio.wait_for(c.nh.idle(), 10)
                self.assertTrue(await wait_for(lambda: nodehealth.read_resets(self.td, "tnode")))
        self.go(run_it())
        (resets,) = nodehealth.read_resets(self.td, "tnode")
        (row,) = triallog.read_trials(self.td, "tnode")
        self.assertEqual(resets["trial_key"], row["key"])
        self.assertNotIn("tail", resets)                                                      # a reference, not a copy of the log

    def test_the_oldest_records_and_their_files_go_when_there_are_too_many(self):
        async def run_it():
            async with Connected(self.td, trial_state=trial(id=1)) as c:
                c.nh.triallogs.max_entries = 2
                await c.connect()
                nid = c.node.client.node_id
                await asyncio.wait_for(c.nh.idle(), 10)
                for i in (2, 3):
                    c.node.trial = trial(id=i)
                    await c.nh.triallogs.capture("tnode", nid, "node_up")
        self.go(run_it())
        keys = [r["key"] for r in triallog.read_trials(self.td, "tnode")]
        self.assertEqual(keys, ["trial-00000002-1a2b3c4d", "trial-00000003-1a2b3c4d"])
        files = sorted(p.name for p in (self.td / "nodes" / "tnode" / "trials").iterdir())
        self.assertEqual(files, ["trial-00000002-1a2b3c4d.log", "trial-00000003-1a2b3c4d.log"])

    def test_a_slow_store_does_not_hold_up_the_hubs_event_loop(self):
        ticks = []

        async def ticker():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.02)

        real = triallog._store

        def slow(*a):
            time.sleep(0.6)
            return real(*a)

        async def run_it():
            async with Connected(self.td, trial_state=trial()) as c:
                t = asyncio.ensure_future(ticker())
                with mock.patch.object(triallog, "_store", slow):
                    await c.connect()
                    self.assertTrue(await wait_for(lambda: c.node.trial is None, 10))
                t.cancel()
        self.go(run_it())
        gaps = [b - a for a, b in zip(ticks, ticks[1:])]
        self.assertLess(max(gaps), 0.3, max(gaps))


class OldBoardsAndOldHubs(unittest.TestCase):
    def setUp(self):
        self.td = tmpdir(self)

    def go(self, coro):
        return asyncio.run(asyncio.wait_for(coro, 30))

    def test_a_board_that_does_not_declare_the_methods_is_never_asked(self):
        saved = SysFirmware.m_trial_log, SysFirmware.m_ack_trial_log
        del SysFirmware.m_trial_log
        del SysFirmware.m_ack_trial_log

        async def run_it():
            try:
                async with Connected(self.td) as c:
                    await c.connect()
                    await asyncio.wait_for(c.nh.idle(), 10)
                    decl = next(d for d in c.hub.registry[c.node.client.node_id].caps if d["kind"] == "sys.firmware")
                    self.assertNotIn("trial_log", decl["methods"])
                    self.assertNotIn("ack_trial_log", decl["methods"])
                    self.assertNotIn("trial_log", c.calls)
                    self.assertEqual(c.errors, [])
            finally:
                SysFirmware.m_trial_log, SysFirmware.m_ack_trial_log = saved
        self.go(run_it())
        self.assertEqual(triallog.read_trials(self.td, "tnode"), [])

    def test_a_node_that_declares_the_methods_but_answers_not_supported_is_left_alone(self):
        def nope(prov, args):
            raise RpcError("not_supported: this node keeps no trial boot log")

        async def run_it():
            async with Connected(self.td) as c:
                with mock.patch.object(SysFirmware, "m_trial_log", nope):
                    await c.connect()
                    await asyncio.wait_for(c.nh.idle(), 10)
                self.assertEqual(c.errors, [], "not_supported is an answer, not an error")
        self.go(run_it())

    def test_nonsense_from_a_node_does_not_hurt_the_hub(self):
        for bad in ({"present": True}, {"present": True, "id": "x"}, {"present": True, "id": 0, "lines": "no"}):
            def weird(prov, args, bad=bad):
                return bad

            async def run_it():
                async with Connected(self.td) as c:
                    with mock.patch.object(SysFirmware, "m_trial_log", weird):
                        await c.connect()
                        await asyncio.wait_for(c.nh.idle(), 10)
            try:
                self.go(run_it())
            except Exception as e:  # noqa: BLE001
                self.fail("%r made the Hub fail: %s" % (bad, e))
            self.assertEqual(triallog.read_trials(self.td, "tnode"), [], bad)

    def test_the_old_way_of_an_abnormal_boot_is_untouched_when_there_is_no_trial_log(self):
        lines = ["task=ui cause=28 LoadProhibited pc=0x4200ab12 vaddr=0x00000010 reset=panic app=1a2b3c4d", "bt 0x4200ab12 0x42001234"]

        async def run_it():
            async with Connected(self.td) as c:
                c.node.crash = {"id": 7, "lines": lines, "same_image": True}
                c.node.boot_info = {"reset": "panic", "boot": 4}
                await c.connect()
                self.assertTrue(await wait_for(lambda: c.node.crash is None))
                await asyncio.wait_for(c.nh.idle(), 10)
        self.go(run_it())
        (row,) = nodehealth.read_resets(self.td, "tnode")
        self.assertEqual((row["panic"], row["panic_acked"]), (lines, True))
        self.assertNotIn("trial_key", row)


class RejectedIsTiedToTheTrialLog(unittest.TestCase):
    """推完（rebooting）之後裝置回來跑的是舊版＝被退回；被退回那個版本的試開機 log 用 key 連上（trial_keys），沒有就是空的。"""

    class Rolls(Fake):
        async def call(self, node_id, cap, method, args=None, timeout=None):
            r = await super().call(node_id, cap, method, args, timeout)
            if method == "status":
                r["rejected"] = True
            return r

    def pushed(self, td):
        data = fake_app_image(size=3000)
        fake = self.Rolls(len(data), cur="v0.2.26")
        hub, mgr, nid = setup(td, fake, data, version="v0.2.31")
        run(mgr.maybe_update(nid, NODE))
        self.assertEqual(status(td)["state"], "rebooting")
        return hub, mgr, nid, status(td)["at"]

    def test_a_trial_log_of_that_version_is_referenced_by_key_not_copied(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid, t0 = self.pushed(td)
            write_trials(Path(td), trial_row(at=t0 + 30))
            run(mgr.maybe_update(nid, NODE))
            st = status(td)
            self.assertEqual((st["state"], st["to"], st["trial_keys"], st["crash_keys"]), ("rejected", "v0.2.31", ["trial-00001267-1a2b3c4d"], []), st)
            self.assertNotIn("tail", st)
            self.assertNotIn("lines", st)

    def test_other_versions_and_older_logs_are_not_this_updates_evidence(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid, t0 = self.pushed(td)
            write_trials(Path(td), trial_row("trial-a", at=t0 - 3600), trial_row("trial-b", at=t0 + 5, version="v0.2.30"), trial_row("trial-c", at=t0 + 5, version="0.2.31"))
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["trial_keys"], ["trial-c"], "the same version written without the v still counts; an older log and another version do not")

    def test_no_trial_log_is_an_empty_list(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid, t0 = self.pushed(td)
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["trial_keys"], [])

    def test_a_log_that_is_stored_after_the_rejection_is_linked_through_the_hook(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as td:
            hub, mgr, nid, t0 = self.pushed(td)
            run(mgr.maybe_update(nid, NODE))
            self.assertEqual(status(td)["trial_keys"], [])
            write_trials(Path(td), trial_row("trial-late", at=time.time() + 10))
            for hook in hub.trial_hooks:
                hook(NODE, {})
            self.assertEqual(status(td)["trial_keys"], ["trial-late"])
            self.assertEqual(status(td)["state"], "rejected")

    def test_the_real_hub_links_the_log_the_node_keeps(self):
        td = tmpdir(self)
        (td / "firmware").mkdir(exist_ok=True)
        now = time.time()
        (td / "firmware" / "ota-status-tnode.json").write_text(json.dumps(
            {"node": "tnode", "board": EPD_BOARD, "state": "rejected", "at": now, "pushed_at": now - 30, "from": "v0.2.26", "to": "v0.2.31", "crash_keys": [], "trial_keys": []}))

        async def go():
            hub = Hub("tok")
            await hub.start()
            FirmwareManager(hub, td / "firmware", poll_s=0, state_dir=td)
            nh = nodehealth.NodeHealth(hub, td)
            n = SimNode("waveshare-esp32-s3-epaper-1.54g", "tnode", "tok")
            n.trial = trial()
            try:
                await n.connect("127.0.0.1", hub.port, wake="timer")
                self.assertTrue(await wait_for(lambda: n.trial is None))
                await asyncio.wait_for(nh.idle(), 20)
            finally:
                await n.close()
                await hub.stop()
        asyncio.run(asyncio.wait_for(go(), 40))
        (row,) = triallog.read_trials(td, "tnode")
        self.assertEqual(json.loads((td / "firmware" / "ota-status-tnode.json").read_text())["trial_keys"], [row["key"]])


class PlainWords(unittest.TestCase):
    """沒有當機紀錄、但有試開機 log：一句話根據 log 說原因，不再寫「沒有當機紀錄」就結束。"""

    def setUp(self):
        self.td = tmpdir(self)
        self.fw = self.td / "firmware"
        self.fw.mkdir()
        now = time.time()
        from tests.support_fw import publish_latest
        publish_latest(self.fw, fake_app_image(size=3000), "v0.2.31", board=EPD_BOARD)
        self.status = {"node": NODE, "board": EPD_BOARD, "state": "rejected", "at": now, "pushed_at": now - 60, "version": "v0.2.26", "from": "v0.2.26", "to": "v0.2.31",
                       "device_rejected": True, "crash_keys": [], "trial_keys": ["trial-00001267-1a2b3c4d"]}

    def write(self, st=None, rows=None):
        write_trials(self.td, *(rows if rows is not None else [trial_row(at=self.status["pushed_at"] + 30)]))
        (self.fw / ("ota-status-%s.json" % NODE)).write_text(json.dumps(st or self.status))

    def weave(self, *args):
        env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "EDGEWEAVE_LANG": "zh-TW", "HOME": str(self.td)}
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), *args], capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def test_ota_status_says_why_from_the_log_when_there_is_no_crash_record(self):
        self.write()
        code, out, err = self.weave("device", "ota", "status", "--state-dir", str(self.td))
        self.assertEqual(code, 0, out + err)
        self.assertIn("v0.2.31 開機失敗：沒有當機紀錄；試開機的 log（共 5 行）最後是「W (9210) node: cycle: cannot reach the hub (failure 2)」「E (14210) wifi: no IP address after 5 s」，"
                      "之後以「斷電後重新上電」重開機、被退回舊版", out)
        self.assertNotIn("可能是連不上主機、看門狗或斷電", out)
        self.assertIn("試開機的 log：trial-00001267-1a2b3c4d", out)

    def test_the_json_carries_the_keys_and_the_index_rows_not_a_copy_of_the_log(self):
        self.write()
        code, out, err = self.weave("--json", "device", "ota", "status", "--state-dir", str(self.td))
        ev = json.loads(out)["nodes"][0]["evidence"]
        self.assertEqual(ev["trial_keys"], ["trial-00001267-1a2b3c4d"])
        self.assertEqual(ev["trials"][0]["file"], "trials/trial-00001267-1a2b3c4d.log")
        self.assertEqual(ev["trials"][0]["reset"], "power_on")

    def test_without_either_it_still_says_what_it_may_have_been(self):
        self.write(dict(self.status, trial_keys=[]), rows=[])
        code, out, err = self.weave("device", "ota", "status", "--state-dir", str(self.td))
        self.assertIn("v0.2.31 開機失敗：沒有當機紀錄（可能是連不上主機、看門狗或斷電）", out)

    def test_a_crash_summary_is_still_the_story_when_both_exist(self):
        from cli import health
        row = {"key": "boot-12/e1", "at": time.time(), "node": NODE, "reset": "panic", "boot": 12, "version": "v0.2.26", "log": [], "crash_same_image": False,
               "panic": ["task=nimble_host cause=0 IllegalInstruction pc=0x40383871 vaddr=0x00000000 reset=panic app=1a2b3c4d", "bt 0x40383871"], "panic_source": "device"}
        nodehealth_dir = self.td / "nodes" / NODE
        nodehealth_dir.mkdir(parents=True, exist_ok=True)
        (nodehealth_dir / "resets.jsonl").write_text(json.dumps(row) + "\n")
        self.write(dict(self.status, crash_keys=["boot-12/e1"]))
        self.assertIn("nimble_host 當機", health.ota_failure(self.td, self.status | {"crash_keys": ["boot-12/e1"]})["sentence"])

    def test_the_log_may_be_gone_and_it_says_so(self):
        self.write(rows=[])
        code, out, err = self.weave("device", "ota", "status", "--state-dir", str(self.td))
        self.assertIn("v0.2.31 開機失敗：試開機的 log 已被清掉", out)

    def test_a_log_with_no_lines_and_no_known_end_is_still_a_sentence(self):
        from cli import health
        s = health.trial_cause(trial_row(tail=[], reset=None, lines=0))
        self.assertEqual(s, "試開機沒有留下任何 log 行，之後重開機、被退回舊版（結束的原因裝置不知道）")

    def test_health_shows_the_conclusion_and_the_log_of_an_abnormal_boot_that_had_no_crash_record(self):
        from cli import health
        from tests.test_timeline import Fixture, at
        from tests.test_node_health import wake
        fx = Fixture()
        self.addCleanup(fx.cleanup)
        fx.trace("09:59:00", wake(at("10:00:00"), 11) + wake(at("10:05:00"), 12, "task_wdt"))
        row = {"key": "boot-12/e9", "at": at("10:05:00"), "node": "metalio-1", "reset": "task_wdt", "boot": 12, "version": "v0.2.26", "slot": "ota_0", "log": [], "panic": [],
               "panic_source": "device", "trial_key": "trial-00001267-1a2b3c4d"}
        p = fx.dir / "nodes" / "metalio-1" / "resets.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(row) + "\n")
        triallog._write_index(fx.dir, "metalio-1", [trial_row(at=at("10:05:00"), node="metalio-1", reset="task_wdt")])
        r = health.build(fx.dir, "metalio-1", at("09:00:00"), now=at("23:59:59"))
        text = "\n".join(health.render(r))
        self.assertIn("結論：試開機沒有通過（沒有當機紀錄）：試開機的 log（共 5 行）最後是「W (9210)", text)
        self.assertIn("E (14210) wifi: no IP address after 5 s", text)
        self.assertEqual(health.as_json(r)["last_abnormal"]["trial"]["key"], "trial-00001267-1a2b3c4d")
        json.dumps(health.as_json(r))


class EndToEndWithTheRealNode(unittest.TestCase):
    """真的 node_core（Linux 版）：試開機的 log 在檔案裡（--trial-file），行程結束之後還在，像 flash。"""

    def setUp(self):
        self.td = tmpdir(self)
        build("build/fw/edgeweave-node-host")
        self.flash = self.td / "trial-flash.bin"

    def fail_trial_boot(self):
        """新映像試用（--trial-pending 1）：連不上 Hub（埠是關的），行程結束＝計畫內的重開機，沒有 panic、沒有 core dump。"""
        r = subprocess.run([str(host_binary()), "--host", "127.0.0.1", "--port", "1", "--name", "tnode", "--state-dir", str(self.td / "node-state"), "--wake", "first_boot",
                            "--token", "tok", "--trial-file", str(self.flash), "--trial-pending", "1"], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 3, r.stderr)                 # 3: it never reached the hub
        self.assertTrue(self.flash.exists())

    def rolled_back_node(self, hub, **kw):
        """退回的舊版開機（沒有 --trial-pending）接著同一塊 flash，連上 Hub。reset 是這次開機的原因＝上一次試開機的結局。"""
        return FwNode("tnode", hub.port, token="tok", reset=kw.pop("reset", "software"), boot=3, extra=("--trial-file", str(self.flash)), **kw)

    def go(self, coro):
        return asyncio.run(asyncio.wait_for(coro, 40))

    def test_a_trial_boot_that_never_reached_the_hub_leaves_its_log_and_the_hub_gets_it(self):
        self.fail_trial_boot()
        state = self.td / "hub"

        async def run_it():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            node = self.rolled_back_node(hub, reset="power_on")
            await node.start()
            try:
                await node.wait_in_pool(hub)
                self.assertTrue(await wait_for(lambda: triallog.read_trials(state, "tnode") and triallog.read_trials(state, "tnode")[0].get("acked") is True, 15))
                await asyncio.wait_for(nh.idle(), 10)
                nid = node.client.node_id
                again = await nh.rpc(nid, "sys.firmware", "trial_log", {"offset": 0})
                self.assertEqual(again, {"present": False}, "after the ack the device has nothing left")
            finally:
                await node.close()
                await hub.stop()
        self.go(run_it())
        (row,) = triallog.read_trials(state, "tnode")
        text = triallog.read_log(state, "tnode", row["key"])
        self.assertTrue(any("pending_verify=1" in l for l in text), text)
        self.assertTrue(any("cannot reach the hub" in l for l in text), text)
        self.assertEqual((row["version"], row["app"], row["reset"], row["acked"], row["omitted"]), ("host-0", "hostapp", "power_on", True, 0))

    def test_the_log_is_still_on_the_device_until_the_hub_has_it(self):
        self.fail_trial_boot()
        before = self.flash.read_bytes()
        state = self.td / "hub"

        async def run_it():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            node = self.rolled_back_node(hub)
            await node.start()
            try:
                with mock.patch.object(triallog, "_store", side_effect=OSError("disk full")):
                    await node.wait_in_pool(hub)
                    await asyncio.wait_for(nh.idle(), 10)
                    await asyncio.sleep(0.3)
                first = await nh.rpc(node.client.node_id, "sys.firmware", "trial_log", {"offset": 0})
                self.assertTrue(first["present"], "the Hub could not store it: the device keeps it")
                self.assertEqual(first["reset"], "software")
            finally:
                await node.close()
                await hub.stop()
        self.go(run_it())
        self.assertEqual(triallog.read_trials(state, "tnode"), [])
        after = self.flash.read_bytes()
        self.assertEqual(before[4096:], after[4096:], "reading clears and changes nothing in the log sectors")

    def test_an_image_marked_valid_stops_writing_and_leaves_no_evidence(self):
        """新映像試用，這次連上了 Hub（被接受＝標成有效）：log 作廢，之後 log 再多（包括行程結束時計畫內的收尾）也不寫 flash。"""
        state = self.td / "hub"
        snaps = []

        async def run_it():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            node = FwNode("tnode", hub.port, token="tok", extra=("--trial-file", str(self.flash), "--trial-pending", "1"))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                await asyncio.sleep(0.5)                              # the manifest was accepted: ota_mark_valid ran
                nid = node.client.node_id
                snaps.append(self.flash.read_bytes())
                tail0 = await nh.rpc(nid, "sys.log", "tail", {"after": -1, "epoch": 0, "lines": 40})
                for _ in range(60):                                   # an OTA that begins and is abandoned logs a line each time: several pages' worth, which a trial log would have written out
                    r = await nh.rpc(nid, "sys.firmware", "begin", {"version": "v9", "size": 4096, "sha256": "00" * 32})
                    self.assertTrue(r["ok"], r)
                    await nh.rpc(nid, "sys.firmware", "abort", {})
                tail1 = await nh.rpc(nid, "sys.log", "tail", {"after": -1, "epoch": 0, "lines": 40})
                self.assertGreater(tail1["next"], tail0["next"], "the node did log more lines")
                self.assertEqual(await nh.rpc(nid, "sys.firmware", "trial_log", {"offset": 0}), {"present": False})
                await asyncio.wait_for(nh.idle(), 10)
                snaps.append(self.flash.read_bytes())
            finally:
                await node.close()
                await hub.stop()
        self.go(run_it())
        self.assertEqual(snaps[0], snaps[1], "not one byte of the flash changed after the image was marked valid")
        self.assertEqual(triallog.read_trials(state, "tnode"), [])

    def test_a_board_without_the_trial_log_does_not_declare_it_and_the_hub_does_not_ask(self):
        state = self.td / "hub"
        asked = []

        async def run_it():
            hub = Hub("tok")
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            real = nh.triallogs.rpc

            async def rpc(*a):
                asked.append(a[2])
                return await real(*a)
            nh.triallogs.rpc = rpc
            node = FwNode("old", hub.port, token="tok")
            await node.start()
            try:
                await node.wait_in_pool(hub)
                await asyncio.sleep(0.5)
                await asyncio.wait_for(nh.idle(), 10)
                from hub import ids
                decl = next(d for d in hub.registry[ids.node_id_for("old")].caps if d["kind"] == "sys.firmware")
                self.assertNotIn("trial_log", decl["methods"])
                self.assertNotIn("ack_trial_log", decl["methods"])
            finally:
                await node.close()
                await hub.stop()
        self.go(run_it())
        self.assertEqual(asked, [])

    def test_a_board_with_the_trial_log_declares_it(self):
        async def run_it():
            hub = Hub("tok")
            await hub.start()
            node = FwNode("new", hub.port, token="tok", extra=("--trial-file", str(self.flash)))
            await node.start()
            try:
                await node.wait_in_pool(hub)
                from hub import ids
                decl = next(d for d in hub.registry[ids.node_id_for("new")].caps if d["kind"] == "sys.firmware")
                self.assertIn("trial_log", decl["methods"])
                self.assertIn("ack_trial_log", decl["methods"])
            finally:
                await node.close()
                await hub.stop()
        self.go(run_it())


class TrialRollbackWithTheRealNode(unittest.TestCase):
    """A new image on trial that never gets to the Hub is rolled back by itself (node_config.trial_min_failures / trial_min_s), by a planned restart that goes through the trial boot log. The real node_core
    (Linux build, deep mode: one round per `wake`); the restart is the `restart` event of the host build (the board's restart is where the trial log writes what is left, the Linux build does the same).
    Each of these fails on a node without the rule: the trial image stayed on trial for ever as long as it neither crashed nor restarted (v0.2.32 sat for nearly an hour)."""

    def setUp(self):
        self.td = tmpdir(self)
        build("build/fw/edgeweave-node-host")
        self.flash = self.td / "trial-flash.bin"

    def go(self, coro):
        return asyncio.run(asyncio.wait_for(coro, 60))

    def node(self, port, failures=3, seconds=0, pending=1, flash=True, **kw):
        extra = ["--trial-min-failures", str(failures), "--trial-min-s", str(seconds), "--trial-pending", str(pending)]
        if flash:
            extra += ["--trial-file", str(self.flash)]
        return FwNode("tnode", port, deep=True, token="tok", wait_ms=300, state_dir=str(self.td / "state"), extra=tuple(extra), **kw)

    @staticmethod
    async def round(n, first=False):
        """One round: the events of the node until its `cycle` line (a `restart` comes before it)."""
        if not first:
            await n.send("wake timer")
        events = []
        while True:
            line = await asyncio.wait_for(n.proc.stdout.readline(), 20)
            if not line:
                raise RuntimeError("the node ended: %s" % (await n.proc.stderr.read()).decode()[-300:])
            e = json.loads(line)
            events.append(e["event"])
            if e["event"] == "cycle":
                return events, e

    def test_the_third_failed_round_restarts_it_once_and_the_trial_log_says_why(self):
        state = self.td / "hub"

        async def run_it():
            n = self.node(1)                                   # a closed port: the Hub is not there
            await n.start()
            try:
                seen = [(await self.round(n, first=True))[0]]
                seen += [(await self.round(n))[0] for _ in range(3)]
            finally:
                await n.close()
            self.assertEqual(seen, [["cycle"], ["cycle"], ["restart", "cycle"], ["restart", "cycle"]], "from the third failed round on, every failed round asks for a restart (a device does not come back from it)")
            hub = Hub("tok")                                    # the old image is back and reaches the Hub: the log of the trial boot is read and stored
            await hub.start()
            nh = nodehealth.NodeHealth(hub, state)
            old = FwNode("tnode", hub.port, token="tok", reset="software", boot=3, extra=("--trial-file", str(self.flash)))
            await old.start()
            try:
                await old.wait_in_pool(hub)
                self.assertTrue(await wait_for(lambda: triallog.read_trials(state, "tnode") and triallog.read_trials(state, "tnode")[0].get("acked") is True, 15))
                await asyncio.wait_for(nh.idle(), 10)
            finally:
                await old.close()
                await hub.stop()
        self.go(run_it())
        (row,) = triallog.read_trials(state, "tnode")
        text = triallog.read_log(state, "tnode", row["key"])
        self.assertTrue(any("trial: 3 rounds failed to connect" in l for l in text), text)
        self.assertEqual(row["reset"], "software")

    def test_failures_alone_do_not_roll_it_back_while_the_time_has_not_come(self):
        async def run_it():
            n = self.node(1, failures=3, seconds=3600)
            await n.start()
            try:
                events = [(await self.round(n, first=True))[0]] + [(await self.round(n))[0] for _ in range(5)]
            finally:
                await n.close()
            self.assertEqual(events, [["cycle"]] * 6)
        self.go(run_it())

    def test_an_image_that_connected_in_time_is_marked_valid_and_never_rolled_back(self):
        async def run_it():
            hub = Hub("tok")
            await hub.start()
            n = self.node(hub.port)
            await n.start()
            try:
                events, first = await self.round(n, first=True)
                self.assertTrue(first["connected"], first)           # the Hub accepted it: marked valid
                await hub.stop()
                after = [(await self.round(n))[0] for _ in range(5)]
            finally:
                await n.close()
                await hub.stop()
            self.assertEqual(events, ["cycle"])
            self.assertEqual(after, [["cycle"]] * 5, "an image that is valid is never sent back by failed rounds")
        self.go(run_it())

    def test_an_image_that_is_not_on_trial_and_a_node_without_the_setting_are_left_alone(self):
        async def run_it():
            for args in ({"pending": 0}, {"failures": 0}):
                n = self.node(1, flash=False, **args)
                await n.start()
                try:
                    events = [(await self.round(n, first=True))[0]] + [(await self.round(n))[0] for _ in range(4)]
                finally:
                    await n.close()
                self.assertEqual(events, [["cycle"]] * 5, args)
        self.go(run_it())


if __name__ == "__main__":
    unittest.main()
