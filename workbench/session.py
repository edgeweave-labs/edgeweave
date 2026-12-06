"""weave ui 的工作階段：沒有執行中的 Hub 就自己起一個（含預設的假板子和示範 app），有就接上去。
結束時只收掉自己起的東西。"""
import asyncio
import os
import secrets
import signal
from pathlib import Path

from cli import hubfile
from cli.lang import T
from cli.demo import HOST, STANDARD
from hub.control import HubControl
from hub.hub import Hub
import plugins
from hub.trace import Trace
from plugins import sources as plugin_sources
from workbench import server
from workbench.core import Workbench

ROOT = Path(__file__).resolve().parent.parent
TRACE_KEEP = 20000
DEMO_VALUES = {("epaper", "temp"): 23.5, ("epaper", "humidity"): 61.0}      # 和 demo 劇本一樣的起始值


def is_loopback(host):
    return host in ("127.0.0.1", "localhost", "::1")


async def run(host="127.0.0.1", port=0, hub_file=hubfile.DEFAULT, apps=("comfort",), watch=True, seed=True,
              defaults=True, allow_hosts=(), say=print, ready=None, stop_event=None, vibe=True, vibe_engine=None):
    """ready(url, info)：伺服器起來後呼叫（測試用）。stop_event：外面可以叫它結束。
    vibe：掛上「說一句話做出功能」（vibe/）；vibe_engine：測試可以放自己的引擎（假 agent）。"""
    hub = control = trace = None
    wrote_hubfile = False
    wb = srv = engine = None
    try:
        if vibe and vibe_engine is None:
            from vibe import agent as vibe_agent, config as vibe_config
            lost = [c for c, found in vibe_agent.preflight(vibe_config.load()) if not found]
            if lost:
                raise RuntimeError(T("cli.ui.vibe_agent_missing", cmds=", ".join(lost)))
        try:
            info = hubfile.read(hub_file)
            mode = "attached"
            say(T("cli.ui.attached", host=info["host"], port=info["port"]))
        except hubfile.NoHub:
            token = secrets.token_hex(16)
            trace_path = Path(hub_file).with_name("ui-trace.jsonl")      # 預設就是 out/ui-trace.jsonl
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            trace = Trace(str(trace_path), max_events=TRACE_KEEP)
            hub = Hub(token, trace=trace)
            await hub.start()
            try:
                plugins.ensure_workspace()            # the workspace exists before the app list is read, so apps vibe makes later are found
            except (OSError, plugins.PluginError):
                pass                                  # no usable workspace: the examples are still listed
            control = HubControl(hub, plugin_sources.app_sources(), watch=watch)
            info = {"host": "127.0.0.1", "port": hub.port, "token": token, "pid": os.getpid()}
            hubfile.write(info, hub_file)
            wrote_hubfile = True
            mode = "own"
            say(T("cli.ui.own_hub", port=hub.port))

        wb = Workbench(info, plugin_sources.board_dirs(), mode)
        if mode == "attached":
            wb.reload_info = lambda: hubfile.read(hub_file)      # after the Hub restarts it writes a new token (and maybe port) here
        await wb.start()
        if mode == "own" and defaults:
            for board, name in list(STANDARD) + [HOST]:
                await wb.add_sim(board, name)
            if seed:
                await wb.seed_values(DEMO_VALUES)
            for a in apps:
                try:
                    await wb.app_action(a, "start")
                except Exception as e:  # noqa: BLE001
                    say(T("cli.ui.app_failed", app=a, err=e))
        srv = server.build(wb, host, port, allow_hosts)
        if vibe:
            from vibe import web as vibe_web
            from vibe.engine import Engine
            try:
                engine = vibe_engine or Engine(plugins.ensure_workspace(), code_root=ROOT)
            except (OSError, plugins.PluginError) as e:      # no usable workspace: the workbench still runs, only "say one sentence" is off
                say(T("cli.ui.no_workspace", err=e))
                engine = None
            if engine is not None:
                vibe_web.mount(srv, engine)
        await srv.start()
        shown = host if ":" not in host else "[%s]" % host
        url = "http://%s:%d/" % (shown, srv.port)
        say(T("cli.ui.url") + url)
        if not is_loopback(host):
            say(T("cli.ui.no_login"))
        say(T("cli.ui.bye"))
        if ready:
            ready(url, info)
        stop = stop_event or asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        await stop.wait()
    finally:
        if engine is not None:
            await engine.close()
        if srv is not None:
            await srv.stop()
        if wb is not None:
            await wb.stop()
        if control is not None:
            await control.shutdown()
        if hub is not None:
            await hub.stop()
        if trace is not None:
            trace.close()
        if wrote_hubfile:
            hubfile.remove(hub_file)
    return 0
