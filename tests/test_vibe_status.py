"""vibe 處理狀態：每一句話是第幾輪、排隊前面還有幾輪；CLI 看到的和工作台是同一份檔案。"""
import asyncio
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from tests.support_vibe import VibeEnv, app_toml, lua_ok
from vibe import status as status_mod
from vibe.store import Store


def run(coro_fn):
    def wrapper(self):
        async def go():
            async with VibeEnv(self, **getattr(self, "limits", {})) as env:
                await asyncio.wait_for(coro_fn(self, env), 120)
        asyncio.run(go())
    wrapper.__name__ = coro_fn.__name__
    return wrapper


async def make(env, sentence="做一個倒數計時器", name="countdown", target="all"):
    env.engine._unique_name = lambda t: asyncio.sleep(0, name)
    await env.engine.create(sentence, target)
    return env.engine.proj(name)


class SayRoundTests(unittest.TestCase):
    @run
    async def test_second_sentence_while_running_gets_round_2_and_position_1(self, env):
        env.script([{"write": "app.toml", "content": app_toml("countdown")},
                    {"write": "main.lua", "content": lua_ok(1)}, {"sleep": 1.5}, {"result": "第一輪"}],
                   [{"write": "main.lua", "content": lua_ok(2)}, {"result": "第二輪"}])
        p = await make(env)
        await asyncio.sleep(0.3)
        ret = await env.engine.say("countdown", "再加一句")
        self.assertEqual(ret, {"queued": True, "round": 2, "position": 1})
        users = [e for e in p.store.chat if e["kind"] == "user"]
        self.assertEqual([(u["text"], u.get("round")) for u in users], [("做一個倒數計時器", 1), ("再加一句", 2)])
        s = env.engine.summary("countdown")
        self.assertEqual((s["round"], s["queued"], s["status"]), (1, 1, "running"))
        st = await env.wait_idle("countdown")
        self.assertEqual(st, "idle")
        self.assertEqual(env.engine.summary("countdown")["round"], 2)


class StatusFileTests(unittest.TestCase):
    def test_info_reads_the_same_files_the_workbench_shows(self):
        import tempfile
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="ew-status-test-") as tmp:
            root = Path(tmp)
            (root / "apps" / "foo").mkdir(parents=True)
            (root / "apps" / "foo" / "app.toml").write_text("id = \"foo\"\n")
            st = Store(root, "foo")
            st.init()
            st.save_meta(title="倒數", sentence="做一個倒數計時器", status="running", rounds=1)
            st.add("user", text="做一個倒數計時器", round=1)
            st.add("step", round=1, sk="start", text="開始處理：做一個倒數計時器", lvl="info", main=True)
            st.add("user", text="再加一句", round=2)
            st.add_need("中文點陣字", "沒有這個能力")
            d = status_mod.info(root, "foo")
            self.assertEqual(d["status"], "stopped")   # 工作台沒在跑：檔案裡的 running 當成已停止
            self.assertTrue(d["stale"])
            self.assertEqual((d["round"], d["title"]), (1, "倒數"))
            self.assertEqual(d["last_user"], {"text": "再加一句", "round": 2})
            self.assertEqual(d["waiting"], [{"text": "再加一句", "round": 2}])
            self.assertEqual(d["recent_steps"][-1]["text"], "開始處理：做一個倒數計時器")
            self.assertEqual(d["needs"], 1)
            self.assertEqual(d["versions"], 0)

    def test_unknown_project_is_an_error_not_a_crash(self):
        import tempfile
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="ew-status-test-") as tmp:
            with self.assertRaises(ValueError):
                status_mod.info(Path(tmp), "nope")

    def test_cli_status_matches_info(self):
        import tempfile
        from vibe import cli as vibe_cli
        with tempfile.TemporaryDirectory(dir="/var/tmp", prefix="ew-status-test-") as tmp:
            root = Path(tmp)
            (root / "apps" / "foo").mkdir(parents=True)
            (root / "apps" / "foo" / "app.toml").write_text("id = \"foo\"\n")
            st = Store(root, "foo")
            st.init()
            st.save_meta(title="倒數", sentence="做一個倒數計時器", status="idle", rounds=2)
            st.add("user", text="做一個倒數計時器", round=1)
            st.add("result", round=1, status="ok", text="完成", seconds=12.0, cost_usd=0.01, turns=3)
            old, vibe_cli.WORK = vibe_cli.WORK, root
            try:
                a = SimpleNamespace(vibe_cmd="status", app="foo", json=True, hub_file="unused")
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = vibe_cli.cmd_status(a, "foo")
                self.assertEqual(rc, 0)
                d = json.loads(buf.getvalue())
                self.assertTrue(d["ok"])
                self.assertEqual((d["status"], d["round"]), ("idle", 2))
                self.assertEqual(d["last_result"]["text"], "完成")
            finally:
                vibe_cli.WORK = old


if __name__ == "__main__":
    unittest.main()
