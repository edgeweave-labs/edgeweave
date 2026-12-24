"""make check-publish: what must hold before the platform repository is pushed to its public remote.

1. Every submodule pin (gitlink) of the revision being published is a commit that a branch of the submodule's
   public url (.gitmodules) already holds; otherwise a clone of the published platform cannot check it out.
2. Every commit that the publish remote does not hold yet (not only the commits that are not on `main`) passes the
   identity and deny-list rules of tools/check_clean.py.

The tests build throwaway repositories: a bare "public" SDK remote reached through a git `insteadOf` rewrite of the
real public url, and a bare "public" platform remote.
"""
import os
import re
import subprocess
import tempfile
import unittest
import sys
from pathlib import Path

from tests.support import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import check_clean as _check_clean  # noqa: E402  the maintainer identity the tool demands

TOOL = ROOT / "tools" / "check_publish.py"
SDK_URL = "git@github.com:edgeweave-labs/edgeweave-sdk.git"
OK_EMAIL = _check_clean.EXPECTED_COMMITTER_EMAIL    # the maintainer identity the tool demands, address included


class PublishCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="ew-check-publish-")
        self.tmp = Path(self._td.name)
        self.addCleanup(self._td.cleanup)
        self.gitconfig = self.tmp / "gitconfig"
        self.deny = self.tmp / "deny.toml"
        self.deny.write_text('[[deny]]\nname = "test private word"\npattern = "zqprivword"\nhint = "say it in a general way"\n', encoding="utf-8")
        self.env = dict(os.environ)
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "EDGEWEAVE_CONFIG"):
            self.env.pop(k, None)
        self.env.update({
            "GIT_CONFIG_GLOBAL": str(self.gitconfig), "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(self.tmp),
            "EDGEWEAVE_CLEAN_DENY": str(self.deny),
            # the throwaway repos' maintainer is the identity the tool demands; the
            # unpublished-commit cases below vary the address, never the name
            "GIT_AUTHOR_NAME": _check_clean.EXPECTED_COMMITTER_NAME, "GIT_AUTHOR_EMAIL": OK_EMAIL,
            "GIT_COMMITTER_NAME": _check_clean.EXPECTED_COMMITTER_NAME, "GIT_COMMITTER_EMAIL": OK_EMAIL,
        })
        # the public SDK remote, reached through the real public url
        self.sdk_pub = self.tmp / "sdk.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.sdk_pub))
        self.route_sdk_url(self.sdk_pub)
        self.sdk = self.tmp / "sdk"
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.sdk))
        self.sdk_published = self.commit(self.sdk, "a.txt", "one\n", "sdk one")
        self.git(self.sdk, "push", "-q", str(self.sdk_pub), "main")
        self.sdk_local_only = self.commit(self.sdk, "a.txt", "two\n", "sdk two")
        # the platform repository and its public remote
        self.pub = self.tmp / "platform.git"
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.pub))
        self.repo = self.tmp / "platform"
        self.git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        self.git(self.repo, "remote", "add", "origin", str(self.pub))
        (self.repo / ".gitmodules").write_text('[submodule "deps/edgeweave-sdk"]\n\tpath = deps/edgeweave-sdk\n\turl = %s\n' % SDK_URL, encoding="utf-8")
        self.git(self.repo, "add", ".gitmodules")
        self.pin(self.sdk_published)
        self.commit(self.repo, "README.txt", "platform\n", "first")
        self.git(self.repo, "push", "-q", "origin", "main")
        self.git(self.repo, "fetch", "-q", "origin")

    # helpers
    def git(self, cwd, *args, env=None):
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env or self.env)
        self.assertEqual(r.returncode, 0, "git %s: %s" % (" ".join(args), r.stderr))
        return r.stdout.strip()

    def commit(self, repo, name, text, msg, email=OK_EMAIL, committer=None):
        (repo / name).write_text(text, encoding="utf-8")
        self.git(repo, "add", name)
        env = dict(self.env, GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email)
        if committer is not None:
            env["GIT_COMMITTER_NAME"], env["GIT_COMMITTER_EMAIL"] = committer
        self.git(repo, "commit", "-q", "-m", msg, env=env)
        return self.git(repo, "rev-parse", "HEAD")

    def pin(self, sha):
        self.git(self.repo, "update-index", "--add", "--cacheinfo", "160000,%s,deps/edgeweave-sdk" % sha)

    def route_sdk_url(self, target):
        self.gitconfig.write_text('[url "%s"]\n\tinsteadOf = %s\n[protocol "file"]\n\tallow = always\n' % (Path(target).as_uri(), SDK_URL), encoding="utf-8")

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(TOOL), "--root", str(self.repo), *args], cwd=str(self.tmp),
                              capture_output=True, text=True, env=self.env, timeout=120)

    def assertPasses(self, r):
        self.assertEqual(r.returncode, 0, "expected a pass, got:\n" + r.stdout + r.stderr)

    def assertFails(self, r, *needles):
        self.assertEqual(r.returncode, 1, "expected exit 1, got %d:\n%s%s" % (r.returncode, r.stdout, r.stderr))
        out = r.stdout + r.stderr
        for n in needles:
            self.assertIn(n, out)


class PinTests(PublishCase):
    def test_a_pin_on_a_public_branch_passes(self):
        self.assertPasses(self.run_tool())

    def test_a_pin_that_only_exists_locally_fails_and_names_the_submodule_and_commit(self):
        self.pin(self.sdk_local_only)
        self.commit(self.repo, "b.txt", "b\n", "move the sdk pin")
        self.assertFails(self.run_tool(), "deps/edgeweave-sdk", self.sdk_local_only[:10])

    def test_any_public_branch_holding_the_pin_is_enough(self):
        self.pin(self.sdk_local_only)
        self.commit(self.repo, "b.txt", "b\n", "move the sdk pin")
        self.git(self.sdk, "push", "-q", str(self.sdk_pub), "main:feat/next")
        self.assertPasses(self.run_tool())

    def test_an_unreachable_public_url_fails_closed(self):
        self.route_sdk_url(self.tmp / "missing.git")
        self.assertFails(self.run_tool(), "deps/edgeweave-sdk")

    def test_the_revision_to_publish_can_be_named(self):
        self.git(self.repo, "branch", "release")
        self.pin(self.sdk_local_only)
        self.commit(self.repo, "b.txt", "b\n", "move the sdk pin")
        self.assertPasses(self.run_tool("--rev", "release"))
        self.assertFails(self.run_tool("--rev", "main"), self.sdk_local_only[:10])


class UnpublishedCommitTests(PublishCase):
    def test_a_personal_committer_below_the_tip_fails(self):
        # the tip is the maintainer's own commit: the commit under it with a personal
        # no-reply committer (an outsider's commit, a fork, the hosting page's merge
        # button) must still block the publish.
        bad = self.commit(self.repo, "b.txt", "b\n", "work",
                          committer=("someone", "1234567+someone@users.noreply.github.com"))
        self.commit(self.repo, "c.txt", "c\n", "more work")
        self.assertFails(self.run_tool(), bad[:10], "committer")

    def test_a_committer_with_the_maintainers_name_but_a_personal_address_below_the_tip_fails(self):
        # the tip is the maintainer's own commit; under it, a commit whose committer kept the
        # maintainer's name but used a personal no-reply address must still block the publish.
        bad = self.commit(self.repo, "b.txt", "b\n", "work",
                          committer=(_check_clean.EXPECTED_COMMITTER_NAME, "1234567+someone@users.noreply.github.com"))
        self.commit(self.repo, "c.txt", "c\n", "more work")
        self.assertFails(self.run_tool(), bad[:10], "committer")

    def test_a_personal_address_below_the_tip_of_main_fails(self):
        # HEAD is main and the newest commit is fine: check-clean's "new" scope would look at HEAD only
        bad = self.commit(self.repo, "b.txt", "b\n", "work", email="someone@example.com")
        self.commit(self.repo, "c.txt", "c\n", "more work")
        self.assertFails(self.run_tool(), bad[:10], "no-reply")

    def test_a_deny_list_word_in_an_unpublished_message_fails(self):
        bad = self.commit(self.repo, "b.txt", "b\n", "merge zqprivword branch")
        self.commit(self.repo, "c.txt", "c\n", "more work")
        self.assertFails(self.run_tool(), bad[:10], "test private word")

    def test_commits_the_public_remote_already_holds_are_not_checked_again(self):
        self.commit(self.repo, "b.txt", "b\n", "work", email="someone@example.com")
        self.git(self.repo, "push", "-q", "origin", "main")
        self.git(self.repo, "fetch", "-q", "origin")
        self.commit(self.repo, "c.txt", "c\n", "more work")
        self.assertPasses(self.run_tool())


class MakeTargetTests(unittest.TestCase):
    def test_make_check_publish_runs_the_tool_with_the_private_lists_required(self):
        text = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"(?m)^check-publish:", text), "the Makefile has no check-publish target")
        block = text.split("\ncheck-publish:", 1)[1].split("\n\n", 1)[0]
        self.assertIn("tools/check_publish.py", block)
        self.assertIn("--require-private", block)


if __name__ == "__main__":
    unittest.main()
