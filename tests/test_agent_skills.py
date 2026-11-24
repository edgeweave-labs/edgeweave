"""給 agent 的技能要接得上入口，不然寫了也沒人讀（2026-11-19 3.49 黑屏的教訓寫進 board-bringup 後加的守衛）。"""
import re
import unittest
from pathlib import Path
from tests.paths import TEST_BOARDS  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / ".agents" / "skills"


class SkillIndex(unittest.TestCase):
    def test_every_skill_folder_is_listed_in_the_index(self):
        index = (SKILLS / "README.md").read_text()
        for d in sorted(p for p in SKILLS.iterdir() if p.is_dir()):
            with self.subTest(skill=d.name):
                self.assertTrue((d / "SKILL.md").is_file(), f"{d.name} 沒有 SKILL.md")
                self.assertIn(f"({d.name}/SKILL.md)", index, f"{d.name} 沒列在 .agents/skills/README.md")

    def test_skill_front_matter_has_name_and_description(self):
        for f in sorted(SKILLS.glob("*/SKILL.md")):
            with self.subTest(skill=f.parent.name):
                head = f.read_text().split("---")
                self.assertGreaterEqual(len(head), 3, "缺 front matter")
                self.assertRegex(head[1], r"(?m)^name: " + re.escape(f.parent.name) + r"$")
                self.assertRegex(head[1], r"(?m)^description: \S")


class BoardBringup(unittest.TestCase):
    def test_agents_md_sends_pin_work_through_board_bringup(self):
        self.assertIn(".agents/skills/board-bringup/SKILL.md", (ROOT / "AGENTS.md").read_text())

    def test_weave_device_points_at_board_bringup(self):
        self.assertIn("board-bringup", (SKILLS / "weave-device" / "SKILL.md").read_text())

    def test_each_board_note_matches_a_board_file_and_is_indexed(self):
        skill = (SKILLS / "board-bringup" / "SKILL.md").read_text()
        notes = sorted((SKILLS / "board-bringup" / "boards").glob("*.md"))
        self.assertTrue(notes, "board-bringup 至少要有一塊建檔的板子")
        for n in notes:
            with self.subTest(board=n.stem):
                self.assertTrue((TEST_BOARDS / f"{n.stem}.toml").is_file(), f"{n.name} 對不到 boards/{n.stem}.toml")
                self.assertIn(f"boards/{n.name}", skill, f"{n.name} 沒列在 board-bringup 的「已建檔的板子」")

    def test_board_note_does_not_become_a_second_pin_table(self):
        # 腳位只在 boards/*.toml：實測資料可以提腳位，但不能是一張 `key = 數字` 的腳位表
        for n in (SKILLS / "board-bringup" / "boards").glob("*.md"):
            with self.subTest(board=n.stem):
                self.assertNotRegex(n.read_text(), r"(?m)^\s*(cs|sck|d[0-3]|sda|scl|rst|te)\s*=\s*\d+\s*$")


if __name__ == "__main__":
    unittest.main()
