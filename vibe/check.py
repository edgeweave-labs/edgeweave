"""The check of an app without a device: app.toml is read the way an install reads it, and every Lua file is compiled and not run (`weave-rt --syntax`).

The agent runs it (`bin/weave vibe check`) and the workbench runs it again after every round; it does not take the agent's word. What the app does and what its
picture looks like is not known here: that is seen on a device."""
import asyncio
import re
import time
import tomllib
from pathlib import Path

import i18n
from hub import msg
from hub.apphost import RT_PATH, AppError, load_app

LANG = "zh-TW"        # this feedback is for the vibe agent, which is addressed in Chinese (vibe/agent.py)
SKIP = {".git", ".vibe", "design", "tests"}      # not what an install runs


class CheckError(Exception):
    pass


def problem(kind, text, node=None, sev="error", **extra):
    return {"sev": sev, "kind": kind, "text": text, "node": node, **extra}


def id_problem(app, app_dir):
    """The id in app.toml must be the name of the folder; None when it is, or when the file cannot be read (another check says so)."""
    try:
        got = tomllib.loads((Path(app_dir) / "app.toml").read_text(encoding="utf-8")).get("id")
    except (OSError, ValueError):
        return None
    if got == app:
        return None
    return problem("bad_id", "app.toml 的 id 是「%s」，但這個小專案的資料夾叫「%s」：id 要和資料夾名稱一樣（不要改它）" % (got, app))


async def syntax(app_dir, rt_path=RT_PATH):
    """The syntax errors of the app's Lua files, one sentence each."""
    base = Path(app_dir)
    files = [f for f in sorted(base.rglob("*.lua")) if f.relative_to(base).parts[0] not in SKIP]
    if not files:
        return []
    try:
        p = await asyncio.create_subprocess_exec(str(rt_path), "--syntax", *(str(f) for f in files), stdout=asyncio.subprocess.PIPE)
    except OSError as e:
        raise CheckError("不能檢查 Lua：%s" % e) from None
    out, _ = await p.communicate()
    if p.returncode not in (0, 1):
        raise CheckError("不能檢查 Lua：weave-rt 結束碼 %s" % p.returncode)
    return [re.sub(re.escape(str(base)) + "/?", "", ln) for ln in out.decode("utf-8", "replace").splitlines()]


async def run(app, app_dir, rt_path=RT_PATH):
    """{"ok", "app", "state", "problems", "screens", "logs", "seconds"}: the shape a check on a device has too, with nothing on a screen."""
    t0, problems = time.monotonic(), []
    try:
        load_app(app_dir)
    except (AppError, OSError) as e:
        problems.append(problem("bad_app", i18n.text(msg.say(e.args[0], LANG), LANG) if e.args else str(e)))
    bad = id_problem(app, app_dir)
    if bad:
        problems.append(bad)
    problems += [problem("syntax", ln) for ln in await syntax(app_dir, rt_path)]
    return {"ok": not problems, "app": app, "state": "stopped", "problems": problems, "screens": [], "logs": [], "seconds": round(time.monotonic() - t0, 1)}


def lines(res):
    out = ["小專案 %s：檢查了 app.toml 和 Lua 的寫法" % res["app"]]
    out += ["  問題 " + p["text"] for p in res["problems"]]
    out.append("結論：" + ("通過（沒有執行，畫面要裝到裝置才看得到）" if res["ok"] else "沒通過，修好再跑一次"))
    return out
