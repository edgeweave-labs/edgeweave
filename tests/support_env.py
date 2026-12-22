"""端到端測試環境：Hub＋電子紙／C6 假節點＋主機服務節點（假時鐘）＋虛擬時鐘的 app。

時間：所有「過了多久」都由 FakeClock 決定，app（weave-rt --virtual-clock）、node.sleep 的計時共用同一個時間軸；
tick(秒) 一次撥快，不等真的時間。
"""
import atexit
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from cli import imaging
from hub.quiet import settle
from hub.apphost import AppHost
from hub.client import Client
from hub.hub import Hub
from hub.trace import Trace
from hostnode import hostactions as hostactions_mod
from hostnode import hoststatus as hoststatus_mod
from tests.fake_device.node import FakeDevice
from tests.support import ROOT

APP_DIR = ROOT / "examples" / "comfort"
TICKER = ROOT / "tests" / "apps" / "wake-ticker"          # test app for the sleep cycle (hint when unchanged, stretch the interval)
EPAPER = "waveshare-esp32-s3-epaper-1.54g"
C6 = "waveshare-esp32-c6-touch-lcd-1.83"
TOKEN = "env-test"
# 2026-11-15 10:42（UTC+8）。
START = datetime(2026, 11, 15, 2, 42, tzinfo=timezone.utc).timestamp()
TZ_OFFSET = 480


class FakeClock:
    def __init__(self, t=START):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class NoRaster:
    """沒有中文字型的主機：不宣告 raster.text，app 退回英文標題。"""

    def available(self):
        return False


_tmp_shots = []


def shots_dir():
    """驗收圖要留下時設 EDGEWEAVE_SHOTS=目錄；平常放 /var/tmp 的暫存目錄，測試結束就刪，不弄髒工作樹。"""
    d = os.environ.get("EDGEWEAVE_SHOTS")
    if d:
        return Path(d)
    if not _tmp_shots:
        t = tempfile.TemporaryDirectory(dir="/var/tmp", prefix="edgeweave-shots-")
        atexit.register(t.cleanup)
        _tmp_shots.append(t)
    return Path(_tmp_shots[0].name)


class Env:
    def __init__(self, boards=(EPAPER,), raster=True, deep=(), app_dir=None, host_actions=None, host_status=None,
                 store_dir=None, ha=None, photos=None, host_board="host-services"):
        """deep：要當成「會深度睡眠」的螢幕名稱（screen0、screen1…）；這些節點由「醒了」驅動，用 cycle() 一輪一輪跑。"""
        self.app_dir = app_dir or APP_DIR
        self.store_dir = store_dir            # weave.store 的存放目錄；沒給＝只在記憶體（測試不碰真的檔案）
        self.deep = set(deep)
        self.boards = list(boards)
        self.raster = raster
        self.clock = FakeClock()
        self.photos = photos
        self.host_board = host_board
        self.hub = Hub(TOKEN, trace=Trace())
        self.nodes, self.tool, self.app = {}, None, None
        # 測試一律用假的動作目錄（不給就是空的；可以給 callable(env)，用 env.clock 組出來）：
        # 絕不讀主機真正的設定檔、不執行任何真的命令
        if host_actions is None:
            host_actions = hostactions_mod.Catalog(None, clock=self.clock)
        elif callable(host_actions):
            host_actions = host_actions(self)
        self.host_actions = host_actions
        # 主機狀態一樣：測試只放固定的假數字（hoststatus_mod.FixedHostStatus），不讀 /proc
        self.host_status = host_status or hoststatus_mod.sandbox_source()
        self.ha = ha                          # 不給＝讀環境（測試把設定與憑證指到不存在的檔案，ha.entity 回 not_configured）；要 HA 就放假的（hostnode.ha.FixedHa 或接到假 HA 的 HaSource）

    async def __aenter__(self):
        await self.hub.start()
        for i, b in enumerate(self.boards):
            name = "screen%d" % i
            self.nodes[name] = await self.make_screen(name, b)
        host = FakeDevice(self.host_board, "host", TOKEN, clock=self.clock, host_actions=self.host_actions,
                       host_status=self.host_status, ha=self.ha, photos=self.photos,
                       raster=None if self.raster else NoRaster())
        await host.connect("127.0.0.1", self.hub.port)
        self.nodes["host"] = host
        self.tool = Client("env-tool", "cli", [], TOKEN)
        await self.tool.connect("127.0.0.1", self.hub.port)
        await self.tool.watch_directory()
        self.app = AppHost(self.hub, self.app_dir, virtual_clock=True, store_dir=self.store_dir)
        await self.app.start()
        await self.settle()
        return self

    async def restart_app(self):
        """只重啟 app 執行器（deploy 重新部署、control 重啟 app 的樣子）：舊的行程結束、新的 AppHost 從同一個存放目錄起來；
        Hub 與節點不動，所以 broker 記著的最後一筆數據點照舊（輸入事件由 AppHost 丟掉補送，亮滅 state 照補）。"""
        await self.app.stop()
        self.app = AppHost(self.hub, self.app_dir, virtual_clock=True, store_dir=self.store_dir)
        await self.app.start()
        await self.settle()

    async def make_screen(self, name, board):
        """一塊螢幕節點。預設是 Python 假裝置；tests/support_fw.py 的 FwEnv 換成 C 節點（firmware/host）。"""
        n = FakeDevice(board, name, TOKEN, clock=self.clock, deep=True if name in self.deep else None)
        await n.connect("127.0.0.1", self.hub.port)
        return n

    async def __aexit__(self, *a):
        if self.app:
            await self.app.stop()
        for c in [self.tool] + [n.client for n in self.nodes.values()]:
            if c is not None:
                try:
                    await c.close()
                except Exception:  # noqa: BLE001
                    pass
        for n in self.nodes.values():
            await n.close()
        await self.hub.stop()

    async def settle(self):
        await settle(self.hub, quiet=0.2)

    async def cycle(self, name="screen0", reason="timer", wait=3.0):
        """讓一個會睡覺的假裝置醒來一次（斷線重連、發「醒了」、等 app 回 show／hint），回傳 FakeDevice.cycle 的結果。"""
        r = await self.nodes[name].cycle("127.0.0.1", self.hub.port, reason, wait)
        await self.settle()
        return r

    async def tick(self, seconds):
        """所有時鐘一起往前撥 seconds 秒，等 app 把這段時間內該做的事做完。"""
        self.clock.advance(seconds)
        for n in self.nodes.values():             # 時間走了：有背光的螢幕節點顧的閒置關屏可能到時了（C 節點自己顧，沒有這個方法）
            if hasattr(n, "check_idle"):
                await n.check_idle()
        self.app.advance(seconds)
        await self.settle()

    # ---- 觀察

    def trace_events(self, ev, **match):
        return self.hub.trace.find(ev, **match)

    def shows(self, name="screen0"):
        return [e for e in self.hub.trace.events if e["ev"] == "rpc_request" and e.get("method") == "show"
                and e.get("target") == name and e.get("status") == "forwarded"]

    def texts(self, show_event):
        return [el["text"] for el in show_event["args"]["scene"]["elements"] if el.get("kind") == "text"]

    def app_errors(self):
        return self.hub.trace.find("app_error")

    async def shot(self, name="screen0", png=None):
        n = self.nodes[name]
        s = await self.tool.rpc(n.client.node_id, "screen", "snapshot", {})
        if png:
            imaging.save_png(Path(png), s["width"], s["height"], s["palette"], s["pixels"])
        s["colors"] = imaging.colors_used(s["palette"], s["pixels"])
        return s

    async def sleep_status(self, name="screen0"):
        return await self.tool.rpc(self.nodes[name].client.node_id, "sleep", "status", {})

    def save(self, sname, snap, png_name):
        d = shots_dir()
        d.mkdir(parents=True, exist_ok=True)
        imaging.save_png(d / png_name, snap["width"], snap["height"], snap["palette"], snap["pixels"])
        return d / png_name
