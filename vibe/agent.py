"""外部 agent 指令：組出命令列、收窄權限、跑起來、把串流輸出一行一行交出去。

指令、模型、旗標都在 config/vibe.toml（agent.argv 等）；這裡只負責把佔位字串換掉，不寫死任何一家的旗標。
權限收窄（給 Claude Code 用的版本）有三層，缺一層都還有另外兩層：
  1. --restricted＋--tools：沒有網路工具、沒有子 agent，檔案工具只准在工作目錄內，不讀使用者／專案設定檔。
  2. --permission-mode dontAsk＋--settings 的 permissions：沒有明確允許的呼叫一律拒絕（不會停下來問人）。
  3. --settings 的 PreToolUse hook（vibe/guard.py）：每次工具呼叫前檢查真實路徑與指令，不合規矩就擋。
另外工作台在每一輪結束後用 git 檢查有沒有越界的變動（見 engine），越界的自動還原並把那一輪標為失敗。
"""
import asyncio
import json
import os
import signal
import sys
import time
import shutil
import uuid
from pathlib import Path

from plugins import offers

PY = sys.executable   # the hook guards with the same interpreter that runs the Hub


def settings_for(root, code_root, app, network=False):
    """Claude Code 的 --settings 內容：權限規則＋PreToolUse hook。"""
    root = str(Path(root).resolve())
    guard = str(Path(code_root).resolve() / "vibe" / "guard.py")
    # 規則只放行讀取類工具（檔案工具本來就被 --restricted 限制在工作目錄內）。Write／Edit／Bash 不在允許清單裡：
    # 只有 hook 檢查過、明確回 allow 的呼叫才會執行；hook 壞了或沒跑起來時這幾個工具一律被拒（dontAsk），不會變成放行。
    # （實測：Claude Code 的 Bash 前綴規則 `Bash(bin/weave *)` 擋不住 `bin/weave pool; echo hacked`，所以不拿它當邊界。）
    r = root.lstrip("/")
    return {
        "permissions": {
            "allow": ["Read", "Glob", "Grep"],
            "deny": ["Read(//%s/**/hub.json)" % r, "Write(//%s/%s/.vibe/**)" % (r, app), "Edit(//%s/%s/.vibe/**)" % (r, app),
                     "Write(//%s/%s/.git/**)" % (r, app), "Edit(//%s/%s/.git/**)" % (r, app),
                     *([] if network else ["WebFetch", "WebSearch"]), "Task", "Agent"],
        },
        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "%s %s%s" % (PY, guard, " --network" if network else ""), "timeout": 10}]}]},
    }


SYSTEM = ("你在 EdgeWeave 工作台的 vibe 模式：使用者只用一句話說想要什麼，你負責做完。"
          "先讀 {code}/AGENTS.md 和 {code}/.agents/skills/weave-app/SKILL.md（裡面的「vibe 模式」一節是這次的流程；範例 app 在 {code}/examples/），照它做。"
          "你只能寫 <小專案>/ 裡的檔案（工作區裡自己那個資料夾，它是自己的 git repo，不要碰 .git；版本由工作台 commit）、只能執行 bin/weave；平台做不到的事用 bin/weave vibe needs 說明，不要自己去改平台。"
          "回覆使用者用繁體中文、白話、一兩句，不貼程式碼。")


NETWORK_SYSTEM = ("網路已開啟：需要品牌或官方圖示時，先用 WebSearch 搜尋官方素材，再用 bin/weave fetch <網址> -o <小專案>/assets/<檔名> "
                  "抓下來，接著用 bin/weave icon 轉成圖示；不要憑記憶手畫。")


def build_command(cfg, *, root, code_root, app, model=None, session=None, resume=False, prompt="", system=None,
                  max_budget=None):
    """回傳 (argv, stdin 文字或 None)。"""
    a = cfg["agent"]
    net = bool(cfg.get("network", {}).get("enabled"))
    tools = list(a["tools"]) + ([t for t in cfg["network"]["tools"] if t not in a["tools"]] if net else [])
    base_system = system or SYSTEM
    sub = {"{tools}": ",".join(tools), "{model}": model or a["model"], "{effort}": a["effort"], "{system}": (base_system + (NETWORK_SYSTEM if net else "")).replace("{code}", str(Path(code_root).resolve())), "{root}": str(root),
           "{settings}": json.dumps(settings_for(root, code_root, app, net), ensure_ascii=False),
           "{max_budget}": str(max_budget if max_budget is not None else cfg["limits"]["max_budget_usd"]),
           "{session}": session or ""}

    def expand(items):
        out = []
        for it in items:
            for k, v in sub.items():
                it = it.replace(k, v)
            out.append(it)
        return out
    argv = expand(a["argv"])
    if session:
        argv += expand(a["resume_argv"] if resume else a["new_session_argv"])
    if a["prompt_via"] == "arg":
        return argv + [prompt], None
    return argv, prompt


def preflight(cfg, env=None):
    """檢查 agent.argv[0]（naming 啟用時再加 naming.argv[0]）在 PATH 上且可執行。
    回傳 [(指令, 解析後路徑或 None)]；給啟動檢查與 doctor 共用，不要在別處重寫 PATH 解析。"""
    path = (env if env is not None else os.environ).get("PATH")
    cmds = []
    for sec, on in (("agent", True), ("naming", bool(cfg.get("naming", {}).get("enabled")))):
        argv = cfg.get(sec, {}).get("argv") or []
        if on and argv and argv[0] not in cmds:
            cmds.append(argv[0])
    return [(c, shutil.which(c, path=path)) for c in cmds]


def build_env(cfg, base=None, **extra):
    """環境：拿掉外層 session 的變數（env_drop_prefixes），再放上這個小專案的 WEAVE_* 。"""
    env = dict(base if base is not None else os.environ)
    drops = cfg["agent"]["env_drop_prefixes"]
    for k in list(env):
        if any(k.startswith(p) for p in drops):
            del env[k]
    env.update({k: str(v) for k, v in extra.items()})
    return env


async def start(argv, **kw):
    """Start an agent command in a process group of its own. Every agent of the platform (vibe rounds, names, model research) starts here and nowhere else, so
    this is where a process that offers no agents (plugins/offers.py) refuses, whatever asked for it."""
    offers.need("agent")
    return await asyncio.create_subprocess_exec(*argv, start_new_session=True, **kw)


class RunResult:
    def __init__(self):
        self.ok = False
        self.text = ""
        self.session_id = None
        self.cost_usd = None
        self.usage = None
        self.turns = 0
        self.agent_ms = None
        self.seconds = 0.0
        self.error = None            # 白話原因（失敗時）
        self.raw_error = None        # 指令原樣的錯誤文字
        self.killed = None           # timeout／max_turns／stopped
        self.denied = 0              # 工具層擋下的次數


class Runner:
    """一次 agent 呼叫。handle 在 self.proc，stop() 會終止整個行程群組。"""

    def __init__(self):
        self.proc = None
        self.stopped = False

    async def run(self, argv, stdin, env, cwd, on_message, timeout, max_turns, raw_path=None):
        res = RunResult()
        t0 = time.monotonic()
        raw = open(raw_path, "w", encoding="utf-8") if raw_path else None
        err_tail = []
        try:
            self.proc = await start(
                argv, stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env, cwd=str(cwd),
                limit=32 * 1024 * 1024)
        except FileNotFoundError:
            res.error = "找不到 agent 指令：%s（config/vibe.toml 的 agent.argv）" % argv[0]
            return res
        except OSError as e:
            res.error = "agent 指令啟動失敗：%s" % e
            return res
        if stdin is not None:
            try:
                self.proc.stdin.write(stdin.encode("utf-8"))
                await self.proc.stdin.drain()
                self.proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass

        async def pump_out():
            async for line in self.proc.stdout:
                text = line.decode("utf-8", "replace").rstrip("\n")
                if raw:
                    raw.write(text + "\n")
                    raw.flush()
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                kind = msg.get("type")
                if kind == "assistant":
                    res.turns += 1
                    if res.turns > max_turns and not res.killed:
                        res.killed = "max_turns"
                        self.kill()
                elif kind == "result":
                    res.text = msg.get("result") or ""
                    res.session_id = msg.get("session_id") or res.session_id
                    res.cost_usd = msg.get("total_cost_usd")
                    res.usage = msg.get("usage")
                    res.agent_ms = msg.get("duration_ms")
                    if msg.get("is_error") or (msg.get("subtype") not in (None, "success")):
                        res.raw_error = res.text or str(msg.get("subtype"))
                        res.error = res.error or "agent 回報錯誤（%s）" % msg.get("subtype")
                    else:
                        res.ok = True
                elif kind == "system" and msg.get("session_id"):
                    res.session_id = msg["session_id"]
                try:
                    on_message(msg)
                except Exception:  # noqa: BLE001  顯示的問題不能害 agent 被中斷
                    pass

        async def pump_err():
            async for line in self.proc.stderr:
                t = line.decode("utf-8", "replace").rstrip()
                if t:
                    err_tail.append(t)
                    del err_tail[:-30]

        tasks = [asyncio.ensure_future(pump_out()), asyncio.ensure_future(pump_err())]
        try:
            await asyncio.wait_for(asyncio.gather(*tasks, self.proc.wait()), timeout)
        except asyncio.TimeoutError:
            res.killed = res.killed or "timeout"
            self.kill()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.proc.wait()
        except asyncio.CancelledError:
            self.kill()
            raise
        finally:
            for t in tasks:
                t.cancel()
            if raw:
                raw.close()
        res.seconds = round(time.monotonic() - t0, 1)
        if self.stopped:
            res.killed = "stopped"
        if res.killed == "timeout":
            res.ok = False
            res.error = "超過 %d 秒還沒做完，已經終止" % timeout
        elif res.killed == "max_turns":
            res.ok = False
            res.error = "超過 %d 個回合還沒做完，已經終止" % max_turns
        elif res.killed == "stopped":
            res.ok = False
            res.error = "已停止"
        elif not res.ok and not res.error:
            code = self.proc.returncode
            res.error = "agent 指令沒有正常結束（結束碼 %s）" % code
        if not res.ok and err_tail and not res.raw_error:
            res.raw_error = "\n".join(err_tail[-8:])
        if raw_path and err_tail:
            Path(str(raw_path) + ".err").write_text("\n".join(err_tail), encoding="utf-8")
        return res

    def kill(self):
        p = self.proc
        if p is None or p.returncode is not None:
            return
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        loop = asyncio.get_event_loop()
        loop.call_later(3.0, self._force)

    def _force(self):
        p = self.proc
        if p is not None and p.returncode is None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def stop(self):
        self.stopped = True
        self.kill()


def new_session():
    return str(uuid.uuid4())
