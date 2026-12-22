"""C 節點（build/fw/edgeweave-node-host，firmware/node_core 的 Linux 平台層）當成 Hub 的一個節點來測。

FwNode 包一個子行程；只管自己起的行程（結束時收乾淨）。節點只連 127.0.0.1。
"""
import asyncio
import json
import os
import shutil
import tempfile
from types import SimpleNamespace

from hub import ids
from tests.support import ROOT, build
from tests.support_env import TOKEN, Env, EPAPER

HOST_BIN = "build/fw/edgeweave-node-host"
EPD_BOARD = "waveshare-esp32-s3-epaper-1.54g"            # C 節點（host 版）編的是這塊板子的描述
LCD349_BOARD = "waveshare-esp32-s3-touch-lcd-3.49"


def fake_app_image(project="edgeweave_epd154g", version="v2", size=40000, chip=9, elf_sha=None):
    """長得像 ESP-IDF 應用映像的假檔：0xE9 開頭、chip id、0xABCD5432 描述符（版本在 48、專案名在 80）。內容不能燒。
    elf_sha（十六進位 64 字元）：描述符裡記的 ELF sha256（位移 176，app_elf_sha256）。"""
    head = bytearray(208 if elf_sha else 112)
    if elf_sha:
        head[176:208] = bytes.fromhex(elf_sha)
    head[0] = 0xE9
    head[12] = chip
    head[32:36] = bytes((0x32, 0x54, 0xCD, 0xAB))
    head[48:48 + len(version)] = version.encode()
    head[80:80 + len(project)] = project.encode()
    body = bytes((i * 7 + 3) % 256 for i in range(max(0, size - len(head))))
    return bytes(head) + body


def publish_latest(fwdir, data, version="v2", board=EPD_BOARD, sha=None):
    """寫一份該板子的公告（latest-<board>.json）＋映像，和 `weave device ota publish` 同一格式。"""
    import hashlib
    from pathlib import Path
    fwdir = Path(fwdir)
    fwdir.mkdir(parents=True, exist_ok=True)
    name = "%s-%s.bin" % (board, version)
    (fwdir / name).write_bytes(data)
    meta = {"board": board, "version": version, "file": name, "size": len(data),
            "sha256": sha or hashlib.sha256(data).hexdigest()}
    (fwdir / ("latest-%s.json" % board)).write_text(__import__("json").dumps(meta))
    return meta


def host_binary():
    """EDGEWEAVE_FW_HOST 可以換成別的建置（例如加了 -fsanitize 的版本）。"""
    return os.environ.get("EDGEWEAVE_FW_HOST") or build(HOST_BIN)


class FwNode:
    """一個在跑的 C 節點。awake 模式（預設）等同 FakeDevice；deep 模式一次一次醒來（cycle）。"""

    def __init__(self, name, port, *, deep=False, token=TOKEN, key_hex=None, host="127.0.0.1", temp=None, humidity=None,
                 battery=None, battery_mv=None, wake="first_boot", reset=None, boot=None, wait_ms=None, linger_ms=0, state_dir=None,
                 extra=(), binary=None):
        self.binary = binary or host_binary()
        self.name, self.port, self.deep = name, port, deep
        self.proc = None
        self.client = SimpleNamespace(node_id=ids.node_id_for(name), close=self._noop)
        self._tmp = None
        if state_dir is None:
            self._tmp = tempfile.mkdtemp(prefix="edgeweave-fw-", dir="/var/tmp")
            state_dir = self._tmp
        self.state_dir = state_dir
        args = [str(self.binary), "--host", host, "--port", str(port), "--name", name, "--state-dir", state_dir,
                "--wake", wake, "--linger-ms", str(linger_ms)]
        # A node without a key gives a Hub that proved nothing neither its firmware nor Debug Mode. This Hub is the test's own, and the tests are about these methods too.
        args += ["--key-hex", key_hex] if key_hex else ["--token", token, "--trust-unproven-hub"]
        if deep:
            args.append("--deep")
        for flag, v in (("--temp", temp), ("--humidity", humidity), ("--battery", battery),
                        ("--battery-mv", battery_mv), ("--reset", reset), ("--boot", boot), ("--wait-ms", wait_ms)):
            if v is not None:
                args += [flag, str(v)]
        self.args = args + list(extra)

    async def _noop(self):
        pass

    async def start(self):
        self.proc = await asyncio.create_subprocess_exec(
            *self.args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        return self

    async def wait_in_pool(self, hub, timeout=8.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            if ids.node_id_for(self.name) in hub.directory.nodes:
                return
            if self.proc.returncode is not None:
                raise RuntimeError("C 節點提早結束（%s）：%s" % (self.proc.returncode, (await self.proc.stderr.read()).decode()[-300:]))
            await asyncio.sleep(0.02)
        raise TimeoutError("C 節點 %s 沒有在 %.0f 秒內出現在能力池" % (self.name, timeout))

    async def send(self, line):
        self.proc.stdin.write((line + "\n").encode())
        await self.proc.stdin.drain()

    async def read_cycle(self, timeout=30.0):
        """deep 模式：讀下一行 cycle 結果。"""
        line = await asyncio.wait_for(self.proc.stdout.readline(), timeout)
        if not line:
            raise RuntimeError("C 節點結束了（%s）：%s" % (self.proc.returncode, (await self.proc.stderr.read()).decode()[-300:]))
        r = json.loads(line)
        assert r["event"] == "cycle", r
        return r

    async def cycle(self, reason="timer", timeout=30.0):
        await self.send("wake " + reason)
        return await self.read_cycle(timeout)

    async def press(self, how="click"):
        await self.send("press " + how)

    async def touch(self, kind="tap", x=0, y=0):
        await self.send("touch %s %d %d" % (kind, x, y))

    async def close(self):
        if self.proc is not None and self.proc.returncode is None:
            try:
                await self.send("quit")
            except (BrokenPipeError, ConnectionResetError):
                pass
            try:
                await asyncio.wait_for(self.proc.wait(), 3.0)
            except asyncio.TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        if self._tmp:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None


class FwEnv(Env):
    """Env，但 screen0 是 C 節點。deep 內的名稱用 --deep（由醒了驅動）。"""

    def __init__(self, c_screens=("screen0",), fw_opts=None, **kw):
        super().__init__(**kw)
        self.c_screens = set(c_screens)
        self.fw_opts = fw_opts or {}

    async def make_screen(self, name, board):
        if name not in self.c_screens:
            return await super().make_screen(name, board)
        n = FwNode(name, self.hub.port, deep=name in self.deep, **self.fw_opts)
        await n.start()
        await n.wait_in_pool(self.hub)
        return n

    async def cycle(self, name="screen0", reason="timer", wait=3.0):
        n = self.nodes[name]
        if isinstance(n, FwNode):
            r = await n.cycle(reason)
            await self.settle()
            return r
        return await super().cycle(name, reason, wait)


def fake_addr2line(directory, table, delay=0.0):
    """一支假的 xtensa-esp32s3-elf-addr2line（Python 腳本，真的被當成外部程式執行）：照 table 回答，{位址: [(函式, "檔:行"), …]}，最內層（內聯）在前；沒列的位址回 ??。
    每次被呼叫把參數記進 <directory>/addr2line.calls（一行一個 JSON）。delay：每次呼叫先睡幾秒（測它不拖住事件迴圈）。回腳本路徑。"""
    import json
    import stat
    import sys
    from pathlib import Path
    path = Path(directory) / "xtensa-esp32s3-elf-addr2line"
    path.write_text("#!%s\n" % sys.executable + """import json, sys, time
TABLE = %s
args = sys.argv[1:]
open(%r, "a").write(json.dumps(args) + "\\n")
time.sleep(%r)
i = args.index("-e")
for a in args[i + 2:]:
    key = "0x%%08x" %% int(a, 16)
    print(key)
    for func, loc in TABLE.get(key) or [("??", "??:0")]:
        print(func)
        print(loc)
""" % (json.dumps(table), str(Path(directory) / "addr2line.calls"), delay))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path
