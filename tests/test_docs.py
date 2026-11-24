"""The documentation of the platform: its links resolve, the root holds only the allowed files, and the documents the rest of the repository points to exist."""
import sys
import unittest

from tests.support import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import check_clean as CC  # noqa: E402
import check_doc_links as L  # noqa: E402


class LinkTests(unittest.TestCase):
    def test_slug_follows_the_github_rule(self):
        self.assertEqual(L.slug("How it fits together"), "how-it-fits-together")
        self.assertEqual(L.slug("`weave` commands (short)"), "weave-commands-short")

    def test_every_relative_link_in_the_documents_resolves(self):
        problems = L.check(ROOT)
        self.assertEqual(problems, [], "\n".join(problems[:30]))

    def test_the_checker_finds_a_broken_link_and_a_broken_anchor(self):
        import shutil
        import tempfile
        from pathlib import Path
        tmp = Path(tempfile.mkdtemp(prefix="edgeweave-links-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "a.md").write_text("# Top\n[ok](b.md#hello) [bad file](nope.md) [bad anchor](b.md#nothing) [web](https://example.org/x) `[code](nope.md)`\n", encoding="utf-8")
        (tmp / "b.md").write_text("# Hello\n\n```\n[in a fence](gone.md)\n```\n", encoding="utf-8")
        got = L.check(tmp)
        self.assertEqual(len(got), 2, got)
        self.assertTrue(any("nope.md" in g for g in got) and any("#nothing" in g for g in got))


class StructureTests(unittest.TestCase):
    def test_the_root_has_only_the_allowed_markdown_files(self):
        self.assertEqual(CC.check_root_docs(ROOT), [])
        names = {p.name for p in ROOT.glob("*.md")}
        self.assertTrue(CC.ROOT_DOCS <= names, sorted(CC.ROOT_DOCS - names))

    def test_the_documentation_tree_has_its_places(self):
        for rel in ("docs/README.md", "docs/architecture.md", "docs/capability-contract.md", "docs/guides", "docs/reference", "docs/design"):
            self.assertTrue((ROOT / rel).exists(), rel)

    def test_no_phase_codes_in_file_names(self):
        import re
        bad = [str(p.relative_to(ROOT)) for p in (ROOT / "docs").rglob("*.md") if re.search(r"(^|[-_/])p[0-9]($|[-_.])", p.name, re.I)]
        self.assertEqual(bad, [])

    def test_agents_md_is_english_and_claude_md_points_at_it(self):
        import re
        text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIsNone(re.search("[\u4e00-\u9fff]", text))
        self.assertIn("AGENTS.md", (ROOT / "CLAUDE.md").read_text(encoding="utf-8"))

    def test_the_english_documents_have_no_chinese_text(self):
        """README, CONTRIBUTING, SECURITY and everything under docs/ except the device notes that a feature branch still works on."""
        import re
        pending = ("docs/superpowers/", "docs/metalio-")        # the Metalio work in progress; translate when that work is merged
        files = [ROOT / n for n in ("README.md", "CONTRIBUTING.md", "SECURITY.md", "AGENTS.md")]
        files += [p for p in sorted((ROOT / "docs").rglob("*.md")) if not str(p.relative_to(ROOT)).startswith(pending)]
        files += sorted((ROOT / ".agents").rglob("*.md"))
        cjk = re.compile("[\u4e00-\u9fff]")
        bad = []
        for p in files:
            fence = False
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if line.lstrip().startswith(("```", "~~~")):
                    fence = not fence
                    continue
                prose = re.sub(r"`[^`]*`", "", line)           # Chinese in code and in inline code is data (a title, a sample text), not prose
                if not fence and cjk.search(prose) and "glossary" not in p.name:
                    bad.append("%s:%d" % (p.relative_to(ROOT), n))
        self.assertEqual(bad[:20], [], "Chinese text in an English document")


if __name__ == "__main__":
    unittest.main()
