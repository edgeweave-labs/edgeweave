"""make check-clean: the generic rules of tools/check_clean.py, the deny lists that live outside the repository, and the platform repository itself.

The tool knows no private word. The tests use an invented word (WORD below) and write their own temporary deny list."""
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.support import ROOT

sys.path.insert(0, str(ROOT / "tools"))
import check_clean as C  # noqa: E402

WORD = "secretproj"
DENY_TOML = '''
[[deny]]
name = "invented project"
pattern = '(?<![A-Za-z0-9_])%s'
hint = "describe it generically"

[[deny]]
name = "exact case only"
pattern = "ONLYUPPER"
case_sensitive = true
''' % WORD
GIT_ENV = {"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def ip(*octets):
    return ".".join(str(o) for o in octets)


def findings(text, deny=()):
    return [f[1] for f in C.scan_text("x.md", text, deny)]


def run_main(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = C.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


class TmpCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="edgeweave-clean-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.deny = self.tmp / "deny.toml"
        self.deny.write_text(DENY_TOML, encoding="utf-8")
        self.tree = self.tmp / "tree"
        self.tree.mkdir()
        self.saved = {k: os.environ.get(k) for k in (C.DENY_ENV, C.CONFIG_ENV)}
        os.environ.pop(C.DENY_ENV, None)
        os.environ[C.CONFIG_ENV] = str(self.tmp / "none.toml")          # no settings file: nothing is configured unless a test says so

        def restore():
            for k, v in self.saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)


class GenericRuleTests(unittest.TestCase):
    def test_every_private_network_range_is_found(self):
        for a in (ip(10, 0, 0, 1), ip(10, 255, 1, 2), ip(172, 16, 0, 1), ip(172, 31, 255, 254), ip(192, 168, 0, 1), ip(192, 168, 3, 7),
                  ip(100, 64, 0, 1), ip(100, 82, 1, 2), ip(100, 127, 255, 254)):
            self.assertIn("private network address", findings("connect to %s:7788" % a), a)

    def test_public_and_documentation_addresses_are_not_flagged(self):
        for a in (ip(192, 0, 2, 10), ip(198, 51, 100, 7), ip(203, 0, 113, 9), ip(100, 63, 0, 1), ip(100, 128, 0, 1), ip(172, 15, 0, 1),
                  ip(172, 32, 0, 1), ip(127, 0, 0, 1), ip(0, 0, 0, 0), ip(93, 184, 216, 34), ip(192, 169, 0, 1), ip(11, 0, 0, 1)):
            self.assertEqual(findings("address %s" % a), [], a)
        self.assertEqual(findings("version 1.2.3 and 300.1.1.1"), [])

    def test_secret_formats_are_found(self):
        key = "-----BEGIN " + "RSA PRIVATE KEY-----"
        cases = {"private key": key, "access token": "token ghp_" + "a" * 36, "api key": "key AKIA" + "A" * 16,
                 "bearer token": "Authorization: Bearer " + "x" * 30}
        for rule, text in cases.items():
            self.assertIn(rule, findings(text), text)
        self.assertEqual(findings("Bearer token handling, bearer of good news"), [])

    def test_the_address_of_a_device_is_found_whole_and_cut_short(self):
        parts = ["a4", "cf", "12", "9b", "7e", "2d"]                             # invented; joined here so that this file passes its own check
        for sep in ":-_":
            for n in (4, 5, 6):
                for text in (sep.join(parts[:n]), sep.join(parts[:n]).upper(), "usb-Maker_serial_unit_%s-if00" % sep.join(parts[:n]), "node_" + sep.join(parts[:n])):
                    self.assertEqual(["hardware address of a device"], findings(text), text)
        for text in (":".join(parts[:4] + ["7e2"]), ":".join(parts[:5] + ["2"]), ":".join(parts + ["00", "01"]), "02:00:5e:" + ":".join(parts[3:])):
            self.assertEqual(["hardware address of a device"], findings(text), text)

    def test_an_address_that_shows_it_is_made_up_passes_and_so_does_what_is_not_an_address(self):
        for text in ("AA:BB:CC:DD:EE:0F", "BB:CC:DD:EE:FF", "aa-bb-cc-dd-ee-ff", "02:00:5e:00:00:01", "70:04:1d", "70:04:1D:00:00:02", "unit_00:11:22:33:44:55", "FF:FF:FF:FF:FF:FF",
                     "at 10:05:30", "2026-12-23-10-11-12", "10-20-30-40", "12:34:56:78", ":".join(["9b"] * 20), "8f14e45f-ceea-467a-9575-3dbb2a1c1d1e", "2001:db8::a4:cf"):
            self.assertEqual([], findings(text), text)

    def test_a_smart_home_entity_with_a_serial_number_is_found(self):
        for domain, name in (("light", "maker_cn_12" + "3456789_model_light"), ("sensor", "plug_0x00158d00" + "01abcdef_power"), ("switch", "a4cf12" + "9b7e2d")):
            self.assertEqual(["smart-home entity of a real device"], findings('x = "%s.%s"' % (domain, name)), name)
        for text in ("light.desk", "sensor.edgeweave_e1002_1_temperature", "weather.forecast_home", "sensor.year_2026", "self.light.x123456", "example.a123456"):
            self.assertEqual([], findings(text), text)

    def test_a_link_to_a_private_page_is_found(self):
        for link in ("claude.ai/" + "artifact/Abc_123xyz", "claude.ai/" + "public/artifacts/0123abcd", "chatgpt.com/" + "share/abcdef12", "docs.google.com/" + "document/d/abcdefghij123",
                     "www.figma.com/" + "design/abc123DEF"):
            self.assertEqual(["link to a private page"], findings("the design: https://%s (draft)" % link), link)
        self.assertEqual([], findings("https://claude.ai/ and https://claude.ai/code, https://docs.google.com/"))

    def test_there_is_no_way_to_silence_a_finding(self):
        deny = C.load_deny_file(self._deny())
        for text in ("%s  # noqa" % WORD, "# check-clean: ignore\n%s" % WORD, "<!-- allow -->%s" % WORD):
            self.assertIn("invented project", findings(text, deny))

    def _deny(self):
        d = Path(tempfile.mkdtemp(prefix="edgeweave-clean-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / "d.toml").write_text(DENY_TOML, encoding="utf-8")
        return d / "d.toml"


class DenyListTests(TmpCase):
    def test_rules_load_and_match(self):
        deny = C.load_deny_file(self.deny)
        self.assertEqual([r[0] for r in deny], ["invented project", "exact case only"])
        self.assertEqual(deny[0][2], "describe it generically")
        self.assertEqual(findings("runs on %s today" % WORD.upper(), deny), ["invented project"])          # ignores case by default
        self.assertEqual(findings("ONLYUPPER and onlyupper", deny), ["exact case only"])                      # case_sensitive = true
        self.assertEqual(findings("a my_%s" % WORD, deny), [])                                          # the rule's own word boundary decides
        self.assertEqual(findings("a perfectly ordinary line", deny), [])

    def test_bad_lists_are_errors(self):
        for text in ("this is = = not toml", '[[deny]]\nname = "x"\n', '[[deny]]\npattern = "x"\n', '[[deny]]\nname = "x"\npattern = "("\n'):
            self.deny.write_text(text, encoding="utf-8")
            with self.assertRaises(C.DenyError, msg=text):
                C.load_deny_file(self.deny)
        with self.assertRaises(C.DenyError):
            C.load_deny_file(self.tmp / "missing.toml")

    def test_the_lists_come_from_the_environment_or_the_settings_file(self):
        self.assertEqual(C.configured_deny_files(), ([], ""))
        cfg = self.tmp / "edgeweave.toml"
        os.environ[C.CONFIG_ENV] = str(cfg)
        cfg.write_text('clean_deny = ["%s", "~/x.toml"]\n' % self.deny, encoding="utf-8")
        files, src = C.configured_deny_files()
        self.assertEqual((files, src), ([self.deny, Path.home() / "x.toml"], "edgeweave.toml"))
        cfg.write_text('clean_deny = "%s"\n' % self.deny, encoding="utf-8")                          # a single path is accepted too
        self.assertEqual(C.configured_deny_files()[0], [self.deny])
        cfg.write_text("clean_deny = 3\n", encoding="utf-8")
        with self.assertRaises(C.DenyError):
            C.configured_deny_files()
        os.environ[C.DENY_ENV] = os.pathsep.join(("/a.toml", "/b.toml"))                               # the environment variable wins
        self.assertEqual(C.configured_deny_files(), ([Path("/a.toml"), Path("/b.toml")], "environment variable EDGEWEAVE_CLEAN_DENY"))

    def test_weave_config_set_writes_what_the_check_reads(self):
        cfg = self.tmp / "edgeweave.toml"
        env = dict(os.environ, EDGEWEAVE_CONFIG=str(cfg))
        r = subprocess.run([sys.executable, str(ROOT / "bin/weave"), "config", "set", "clean_deny", str(self.deny)], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        os.environ[C.CONFIG_ENV] = str(cfg)
        self.assertEqual(C.configured_deny_files(), ([self.deny], "edgeweave.toml"))
        r = subprocess.run([sys.executable, str(ROOT / "bin/weave"), "config", "--json"], capture_output=True, text=True, env=env)
        self.assertIn('"clean_deny"', r.stdout)


class TreeTests(TmpCase):
    def test_a_tree_with_a_denied_word_fails_and_a_clean_one_passes(self):
        deny = C.load_deny_file(self.deny)
        (self.tree / "a.txt").write_text("hello\n", encoding="utf-8")
        self.assertEqual(C.scan_tree(self.tree, deny), [])
        (self.tree / "b.txt").write_text("run on %s\n" % WORD, encoding="utf-8")
        self.assertEqual(len(C.scan_tree(self.tree, deny)), 1)
        self.assertEqual(C.scan_tree(self.tree), [])                                    # without the list the word is not known
        self.assertEqual(run_main("--root", str(self.tree), "--no-history", "--deny", str(self.deny))[0], 1)
        (self.tree / "b.txt").write_text("run on the host\n", encoding="utf-8")
        self.assertEqual(run_main("--root", str(self.tree), "--no-history", "--deny", str(self.deny))[0], 0)

    def test_file_names_count_and_binary_files_are_skipped(self):
        deny = C.load_deny_file(self.deny)
        (self.tree / (WORD + "-notes.md")).write_text("x\n", encoding="utf-8")
        self.assertEqual(len(C.scan_tree(self.tree, deny)), 1)
        (self.tree / (WORD + "-notes.md")).unlink()
        (self.tree / "img.bin").write_bytes(b"\0\1" + WORD.encode())
        self.assertEqual(C.scan_tree(self.tree, deny), [])

    def test_a_private_address_in_a_file_fails_without_any_list(self):
        (self.tree / "n.md").write_text("hub at %s\n" % ip(192, 168, 1, 20), encoding="utf-8")
        rc, out, _ = run_main("--root", str(self.tree), "--no-history")
        self.assertEqual(rc, 1)
        self.assertIn("private network address", out)

    def test_examples_hold_example_apps_only(self):
        ex = self.tree / "examples"
        (ex / "good").mkdir(parents=True)
        (ex / "good" / "app.toml").write_text('id = "good"\nexample = true\n', encoding="utf-8")
        (ex / "mine").mkdir()
        (ex / "mine" / "app.toml").write_text('id = "mine"\n', encoding="utf-8")
        (ex / "empty").mkdir()
        problems = C.check_examples(self.tree)
        self.assertEqual(sorted(p.split(":")[0] for p in problems), ["examples/empty", "examples/mine"])

    def test_the_root_holds_only_the_allowed_documents(self):
        for name in sorted(C.ROOT_DOCS):
            (self.tree / name).write_text("x\n", encoding="utf-8")
        (self.tree / "Makefile").write_text("all:\n", encoding="utf-8")
        (self.tree / "docs").mkdir()
        (self.tree / "docs" / "plan.md").write_text("fine below docs/\n", encoding="utf-8")
        self.assertEqual(C.check_root_docs(self.tree), [])
        for stray in ("SPEC-P1.md", "DESIGN.md", "notes.md", "TODO.MD"):
            (self.tree / stray).write_text("x\n", encoding="utf-8")
        problems = C.check_root_docs(self.tree)
        self.assertEqual(sorted(p.split(":")[0] for p in problems), ["DESIGN.md", "SPEC-P1.md", "TODO.MD", "notes.md"])
        self.assertEqual(run_main("--root", str(self.tree), "--no-history")[0], 1)
        # the one temporary exception is spelled out in the tool
        self.assertEqual(C.ROOT_DOCS_TEMPORARY, {"SPEC-METALIO.md"})


class SubmoduleTests(TmpCase):
    POLICY = {"allowed_emails": [], "public_submodule_urls": ["github.com/example-org/lib", "github.com/example-org/other"]}

    def gitmodules(self, *urls):
        (self.tree / ".gitmodules").write_text("".join('[submodule "m%d"]\n\tpath = deps/m%d\n\turl = %s\n' % (i, i, u) for i, u in enumerate(urls)), encoding="utf-8")

    def test_public_urls_pass_in_any_spelling(self):
        self.gitmodules("git@github.com:example-org/lib.git", "https://github.com/example-org/other", "https://GitHub.com/example-org/lib.git/",
                        "ssh://git@github.com/example-org/other.git")
        self.assertEqual(C.check_submodules(self.tree, self.POLICY), [])

    def test_other_urls_are_refused(self):
        self.gitmodules("git@github.com:example-org/lib.git", "git@github.com:example-org/private-thing.git", "https://example.net/x.git",
                        "../sibling", "/srv/git/lib.git", "file:///srv/git/lib.git")
        got = C.check_submodules(self.tree, self.POLICY)
        self.assertEqual(len(got), 5, got)
        self.assertTrue(all(".gitmodules:" in g for g in got))

    def test_no_gitmodules_no_problem(self):
        self.assertEqual(C.check_submodules(self.tree, self.POLICY), [])

    def test_the_policy_file_of_the_repository_lists_public_repositories_only(self):
        pol = C.load_policy()
        self.assertTrue(pol["public_submodule_urls"])
        for u in pol["public_submodule_urls"]:
            self.assertTrue(u.startswith("github.com/edgeweave-labs/"), u)
        self.assertEqual(C.check_submodules(ROOT, pol), [])


class EmailTests(unittest.TestCase):
    def test_no_reply_addresses_and_listed_ones_pass(self):
        for e in ("12345+someone@users.noreply.github.com", "noreply@github.com", "no-reply@example.org", "NoReply@Example.org"):
            self.assertTrue(C.email_ok(e), e)
        for e in ("someone@gmail.com", "someone@example.org", "evil.noreply@gmail.com", "noreply.person@example.org", ""):
            self.assertFalse(C.email_ok(e), e)
        self.assertTrue(C.email_ok("Dev@Example.org", ["dev@example.org"]))
        self.assertTrue(C.email_ok("anyone@corp.example", ["*@corp.example"]))
        self.assertFalse(C.email_ok("anyone@other.example", ["*@corp.example"]))


class CommitTests(TmpCase):
    def git(self, *a, env=None):
        r = subprocess.run(["git", "-C", str(self.tree)] + list(a), capture_output=True, text=True, env={**GIT_ENV, **(env or {})})
        self.assertEqual(r.returncode, 0, r.stderr)

    @staticmethod
    def who(name, email, cname="EdgeWeave Labs", cemail=None):
        return {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": cname, "GIT_COMMITTER_EMAIL": cemail or email}

    def test_a_personal_account_as_committer_passes_unless_the_maintainer_is_required(self):
        """反例：作者正確，提交者是個人的 no-reply 帳號 → 平時不紅（外人、合併按鈕、fork 都長這樣），
        只有維護者推送前檢查（require_maintainer）才紅。"""
        self.git("init", "-q", "-b", "main")
        (self.tree / "f").write_text("1\n")
        self.git("add", "f")
        self.git("commit", "-q", "-m", "work", env=self.who(
            "EdgeWeave Labs", "319481507+edgeweave-labs@users.noreply.github.com",
            cname="someone", cemail="1234567+someone@users.noreply.github.com"))
        self.assertEqual(C.check_commits(self.tree), [])
        got = C.check_commits(self.tree, require_maintainer=True)
        self.assertEqual(len(got), 1, got)
        self.assertTrue(any("committer" in g for g in got), got)

    def test_the_maintainers_name_with_a_personal_address_as_committer_fails_only_when_required(self):
        """提交者名稱是維護者、信箱卻是個人的 no-reply：平時不紅（外人、合併按鈕、fork 都長這樣），
        只有維護者推送前檢查（require_maintainer，信箱精確比對）才紅。"""
        self.git("init", "-q", "-b", "main")
        (self.tree / "f").write_text("1\n")
        self.git("add", "f")
        self.git("commit", "-q", "-m", "work", env=self.who(
            "EdgeWeave Labs", "319481507+edgeweave-labs@users.noreply.github.com",
            cname="EdgeWeave Labs", cemail="1234567+someone@users.noreply.github.com"))
        self.assertEqual(C.check_commits(self.tree), [])
        got = C.check_commits(self.tree, require_maintainer=True)
        self.assertEqual(len(got), 1, got)
        self.assertTrue(any("committer" in g for g in got), got)

    def test_a_merge_button_commit_passes_unless_the_maintainer_is_required(self):
        """真的合併提交：作者是按按鈕的人，提交者是 GitHub → 平時不紅，維護者推送前檢查才紅。"""
        me = self.who("EdgeWeave Labs", "319481507+edgeweave-labs@users.noreply.github.com")
        self.git("init", "-q", "-b", "main")
        (self.tree / "f").write_text("1\n")
        self.git("add", "f")
        self.git("commit", "-q", "-m", "start", env=me)
        self.git("checkout", "-q", "-b", "outsider")
        (self.tree / "f").write_text("2\n")
        self.git("commit", "-q", "-am", "from a fork", env=self.who(
            "someone", "1234567+someone@users.noreply.github.com",
            cname="someone", cemail="1234567+someone@users.noreply.github.com"))
        self.git("checkout", "-q", "main")
        self.git("merge", "--no-ff", "-q", "-m", "merge the fork", "outsider", env={
            **GIT_ENV, "GIT_AUTHOR_NAME": "EdgeWeave Labs",
            "GIT_AUTHOR_EMAIL": "319481507+edgeweave-labs@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "GitHub", "GIT_COMMITTER_EMAIL": "noreply@github.com"})
        got = C.check_commits(self.tree)
        self.assertEqual(got, [], got)
        got = C.check_commits(self.tree, require_maintainer=True)
        self.assertEqual(len(got), 1, got)
        self.assertIn("committer", got[0])

    def test_commit_authors_are_checked(self):
        self.git("init", "-q", "-b", "main")
        (self.tree / "f").write_text("1\n")
        self.git("add", "f")
        bad = self.who("x", "someone@gmail.com")
        good = self.who("x", "1+x@users.noreply.example")
        self.git("commit", "-q", "-m", "old", env=bad)
        self.assertEqual(len(C.check_commits(self.tree)), 1)                     # on main: the newest commit is checked (the committer is only judged with require_maintainer)
        self.assertEqual(C.check_commits(self.tree, allowed_emails=["someone@gmail.com"]), [])   # an allowed address passes (an outside contributor)
        self.git("checkout", "-q", "-b", "work")
        (self.tree / "f").write_text("2\n")
        self.git("commit", "-q", "-am", "new", env=good)
        self.assertEqual(C.check_commits(self.tree), [])                          # on a branch: only commits that are not on main (older history is not judged)
        self.assertEqual(len(C.check_commits(self.tree, "all")), 1)               # --history all judges every commit
        (self.tree / "f").write_text("3\n")
        self.git("commit", "-q", "-am", "new bad", env=bad)
        self.assertEqual(len(C.check_commits(self.tree)), 1)

    def test_names_and_messages_of_new_commits_are_checked_against_the_lists(self):
        deny = C.load_deny_file(self.deny)
        self.git("init", "-q", "-b", "main")
        (self.tree / "f").write_text("1\n")
        self.git("add", "f")
        self.git("commit", "-q", "-m", "first", env=self.who("x", "1+x@users.noreply.example"))
        self.git("checkout", "-q", "-b", "work")
        (self.tree / "f").write_text("2\n")
        self.git("commit", "-q", "-am", "work on %s" % WORD, env=self.who("x", "1+x@users.noreply.example"))
        got = C.check_commits(self.tree, deny=deny)
        self.assertEqual(len(got), 1, got)
        self.assertIn("message", got[0])
        (self.tree / "f").write_text("3\n")
        self.git("commit", "-q", "-am", "plain", env=self.who("the %s person" % WORD, "1+x@users.noreply.example"))
        got = C.check_commits(self.tree, deny=deny)
        self.assertEqual(len(got), 2, got)
        self.assertTrue(any("author/committer" in g for g in got))

    def test_a_message_may_not_hold_what_a_file_may_not_hold(self):
        self.git("init", "-q", "-b", "main")
        (self.tree / "f").write_text("1\n")
        self.git("add", "f")
        self.git("commit", "-q", "-m", "tried on light.maker_12" + "3456789 at " + ip(10, 1, 2, 3), env=self.who("x", "1+x@users.noreply.example"))
        got = C.check_commits(self.tree)
        self.assertEqual(2, len(got), got)
        self.assertTrue(all("in the message" in g for g in got), got)


class MainTests(TmpCase):
    def setUp(self):
        super().setUp()
        (self.tree / "a.txt").write_text("hello\n", encoding="utf-8")

    def test_without_a_list_the_run_says_so_and_still_passes(self):
        rc, out, err = run_main("--root", str(self.tree), "--no-history")
        self.assertEqual(rc, 0)
        self.assertIn("only generic rules ran", err)
        self.assertIn("check-clean: ok", out)
        self.assertNotIn("private rules", out)

    def test_require_private_fails_without_a_list(self):
        rc, _, err = run_main("--root", str(self.tree), "--no-history", "--require-private")
        self.assertEqual(rc, 1)
        self.assertIn("only generic rules ran", err)

    def test_with_a_list_the_run_counts_the_rules_and_the_lists(self):
        rc, out, err = run_main("--root", str(self.tree), "--no-history", "--require-private", "--deny", str(self.deny))
        self.assertEqual(rc, 0, err)
        self.assertIn("checked with 2 private rules from 1 lists", out)
        self.assertNotIn("only generic rules ran", err)

    def test_lists_from_the_environment_and_the_settings_file_are_used(self):
        other = self.tmp / "other.toml"
        other.write_text('[[deny]]\nname = "third"\npattern = "thirdword"\n', encoding="utf-8")
        os.environ[C.DENY_ENV] = os.pathsep.join((str(self.deny), str(other)))
        rc, out, _ = run_main("--root", str(self.tree), "--no-history", "--require-private")
        self.assertEqual((rc, "checked with 3 private rules from 2 lists" in out), (0, True), out)
        os.environ.pop(C.DENY_ENV)
        cfg = self.tmp / "edgeweave.toml"
        cfg.write_text('clean_deny = ["%s"]\n' % other, encoding="utf-8")
        os.environ[C.CONFIG_ENV] = str(cfg)
        (self.tree / "a.txt").write_text("has thirdword in it\n", encoding="utf-8")
        rc, out, _ = run_main("--root", str(self.tree), "--no-history")
        self.assertEqual(rc, 1)
        self.assertIn("third", out)

    def test_a_configured_list_that_is_missing_or_broken_is_an_error_not_a_skip(self):
        os.environ[C.DENY_ENV] = str(self.tmp / "gone.toml")
        rc, _, err = run_main("--root", str(self.tree), "--no-history")
        self.assertEqual(rc, 1)
        self.assertIn("gone.toml", err)
        self.deny.write_text("not = = toml", encoding="utf-8")
        rc, _, err = run_main("--root", str(self.tree), "--no-history", "--deny", str(self.deny))
        self.assertEqual(rc, 1)

    def test_the_findings_never_print_the_rule_itself(self):
        (self.tree / "a.txt").write_text("run on %s\n" % WORD, encoding="utf-8")
        rc, out, _ = run_main("--root", str(self.tree), "--no-history", "--deny", str(self.deny))
        self.assertEqual(rc, 1)
        self.assertIn("invented project", out)
        self.assertNotIn("(?<!", out)                                               # the finding names the rule and the line, not the pattern


class NoAccountsTests(TmpCase):
    """The workbench of this repository has no accounts: whoever needs them puts a program of their own in front (`front`). The samples are put together
    here from parts, because this file is scanned too."""
    SAMPLES = [("workbench/x.py", 'res.headers["Set-' + 'Cookie"] = "a=b"'), ("workbench/x.py", "from http.cookies import Simple" + "Cookie"),
               ("hub/x.py", "import arg" + "on2"), ("hub/x.py", "hashlib.sc" + "rypt(b'')"), ("cli/x.py", 'ISSUER = "https://acc' + 'ounts.google.com"'),
               ("cli/x.py", "GOOGLE_OA" + "UTH = 1"), ("config/x.toml", "client_" + 'secret = "x"'), ("docs/x.md", "Open" + "ID Connect"), ("tests/x.py", "claims from the id_" + "token"),
               ("workbench/x.py", '@get("/lo' + 'gin")'), ("workbench/static/x.js", "fetch('/api/lo" + "gout')"), ("workbench/static/x.js", "h('input', { type: 'pass" + "word' })"),
               ("workbench/static/x.html", '<input type="pass' + 'word">'), ("i18n/en/x.json", '"app.x": "Log ' + 'in"'), ("i18n/en/x.json", '"app.x": "Sign ' + 'in with Google"'),
               ("i18n/en/x.json", '"app.x": "Forgot your pass' + 'word?"'), ("i18n/zh-TW/x.json", '"app.x": "登' + '入"'), ("i18n/zh-TW/x.json", '"app.x": "登' + '出"'),
               ("i18n/zh-TW/x.json", '"app.x": "使用 Google 帳號' + '登入"')]

    def test_each_part_of_a_login_is_found_wherever_it_is(self):
        for rel, text in self.SAMPLES:
            with self.subTest(text):
                p = self.tree / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("first\n" + text + "\n", encoding="utf-8")
                got = C.scan_tree(self.tree)
                p.unlink()
                self.assertEqual(1, len(got), got)
                self.assertIn("%s:2: accounts and logins" % rel, got[0])

    def test_a_file_that_is_named_after_it_is_found(self):
        for name in ("workbench/lo" + "gin.py", "workbench/static/lo" + "gin.html", "hub/oi" + "dc.py", "workbench/acc" + "ounts/x.py"):
            p = self.tree / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x\n", encoding="utf-8")
            self.assertTrue(any("in the file name" in f for f in C.scan_tree(self.tree)), name)
            p.unlink()

    def test_saying_that_there_is_no_login_is_fine(self):
        for text in ("There is no login; do not put it on an open network.", "注意：沒有登入。", "loginctl enable-linger", "a service, a login item", "for log in logs:", "who = getpass.getuser()",
                     "the co" + "author of a commit", '("Set-' + 'Cookie", "a=b")', "Invalid API key · Please run /lo" + "gin", "node keys (HMAC), hub/auth.py"):
            self.assertEqual([], C.scan_accounts("i18n/en/x.json", text), text)

    def test_unpublished_history_counts_too(self):
        """Added in one commit and taken out in the next: the tree is clean, what would be published is not."""
        def git(*a):
            r = subprocess.run(["git", "-c", "user.name=n", "-c", "user.email=n@users.noreply.github.com", *a], cwd=self.tree, capture_output=True, text=True, env=GIT_ENV)
            self.assertEqual(0, r.returncode, r.stderr)
            return r.stdout.strip()
        git("init", "-q", "-b", "main")
        (self.tree / "a.py").write_text("a = 1\n", encoding="utf-8")
        git("add", "."), git("commit", "-qm", "one")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual([], C.check_added_lines(self.tree, ["HEAD", "--not", "--remotes=origin"]))
        (self.tree / "a.py").write_text("a = 1\nimport arg" + "on2\n", encoding="utf-8")
        git("commit", "-qam", "two")
        bad = git("rev-parse", "HEAD")
        (self.tree / "a.py").write_text("a = 1\n", encoding="utf-8")
        git("commit", "-qam", "three")
        self.assertEqual([], C.scan_tree(self.tree))
        got = C.check_added_lines(self.tree, ["HEAD", "--not", "--remotes=origin"])
        self.assertEqual(1, len(got), got)
        self.assertIn("commit %s: a.py: accounts and logins" % bad[:10], got[0])
        (self.tree / "a.py").write_text("a = 1\nlamp = 'light.maker_12" + "3456789'\nb = '%s'\n" % WORD, encoding="utf-8")
        git("commit", "-qam", "four")
        (self.tree / "a.py").write_text("a = 1\n", encoding="utf-8")
        git("commit", "-qam", "five")
        got = C.check_added_lines(self.tree, ["HEAD", "--not", "--remotes=origin"], C.load_deny_file(self.deny))
        self.assertEqual(["accounts and logins", "invented project", "smart-home entity"],
                         sorted(next(w for w in ("accounts and logins", "invented project", "smart-home entity") if w in g) for g in got), got)


class RepositoryTests(unittest.TestCase):
    def test_the_platform_repository_is_clean_by_the_generic_rules(self):
        pol = C.load_policy()
        problems = C.scan_tree(ROOT) + C.check_examples(ROOT) + C.check_root_docs(ROOT) + C.check_submodules(ROOT, pol)
        self.assertEqual(problems, [], "\n".join(problems[:20]))

    def test_the_platform_repository_is_clean_by_the_configured_deny_lists(self):
        """`make test` holds the same content rules as `make check-clean`: where the maintainer's deny lists are configured
        (clean_deny / EDGEWEAVE_CLEAN_DENY), the tree is scanned with them too, so a private word in a test docstring turns
        the suite red instead of slipping through to the next `make check-clean`. Without a list (CI) only the generic test above runs.
        tests/__init__.py points EDGEWEAVE_CONFIG at a missing file, so the lists are looked up where check-clean itself looks
        (EDGEWEAVE_CLEAN_DENY, else `clean_deny` of the default settings file); the lists are only read, never changed."""
        files, _ = C.configured_deny_files(C.DEFAULT_CONFIG)
        deny, nlists = C.load_deny(files)
        if nlists == 0:
            self.skipTest("no deny list configured on this machine")
        problems = C.scan_tree(ROOT, deny, C.load_policy()["allowed_address"])
        self.assertEqual(problems, [], "\n".join(problems[:20]))

    def test_identity_rules_on_a_fixture_history_with_a_real_merge(self):
        """The suite never judges the current history: a fixture repository with a genuine merge commit
        (committer GitHub, the way the hosting page's button makes it) is green without --require-maintainer
        and names the committer with it."""
        tmp = Path(tempfile.mkdtemp(prefix="edgeweave-clean-merge-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, tmp, True)

        def git(*a, env=None):
            r = subprocess.run(["git", "-C", str(tmp)] + list(a), capture_output=True, text=True,
                               env={**GIT_ENV, **(env or {})})
            self.assertEqual(r.returncode, 0, r.stderr)

        me = {"GIT_AUTHOR_NAME": "EdgeWeave Labs",
              "GIT_AUTHOR_EMAIL": "319481507+edgeweave-labs@users.noreply.github.com",
              "GIT_COMMITTER_NAME": "EdgeWeave Labs",
              "GIT_COMMITTER_EMAIL": "319481507+edgeweave-labs@users.noreply.github.com"}
        git("init", "-q", "-b", "main")
        (tmp / "f").write_text("1\n")
        git("add", "f")
        git("commit", "-q", "-m", "start", env=me)
        git("checkout", "-q", "-b", "outsider")
        (tmp / "f").write_text("2\n")
        git("commit", "-q", "-am", "from a fork", env={
            "GIT_AUTHOR_NAME": "someone", "GIT_AUTHOR_EMAIL": "1234567+someone@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "someone", "GIT_COMMITTER_EMAIL": "1234567+someone@users.noreply.github.com"})
        git("checkout", "-q", "main")
        git("merge", "--no-ff", "-q", "-m", "merge the fork", "outsider", env={
            "GIT_AUTHOR_NAME": me["GIT_AUTHOR_NAME"], "GIT_AUTHOR_EMAIL": me["GIT_AUTHOR_EMAIL"],
            "GIT_COMMITTER_NAME": "GitHub", "GIT_COMMITTER_EMAIL": "noreply@github.com"})
        self.assertEqual(C.check_commits(tmp), [])
        got = C.check_commits(tmp, require_maintainer=True)
        self.assertEqual(len(got), 1, got)
        self.assertIn("committer", got[0])

    def test_the_tool_and_its_policy_hold_no_private_word(self):
        """The tool is public: it names no word of any deny list (a list in the repository would be the leak). A regression guard for the
        shape of the code: no table of private words in it."""
        text = (ROOT / "tools" / "check_clean.py").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?m)^RULES = \[")


if __name__ == "__main__":
    unittest.main()
