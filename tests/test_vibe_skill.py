"""技能檔（.agents/skills/weave-app/SKILL.md 的 vibe 模式）裡給 agent 抄的程式要真的能跑：日期配方在模擬場讀回的畫面上要是對的天數。"""
import asyncio
import datetime
import re
import shutil
import unittest

from tests.support import ROOT, build
from tests.support_vibe import C6_ID, EPAPER_ID, make_workspace, test_config
from vibe import check
from vibe.field import Field

SKILL = (ROOT / ".agents" / "skills" / "weave-app" / "SKILL.md").read_text(encoding="utf-8")

APP = '''id = "foo"
summary = "倒數"
[settings]
target_date = "2099-01-01"
[needs.screen]
kind  = "display.scene"
count = "all"
[needs.clock]
kind  = "host.status"
count = "one"
'''
HARNESS = '''
local y, m, d = weave.settings.target_date:match("^(%d+)-(%d+)-(%d+)$")
local t = today()
for _, s in ipairs(screens) do
  local scene = weave.layout.big_number(s.spec, { title = "DAYS", value = tostring(days_from_civil(tonumber(y), tonumber(m), tonumber(d)) - t),
                                                   unit = "d", footer = weave.settings.target_date })
  local res = s:show(scene)
  if not res.ok then weave.log(res.error) end
end
'''


class SkillRecipeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build("build/libweave_scene.so")
        build("build/weave-rt")

    def test_date_recipe_in_the_skill_gives_the_right_number_of_days(self):
        blocks = re.findall(r"```lua\n(.*?)```", SKILL, re.S)
        recipe = next(b for b in blocks if "days_from_civil" in b and "local function today" in b)
        lua = 'local weave = require "weave"\nlocal screens = weave.need("screen")\n' + recipe + HARNESS
        want = (datetime.date(2099, 1, 1) - datetime.date.today()).days

        async def go():
            root = make_workspace()
            self.addCleanup(shutil.rmtree, root, True)
            d = root / "foo"
            d.mkdir()
            (d / "app.toml").write_text(APP)
            (d / "main.lua").write_text(lua)
            f = Field(root, "foo", test_config(), [EPAPER_ID, C6_ID], code_root=ROOT)
            await f.start()
            try:
                return await check.run_check(f.info, "foo", root / "out/vibe/foo/shots", timeout=8.0, app_dir=d)
            finally:
                await f.stop()
        res = asyncio.run(go())
        self.assertTrue(res["ok"], res["problems"])
        for s in res["screens"]:
            self.assertIn(str(want), s["texts"], "%s：%s" % (s["node"], s["texts"]))
            self.assertIn("2099-01-01", s["texts"])
        # 日期差的驗證用的是今天（本地時區），所以要在今天和 2099-01-01 之間

    def test_skill_documents_the_vibe_contract(self):
        for must in ("bin/weave vibe check", "bin/weave vibe designs", "bin/weave vibe needs", "bin/weave vibe choice",
                     "`id` must equal the folder name", "do not use git", "every PNG with Read", "host.status"):
            self.assertIn(must, SKILL)


if __name__ == "__main__":
    unittest.main()
