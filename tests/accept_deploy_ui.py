"""驗收「裝到裝置」介面用的場地（不是單元測試，make test 不會跑它）。

起一個正式場 Hub（只聽 127.0.0.1、port 自動分配、狀態放 /var/tmp）：
  - 假裝置：客廳電子紙、書桌彩色屏、窗邊電子紙（會深睡）、mono（小螢幕）、host（沒有螢幕）
  - Linux 版 C 節點 c-host（不是真機）
  - 小專案 countdown（vibe，用假 agent 做出三個版本）、weather（佔著客廳電子紙）、clock（佔著窗邊電子紙）、flaky（已經故障）
再起兩個工作台：一個接在正式場上（印在 "prod"），一個接在普通的模擬場 Hub 上（印在 "plain"，用來看按鈕停用與「null」的修正）。
全部都是假裝置或主機版節點，不是真機。

  /usr/bin/python3 tests/accept_deploy_ui.py --out /var/tmp/ew-accept/info.json
等到收到 SIGTERM／SIGINT 才收乾淨。額外的控制網址（只有這個場地有）：
  POST /__accept/cycle {"node": 名稱}   讓會深睡的節點醒來一次
  POST /__accept/tick  {"seconds": n}   小專案的虛擬時鐘往前 n 秒
  POST /__accept/say   {"text": …}      和 vibe 說一句話（等同在頁面上送出；假 agent 照劇本做第 4 版）
"""
import argparse
import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path
from tests.paths import TEST_BOARDS  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.fake_device.node import FakeDevice  # noqa: E402
from tests.support import ROOT, build  # noqa: E402
from tests.support_deploy import HOST, BAD_LUA, C6, EPAPER, REJECT_LUA, SHOW_LUA, SHOW_TOML, TOKEN, ProdEnv, Repo  # noqa: E402
from tests.support_fw import FwNode  # noqa: E402
from tests.support_vibe import app_toml, lua_ok, make_workspace, test_config  # noqa: E402
from vibe import web as vibe_web  # noqa: E402
from vibe.engine import Engine  # noqa: E402
from workbench import server  # noqa: E402
from workbench.core import Workbench  # noqa: E402
from workbench.httpd import json_response  # noqa: E402

NAMES = {"e": "客廳電子紙", "c": "書桌彩色屏", "s": "窗邊電子紙", "m": "mono", "a": "host", "h": "c-host"}
CLOCK_TOML = SHOW_TOML % "clock" + '[needs.z]\nkind = "node.sleep"\ncount = "all"\n'
CLOCK_LUA = '''local weave = require "weave"
local screens = weave.need("s")
local sleeps = weave.need("z")
for _, c in ipairs(sleeps) do
  c:on("woke", function(ev)
    for _, s in ipairs(screens) do
      s:show({ background = "white", elements = { { kind = "text", x = 4, y = 4, text = "12:00", tier = "large", color = "black" } } }, 5400)
    end
  end)
end
'''


def counting(value, sentence=None):
    return [{"write": "app.toml", "content": app_toml("countdown", "倒數計時器")}, {"write": "main.lua", "content": lua_ok(value)},
            {"weave": ["vibe", "check"]}, {"result": sentence or "做好了"}]


def edit(value):
    return [{"write": "main.lua", "content": lua_ok(value)}, {"weave": ["vibe", "check"]}, {"result": "改好了"}]


async def main(out):
    build("build/weave-rt")
    build("build/libweave_scene.so")
    build("build/fw/edgeweave-node-host")
    ws = make_workspace()
    script = ws / "out" / "fake-script.json"
    script.parent.mkdir(exist_ok=True)
    script.write_text(json.dumps({"calls": [counting(12), edit(11), edit(10), edit(9)], "apps": {}}))
    os.environ["FAKE_SCRIPT"] = str(script)
    cfg = test_config()
    engine = Engine(ws, cfg=cfg, code_root=ROOT, check_timeout=12.0)
    engine._unique_name = lambda t: asyncio.sleep(0, "countdown")
    plain_engine = Engine(ws, cfg=cfg, code_root=ROOT, check_timeout=12.0)
    repo = Repo(ws)
    stack = []
    try:
        # ---- vibe：countdown 三個版本
        await engine.create("做一個倒數計時器，放在所有螢幕上", "all")
        for s in ("數字改成 11", "數字改成 10"):
            await wait_idle(engine, "countdown")
            await engine.say("countdown", s)
        await wait_idle(engine, "countdown")
        engine.proj("countdown").store.save_meta(title="倒數計時器")
        repo.commit("weather", "天氣第一版", toml=SHOW_TOML % "weather", lua=SHOW_LUA % ("Sunny", "sunny"))
        repo.commit("clock", "時鐘第一版", toml=CLOCK_TOML, lua=CLOCK_LUA)
        repo.commit("flaky", "會出錯的版本", toml=SHOW_TOML % "flaky", lua=BAD_LUA)
        repo.commit("offscreen", "字超出螢幕", toml=SHOW_TOML % "offscreen", lua=REJECT_LUA)

        # ---- 正式場
        env = ProdEnv(repo=ws, sim_check=True, fault_threshold=1)
        await env.__aenter__()
        stack.append(env)
        await env.add_node(NAMES["e"], EPAPER)
        await env.add_node(NAMES["c"], C6)
        await env.add_node(NAMES["m"], "sim-mono-128x64")
        await env.add_node(NAMES["a"], HOST)
        await env.add_node(NAMES["s"], EPAPER, deep=True)
        await env.cycle(NAMES["s"], "first_boot", wait=0.3)
        host = FwNode(NAMES["h"], env.hub.port, token=TOKEN)
        stack.append(_Closer(host.close))
        await host.start()
        await host.wait_in_pool(env.hub)
        await env.call("register_node", node=NAMES["h"], kind="fw-host")
        # 佔用：weather 在客廳電子紙、clock 在窗邊電子紙（醒來一次，留下下次醒來的時間）
        assert (await env.deploy("weather", [NAMES["e"]]))["ok"]
        assert (await env.deploy("clock", [NAMES["s"]], wait=0))["ok"]
        await env.cycle(NAMES["s"], "timer", wait=6.0)
        await env.wait_for(lambda: env.deployer.data["deployments"]["clock"]["last_update"].get(NAMES["s"]))
        # 故障：flaky 在 mono 上，過一輪就出錯被停掉（連續 1 次出錯就停；測試場地的門檻）
        env.deployer.sim_check = False
        assert (await env.deploy("flaky", [NAMES["m"]]))["ok"]
        env.deployer.sim_check = True
        await env.tick(61)
        await env.wait_for(lambda: env.deployer.data["deployments"]["flaky"]["state"] == "faulted")

        info = {"host": "127.0.0.1", "port": env.hub.port, "token": TOKEN}
        wb = Workbench(info, TEST_BOARDS, "attached")
        await wb.start()
        stack.append(_Closer(wb.stop))
        srv = server.build(wb)
        vibe_web.mount(srv, engine)
        stack.append(_Closer(engine.close))

        @srv.route("POST", "/__accept/cycle")
        async def cycle(req):
            r = await env.cycle(str(req.json()["node"]), "timer", wait=6.0)
            return json_response({"ok": True, "answered": bool(r.get("answered"))})

        @srv.route("POST", "/__accept/tick")
        async def tick(req):
            await env.tick(float(req.json().get("seconds", 60)))
            return json_response({"ok": True})

        @srv.route("POST", "/__accept/say")
        async def say(req):
            await engine.say("countdown", str(req.json()["text"]))
            return json_response({"ok": True})
        await srv.start()
        stack.append(_Closer(srv.stop))

        # ---- 普通的模擬場（沒有 hub.deploy）：按鈕要停用；裝置卡片右上角不能出現「null」
        from hub.control import HubControl
        from hub.hub import Hub
        plain_hub = Hub("plain-token")
        await plain_hub.start()
        stack.append(_Closer(plain_hub.stop))
        plain_ctl = HubControl(plain_hub, ws, watch=False)
        stack.append(_Closer(plain_ctl.shutdown))
        for board, name in ((EPAPER, "epaper"), (C6, "c6")):
            n = FakeDevice(board, name, "plain-token")
            await n.connect("127.0.0.1", plain_hub.port)
            stack.append(_Closer(n.close))
        wb2 = Workbench({"host": "127.0.0.1", "port": plain_hub.port, "token": "plain-token"}, TEST_BOARDS, "attached")
        await wb2.start()
        stack.append(_Closer(wb2.stop))
        srv2 = server.build(wb2)
        vibe_web.mount(srv2, plain_engine)
        stack.append(_Closer(plain_engine.close))
        await srv2.start()
        stack.append(_Closer(srv2.stop))

        data = {"prod": "http://127.0.0.1:%d/" % srv.port, "plain": "http://127.0.0.1:%d/" % srv2.port, "workspace": str(ws),
                "state_dir": str(env.state_path), "pid": os.getpid(), "nodes": NAMES}
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(data, ensure_ascii=False), flush=True)
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        await stop.wait()
    finally:
        for c in reversed(stack):
            try:
                if isinstance(c, ProdEnv):
                    await c.__aexit__(None, None, None)
                else:
                    await c.close()
            except Exception as e:  # noqa: BLE001
                print("收尾時：", type(e).__name__, e, file=sys.stderr)
        shutil.rmtree(ws, ignore_errors=True)
        os.environ.pop("FAKE_SCRIPT", None)


class _Closer:
    def __init__(self, fn):
        self.fn = fn

    async def close(self):
        r = self.fn()
        if asyncio.iscoroutine(r):
            await r


async def wait_idle(engine, name, timeout=90):
    end = asyncio.get_running_loop().time() + timeout
    p = engine.proj(name)
    while asyncio.get_running_loop().time() < end:
        if p.status in ("idle", "failed", "waiting", "needs_platform", "stopped") and (p.worker is None or p.worker.done()):
            return p.status
        await asyncio.sleep(0.1)
    raise AssertionError("等不到 %s 結束" % name)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/var/tmp/ew-accept/info.json")
    asyncio.run(main(ap.parse_args().out))
