"""weave ui 的工作階段：有執行中的 Hub 就接上去；沒有就在行程內起同一套 live Hub（hub/stack.py，自己的狀態資料夾）。
結束時只收掉自己起的東西。"""
import asyncio
import os
import signal
from pathlib import Path

from cli import hubfile
from cli.lang import T
from hub.stack import Stack
import plugins
from plugins import sources as plugin_sources
from workbench import server
from workbench.core import Workbench

ROOT = Path(__file__).resolve().parent.parent


def is_loopback(host):
    return host in ("127.0.0.1", "localhost", "::1")


async def run(host="127.0.0.1", port=0, hub_file=hubfile.DEFAULT, allow_hosts=(), say=print, ready=None, stop_event=None, vibe=True, vibe_engine=None,
              state_dir=None):
    """ready(url, info)：伺服器起來後呼叫（測試用）。stop_event：外面可以叫它結束。
    state_dir：自己起 Hub 時的狀態資料夾（預設是連線資訊檔旁邊的 ui-state）。
    vibe：掛上「說一句話做出功能」（vibe/）；vibe_engine：測試可以放自己的引擎（假 agent）。"""
    stack = None
    wrote_hubfile = False
    wb = srv = engine = None
    try:
        try:
            info = hubfile.read(hub_file)
            mode = "attached"
            say(T("cli.ui.attached", host=info["host"], port=info["port"]))
        except hubfile.NoHub:
            try:
                plugins.ensure_workspace()            # the workspace exists before the app list is read, so apps vibe makes later are found
            except (OSError, plugins.PluginError):
                pass                                  # no usable workspace: the examples are still listed
            stack = Stack(state_dir or Path(hub_file).with_name("ui-state"))
            await stack.start()
            info = {**stack.info, "pid": os.getpid()}
            hubfile.write(info, hub_file)
            wrote_hubfile = True
            mode = "own"
            say(T("cli.ui.own_hub", port=stack.hub.port))

        wb = Workbench(info, plugin_sources.board_dirs(), mode)
        if mode == "attached":
            wb.reload_info = lambda: hubfile.read(hub_file)      # after the Hub restarts it writes a new token (and maybe port) here
        await wb.start()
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
                if vibe_engine is None:
                    from vibe.engine import HubLink
                    engine.hub = HubLink(wb)                                    # drafts and trial devices are the live Hub's: the engine asks it
                    engine.physical_devices = wb.deploy.physical_devices       # a new app is first tried on copies of the devices you have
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
        if wrote_hubfile:
            hubfile.remove(hub_file)
        if stack is not None:
            await stack.stop()
    return 0
