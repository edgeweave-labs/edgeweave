"""weave app new：從範本在工作區（edgeweave.toml 的 workspace，預設 ~/.local/share/edgeweave/apps）產生 <name>/。
已存在就拒絕覆蓋；--dry-run 只列出會建立的檔案。使用者的 app 不寫進平台 repo。"""
import re
from pathlib import Path

import plugins

ROOT = Path(__file__).resolve().parent.parent
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")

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
    base = Path(base) if base else plugins.workspace_apps_dir()
    d = base / name
    return d, {"app.toml": APP_TOML.replace("{name}", name), "main.lua": MAIN_LUA.replace("{name}", name)}


def create(name, dry_run=False, base=None):
    """回傳 (目錄, 檔案清單)。名稱不合法或已存在時丟 ValueError。"""
    if not NAME_RE.match(name):
        raise ValueError("app 名稱要是小寫英文開頭、只含小寫英數與 - _（最多 32 字）：%r" % name)
    try:
        d, files = plan(name, base)
    except plugins.PluginError as e:
        raise ValueError(str(e)) from None
    if d.exists():
        raise ValueError("%s 已經存在，不覆蓋。換個名字，或自己先刪掉。" % d)
    if not dry_run:
        if base is None:
            plugins.ensure_workspace()          # 第一次用：建立工作區並 git init，之後 deploy、vibe 才有版本可用
        d.mkdir(parents=True)
        for fn, text in files.items():
            (d / fn).write_text(text, encoding="utf-8")
    return d, sorted(files)
