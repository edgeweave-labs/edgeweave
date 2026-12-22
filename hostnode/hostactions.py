"""host.actions 的提供者核心：讀主機設定檔裡的動作目錄、列出（含即時狀態 sub）、執行其中一個。純標準函式庫。

規矩（docs/reference/host-actions.md）：
- 動作只能由設定檔定義：固定的 argv，不經 shell；呼叫端只能傳 id，不能傳參數或指令。
- 設定驗證不過就整份拒絕（ConfigError，白話訊息），不部分載入。沒有設定檔：一個動作都沒有，不猜預設。
- 命令的 stdout／stderr 不寫進 log、不傳給呼叫端（可能含私人資訊）：status 的輸出只用來抓那 ≤8 字的 sub，
  run 只回白話摘要（已執行／逾時 N 秒／結束碼 N）。例外訊息也不帶命令的輸出。
- 逾時會砍掉整個行程群組（start_new_session）。同一個 id 同時只能跑一個 run。
- status 有快取（refresh_seconds）；list 最多等 wait_seconds 就先回快取，不卡 Hub。背景更新：
  該更新的在背景跑、list 只等一小段。start() 在提供者上線時預熱一次，之後由 list／run 推動（沒人問就不空轉）。
- Hub 的 RPC 逾時是 10 秒，run 要在它之前回覆：單一命令的 timeout_seconds 上限 8、預設 6，run 總共（命令加事後重讀狀態）最多 8 秒。
"""
import asyncio
import os
import re
import signal
import sys
import time
import tomllib
from pathlib import Path

REFRESH_SECONDS = 30
WAIT_SECONDS = 3.0
TIMEOUT_SECONDS = 6.0
MAX_TIMEOUT_SECONDS = 8.0           # Hub 的 RPC 逾時是 10 秒；run 的整體預算也是這個數字
RUN_BUDGET_SECONDS = 8.0
MAX_CAPTURE = 65536                 # a captured text keeps at most this many bytes of stdout; more raises OutputTooLong
DISCARD_SECONDS = 1.0
CHUNK = 65536                       # a consumer gets stdout in pieces of at most this many bytes
SUB_MAX = 8

ID_RE = re.compile(r"^[a-z0-9-]{1,24}\Z")
LABEL_RE = re.compile(r"^[A-Z0-9][A-Z0-9 ._+-]{0,7}\Z")
SUB_CHARS = re.compile(r"[^A-Z0-9 ._%+:/?-]")
BUILTIN_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,39}\Z")     # status_builtin 的名稱；實作由掛載的節點（它的提供者）提供，沒人提供時讀不到（ok＝false）

TOP_KEYS = {"refresh_seconds", "wait_seconds", "action"}
ACTION_KEYS = {"id", "label", "zh", "run", "status", "status_regex", "status_map", "status_builtin", "status_scale",
               "sub_prefix", "sub_suffix", "timeout_seconds", "refresh_seconds", "confirm"}


class ConfigError(ValueError):
    pass


class ActionTimeout(Exception):
    pass


class SpawnError(Exception):
    pass


class OutputTooLong(OSError):
    """The command printed more than MAX_CAPTURE bytes. `text` is the part that was kept, `returncode` how the command ended.

    A cut text is never returned like a whole one: a caller that can work with the beginning says so by catching this. It is an OSError,
    so a caller that only knows "the command could not be read" treats it as that. The message does not contain any of the output."""

    def __init__(self, text, returncode):
        super().__init__("the command printed more than %d bytes" % MAX_CAPTURE)
        self.text, self.returncode = text, returncode


# ---------------------------------------------------------------- 設定

def default_config_path():
    env = os.environ.get("EDGEWEAVE_HOST_ACTIONS_CONFIG")
    return Path(env) if env else Path.home() / ".config" / "edgeweave" / "host-actions.toml"


def load_config_file(path=None):
    """讀設定檔；檔案不存在回傳 None（沒有任何動作）。檔案壞掉（不是合法 TOML）丟 ConfigError。"""
    p = Path(path) if path else default_config_path()
    if not p.exists():
        return None
    try:
        with open(p, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError("設定檔不是合法的 TOML：%s" % e) from None
    except OSError as e:
        raise ConfigError("設定檔讀不了：%s" % e.strerror) from None


def clean_sub(s):
    """任何來源的文字 → 鍵上的 sub：轉大寫、只留 ASCII 可顯示字元（A–Z 0–9 空格 . _ % + : / ? -）、壓縮空白、最多 8 字。空字串代表讀不到。"""
    if s is None:
        return ""
    s = SUB_CHARS.sub("", str(s).upper())
    return " ".join(s.split())[:SUB_MAX].strip()


def _num(v, what, lo=None, hi=None, positive=True):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ConfigError("%s 要是數字" % what)
    if positive and v <= 0:
        raise ConfigError("%s 要是正數" % what)
    if hi is not None and v > hi:
        raise ConfigError("%s 不能超過 %g" % (what, hi))
    return v


def _argv(v, what):
    if not isinstance(v, list) or not v or any(not isinstance(x, str) or not x or "\0" in x for x in v):
        raise ConfigError("%s 要是非空的字串清單，例如 [\"/usr/bin/true\"]（每一項是 argv 的一個元素，不經 shell）" % what)
    return list(v)


def _regex(v, what):
    if not isinstance(v, str) or not v:
        raise ConfigError("%s 要是非空的正規表示式文字" % what)
    try:
        return re.compile(v, re.MULTILINE)
    except re.error as e:
        raise ConfigError("%s 不是合法的正規表示式：%s" % (what, e)) from None


def _affix(v, what):
    if not isinstance(v, str) or len(v) > 4 or v != v.upper() or SUB_CHARS.search(v):
        raise ConfigError("%s 要是最多 4 個 ASCII 字元（A–Z、0–9、%% . _ + : / ? -）" % what)
    return v


def normalize_config(raw):
    """設定檔內容（dict 或 None）→ 驗證過的設定。任何一處不合格都整份拒絕。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("設定檔要是一份 TOML 表")
    extra = set(raw) - TOP_KEYS
    if extra:
        raise ConfigError("設定檔有不認得的欄位：%s" % "、".join(sorted(extra)))
    cfg = {
        "refresh_seconds": int(_num(raw.get("refresh_seconds", REFRESH_SECONDS), "refresh_seconds")),
        "wait_seconds": float(_num(raw.get("wait_seconds", WAIT_SECONDS), "wait_seconds", positive=False)),
        "actions": [],
    }
    if cfg["wait_seconds"] < 0:
        raise ConfigError("wait_seconds 不能是負的")
    actions = raw.get("action", [])
    if not isinstance(actions, list):
        raise ConfigError("[[action]] 要是一個清單")
    seen = set()
    for i, a in enumerate(actions):
        where = "動作 #%d" % (i + 1)
        if not isinstance(a, dict):
            raise ConfigError("%s 要是一張表" % where)
        aid = a.get("id")
        if not isinstance(aid, str) or not ID_RE.match(aid):
            raise ConfigError("%s 的 id 不合格：要是 1–24 個小寫英數字或 -" % where)
        where = "動作 %s" % aid
        if aid in seen:
            raise ConfigError("%s 重複了：id 不能重複" % where)
        seen.add(aid)
        extra = set(a) - ACTION_KEYS
        if extra:
            raise ConfigError("%s 有不認得的欄位：%s" % (where, "、".join(sorted(extra))))
        label = a.get("label")
        if not isinstance(label, str) or not LABEL_RE.match(label):
            raise ConfigError("%s 的 label 不合格：要是 1–8 個 ASCII 大寫字元（A–Z、0–9、空格、. _ + -）" % where)
        zh = a.get("zh")
        if zh is not None and (not isinstance(zh, str) or not zh.strip() or len(zh) > 16):
            raise ConfigError("%s 的 zh 要是 1–16 字的文字" % where)
        act = {"id": aid, "label": label, "zh": zh.strip() if zh else None,
               "run": _argv(a["run"], where + " 的 run") if "run" in a else None,
               "status": _argv(a["status"], where + " 的 status") if "status" in a else None,
               "status_regex": None, "status_map": [], "status_builtin": None, "status_scale": None,
               "sub_prefix": "", "sub_suffix": "",
               "timeout_seconds": float(_num(a.get("timeout_seconds", TIMEOUT_SECONDS), where + " 的 timeout_seconds",
                                             hi=MAX_TIMEOUT_SECONDS)),
               "refresh_seconds": int(_num(a["refresh_seconds"], where + " 的 refresh_seconds")) if "refresh_seconds" in a
               else cfg["refresh_seconds"],
               "confirm": None}
        if "confirm" in a:
            if not isinstance(a["confirm"], bool):
                raise ConfigError("%s 的 confirm 要是 true 或 false" % where)
            act["confirm"] = a["confirm"]
        if "status_builtin" in a:
            if not isinstance(a["status_builtin"], str) or not BUILTIN_RE.match(a["status_builtin"]):
                raise ConfigError("%s 的 status_builtin 要是小寫名稱（例如 vendor.source）" % where)
            if "status" in a:
                raise ConfigError("%s：status 和 status_builtin 只能二選一" % where)
            act["status_builtin"] = a["status_builtin"]
        parse_keys = ("status_regex", "status_map", "status_scale", "sub_prefix", "sub_suffix")
        if act["status"] is None and act["status_builtin"] is None and any(k in a for k in parse_keys):
            raise ConfigError("%s 設了狀態的解析規則，但沒有 status 命令" % where)
        if "status_regex" in a:
            act["status_regex"] = _regex(a["status_regex"], where + " 的 status_regex")
        if "status_scale" in a:
            act["status_scale"] = float(_num(a["status_scale"], where + " 的 status_scale"))
        for k in ("sub_prefix", "sub_suffix"):
            if k in a:
                act[k] = _affix(a[k], where + " 的 " + k)
        maps = a.get("status_map", [])
        if not isinstance(maps, list):
            raise ConfigError("%s 的 status_map 要是 [[action.status_map]] 清單" % where)
        for j, m in enumerate(maps):
            mw = "%s 的 status_map #%d" % (where, j + 1)
            if not isinstance(m, dict) or set(m) != {"match", "text"}:
                raise ConfigError("%s 要有 match（正規表示式）和 text（固定的字）兩個欄位" % mw)
            text = m["text"]
            if not isinstance(text, str) or not text or clean_sub(text) != text or text != text.upper():
                raise ConfigError("%s 的 text 要是 1–8 個 ASCII 大寫字元（A–Z、0–9、%% . _ + : / ? -）" % mw)
            act["status_map"].append({"match": _regex(m["match"], mw + " 的 match"), "text": text})
        cfg["actions"].append(act)
    return cfg


# ---------------------------------------------------------------- 命令執行

class _Text:
    """The consumer behind `capture=True`: keeps the first MAX_CAPTURE bytes, drops the rest, and remembers that it did."""

    def __init__(self):
        self.kept, self.cut = bytearray(), False

    def feed(self, data):
        room = MAX_CAPTURE - len(self.kept)
        self.cut = self.cut or len(data) > room
        self.kept += data[:room]

    def result(self, returncode):
        text = self.kept.decode("utf-8", "replace")
        if self.cut:
            raise OutputTooLong(text, returncode)
        return returncode, text


async def _discard_rest(proc):
    """After the group was killed: read what is left in the pipe, so that its end is seen and the descriptor is closed. A process that left the
    group could still hold the pipe open; it is not waited for longer than DISCARD_SECONDS."""
    async def drain():
        while await proc.stdout.read(CHUNK):
            pass
        await proc.wait()
    try:
        await asyncio.wait_for(drain(), DISCARD_SECONDS)
    except asyncio.TimeoutError:
        pass


async def subprocess_runner(argv, timeout, capture):
    """Runs a command for real: no shell, stdin from /dev/null, stderr discarded. Returns (exit code, stdout text).

    capture says what happens to stdout:
    - False: discarded, the text is "".
    - True: returned as text; more than MAX_CAPTURE bytes raise OutputTooLong (the command still runs to its end).
    - a callable: called with each piece of bytes as it arrives (never more than CHUNK bytes, cut anywhere, also inside a character); the
      text is "". Nothing is kept here, so the output may have any length and the consumer decides what to keep. An exception it raises
      ends the command and goes to the caller. It runs in the event loop, so it must not block.

    On a timeout, a cancellation or a refusing consumer the whole process group is killed; a timeout raises ActionTimeout."""
    text = _Text() if capture is True else None
    consume = text.feed if text is not None else capture
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if consume else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
    except (FileNotFoundError, PermissionError, NotADirectoryError):
        raise SpawnError() from None

    def kill():
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    async def finish():
        if consume:
            while data := await proc.stdout.read(CHUNK):
                consume(data)
        return await proc.wait()
    try:
        rc = await asyncio.wait_for(finish(), timeout)
    except asyncio.TimeoutError:
        kill()
        await proc.wait()
        raise ActionTimeout() from None
    except asyncio.CancelledError:
        kill()
        raise
    except BaseException:                 # the consumer refused
        kill()
        await _discard_rest(proc)
        raise
    return text.result(rc) if text is not None else (rc, "")


class FixtureRunner:
    """測試與模擬場用：不跑任何真的命令。replies 是 {argv 的 tuple: (結束碼, stdout) 或 "timeout" 或 "spawn_failed"}，
    或一個 callable(argv)；沒有登記的 argv 回 (0, "")。calls 記錄每次呼叫（argv, capture）。delay 讓回覆慢一點（秒）。
    `capture` means the same as for subprocess_runner: a callable gets the reply as bytes, and a text over MAX_CAPTURE raises OutputTooLong."""

    def __init__(self, replies=None, delay=0.0):
        self.replies = replies or {}
        self.delay = delay
        self.calls = []

    async def __call__(self, argv, timeout, capture):
        self.calls.append((list(argv), capture))
        if self.delay:
            try:
                await asyncio.wait_for(asyncio.sleep(self.delay), timeout)
            except asyncio.TimeoutError:
                raise ActionTimeout() from None
        r = self.replies(argv) if callable(self.replies) else self.replies.get(tuple(argv), (0, ""))
        if r == "timeout":
            raise ActionTimeout()
        if r == "spawn_failed":
            raise SpawnError()
        rc, out = r
        if callable(capture):
            capture(out.encode("utf-8"))
            return rc, ""
        text = _Text()
        text.feed(out.encode("utf-8"))
        return text.result(rc)


# ---------------------------------------------------------------- 狀態解析

def parse_status(act, out):
    """命令的 stdout → sub 文字（清過）；讀不到回 None。順序：status_map（第一個吻合的）→ status_regex 的第一個 group
    （沒有就用整段吻合）→ 第一個非空行；再套 status_scale（數字乘上倍數、四捨五入成整數）與 sub_prefix／sub_suffix。
    status_map 給的是固定的字，不再加前後綴。"""
    for m in act["status_map"]:
        if m["match"].search(out):
            return clean_sub(m["text"]) or None
    if act["status_regex"] is not None:
        m = act["status_regex"].search(out)
        if not m:
            return None
        raw = m.group(1) if m.re.groups else m.group(0)
        if raw is None:
            return None
    else:
        raw = next((ln.strip() for ln in out.splitlines() if ln.strip()), None)
        if raw is None:
            return None
    if act["status_scale"] is not None:
        try:
            raw = str(int(round(float(raw) * act["status_scale"])))
        except ValueError:
            return None
    return clean_sub(act["sub_prefix"] + raw + act["sub_suffix"]) or None


# ---------------------------------------------------------------- 目錄

class Catalog:
    """builtins：{名稱: async callable() -> sub 文字或 None}，由掛載的節點提供；沒提供的內建來源讀不到（ok＝false）。"""

    def __init__(self, config=None, runner=None, builtins=None, clock=time.time, error=None):
        self.cfg = normalize_config(config)
        self.error = error                    # 設定檔壞掉時的白話原因；此時沒有任何動作，list／run 都回報這個原因
        self._runner = runner or subprocess_runner
        self.builtins = builtins or {}
        self.clock = clock
        self.actions = {a["id"]: a for a in self.cfg["actions"]}
        self.state = {a["id"]: {"sub": None, "ok": a["status"] is None and a["status_builtin"] is None,
                                "fetched_at": None, "task": None, "lock": None, "began": None}
                      for a in self.cfg["actions"]}
        self.running = set()

    @classmethod
    def broken(cls, message, **kw):
        return cls(None, error=message, **kw)

    @property
    def refresh_seconds(self):
        return self.cfg["refresh_seconds"]

    def has_status(self, act):
        return act["status"] is not None or act["status_builtin"] is not None

    # ---- 狀態更新

    def _lock(self, aid):
        st = self.state[aid]
        if st["lock"] is None:           # 在事件迴圈裡才建立（Python 3.10+ 的 Lock 不綁迴圈，但保持一致）
            st["lock"] = asyncio.Lock()
        return st["lock"]

    async def _read_status(self, act):
        """跑一次狀態來源，回傳 sub 文字或 None。任何失敗都是 None（不記錄命令的輸出）。"""
        if act["status_builtin"] is not None:
            fn = self.builtins.get(act["status_builtin"])
            if fn is None:
                return None
            try:
                return clean_sub(await fn()) or None
            except Exception:  # noqa: BLE001  內建來源出事就當讀不到
                return None
        try:
            rc, out = await self._runner(act["status"], act["timeout_seconds"], True)
        except OutputTooLong as e:        # a status is read from the first MAX_CAPTURE bytes (docs/reference/host-actions.md)
            rc, out = e.returncode, e.text
        except (ActionTimeout, SpawnError, OSError):
            return None
        if rc != 0:
            return None
        return parse_status(act, out)

    async def _refresh(self, aid):
        act, st = self.actions[aid], self.state[aid]
        async with self._lock(aid):
            began = time.monotonic()
            sub = await self._read_status(act)
            st["sub"], st["ok"], st["fetched_at"], st["began"] = sub, sub is not None, self.clock(), began

    def _maybe_start(self, aid, now):
        act, st = self.actions[aid], self.state[aid]
        if not self.has_status(act):
            return None
        if st["task"] is not None and not st["task"].done():
            return st["task"]
        if st["fetched_at"] is not None and now - st["fetched_at"] < act["refresh_seconds"]:
            return None
        st["task"] = asyncio.ensure_future(self._refresh(aid))
        return st["task"]

    def start(self):
        """提供者上線時預熱：每個有狀態的動作在背景讀一次，第一次 list 就幾乎總有值。不會一直空轉。"""
        now = self.clock()
        return [self._maybe_start(aid, now) for aid in self.actions]

    # ---- 對外

    async def list(self):
        """該更新狀態的動作在背景更新，最多等 wait_seconds，之後一律回快取。"""
        now = self.clock()
        tasks = [t for t in (self._maybe_start(aid, now) for aid in self.actions) if t is not None]
        if tasks:
            await asyncio.wait(tasks, timeout=self.cfg["wait_seconds"])
        return self.build()

    def build(self):
        out = []
        for aid, act in self.actions.items():
            st = self.state[aid]
            item = {"id": aid, "label": act["label"], "ok": bool(st["ok"]), "runnable": act["run"] is not None}
            if act["zh"]:
                item["zh"] = act["zh"]
            if st["ok"] and st["sub"]:
                item["sub"] = st["sub"]
            if act["confirm"] is not None:
                item["confirm"] = act["confirm"]
            out.append(item)
        return {"actions": out, "now": int(self.clock())}

    async def run(self, aid):
        """執行一個動作。回傳 {ok, message, sub?, error?}。整個過程（命令加事後重讀狀態）不超過 RUN_BUDGET_SECONDS。"""
        if self.error:
            return {"ok": False, "message": "主機動作的設定檔有問題，先修好它", "error": "bad_config"}
        act = self.actions.get(aid) if isinstance(aid, str) else None
        if act is None:
            return {"ok": False, "message": "沒有這個動作", "error": "unknown_action"}
        if act["run"] is None:
            return {"ok": False, "message": "這個動作只是顯示，沒有可執行的命令", "error": "not_runnable"}
        if aid in self.running:
            return {"ok": False, "message": "還在執行", "error": "busy"}
        self.running.add(aid)
        t0 = time.monotonic()
        try:
            try:
                rc, _ = await self._runner(act["run"], act["timeout_seconds"], False)
            except ActionTimeout:
                return {"ok": False, "message": "逾時 %g 秒" % act["timeout_seconds"], "error": "timeout"}
            except (SpawnError, OSError):
                return {"ok": False, "message": "找不到或無法執行這個命令", "error": "spawn_failed"}
            if rc != 0:
                return {"ok": False, "message": "結束碼 %s" % rc, "error": "exit_code"}
            res = {"ok": True, "message": "已執行"}
            if self.has_status(act):
                st = self.state[aid]
                done_at = time.monotonic()
                left = RUN_BUDGET_SECONDS - (time.monotonic() - t0)
                if left > 0.2:
                    task = asyncio.ensure_future(self._refresh(aid))
                    await asyncio.wait([task], timeout=left)      # 來不及就不等：下一次 list 拿得到新值
                if st["began"] is not None and st["began"] >= done_at and st["ok"] and st["sub"]:   # 只回「動作做完之後」才開始讀的值
                    res["sub"] = st["sub"]
            return res
        finally:
            self.running.discard(aid)

    async def close(self):
        for st in self.state.values():
            t = st["task"]
            if t is not None and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass


def from_environment(runner=None, builtins=None, clock=time.time, warn=True):
    """正式用：讀設定檔（EDGEWEAVE_HOST_ACTIONS_CONFIG 或 ~/.config/edgeweave/host-actions.toml；不存在就是空目錄）。
    設定檔有問題時回一個「壞掉的」目錄：沒有動作，list／run 帶白話原因；同時往 stderr 講一次，不讓它安靜地失效。"""
    try:
        return Catalog(load_config_file(), runner=runner, builtins=builtins, clock=clock)
    except ConfigError as e:
        if warn:
            print("host.actions：設定檔有問題，這個能力暫時沒有任何動作：%s" % e, file=sys.stderr, flush=True)
        return Catalog.broken(str(e), runner=runner, builtins=builtins, clock=clock)


def sandbox_catalog(clock=time.time, extra_actions=(), extra_fixtures=None):
    """模擬場、小專案上線前的模擬檢查、vibe 用：固定的示範動作，命令是假的（不碰主機）。
    這些場合跑的是還沒驗證過的 app，絕對不能讓它碰到主機真正的設定檔。
    外掛的提供者可以用 sandbox_host_actions() 多給幾個動作（extra_actions）和它們假命令的輸出（extra_fixtures）。"""
    cfg = {"refresh_seconds": 30, "action": [
        {"id": "queue", "label": "QUEUE", "zh": "佇列", "status": ["demo-queue"], "status_regex": "Q (\\d+)", "sub_prefix": "Q"},
        {"id": "mute", "label": "MUTE", "zh": "靜音", "run": ["demo-mute"], "status": ["demo-vol"],
         "status_map": [{"match": "MUTED", "text": "MUTED"}], "status_regex": "VOL (\\d+)", "sub_suffix": "%"},
    ] + list(extra_actions)}
    fixtures = {("demo-queue",): (0, "Q 7"), ("demo-vol",): (0, "VOL 50"), ("demo-mute",): (0, "")}
    fixtures.update(extra_fixtures or {})
    return Catalog(cfg, runner=FixtureRunner(fixtures), clock=clock)
