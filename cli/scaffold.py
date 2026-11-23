"""weave app new：從範本在工作區（edgeweave.toml 的 workspace；見 weave config）產生 <name>/，並把它做成自己的 git repo
（範本、.gitignore 含 .vibe/、第一個 commit；commit 的身分用使用者自己的 git 設定）。
已存在就拒絕覆蓋；--dry-run 只列出會建立的檔案。使用者的 app 不寫進平台 repo。"""
import re
import shutil
import subprocess
from pathlib import Path

import plugins

ROOT = Path(__file__).resolve().parent.parent
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
RESERVED = {"bin", "out"}        # 工作區裡這兩個名字是 vibe 用的（平台工具的連結、驗證輸出）
GITIGNORE = ".vibe/\n"            # 工作台（vibe）的對話與版本紀錄，不進版控

APP_TOML = '''id = "{name}"
summary = "一句白話：這個 app 做什麼（平台的 app 清單會顯示它）"
tags = ["display"]
# interval_minutes = 15   # 需要定時更新的 app：多久做一次（main.lua 用 weave.settings.interval_minutes 讀）
# [settings]              # app 自己的設定，main.lua 用 weave.settings.<名字> 讀

[needs.screen]            # 所有螢幕（沒有螢幕就啟動失敗）
kind  = "display.scene"
count = "all"

# 想要別的能力就加一段，例如溫度計：
# [needs.temp]
# kind  = "sense.temperature"
# count = "one"           # "one"＝一個；"all"＝全部
# optional = true         # 選用：沒有就是 nil
'''

MAIN_LUA = '''-- {name}：最小可跑的範本。只對「能力」寫：不要出現板子名稱或寬高數字，尺寸從 .spec 讀。
local weave = require "weave"
local screens = weave.need("screen")

for _, s in ipairs(screens) do
  local res = s:show(weave.layout.big_number(s.spec, { title = "{name}", value = 0, unit = "" }))
  if not res.ok then
    weave.log("螢幕 " .. s.node .. " 拒絕了場景：", res.error)
  end
end
'''


def plan(name, base=None):
    base = Path(base) if base else plugins.workspace_dir()
    d = base / name
    return d, {"app.toml": APP_TOML.replace("{name}", name), "main.lua": MAIN_LUA.replace("{name}", name), ".gitignore": GITIGNORE}


def _git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd)] + list(args), capture_output=True, text=True)


def _check_identity(base):
    """The commit is made with the user's own git settings (user.name, user.email); the platform has none of its own.
    Say so before anything is created when git has no identity to use."""
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        r = _git(base, "var", var)
        if r.returncode != 0:
            why = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else var
            raise ValueError("git 不知道你是誰，沒辦法做第一個 commit。先設定：git config --global user.name \"你的名字\"、"
                             "git config --global user.email \"你的信箱\"（%s）" % why)


def create(name, dry_run=False, base=None):
    """建立 <工作區>/<name>/ 並把它做成一個 git repo（範本＋.gitignore＋第一個 commit）。回傳 (目錄, 檔案清單)。
    名稱不合法或已存在時丟 ValueError。"""
    if not NAME_RE.match(name) or name in RESERVED:
        raise ValueError("app 名稱要是小寫英文開頭、只含小寫英數與 - _（最多 32 字），而且不能是 %s：%r" % ("、".join(sorted(RESERVED)), name))
    try:
        d, files = plan(name, base)
    except plugins.PluginError as e:
        raise ValueError(str(e)) from None
    if d.exists():
        raise ValueError("%s 已經存在，不覆蓋。換個名字，或自己先刪掉。" % d)
    if not dry_run:
        root = Path(base) if base else plugins.workspace_dir()          # 第一次用：建立工作區資料夾
        root.mkdir(parents=True, exist_ok=True)
        _check_identity(root)
        d.mkdir(parents=True)
        try:
            for fn, text in files.items():
                (d / fn).write_text(text, encoding="utf-8")
            for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "新增 app：%s（範本）" % name]):
                r = _git(d, *cmd)
                if r.returncode != 0:
                    raise ValueError("git %s 失敗：%s" % (cmd[0], r.stderr.strip()[:300]))
        except (ValueError, OSError):
            shutil.rmtree(d, ignore_errors=True)               # 不留下做到一半的 app
            raise
    return d, sorted(files)
