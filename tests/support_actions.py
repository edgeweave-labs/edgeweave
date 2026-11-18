"""…"""
import time

from sim import hostactions as H
from tests.support import ROOT

HOST_CONFIG = ROOT / "config" / "host-actions.local.toml"
WPCTL = "/usr/bin/wpctl"


class FakeHost:
    """代替真的命令：實作 hostactions 的 runner 介面 async (argv, timeout, capture) -> (結束碼, stdout)。
    muted／volume 是假的 PipeWire 狀態，set-mute toggle 會真的切換；
    gate：{"mute": asyncio.Event}，設了就讓 mute 的 run 卡住，直到 event 被 set（測「執行中」的畫面）。
    …"""

    def __init__(self):
        self.muted, self.volume, self.queue = False, 0.45, 31
        self.gate, self.fail, self.calls = {}, set(), []

    def count(self, name):
        return sum(1 for c in self.calls if c == name)

    async def __call__(self, argv, timeout, capture):
        exe = argv[0].rsplit("/", 1)[-1]
        self.calls.append(name)
        gate = self.gate.get(name)
        if gate is not None:
            await gate.wait()
        if name in self.fail:
            return 1, ""
        if name == "get-volume":
            return 0, "Volume: %.2f%s\n" % (self.volume, " [MUTED]" if self.muted else "")
        if name == "set-mute":
            self.muted = not self.muted
            return 0, ""
        return 0, ""


class Env:
    """沒有 AiqEnv 時給 host_catalog 用的最小環境：時鐘，以及（可選的）usage.ai 來源。"""

    def __init__(self, clock=time.time, source=None):
        self.clock, self.source = clock, source


def host_catalog(env, host, **kw):
    """用 config/host-actions.local.toml（正式建議設定）＋假主機組出目錄；usage 的狀態取自 env 的 usage.ai 來源（沒有就讀不到）。"""
    async def usage_sub():
        return H.usage_headline(await env.source.snapshot()) if env.source else None
    return H.Catalog(H.load_config_file(HOST_CONFIG), runner=host, builtins={"usage.ai": usage_sub}, clock=env.clock, **kw)
