"""裝置端系統層的測試驅動：build/fw/edgeweave-sys-host（tests/c/sys_host.c）的子行程，一行命令、幾行 JSON。

字型檔（16／28／96 px）用 tools/ewfont.py 產生一次，整個測試行程共用（放 /var/tmp，結束時清掉）。
"""
import atexit
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from tests.support import ROOT, build

SYS_HOST = "build/fw/edgeweave-sys-host"               # 帶測試用的 app（tests/sysapps）
SYS_HOST_SHOTS = "build/fw/edgeweave-sys-host-shots"   # 只有 firmware/sysapps，和韌體正式版同一組 app
_FONTS = {}


def font_dir():
    if "dir" not in _FONTS:
        d = Path(tempfile.mkdtemp(prefix="ew-sys-fonts-", dir="/var/tmp"))
        atexit.register(shutil.rmtree, d, True)
        for name, px, cs in (("t16", 16, "std"), ("t28", 28, "std"), ("t96", 96, "digits")):
            subprocess.run(["/usr/bin/python3", str(ROOT / "tools" / "ewfont.py"), "build", "--px", str(px), "--set", cs,
                            "--out", str(d / (name + ".ewf"))], check=True, capture_output=True)
        _FONTS["dir"] = d
    return _FONTS["dir"]


REFS_CURRENT = ROOT / "docs" / "design" / "metalio-ui" / "v0.2.13"     # 系統外框（狀態列、標題列）、UI 零件庫、App 圖示：每一頁都換了


def check_ref(case, im, name, old_dir, new_dir=None):
    """和參考圖逐像素比。參考圖在 v0.2.13/（這一版有變的）或 old_dir（沒變的、留在它最後一次改的那一版資料夾）。
    EW_UPDATE_REFS=1：畫面和 old_dir 的一樣就不另存（刪掉 v0.2.13 裡的同名檔），不一樣就存進 v0.2.13/；存完要人工檢視。"""
    import os

    from PIL import Image
    cur = Path(new_dir) if new_dir else REFS_CURRENT          # new_dir：這張圖在更新的版本資料夾裡重產（其他圖照舊留在 REFS_CURRENT）
    new, old = cur / (name + ".png"), Path(old_dir) / (name + ".png")
    same_as_old = old.exists() and Image.open(old).convert("RGB").tobytes() == im.convert("RGB").tobytes()
    if os.environ.get("EW_UPDATE_REFS") == "1":
        if same_as_old:
            new.unlink(missing_ok=True)
        else:
            cur.mkdir(parents=True, exist_ok=True)
            im.save(new)
    elif not new.exists() and not old.exists():
        cur.mkdir(parents=True, exist_ok=True)
        im.save(new)
        case.fail("參考圖 %s 不存在，已用現在的畫面產生；請人工檢視之後再提交" % new)
    ref = new if new.exists() else old
    case.assertEqual(Image.open(ref).convert("RGB").tobytes(), im.convert("RGB").tobytes(), "畫面和 %s 不同（EW_UPDATE_REFS=1 重產後要重新檢視）" % ref)


class SysHost:
    """一個模擬裝置。cmd() 送一行命令，收集到 done 之前的所有事件。"""

    def __init__(self, *opts, fonts=True, shots=False, kv=False, examples=False, sd=None, internal=None, hub=None):
        """sd、internal：SD 卡與內建儲存的模擬資料夾（模擬裝置的 --sd、--internal）；True＝一個空的暫存資料夾（self.sd_dir、self.internal_dir）。
        examples：firmware/sysapps 那一組 app，加上 SD 卡上的 examples/metalio-*（和真機一樣用 hub.apppack 打包放在 <SD>/apps/<id>/；weave app test examples/metalio-<app> 用）。
        hub：(port, token, name)＝真的連到這個 Hub（node_core 在另一條執行緒，裝置上的 app 向 Hub 借能力走真的 BorrowLink）；這時 Hub 要在別的執行緒（asyncio 的事件迴圈）跑，命令用 acmd／pump。"""
        args = [str(build(SYS_HOST_SHOTS if (shots or examples) else SYS_HOST))]
        self.sd_dir = self.internal_dir = None
        self._tmp = []
        if examples:
            sd = True
        for flag, want in (("--sd", sd), ("--internal", internal)):
            if want:
                d = Path(tempfile.mkdtemp(prefix="ew-store-", dir="/var/tmp"))
                self._tmp.append(d)
                (d / "apps").mkdir()
                args += [flag, str(d)]
                if flag == "--sd":
                    self.sd_dir = d
                else:
                    self.internal_dir = d
        if examples:
            from hub import apppack
            for app in sorted((ROOT / "examples").glob("metalio-*")):
                apppack.write(app, self.sd_dir / "apps" / app.name)
        if fonts:
            args += ["--fonts", str(font_dir())]
        self.kv_dir = None
        if kv:                    # 持久的小設定（sys 分區）的模擬：一個暫存目錄；reboot 之後還在
            self.kv_dir = tempfile.mkdtemp(prefix="ew-kv-", dir="/var/tmp")
            args += ["--kv", self.kv_dir]
        if hub is not None:
            args += ["--hub", str(hub[0]), "--token", hub[1], "--name", hub[2]]
        args += list(opts)
        self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.events = []          # 全部事件（依序）
        self.logs = []            # 系統層與 app 的 log 行
        self.read_until("ready")

    def read_until(self, name):
        got = []
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("edgeweave-sys-host 結束了（%s）" % self.proc.poll())
            ev = json.loads(line)
            self.events.append(ev)
            if ev["event"] == "log":
                self.logs.append(ev["line"])
            got.append(ev)
            if ev["event"] == name:
                return got

    def cmd(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        return self.read_until("done")

    async def acmd(self, line):
        """cmd，但不擋住 asyncio 的事件迴圈（同一個行程裡的 Hub 要能回答裝置）。"""
        import asyncio
        return await asyncio.to_thread(self.cmd, line)

    async def pump(self, until, timeout=15.0, step_ms=20):
        """一直 step，直到 until() 為真（Hub 的回覆要在別的執行緒到、再由 ui task 交給 app）；逾時就失敗。"""
        import asyncio
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            await self.acmd("step %d" % step_ms)
            if until():
                return
            if loop.time() > end:
                raise AssertionError("等不到條件成立；最後的 log：%s" % self.logs[-12:])
            await asyncio.sleep(0.02)

    def send(self, line):
        """只送、不等（race_home 之後立刻要送下一個命令）。"""
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def key(self, name, code="click"):
        return self.cmd("key %s %s" % (name, code))

    def touch(self, x, y, kind="tap"):
        return self.cmd("touch %s %d %d" % (kind, x, y))

    def step(self, ms=0):
        return self.cmd("step %d" % ms)

    def info(self):
        return [e for e in self.cmd("info") if e["event"] == "info"][0]

    def lat_take(self):
        """電源紀錄取走的互動延遲：{(kind, phase): {"hist": [...], "max": n}}（只有有次數的）。沒有 commit 之前再取一次，會連同新量的一起回來。"""
        e = [e for e in self.cmd("lat_take") if e["event"] == "lat"][0]
        return {(x["kind"], x["phase"]): {"hist": x["hist"], "max": x["max"]} for x in e["entries"]}

    def lat_commit(self):
        """woke 送出之後：已取走的那一份歸零。"""
        return self.cmd("lat_commit")

    def battery(self, pct):
        """The battery percentage that `sys.status`, the status bar and the power record all read (the simulated sensor)."""
        return self.cmd("sensor battery %d" % pct)

    def power_add(self, t0=0, t1=0, t2=0, t3=0, asleep=0, wakes=0, wifi=0):
        """Add milliseconds (per tier, asleep, Wi-Fi) and wake counts to the simulated power record, the cumulative counters since boot that `woke.power` carries. After the first call only what is given counts."""
        return self.cmd("power_add %d %d %d %d %d %d %d" % (t0, t1, t2, t3, asleep, wakes, wifi))

    def vbus(self, on):
        return self.cmd("vbus %d" % (1 if on else 0))

    def lock(self):
        """鎖定狀態：state 0 沒鎖、1 請求中（待機頁還沒畫好）、2 鎖著；since＝這一次鎖定的開始時間；saved＝平台最後存下的鎖定狀態。"""
        return [e for e in self.cmd("lock") if e["event"] == "lock"][0]

    def fb(self, path):
        self.cmd("fb %s" % path)
        return Path(path).read_bytes()

    def reboot(self):
        """重開機：系統層整個重建（持久的小設定留著），再開首頁。"""
        self.logs.clear()
        return self.cmd("reboot")

    def clock(self, epoch):
        """sys.clock 的時間；None＝時鐘還沒校準。"""
        return self.cmd("clock %s" % ("none" if epoch is None else int(epoch)))

    def check(self, decl, value):
        """一筆設定值驗證（裝置端 C 版本）：decl、value 用契約的 CBOR 編。"""
        from contract import cbor
        r = self.cmd("check %s %s" % (cbor.dumps(decl).hex(), cbor.dumps(value).hex()))
        return [e for e in r if e["event"] == "check"][0]["ok"]

    def kv_put(self, ns, key, data):
        """直接塞一筆設定（鍵 set.<分類>.<名字>）：測壞資料。"""
        return self.cmd("kv_put %s %s %s" % (ns, key, data.hex()))

    def install_call(self, method, args=None):
        """Hub → device: one `sys.install` call, through the same entry the Hub's RPC takes on the device (ew_system_ext_call). Returns the result dict (None when the device has no such method)."""
        from contract import cbor
        r = [e for e in self.cmd("install %s %s" % (method, cbor.dumps(args or {}).hex())) if e["event"] == "install"][0]
        return cbor.loads(bytes.fromhex(r["result"])) if r["rc"] == 0 else None

    def log_has(self, text):
        return any(text in line for line in self.logs)

    def close(self):
        try:
            self.proc.stdin.write("quit\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()
        self.proc.stdin.close()
        if self.kv_dir:
            shutil.rmtree(self.kv_dir, True)
        for d in self._tmp:
            shutil.rmtree(d, True)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()
