"""The skill the app-writing agent reads (.agents/skills/weave-app/SKILL.md): its Lua compiles, and it names only commands that this platform has."""
import asyncio
import re
import tempfile
import unittest
from pathlib import Path

from cli import main
from tests.support import ROOT, build
from tests.test_cli_reference import verbs
from vibe import check
from vibe.guard import Guard

SKILL = (ROOT / ".agents" / "skills" / "weave-app" / "SKILL.md").read_text(encoding="utf-8")


class SkillTests(unittest.TestCase):
    def test_the_lua_of_the_skill_compiles(self):
        build("build/weave-rt")
        blocks = re.findall(r"```lua\n(.*?)```", SKILL, re.S)
        self.assertTrue(any("days_from_civil" in b for b in blocks))
        with tempfile.TemporaryDirectory(dir="/var/tmp") as d:
            for i, b in enumerate(blocks):
                (Path(d) / ("%d.lua" % i)).write_text(b, encoding="utf-8")
            self.assertEqual(asyncio.run(check.syntax(Path(d))), [])

    def test_skill_documents_the_vibe_contract(self):
        for must in ("bin/weave vibe check", "bin/weave vibe needs", "bin/weave vibe choice", "`id` must equal the folder name", "do not use git", "host.status"):
            self.assertIn(must, SKILL)

    def test_it_names_only_commands_that_there_are(self):
        have = set(verbs(main.parser()))
        used = set(re.findall(r"(?:bin/)?weave ([a-z][a-z-]*)", SKILL))
        self.assertEqual(sorted(used - have), [])
        vibe = SKILL[SKILL.index("## Vibe mode"):SKILL.index("## Writing the app")]
        for cmd in set(re.findall(r"`bin/weave (vibe [a-z]+)", vibe)):
            Guard(ROOT, "foo").check_bash("bin/weave %s x" % cmd)


if __name__ == "__main__":
    unittest.main()
