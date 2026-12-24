"""一個名字、一個 Hub：所有 weave app、deploy 指令用同一個找 App 的方法，所有指令用同一個找 Hub 的方法。

- 同一個 App 名稱在 run、test、deploy 結果一致（plugins/sources.resolve_app 和 Hub 的 Deployer._repo 走同一份來源、同一個順序）；原本寫路徑的照用。
- 照 README 開 Hub 後，pool、ui 不用再指定檔案：cli/hubfile.resolve 只有一個找法（指定的檔案一定用它；否則 Live Hub，沒有才用前景預設）。
- 載入失敗（沒有這個 App、app.toml 讀不了）2 秒內以非 0 結束；缺能力要說缺哪一個。"""
import asyncio
import json
import os
from contextlib import contextmanager
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import plugins
from cli import hubfile
from hub.deploy import Deployer
from plugins import sources
from tests.support import ROOT

WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]


def sh(*args, timeout=60, env=None):
    env = {**(os.environ if env is None else env), "EDGEWEAVE_LANG": "en"}
    return subprocess.run(WEAVE + list(args), capture_output=True, text=True, timeout=timeout, cwd=ROOT, env=env)


def write_app(d, app_id="myapp", bad_toml=False, no_main=False):
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    (d / "app.toml").write_text("not toml [[[" if bad_toml else 'id = "%s"\n' % app_id, encoding="utf-8")
    if not no_main:
        (d / "main.lua").write_text("-- hello\n", encoding="utf-8")
    return d


class ResolveAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-1n1h-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(plugins.configure)
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        plugins.configure(workspace=self.ws)

    def test_workspace_shadows_the_examples(self):
        write_app(self.ws / "comfort")
        self.assertEqual(sources.resolve_app("comfort"), self.ws / "comfort")

    def test_an_example_is_found_without_a_workspace_copy(self):
        self.assertEqual(sources.resolve_app("comfort"), sources.examples_source().dir / "comfort")

    def test_an_explicit_path_is_used_as_is(self):
        d = write_app(self.tmp / "elsewhere" / "mine")
        self.assertEqual(sources.resolve_app(str(d)), d.resolve())

    def test_unknown_name_is_none(self):
        self.assertIsNone(sources.resolve_app("no-such-app-anywhere"))

    def test_run_test_deploy_agree(self):
        """CLI（run/test/pack）和 Hub（deploy）用同一份來源：同一個名字找到同一個資料夾；都沒有時兩邊都說沒有。"""
        write_app(self.ws / "comfort")
        deploy_sources = Deployer.__new__(Deployer)  # _repo 只用 .sources，不用 Hub
        deploy_sources.sources = sources.app_sources()
        for name in ("comfort", "hello"):
            if name == "hello" and not (self.ws / "hello").exists():
                write_app(self.ws / "hello")
            s, d = sources.find_app(name)
            loc = Deployer._repo(deploy_sources, name)
            self.assertIsNotNone(s, name)
            self.assertEqual(d, Path(loc.dir), name)
            self.assertEqual(loc.app, name)
        self.assertIsNone(sources.resolve_app("no-such-app-anywhere"))
        missing = Deployer._repo(deploy_sources, "no-such-app-anywhere")
        self.assertFalse((Path(missing.dir) / "app.toml").is_file())


class HubFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-1n1h-hub-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def ns(self, **kw):
        return types.SimpleNamespace(**{"hub_file": None, "state_dir": None, **kw})

    def test_a_named_hub_is_never_replaced(self):
        live = self.tmp / "state" / "hub.json"
        live.parent.mkdir(parents=True)
        live.write_text("{}")
        with mock.patch.dict(os.environ, {"EDGEWEAVE_STATE_DIR": str(live.parent)}):
            self.assertEqual(hubfile.resolve(self.ns(hub_file="/x/hub.json")), "/x/hub.json")

    def test_an_environment_named_hub_counts_as_named(self):
        with mock.patch.dict(os.environ, {"WEAVE_HUB_FILE": "/y/hub.json"}):
            self.assertEqual(hubfile.resolve(self.ns()), "/y/hub.json")
            self.assertTrue(hubfile.named(self.ns()))
        self.assertIsNone(hubfile.named(self.ns()))

    def test_live_hub_of_a_named_state_dir_wins_over_the_default(self):
        d = self.tmp / "sd"
        self.assertEqual(hubfile.resolve(self.ns(state_dir=str(d))), str(d / "hub.json"))

    def test_an_explicit_state_dir_wins_over_the_environment_named_hub(self):
        d = self.tmp / "explicit-sd"
        with mock.patch.dict(os.environ, {"WEAVE_HUB_FILE": "/y/hub.json"}):
            got = hubfile.resolve(self.ns(state_dir=str(d)))
            self.assertEqual(got, str(d / "hub.json"))
            self.assertFalse(got.named)         # 明寫的狀態資料夾：跟著找，不是被指名

    def test_live_hub_wins_when_it_is_there(self):
        d = self.tmp / "env-state"
        (d / "hub.json").parent.mkdir(parents=True)
        (d / "hub.json").write_text("{}")
        with mock.patch.dict(os.environ, {"EDGEWEAVE_STATE_DIR": str(d)}):
            self.assertEqual(hubfile.resolve(self.ns()), str(d / "hub.json"))

    def test_default_when_no_live_hub(self):
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch("hub.deploystate.default_state_dir", return_value=self.tmp / "nostate"):
            os.environ.pop("EDGEWEAVE_STATE_DIR", None)
            self.assertEqual(hubfile.resolve(self.ns()), str(hubfile.DEFAULT))

    def test_device_verbs_without_a_hub_file_use_the_same_rule(self):
        d = self.tmp / "dev-state"
        (d / "hub.json").parent.mkdir(parents=True)
        (d / "hub.json").write_text("{}")
        with mock.patch.dict(os.environ, {"EDGEWEAVE_STATE_DIR": str(d)}):
            self.assertEqual(hubfile.resolve(types.SimpleNamespace(hub_file=None, state_dir=None)), str(d / "hub.json"))

    def test_ble_bridge_without_a_hub_file_uses_the_same_rule(self):
        """ble-bridge 不指名：跟大家走同一套找法（正式 Hub 的檔），而不是只找預設位置。"""
        from cli import main as cli_main
        from link import ble_bridge
        d = self.tmp / "ble-state"
        (d / "hub.json").parent.mkdir(parents=True)
        (d / "hub.json").write_text("{}")
        seen = {}

        def fake_main(argv):
            seen["argv"] = argv
            return 0

        def ns(**kw):
            return types.SimpleNamespace(**{"device": "AA:BB:CC:DD:EE:01", "scan_seconds": 1, "forever": False,
                                            "hub_addr": None, "write_mode": "request",
                                            "hub_file": None, "state_dir": None, **kw})
        with mock.patch.dict(os.environ, {"EDGEWEAVE_STATE_DIR": str(d)}), \
                mock.patch.object(ble_bridge, "main", fake_main):
            self.assertEqual(cli_main.cmd_ble_bridge(ns()), 0)
            i = seen["argv"].index("--hub-file")
            self.assertEqual(seen["argv"][i + 1], str(d / "hub.json"))
            self.assertEqual(cli_main.cmd_ble_bridge(ns(hub_file="/z/hub.json")), 0)
            i = seen["argv"].index("--hub-file")
            self.assertEqual(seen["argv"][i + 1], "/z/hub.json")


class AppRunFailsFastTests(unittest.TestCase):
    def test_unknown_app_exits_nonzero_fast(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            env = {**os.environ, "EDGEWEAVE_WORKSPACE": str(Path(d) / "ws")}
            t0 = time.monotonic()
            r = sh("app", "run", "no-such-app-anywhere", timeout=30, env=env)
            dt = time.monotonic() - t0
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no-such-app-anywhere", r.stdout + r.stderr)
        self.assertLess(dt, 2.0, "載入失敗要在 2 秒內結束，不要掛著等")

    def test_broken_app_exits_nonzero_fast(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            write_app(Path(d) / "ws" / "broken", bad_toml=True)
            env = {**os.environ, "EDGEWEAVE_WORKSPACE": str(Path(d) / "ws")}
            t0 = time.monotonic()
            r = sh("app", "run", "broken", timeout=30, env=env)
            dt = time.monotonic() - t0
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(dt, 2.0, "載入失敗要在 2 秒內結束，不要掛著等")

    def test_run_and_test_agree_on_a_missing_name(self):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            env = {**os.environ, "EDGEWEAVE_WORKSPACE": str(Path(d) / "ws")}
            run = sh("app", "run", "no-such-app-anywhere", timeout=30, env=env)
            test = sh("app", "test", "no-such-app-anywhere", timeout=30, env=env)
        self.assertNotEqual(run.returncode, 0)
        self.assertNotEqual(test.returncode, 0)
        self.assertIn("no-such-app-anywhere", run.stdout + run.stderr)
        self.assertIn("no-such-app-anywhere", test.stdout + test.stderr)


class MissingCapsTests(unittest.TestCase):
    def test_missing_required_capabilities_are_named(self):
        from cli.main import missing_needs

        class Dir:
            def query(self, kind, where):
                return []

        hub = types.SimpleNamespace(directory=Dir())
        spec = {"needs": {"screen": {"kind": "display.scene", "count": "one", "optional": False, "where": {}},
                          "photo": {"kind": "media.photo", "count": "one", "optional": True, "where": {}}}}
        missing = missing_needs(hub, spec)
        self.assertEqual([m[0] for m in missing], ["screen"])


DEAD_PID = 99999999            # 必不存在的行程編號：寫進檔就是舊檔


@contextmanager
def isolated_state_dir():
    """Drop the harness's EDGEWEAVE_STATE_DIR: the cells below mean "no state dir named"."""
    with mock.patch.dict(os.environ):
        os.environ.pop("EDGEWEAVE_STATE_DIR", None)
        yield


class HubFileMatrixTests(unittest.TestCase):
    """指名方式 × 正式 Hub × 前景 Hub × 工作台自己的 Hub：選哪一個、連不連得上、錯誤訊息說什麼。

    正式、前景、工作台自己的都是真的 Hub（in-process，活著就在聽）。每一格都斷言三件事：
    resolve 回哪一個檔、read 過不過、錯誤訊息裡有沒有該有的白話（路徑、
    該下的指令、只用這一個檔的保證）。工作台自己的 Hub（hub.json.ui）永遠不會被自動選中：
    正式活著就連正式並說一聲，正式倒了就報正式的檔（旁邊的工作台 Hub 只在訊息裡指名，不連）。
    訊息斷言只用中英都有的記號（路徑、WEAVE_HUB_FILE、--production、bin/weave hub、ps -p）。
    """
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-1n1h-matrix-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_d = self.tmp / "state"
        self.state_d.mkdir()
        self.prod_file = self.state_d / "hub.json"
        self.ui_file = self.state_d / "hub.json.ui"
        self.fore_file = self.tmp / "fore.json"
        self.named_file = self.tmp / "named.json"

    def _write(self, path, port, token, pid, mode=None):
        info = {"host": "127.0.0.1", "port": port, "token": token, "pid": pid}
        if mode:
            info["mode"] = mode
        Path(path).write_text(json.dumps(info), encoding="utf-8")

    def test_matrix(self):
        import secrets
        from hub.hub import Hub
        from hub.trace import Trace

        async def started():
            hubs = []
            for name in ("prod", "fore", "ui"):
                trace = Trace(str(self.tmp / ("%s-trace.jsonl" % name)))
                hub = Hub(secrets.token_hex(16), trace=trace)
                await hub.start()
                hubs.append((hub, trace))
            return hubs

        async def stopped(hubs):
            for hub, trace in hubs:
                await hub.stop()
                trace.close()

        hubs = asyncio.run(started())
        try:
            (prod_hub, _), (fore_hub, _), (ui_hub, _) = hubs
            self._run_matrix(prod_hub, fore_hub, ui_hub)
        finally:
            asyncio.run(stopped(hubs))

    def _run_matrix(self, prod_hub, fore_hub, ui_hub):
        prod_port, fore_port, ui_port = prod_hub.port, fore_hub.port, ui_hub.port
        with isolated_state_dir(), \
                mock.patch("hub.deploystate.default_state_dir", return_value=self.state_d), \
                mock.patch.object(hubfile, "DEFAULT", self.fore_file):
            for specified in ("flag", "env", "none"):
                for pstate in ("live", "dead", "missing"):
                    for fstate in ("live", "dead", "missing"):
                        for ustate in ("live", "dead", "missing"):
                            with self.subTest(specified=specified, prod=pstate, fore=fstate, ui=ustate):
                                self._one_cell(specified, pstate, fstate, ustate, prod_port, fore_port, ui_port)

    def _one_cell(self, specified, pstate, fstate, ustate, prod_port, fore_port, ui_port):
        for path, port, mode, state in ((self.prod_file, prod_port, "production", pstate),
                                        (self.fore_file, fore_port, None, fstate),
                                        (self.ui_file, ui_port, "ui", ustate)):
            if state == "missing":
                path.unlink(missing_ok=True)
            else:
                self._write(path, port, "token-%s" % port, os.getpid() if state == "live" else DEAD_PID, mode)
        # 指名的檔一直是活的（連的是它），權限格另外測它倒掉的情況
        self._write(self.named_file, fore_port, "token-narrow", os.getpid())
        env = {}
        flag = self.named_file if specified == "flag" else None
        if specified == "env":
            env["WEAVE_HUB_FILE"] = str(self.named_file)
        a = types.SimpleNamespace(hub_file=str(flag) if flag else None, state_dir=None)
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("WEAVE_HUB_FILE", None) if specified != "env" else None
            got = hubfile.resolve(a)
            if specified == "none":
                if pstate == "live":
                    self.assertEqual(got, str(self.prod_file))
                    self.assertEqual(hubfile.read(got)["port"], prod_port)
                    note = hubfile.choice_note(a)
                    if ustate == "live":
                        # 工作台自己的 Hub 也有在跑：說清楚連的是正式，不是它
                        self.assertIsNotNone(note)
                        self.assertIn(str(self.prod_file), note)
                        self.assertIn(str(self.ui_file), note)
                    if fstate == "live":
                        self.assertIsNotNone(note)
                        self.assertIn(str(self.prod_file), note)
                        self.assertIn(str(self.fore_file), note)
                    if fstate != "live" and ustate != "live":
                        self.assertIsNone(note)
                elif fstate == "live":
                    self.assertEqual(got, str(self.fore_file))
                    self.assertEqual(hubfile.read(got)["port"], fore_port)
                    self.assertIsNone(hubfile.choice_note(a))
                elif pstate == "missing":
                    # 正式檔連沒有：看前景那一個（死檔就報死檔，不報不存在的正式檔）
                    self.assertEqual(got, str(self.fore_file))
                    with self.assertRaises(hubfile.NoHub) as cm:
                        hubfile.read(got)
                    self.assertIn(str(self.fore_file), str(cm.exception))
                else:
                    # 正式檔留著但不是活的：報那個檔，說怎麼救回來，不報前景的；
                    # 旁邊的工作台 Hub 還活著就指名它（不連過去）
                    self.assertEqual(got, str(self.prod_file))
                    with self.assertRaises(hubfile.NoHub) as cm:
                        hubfile.read(got)
                    msg = str(cm.exception)
                    self.assertIn(str(self.prod_file), msg)
                    if pstate == "dead":
                        self.assertIn("--production", msg)
                    if ustate == "live":
                        self.assertIn(str(self.ui_file), msg)
                    else:
                        self.assertNotIn("hub.json.ui", msg)
            else:
                self.assertEqual(got, str(self.named_file))
                self.assertTrue(getattr(got, "named", False))
                self.assertEqual(hubfile.read(got)["port"], fore_port)
                self.assertIsNone(hubfile.choice_note(a))

    def test_named_dead_or_missing_never_falls_back(self):
        """指名的檔倒了（正式 Hub 還活著）：報錯，不改連正式 Hub。"""
        from hub.hub import Hub
        from hub.trace import Trace

        async def go():
            trace = Trace(str(self.tmp / "prod-trace.jsonl"))
            hub = Hub("prod-owner-token", trace=trace)
            await hub.start()
            try:
                self._write(self.prod_file, hub.port, "prod-owner-token", os.getpid(), "production")
                with mock.patch("hub.deploystate.default_state_dir", return_value=self.state_d), \
                        mock.patch.object(hubfile, "DEFAULT", self.tmp / "no-fore.json"), \
                        mock.patch.dict(os.environ, {"WEAVE_HUB_FILE": str(self.named_file)}):
                    a = types.SimpleNamespace(hub_file=None, state_dir=None)
                    for state in ("dead", "missing"):
                        with self.subTest(named=state):
                            if state == "missing":
                                self.named_file.unlink(missing_ok=True)
                            else:
                                self._write(self.named_file, 1, "narrow", DEAD_PID)
                            self.assertEqual(hubfile.resolve(a), str(self.named_file))
                            with self.assertRaises(hubfile.NoHub) as cm:
                                hubfile.read(hubfile.resolve(a))
                            msg = str(cm.exception)
                            self.assertIn(str(self.named_file), msg)
                            self.assertIn("WEAVE_HUB_FILE", msg)     # 只用這一個檔的保證
                            self.assertNotIn("prod-owner-token", msg)
            finally:
                await hub.stop()
                trace.close()

        asyncio.run(go())

    def test_dead_files_speak_plainly(self):
        """空檔、壞檔、行程編號被別人用掉：不噴 Python 錯誤，說白話。"""
        import socket as _socket
        s = _socket.socket()
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
        s.close()                                                     # 一定沒人在聽的埠
        with isolated_state_dir(), \
                mock.patch("hub.deploystate.default_state_dir", return_value=self.state_d), \
                mock.patch.object(hubfile, "DEFAULT", self.tmp / "no-fore.json"):
            a = types.SimpleNamespace(hub_file=None, state_dir=None)
            self.prod_file.write_text("", encoding="utf-8")
            with self.assertRaises(hubfile.NoHub) as cm:
                hubfile.read(hubfile.resolve(a))
            self.assertIn(str(self.prod_file), str(cm.exception))
            self.prod_file.write_text("not json {{", encoding="utf-8")
            with self.assertRaises(hubfile.NoHub) as cm:
                hubfile.read(hubfile.resolve(a))
            self.assertIn(str(self.prod_file), str(cm.exception))
            self._write(self.prod_file, closed_port, "t", os.getpid())   # 行程活著（就是自己），埠沒人聽
            with self.assertRaises(hubfile.NoHub) as cm:
                hubfile.read(hubfile.resolve(a))
            msg = str(cm.exception)
            self.assertIn(str(os.getpid()), msg)
            self.assertIn("ps -p", msg)

    def test_pool_with_a_dead_or_empty_file_says_it_plainly(self):
        """`weave pool` 拿著舊檔或空檔：結束碼 1、白話，不噴 Python 錯誤。"""
        import socket as _socket
        s = _socket.socket()
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
        s.close()                                                     # 一定沒人在聽的埠
        dead = self.tmp / "dead-pool.json"
        (self.tmp / "empty-pool.json").write_text("", encoding="utf-8")
        dead.write_text(json.dumps({"host": "127.0.0.1", "port": closed_port, "token": "t", "pid": os.getpid()}),
                        encoding="utf-8")                            # 行程活著（就是自己），埠沒人聽
        for path in (dead, self.tmp / "empty-pool.json"):
            with self.subTest(path=path.name):
                r = sh("pool", "--hub-file", str(path))
                self.assertEqual(r.returncode, 1)
                self.assertNotIn("Traceback", r.stderr)
                self.assertIn(str(path), r.stderr)

    def test_pool_with_a_port_used_by_another_program_says_it_plainly(self):
        """舊檔的行程編號和埠被別的程式佔用（會回應但不是 Hub）：結束碼 1、白話，不噴 Python 錯誤。"""
        import socket as _socket
        import threading
        srv = _socket.socket()
        srv.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        port = srv.getsockname()[1]
        stop = threading.Event()
        srv.settimeout(0.5)

        def serve():
            while not stop.is_set():
                try:
                    c, _ = srv.accept()
                except _socket.timeout:
                    continue
                try:
                    c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                except OSError:
                    pass
                finally:
                    c.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        occupied = self.tmp / "occupied-pool.json"
        occupied.write_text(json.dumps({"host": "127.0.0.1", "port": port, "token": "t", "pid": os.getpid()}),
                            encoding="utf-8")
        try:
            r = sh("pool", "--hub-file", str(occupied))
        finally:
            stop.set()
            t.join()
            srv.close()
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn(str(port), r.stderr)
        self.assertIn(str(occupied), r.stderr)

    def test_a_hub_that_refuses_the_token_says_it_refused(self):
        """真的 Hub 拒絕舊權杖（重開換了新權杖）：結束碼 1，說「不接受這個權杖、權杖已送出」，不說「不是 Hub、沒送出」。"""
        from hub.hub import Hub
        from hub.trace import Trace

        async def go():
            trace = Trace(str(self.tmp / "ref-trace.jsonl"))
            hub = Hub("real-token", trace=trace)
            await hub.start()
            try:
                stale = self.tmp / "stale.json"
                stale.write_text(json.dumps({"host": "127.0.0.1", "port": hub.port, "token": "old-token",
                                             "pid": os.getpid()}), encoding="utf-8")
                # 子行程放 executor 跑：Hub 才能在它連線時回應（主執行緒阻塞的話 Hub 餓死，測到的是逾時不是拒絕）
                return await asyncio.get_running_loop().run_in_executor(
                    None, lambda: sh("pool", "--hub-file", str(stale)))
            finally:
                await hub.stop()
                trace.close()

        r = asyncio.run(go())
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("did not accept this token", r.stderr)
        self.assertIn("already sent", r.stderr)
        self.assertNotIn("not a Hub", r.stderr)
        self.assertIn(str(self.tmp / "stale.json"), r.stderr)

    def test_two_live_hubs_says_which_one(self):
        """兩個都活著：連正式那一個，而且說清楚。"""
        from hub.hub import Hub
        from hub.trace import Trace

        async def go():
            hubs = []
            for name in ("prod", "fore"):
                trace = Trace(str(self.tmp / ("%s-trace.jsonl" % name)))
                hub = Hub("token-%s" % name, trace=trace)
                await hub.start()
                hubs.append((hub, trace))
            try:
                self._write(self.prod_file, hubs[0][0].port, "token-prod", os.getpid(), "production")
                self._write(self.fore_file, hubs[1][0].port, "token-fore", os.getpid())
                with isolated_state_dir(), \
                        mock.patch("hub.deploystate.default_state_dir", return_value=self.state_d), \
                        mock.patch.object(hubfile, "DEFAULT", self.fore_file):
                    a = types.SimpleNamespace(hub_file=None, state_dir=None)
                    self.assertEqual(hubfile.resolve(a), str(self.prod_file))
                    note = hubfile.choice_note(a)
                    self.assertIn(str(self.prod_file), note)
                    self.assertIn(str(self.fore_file), note)
                    b = types.SimpleNamespace(hub_file=str(self.fore_file), state_dir=None)
                    self.assertIsNone(hubfile.choice_note(b))
            finally:
                for hub, trace in hubs:
                    await hub.stop()
                    trace.close()

        asyncio.run(go())


class SpecifiedHubE2ETests(unittest.TestCase):
    """拿真正的 bin/weave 跑：WEAVE_HUB_FILE 指名的窄 Hub 活著就連它，倒了就報錯。

    正式 Hub 全程活著（production 模式，權杖是擁有者等級）：舊程式在這裡會
    靜靜改連正式 Hub，新程式絕不這麼做。窄 Hub 和正式 Hub 都是測試程序裡
    真的 Hub（在聽），CLI 是子程序。
    """
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-1n1h-e2e-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_d = self.tmp / "state"
        self.state_d.mkdir()
        self.prod_file = self.state_d / "hub.json"
        self.narrow_file = self.tmp / "narrow.json"

    def _pool(self, env_extra):
        env = {**os.environ, "EDGEWEAVE_LANG": "en",
               "EDGEWEAVE_STATE_DIR": str(self.state_d),
               "EDGEWEAVE_WORKSPACE": str(self.tmp / "ws"),
               "EDGEWEAVE_CONFIG": str(self.tmp / "edgeweave.toml"),
               "EDGEWEAVE_PLUGINS": "", **env_extra}
        return subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), "pool"],
                              capture_output=True, text=True, timeout=60, cwd=ROOT, env=env)

    def test_agent_env_uses_only_the_narrow_hub(self):
        import secrets
        from hub.hub import Hub
        from hub.trace import Trace
        owner_token = "owner-" + secrets.token_hex(8)

        async def go():
            prod_trace = Trace(str(self.tmp / "prod-trace.jsonl"))
            narrow_trace = Trace(str(self.tmp / "narrow-trace.jsonl"))
            narrow_token = "narrow-" + secrets.token_hex(8)
            prod = Hub(owner_token, trace=prod_trace)
            narrow = Hub(narrow_token, trace=narrow_trace)
            await prod.start()
            await narrow.start()
            try:
                hubfile.write({"host": "127.0.0.1", "port": prod.port, "token": owner_token,
                               "pid": os.getpid(), "mode": "production"}, self.prod_file)
                hubfile.write({"host": "127.0.0.1", "port": narrow.port, "token": narrow_token,
                               "pid": os.getpid()}, self.narrow_file)
                agent_env = {"WEAVE_HUB_FILE": str(self.narrow_file)}     # 代理程式只拿到這四個變數
                r = await asyncio.get_running_loop().run_in_executor(None, self._pool, agent_env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertNotIn(owner_token, r.stdout + r.stderr)
                await narrow.stop()                                      # 窄 Hub 倒了：檔還在，行程沒了
                r = await asyncio.get_running_loop().run_in_executor(None, self._pool, agent_env)
                self.assertNotEqual(r.returncode, 0)
                out = r.stdout + r.stderr
                self.assertIn(str(self.narrow_file), out)                # 報的是窄檔
                self.assertIn("WEAVE_HUB_FILE", out)                     # 保證只用它
                self.assertNotIn(owner_token, out)                       # 沒拿到擁有者權杖
            finally:
                try:
                    await narrow.stop()
                except Exception:                                        # noqa: BLE001 - 已經停了也沒關係
                    pass
                await prod.stop()
                prod_trace.close()
                narrow_trace.close()

        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
