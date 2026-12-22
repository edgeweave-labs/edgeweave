"""host.status 的提供者核心：讀 /proc 與 hwmon，回主機現在的 CPU、記憶體、功耗、溫度，以及 Hub 服務已經執行多久。純標準函式庫。

規矩（和 hostnode/hostactions.py 同一套）：
- 全是讀檔，很便宜；沒人問就什麼都不做（沒有背景輪詢）。讀不到的欄位省略，不用 0 或猜的值代替。
- 唯一會跑命令的是 hub_up_s：`systemctl --user show` 用絕對路徑的 argv（systemd 起的服務 PATH 很短）、不經 shell，
  結果快取 UNIT_CACHE_SECONDS 秒；之後每次讀都用快取的「啟動時間點」重新算已執行秒數。命令的輸出不外傳。
- cpu_pct：/proc/stat 第一行（整體）兩次取樣之間的 (total − idle) / total，idle＝idle＋iowait。
  第一次讀、或距離上次取樣超過 STALE_SAMPLE_SECONDS（區間太長不代表「現在」）時，先隔 SAMPLE_SECONDS 秒現場取兩次樣。
- mem：MemTotal 與 MemAvailable（kB）換成 GiB 四捨五入（和 free -g 同一個算法），已用＝總量−可用。
- power_w：選 amdgpu 的 power1_average（µW）——這台是 AMD APU，amdgpu 回報的是整顆 SoC（CPU＋GPU＋記憶體控制器）的封裝功耗，
  是能讀到的最接近「這台在吃多少」的數字，但不是牆上功耗（不含風扇、SSD、Wi-Fi 等）。沒有 power1_average 才用 power1_input；
  都沒有時才退到電池（BAT0）的 power1_input——AC 供電時電池讀 0，不算讀得到。
- temp_c：k10temp（CPU 的 Tctl）與 amdgpu（內顯）的 temp1_input（m°C）取較高的那個，四捨五入成整數。
"""
import asyncio
import re
import time
from pathlib import Path

from hostnode import hostactions as H

SAMPLE_SECONDS = 0.25
STALE_SAMPLE_SECONDS = 10.0
MIN_SAMPLE_GAP = 1.0                # 兩次取樣至少隔這麼久才算得準；更近就沿用上次的值
UNIT_CACHE_SECONDS = 30.0
UNIT_TIMEOUT_SECONDS = 2.0
SYSTEMCTL = "/usr/bin/systemctl"
HUB_UNIT = "edgeweave-hub"
GIB_KB = 1024 * 1024
REQUIRED = ("cpu_pct", "mem_used_gb", "mem_total_gb")      # 契約裡不是選用的欄位


def _read(path):
    try:
        return Path(path).read_text()
    except (OSError, UnicodeDecodeError):
        return None


def _read_int(path):
    s = _read(path)
    try:
        return int(s.strip()) if s is not None else None
    except ValueError:
        return None


def parse_cpu_line(text):
    """/proc/stat 的內容 → (total, idle) jiffies；讀不懂回 None。"""
    for ln in (text or "").splitlines():
        if ln.startswith("cpu "):
            try:
                v = [int(x) for x in ln.split()[1:]]
            except ValueError:
                return None
            if len(v) < 5:
                return None
            return sum(v[:8]), v[3] + v[4]          # user nice system idle iowait irq softirq steal；guest 已含在 user 裡，不重複加
    return None


def parse_meminfo(text):
    """/proc/meminfo → (總量 kB, 可用 kB)；缺一個就回 None。"""
    got = {}
    for ln in (text or "").splitlines():
        m = re.match(r"(MemTotal|MemAvailable):\s+(\d+)\s*kB", ln)
        if m:
            got[m.group(1)] = int(m.group(2))
    if "MemTotal" in got and "MemAvailable" in got:
        return got["MemTotal"], got["MemAvailable"]
    return None


def parse_unit_show(text):
    """`systemctl show -p ActiveState -p ActiveEnterTimestampMonotonic` 的輸出 → 啟動時間點（單調時鐘，秒）或 None（沒在執行）。"""
    kv = dict(ln.split("=", 1) for ln in (text or "").splitlines() if "=" in ln)
    if kv.get("ActiveState") != "active":
        return None
    try:
        us = int(kv.get("ActiveEnterTimestampMonotonic", ""))
    except ValueError:
        return None
    return us / 1e6 if us > 0 else None


class HostStatusSource:
    """proc／hwmon：測試指到假的目錄。runner：和 hostnode/hostactions.py 同一個介面（async (argv, timeout, capture) -> (結束碼, stdout)）。
    monotonic（和 systemd 的 ActiveEnterTimestampMonotonic 同一個時鐘，Linux 的 CLOCK_MONOTONIC）、sleep 讓測試不用真的等。"""

    def __init__(self, proc="/proc", hwmon="/sys/class/hwmon", runner=None, monotonic=time.monotonic, sleep=asyncio.sleep,
                 unit=HUB_UNIT, systemctl=SYSTEMCTL):
        self.proc, self.hwmon = Path(proc), Path(hwmon)
        self._runner = runner or H.subprocess_runner
        self._mono, self._sleep = monotonic, sleep
        self.unit_argv = [systemctl, "--user", "show", unit, "-p", "ActiveState", "-p", "ActiveEnterTimestampMonotonic"]
        self._prev = None                 # (取樣時間, total, idle)
        self._cpu = None                  # 上次算出的百分比
        self._unit = None                 # (讀取時間, 啟動時間點或 None)
        self._lock = None

    def start(self):
        pass                              # 沒有背景工作：沒人問就不動

    async def close(self):
        pass

    # ---- 各欄位

    def _sample(self):
        s = parse_cpu_line(_read(self.proc / "stat"))
        return None if s is None else (self._mono(), s[0], s[1])

    @staticmethod
    def _pct(a, b):
        dt = b[1] - a[1]
        if dt <= 0:
            return None
        return max(0, min(100, int(round(100.0 * (dt - (b[2] - a[2])) / dt))))

    async def _cpu_pct(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            now = self._sample()
            if now is None:
                return None
            prev = self._prev
            if prev is None or now[0] - prev[0] > STALE_SAMPLE_SECONDS:
                prev = now
                await self._sleep(SAMPLE_SECONDS)
                now = self._sample()
                if now is None:
                    return None
            elif now[0] - prev[0] < MIN_SAMPLE_GAP:
                return self._cpu
            pct = self._pct(prev, now)
            if pct is None:
                return self._cpu
            self._prev, self._cpu = now, pct
            return pct

    def _mem(self):
        m = parse_meminfo(_read(self.proc / "meminfo"))
        if m is None:
            return None
        total, avail = m
        return int(round((total - avail) / GIB_KB)), int(round(total / GIB_KB))

    def _hwmon(self, name):
        """名字吻合的 hwmon 目錄（編號開機後會變，所以每次用名字找），依編號排序。"""
        out = []
        try:
            dirs = sorted(self.hwmon.iterdir())
        except OSError:
            return out
        for d in dirs:
            n = _read(d / "name")
            if n is not None and n.strip() == name:
                out.append(d)
        return out

    def _power(self):
        for d in self._hwmon("amdgpu"):
            for f in ("power1_average", "power1_input"):
                uw = _read_int(d / f)
                if uw is not None and uw > 0:
                    return int(round(uw / 1e6))
        for d in self._hwmon("BAT0"):
            uw = _read_int(d / "power1_input")
            if uw is not None and uw > 0:
                return int(round(uw / 1e6))
        return None

    def _temp(self):
        best = None
        for name in ("k10temp", "amdgpu"):
            for d in self._hwmon(name):
                m = _read_int(d / "temp1_input")
                if m is not None and m > 0 and (best is None or m > best):
                    best = m
        return None if best is None else int(round(best / 1000.0))

    async def _hub_up(self):
        now = self._mono()
        if self._unit is None or now - self._unit[0] > UNIT_CACHE_SECONDS:
            began = None
            try:
                rc, out = await self._runner(self.unit_argv, UNIT_TIMEOUT_SECONDS, True)
                if rc == 0:
                    began = parse_unit_show(out)
            except (H.ActionTimeout, H.SpawnError, OSError):
                pass
            self._unit = (now, began)
        began = self._unit[1]
        if began is None:
            return None
        return max(0, int(self._mono() - began))

    # ---- 對外

    async def read(self):
        """回契約的 host.status.read 結果；讀不到的欄位省略（呼叫端要檢查 REQUIRED 的欄位在不在）。"""
        out = {}
        cpu = await self._cpu_pct()
        mem = self._mem()
        if cpu is not None:
            out["cpu_pct"] = cpu
        if mem is not None:
            out["mem_used_gb"], out["mem_total_gb"] = mem
        for k, v in (("power_w", self._power()), ("temp_c", self._temp()), ("hub_up_s", await self._hub_up())):
            if v is not None:
                out[k] = v
        out.update(wall_clock())
        return out


def wall_clock():
    """主機的現在（epoch 秒）與本地時區（分鐘）：host.status.read 的 now、utc_offset_minutes。"""
    t = time.time()
    return {"now": int(t), "utc_offset_minutes": int(time.localtime(t).tm_gmtoff // 60)}


class FixedHostStatus:
    """模擬場、小專案上線前的模擬檢查、vibe 用：固定的假數字，不碰主機（這些場合跑的是還沒驗證過的 app）。
    with_time＝True（沙箱）時 now、utc_offset_minutes 是真的現在：app 要算日期，數字是假的、日期不是。"""

    def __init__(self, values=None, with_time=False):
        self.with_time = with_time
        self.values = dict(values or {"cpu_pct": 12, "mem_used_gb": 24, "mem_total_gb": 121, "power_w": 18, "temp_c": 52,
                                      "hub_up_s": 3600})

    def start(self):
        pass

    async def read(self):
        return {**self.values, **(wall_clock() if self.with_time else {})}

    async def close(self):
        pass


def from_environment():
    return HostStatusSource()


def sandbox_source():
    return FixedHostStatus(with_time=True)
