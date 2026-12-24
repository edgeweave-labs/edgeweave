"""host.actions 提供者（hostnode/hostactions.py）與它掛在假裝置上的樣子（docs/reference/host-actions.md）。

命令執行的測試用真的行程（/usr/bin/touch、/bin/sh、sleep，只碰 /var/tmp 的暫存目錄）；
其餘用假的 runner。不碰主機真正的設定檔（EDGEWEAVE_HOST_ACTIONS_CONFIG 在這裡指到暫存檔）。
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

import contract
from hub.client import Client, RpcError
from hostnode import hostactions as H
from tests.fake_device.node import FakeDevice
from tests.support import ROOT
from tests.support_actions import EXAMPLE_CONFIG, Env, FakeHost, example_catalog
from tests.support_async import TOKEN, asynctest

HOST = "host-services"


def run(coro, t=20):
    return asyncio.run(asyncio.wait_for(coro, t))


def cfg(*actions, **top):
    return {**top, "action": list(actions)}


def act(aid="a", label="A", **kw):
    return {"id": aid, "label": label, **kw}


def _stat_after_comm(pid):
    """The fields of /proc/<pid>/stat after the comm name, or None when the process is gone (also when it goes away between open and read)."""
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()
    except (FileNotFoundError, ProcessLookupError):
        return None


def proc_start(pid):
    """The start time of the process, or None when it is already gone: two processes never share one."""
    fields = _stat_after_comm(pid)
    return fields[19] if fields is not None and len(fields) > 19 else None


def is_dead(pid, start=None):
    """行程不存在，或已經是殭屍（被砍了、只是還沒被 init 收走）。A pid that now names another process
    (its start time differs from *start*) counts as dead: the one watched is gone and the number was reused."""
    fields = _stat_after_comm(pid)
    if fields is None:
        return True
    if start is not None and len(fields) > 19 and fields[19] != start:
        return True
    return fields[0] == "Z"


class TestsNeverTouchTheLiveHostTests(unittest.TestCase):
    """測試的預設環境（tests/__init__.py）：動作設定檔的路徑不指到主機真正的家目錄。"""

    def test_default_paths_are_not_under_the_real_home(self):
        p = H.default_config_path()
        self.assertFalse(str(p).startswith(str(Path.home())), p)
        self.assertFalse(Path(p).exists(), p)
        self.assertIsNone(H.load_config_file())


class TmpDir(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir="/var/tmp", prefix="hostactions-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)


class ConfigTests(TmpDir):
    def bad(self, raw, needle=None):
        with self.assertRaises(H.ConfigError) as cm:
            H.normalize_config(raw)
        if needle:
            self.assertIn(needle, str(cm.exception))

    def test_no_config_means_no_actions(self):
        async def go():
            c = H.Catalog(None)
            self.assertEqual((await c.list())["actions"], [])
            self.assertEqual(c.refresh_seconds, 30)
        run(go())
        p = self.tmp / "nope.toml"
        self.assertIsNone(H.load_config_file(p))
        old = os.environ.get("EDGEWEAVE_HOST_ACTIONS_CONFIG")
        os.environ["EDGEWEAVE_HOST_ACTIONS_CONFIG"] = str(p)
        try:
            self.assertEqual(H.default_config_path(), p)
            self.assertEqual(H.from_environment().build()["actions"], [])
        finally:
            if old is None:
                del os.environ["EDGEWEAVE_HOST_ACTIONS_CONFIG"]
            else:
                os.environ["EDGEWEAVE_HOST_ACTIONS_CONFIG"] = old

    def test_shipped_configs_are_valid(self):
        c = H.Catalog(H.load_config_file(ROOT / "config" / "host-actions.example.toml"))
        self.assertGreaterEqual(len(c.actions), 3)

    def test_one_bad_action_rejects_the_whole_file(self):
        good = act("good", "GOOD", run=["/usr/bin/true"])
        for broken in (act("Bad", "BAD"), act("x", "lower"), act("x", "NINECHARS"), act("x", "Ünï"),
                       act("x", "X", run="not-a-list"), act("x", "X", run=[]), act("x", "X", run=["ok", 3]),
                       act("x", "X", run=["ok", ""])):
            self.bad(cfg(good, broken))
        with self.assertRaises(H.ConfigError):
            H.Catalog(cfg(good, act("x", "X", run="nope")))       # 不會只載入好的那個

    def test_validation_rules_have_plain_messages(self):
        self.bad(cfg(act("a", "A"), act("a", "B")), "重複")
        self.bad(cfg(act("x" * 25, "A")), "id")
        self.bad(cfg(act("a", "A", typo=1)), "不認得的欄位")
        self.bad({"actoin": []}, "不認得的欄位")
        self.bad(cfg(act("a", "A", status=["x"], status_regex="(")), "正規表示式")
        self.bad(cfg(act("a", "A", status=["x"], timeout_seconds=9)), "不能超過")
        self.bad(cfg(act("a", "A", timeout_seconds=0, status=["x"])), "正數")
        self.bad(cfg(act("a", "A", status_regex="(\\d+)")), "沒有 status")
        self.bad(cfg(act("a", "A", status=["x"], status_builtin="vendor.gauge")), "二選一")
        self.bad(cfg(act("a", "A", status_builtin="rm -rf; echo")), "status_builtin")
        self.bad(cfg(act("a", "A", status=["x"], status_map=[{"match": "x"}])), "match")
        self.bad(cfg(act("a", "A", status=["x"], status_map=[{"match": "x", "text": "toolongtext"}])), "text")
        self.bad(cfg(act("a", "A", status=["x"], sub_prefix="TOOLONG")), "sub_prefix")
        self.bad(cfg(act("a", "A", confirm="yes")), "confirm")
        self.bad(cfg(refresh_seconds=0), "正數")
        with open(self.tmp / "broken.toml", "w") as f:
            f.write("[[action\nid=")
        with self.assertRaises(H.ConfigError):
            H.load_config_file(self.tmp / "broken.toml")

    def test_broken_config_keeps_the_node_up_and_says_why(self):
        c = H.Catalog.broken("壞掉了")
        self.assertEqual(c.build()["actions"], [])
        r = run(c.run("x"))
        self.assertEqual((r["ok"], r["error"]), (False, "bad_config"))


class ParseTests(unittest.TestCase):
    def parse(self, out, **kw):
        a = H.normalize_config(cfg(act("a", "A", status=["x"], **kw)))["actions"][0]
        return H.parse_status(a, out)

    def test_first_line_is_the_default(self):
        self.assertEqual(self.parse("\n  hello world, long line\nsecond"), "HELLO WO")

    def test_regex_group_prefix_suffix(self):
        self.assertEqual(self.parse("排隊中 31（根項目", status_regex="排隊中 (\\d+)", sub_prefix="Q"), "Q31")
        self.assertEqual(self.parse("n:7", status_regex="n:\\d+"), "N:7")          # 沒有 group：整段吻合
        self.assertIsNone(self.parse("nothing here", status_regex="排隊中 (\\d+)"))  # 抓不到＝讀不到

    def test_scale(self):
        self.assertEqual(self.parse("Volume: 0.45", status_regex="Volume: ([0-9.]+)", status_scale=100, sub_suffix="%"), "45%")
        self.assertEqual(self.parse("Volume: 1.00", status_regex="Volume: ([0-9.]+)", status_scale=100, sub_suffix="%"), "100%")
        self.assertIsNone(self.parse("Volume: abc", status_regex="Volume: (\\w+)", status_scale=100))

    def test_map_wins_over_regex_and_is_fixed_text(self):
        kw = dict(status_regex="Volume: ([0-9.]+)", status_scale=100, sub_suffix="%",
                  status_map=[{"match": "\\[MUTED\\]", "text": "MUTED"}])
        self.assertEqual(self.parse("Volume: 0.45 [MUTED]", **kw), "MUTED")
        self.assertEqual(self.parse("Volume: 0.45", **kw), "45%")

    def test_clean_sub_is_ascii_upper_max_eight(self):
        self.assertEqual(H.clean_sub("日本語 abc"), "ABC")
        self.assertEqual(H.clean_sub("  ok   fine  "), "OK FINE")
        self.assertEqual(H.clean_sub("0123456789"), "01234567")
        self.assertEqual(H.clean_sub("100%"), "100%")
        self.assertEqual(H.clean_sub("中文"), "")
        self.assertEqual(self.parse("   \n\n"), None)


class ExecutionTests(TmpDir):
    """真的起行程。只碰這個測試自己的暫存目錄。"""

    def catalog(self, *actions, **kw):
        return H.Catalog(cfg(*actions), **kw)

    def test_argv_is_not_parsed_by_a_shell(self):
        async def go():
            nasty = "a;b$(echo hi)`id`&|>*"            # 經 shell 的話會被拆開、展開；不經 shell 就只是一個檔名
            c = self.catalog(act("t", "T", run=["/usr/bin/touch", "%s/%s" % (self.tmp, nasty)]))
            r = await c.run("t")
            self.assertEqual(r, {"ok": True, "message": "已執行"})
            self.assertEqual([p.name for p in self.tmp.iterdir()], [nasty])      # 剛好一個檔案、名字原封不動
        run(go())

    def test_exit_code_missing_command_and_unknown_id(self):
        async def go():
            c = self.catalog(act("f", "F", run=["/bin/sh", "-c", "exit 3"]), act("m", "M", run=[str(self.tmp / "nope")]),
                             act("d", "D"))
            self.assertEqual((await c.run("f"))["message"], "結束碼 3")
            self.assertEqual((await c.run("f"))["error"], "exit_code")
            self.assertEqual((await c.run("m"))["error"], "spawn_failed")
            self.assertEqual((await c.run("d"))["error"], "not_runnable")
            self.assertEqual((await c.run("zzz"))["error"], "unknown_action")
            self.assertEqual((await c.run({"id": "f"}))["error"], "unknown_action")      # 呼叫端只能傳 id 文字
        run(go())

    def test_timeout_kills_the_whole_process_group(self):
        async def go():
            pidfile = self.tmp / "pid"
            script = "sleep 60 & echo $! > %s; wait" % pidfile        # 子行程在背景，主行程在等它
            c = self.catalog(act("slow", "SLOW", run=["/bin/sh", "-c", script], timeout_seconds=0.6))
            t0 = time.monotonic()
            r = await c.run("slow")
            self.assertLess(time.monotonic() - t0, 3)
            self.assertEqual((r["ok"], r["error"], r["message"]), (False, "timeout", "逾時 0.6 秒"))
            pid = int(pidfile.read_text())
            born = proc_start(pid)     # 之後這個編號若指到別的行程（啟動時間不同），算已經死了
            for _ in range(40):
                if is_dead(pid, born):
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(is_dead(pid, born), "逾時之後子行程還活著")
            self.assertNotIn("slow", c.running)                          # 鎖放掉了，可以再按
        run(go())

    def test_output_is_never_leaked(self):
        async def go():
            secret = "SECRET-person@example.invalid"
            noisy = ["/bin/sh", "-c", "echo %s; echo %s >&2; exit 2" % (secret, secret)]
            c = self.catalog(act("n", "N", run=noisy,
                                 status=["/bin/sh", "-c", "echo %s; echo Q5; echo %s >&2" % (secret, secret)],
                                 status_regex="Q(\\d)"))
            lst = await c.list()
            res = await c.run("n")
            blob = json.dumps(lst, ensure_ascii=False) + json.dumps(res, ensure_ascii=False)
            self.assertNotIn("SECRET", blob)
            self.assertNotIn("example", blob)
            self.assertEqual(lst["actions"][0]["sub"], "5")
            self.assertEqual(res["message"], "結束碼 2")
        run(go())

    def test_same_id_is_blocked_while_running_but_other_ids_are_not(self):
        async def go():
            c = self.catalog(act("a", "A", run=["/bin/sleep", "0.6"], timeout_seconds=5),
                             act("b", "B", run=["/bin/sleep", "0.1"]))
            first = asyncio.ensure_future(c.run("a"))
            await asyncio.sleep(0.15)
            second = await c.run("a")
            self.assertEqual((second["ok"], second["error"], second["message"]), (False, "busy", "還在執行"))
            self.assertTrue((await c.run("b"))["ok"])                    # 不同 id 不互擋
            self.assertTrue((await first)["ok"])
            self.assertTrue((await c.run("a"))["ok"])                    # 做完就能再按
        run(go())


class RunnerOutputTests(TmpDir):
    """What subprocess_runner does with stdout: a bounded text, or the bytes handed on as they arrive. Real processes."""

    PRINT = "import sys\nw = sys.stdout.buffer.write\n"

    def python(self, code):
        return [sys.executable, "-c", self.PRINT + code]

    def test_short_text_comes_back_whole(self):
        self.assertEqual(run(H.subprocess_runner(self.python("w('字'.encode() * 9)"), 10, True)), (0, "字" * 9))
        exact = self.python("w(b'x' * %d)" % H.MAX_CAPTURE)
        self.assertEqual(run(H.subprocess_runner(exact, 10, True)), (0, "x" * H.MAX_CAPTURE))      # exactly the bound is not a cut

    def test_a_cut_text_is_never_returned_as_if_it_were_whole(self):
        with self.assertRaises(H.OutputTooLong) as cm:
            run(H.subprocess_runner(self.python("w(b'x' * 300000); sys.exit(4)"), 10, True))
        self.assertEqual((cm.exception.text, cm.exception.returncode), ("x" * H.MAX_CAPTURE, 4))
        self.assertIsInstance(cm.exception, OSError)                    # callers that treat OSError as "cannot be read" stay right
        self.assertNotIn("xxx", str(cm.exception))                      # the output does not leak through the message

    def test_a_status_still_reads_only_the_first_64_kb(self):
        c = H.Catalog(cfg(act("s", "S", status=self.python("w(b'Q5\\n' + b'x' * 300000)"), status_regex="Q(\\d)", timeout_seconds=5),
                          act("f", "F", status=self.python("w(b'Q5\\n' + b'x' * 300000); sys.exit(1)"), timeout_seconds=5)))
        got = {a["id"]: a for a in run(c.list())["actions"]}
        self.assertEqual((got["s"]["ok"], got["s"].get("sub")), (True, "5"))
        self.assertFalse(got["f"]["ok"])                                # a long output does not hide the exit code

    def test_a_consumer_gets_every_byte_in_order(self):
        chunks = []
        rc, out = run(H.subprocess_runner(self.python("w(b''.join(b'%07d\\n' % i for i in range(100000))); sys.exit(3)"), 10, chunks.append))
        self.assertEqual((rc, out), (3, ""))
        self.assertEqual(b"".join(chunks), b"".join(b"%07d\n" % i for i in range(100000)))
        self.assertGreater(len(chunks), 1)
        self.assertLessEqual(max(map(len, chunks)), H.MAX_CAPTURE)

    def test_a_consumer_sees_output_before_the_command_ends(self):
        async def go():
            seen = asyncio.Event()
            task = asyncio.ensure_future(H.subprocess_runner(["/bin/sh", "-c", "echo one; exec sleep 60"], 30, lambda b: seen.set()))
            await asyncio.wait_for(seen.wait(), 5)
            self.assertFalse(task.done())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0.1)                                     # the killed command is reaped
        run(go())

    def assert_group_dies(self, code, timeout, consumer, error):
        """The command leaves a child in the background; both are gone after the runner gives up."""
        async def go():
            pidfile = self.tmp / "pid"
            script = "sleep 60 & echo $! > %s; %s" % (pidfile, code)
            t0 = time.monotonic()
            with self.assertRaises(error):
                await H.subprocess_runner(["/bin/sh", "-c", script], timeout, consumer)
            self.assertLess(time.monotonic() - t0, 5)
            pid = int(pidfile.read_text())
            born = proc_start(pid)     # 之後這個編號若指到別的行程（啟動時間不同），算已經死了
            for _ in range(40):
                if is_dead(pid, born):
                    break
                await asyncio.sleep(0.05)
            self.assertTrue(is_dead(pid, born), "the child is still alive")
        run(go())

    def test_timeout_with_a_consumer_kills_the_group(self):
        self.assert_group_dies("echo x; wait", 0.6, lambda b: None, H.ActionTimeout)

    def test_a_consumer_that_refuses_ends_the_command(self):
        def refuse(data):
            raise ValueError("not what I expected")
        self.assert_group_dies("while :; do echo xxxxxxxxxxxxxxxx; done", 30, refuse, ValueError)

    def test_the_fixture_runner_behaves_the_same(self):
        r = H.FixtureRunner({("a",): (0, "字"), ("long",): (0, "x" * 70000)})
        got = []
        self.assertEqual(run(r(["a"], 1, got.append)), (0, ""))
        self.assertEqual(b"".join(got), "字".encode())
        self.assertEqual(run(r(["a"], 1, True)), (0, "字"))
        with self.assertRaises(H.OutputTooLong):
            run(r(["long"], 1, True))
        self.assertEqual(run(r(["long"], 1, got.append)), (0, ""))
        self.assertEqual(len(b"".join(got)), 70003)


class StatusCacheTests(unittest.TestCase):
    def test_run_returns_the_status_read_after_the_action(self):
        async def go():
            host = FakeHost()
            c = example_catalog(Env(), host)
            await c.list()
            self.assertEqual([a.get("sub") for a in c.build()["actions"]], ["Q31", "45%", None])
            r = await c.run("mute")
            self.assertEqual(r, {"ok": True, "message": "已執行", "sub": "MUTED"})
            self.assertEqual(host.count("get-volume"), 2)                # run 之後又讀了一次
            self.assertEqual(c.build()["actions"][1]["sub"], "MUTED")
        run(go())

    def test_list_serves_the_cache_until_it_expires(self):
        async def go():
            runner = H.FixtureRunner({("queue",): (0, "Q 7")})
            clock = [1000.0]
            c = H.Catalog(cfg(act("f", "F", status=["queue"], status_regex="Q (\\d+)", refresh_seconds=60)),
                          runner=runner, clock=lambda: clock[0])
            for _ in range(3):
                await c.list()
            self.assertEqual(len(runner.calls), 1)
            clock[0] += 61
            await c.list()
            self.assertEqual(len(runner.calls), 2)
        run(go())

    def test_failed_status_is_not_ok_and_has_no_sub(self):
        async def go():
            host = FakeHost()
            host.fail.add("get-volume")
            c = example_catalog(Env(), host)
            mute = [a for a in (await c.list())["actions"] if a["id"] == "mute"][0]
            self.assertEqual((mute["ok"], "sub" in mute), (False, False))
            self.assertTrue(mute["runnable"])
        run(go())

    def test_list_does_not_wait_longer_than_wait_seconds(self):
        async def go():
            runner = H.FixtureRunner({("slow",): (0, "Q 9")}, delay=0.8)
            c = H.Catalog(cfg(act("s", "S", status=["slow"], status_regex="Q (\\d)", timeout_seconds=5),
                              wait_seconds=0.1), runner=runner)
            t0 = time.monotonic()
            first = await c.list()
            self.assertLess(time.monotonic() - t0, 0.6)                  # 沒有等滿 0.8 秒
            self.assertEqual((first["actions"][0]["ok"], "sub" in first["actions"][0]), (False, False))
            await asyncio.sleep(0.9)                                     # 背景讀完了
            second = await c.list()
            self.assertEqual(second["actions"][0]["sub"], "9")
            self.assertEqual(len(runner.calls), 1)
            await c.close()
        run(go())

    def test_builtin_status_source(self):
        async def go():
            async def gauge():
                return "35%"
            c = H.Catalog(cfg(act("u", "U", status_builtin="vendor.gauge")), builtins={"vendor.gauge": gauge})
            self.assertEqual((await c.list())["actions"][0]["sub"], "35%")
            nobody = H.Catalog(cfg(act("u", "U", status_builtin="vendor.gauge")))     # 沒有人提供內建來源
            self.assertEqual((await nobody.list())["actions"][0]["ok"], False)
        run(go())

    def test_sandbox_catalog_never_touches_the_host(self):
        async def go():
            c = H.sandbox_catalog()
            lst = await c.list()
            self.assertEqual([a["label"] for a in lst["actions"]], ["QUEUE", "MUTE"])
            self.assertTrue((await c.run("mute"))["ok"])
            self.assertTrue(all(argv[0].startswith("demo-") for argv, _ in c._runner.calls))      # 只有假命令
        run(go())


class HubRestartTests(unittest.TestCase):
    """範例設定裡的 hub-restart：要確認、命令是「兩秒後才重啟」的計時器（先把回覆送出去），不碰真的 Hub。"""

    def catalog(self, runner):
        return H.Catalog(H.load_config_file(EXAMPLE_CONFIG), runner=runner)

    def action(self, lst):
        return next(a for a in lst["actions"] if a["id"] == "hub-restart")

    def test_listed_with_confirm_and_absolute_argv(self):
        async def go():
            runner = H.FixtureRunner()
            c = self.catalog(runner)
            a = self.action(await c.list())
            self.assertEqual((a["label"], a["zh"], a["runnable"], a["confirm"], a["ok"]), ("HUB RST", "重啟 Hub", True, True, True))
            self.assertNotIn("sub", a)
            self.assertFalse([1 for argv, _ in runner.calls if "systemd-run" in argv[0] or "restart" in argv])     # 列出只讀狀態，不會執行 hub-restart
        run(go())
        # 其他動作都不要求確認：只有會中斷服務的這個要
        acts = H.normalize_config(H.load_config_file(EXAMPLE_CONFIG))["actions"]
        self.assertEqual([a["id"] for a in acts if a["confirm"]], ["hub-restart"])

    def test_run_argv_and_immediate_reply(self):
        async def go():
            runner = H.FixtureRunner()
            c = self.catalog(runner)
            t0 = time.monotonic()
            r = await c.run("hub-restart")
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertEqual(r, {"ok": True, "message": "已執行"})
            self.assertEqual(runner.calls, [(["/usr/bin/systemd-run", "--user", "--on-active=2", "/usr/bin/systemctl", "--user",
                                              "restart", "edgeweave-hub"], False)])
        run(go())

    def test_failure_is_reported_not_swallowed(self):
        async def go():
            argv = H.normalize_config(H.load_config_file(EXAMPLE_CONFIG))["actions"][-1]["run"]
            for reply, error in (((1, ""), "exit_code"), ("spawn_failed", "spawn_failed")):
                c = self.catalog(H.FixtureRunner({tuple(argv): reply}))
                r = await c.run("hub-restart")
                self.assertEqual((r["ok"], r["error"]), (False, error))
        run(go())


class OnTheFakeDeviceTests(unittest.TestCase):
    """提供者掛在假裝置上：list／run 經過真的 TCP＋BorrowLink＋Hub 的 RPC。"""

    async def setup(self, env, catalog, **hub_kw):
        n = FakeDevice(HOST, "host", TOKEN, host_actions=catalog)
        await n.connect("127.0.0.1", env.hub.port)
        env.clients.append(n.client)
        t = Client("tool", "tool", [], TOKEN)
        await t.connect("127.0.0.1", env.hub.port)
        env.clients.append(t)
        await t.watch_directory()
        return n, t

    @asynctest
    async def test_list_and_run_over_rpc(self, env):
        host = FakeHost()
        catalog = example_catalog(Env(), host, without=())
        n, t = await self.setup(env, catalog)
        node = env.hub.directory.nodes[n.client.node_id]
        cap = next(c for c in node["caps"] if c["kind"] == "host.actions")
        self.assertEqual((cap["id"], cap["spec"]), ("actions", {"refresh_seconds": 30}))
        self.assertEqual(sorted(cap["methods"]), ["list", "run"])
        c = contract.load()
        self.assertEqual(c["capabilities"]["host.actions"]["permission"], "control")
        lst = await t.rpc(n.client.node_id, "actions", "list", {})
        self.assertEqual([a["id"] for a in lst["actions"]], ["queue", "mute", "gauge", "hub-restart"])
        self.assertEqual([a["label"] for a in lst["actions"]], ["QUEUE", "MUTE", "GAUGE", "HUB RST"])
        self.assertEqual([a["runnable"] for a in lst["actions"]], [False, True, False, True])
        self.assertEqual(lst["actions"][0]["sub"], "Q31")
        self.assertEqual(lst["actions"][0]["zh"], "排隊")
        self.assertIsInstance(lst["now"], int)
        r = await t.rpc(n.client.node_id, "actions", "run", {"id": "mute"})
        self.assertEqual(r, {"ok": True, "message": "已執行", "sub": "MUTED"})
        self.assertTrue(host.muted)
        r = await t.rpc(n.client.node_id, "actions", "run", {"id": "queue"})
        self.assertEqual((r["ok"], r["error"]), (False, "not_runnable"))
        # 呼叫端只能傳 id：多餘的參數（想塞指令）被契約檢查擋下，不會到達提供者
        with self.assertRaises(RpcError):
            await t.rpc(n.client.node_id, "actions", "run", {"id": "mute", "argv": ["/bin/true"]})

    @asynctest
    async def test_no_config_and_broken_config(self, env):
        n, t = await self.setup(env, H.Catalog(None))
        self.assertEqual((await t.rpc(n.client.node_id, "actions", "list", {}))["actions"], [])
        r = await t.rpc(n.client.node_id, "actions", "run", {"id": "mute"})
        self.assertEqual((r["ok"], r["error"]), (False, "unknown_action"))
        n2 = FakeDevice(HOST, "host2", TOKEN, host_actions=H.Catalog.broken("壞掉了"))
        await n2.connect("127.0.0.1", env.hub.port)
        env.clients.append(n2.client)
        with self.assertRaises(RpcError) as cm:
            await t.rpc(n2.client.node_id, "actions", "list", {})
        self.assertIn("bad_config", str(cm.exception))

    @asynctest
    async def test_control_permission_gates_it(self, env):
        env.hub.policy.set("control", "deny")
        host = FakeHost()
        n, t = await self.setup(env, example_catalog(Env(), host))
        with self.assertRaises(RpcError) as cm:
            await t.rpc(n.client.node_id, "actions", "run", {"id": "mute"})
        self.assertIn("permission_denied", str(cm.exception))
        self.assertFalse(host.muted)


if __name__ == "__main__":
    unittest.main()
