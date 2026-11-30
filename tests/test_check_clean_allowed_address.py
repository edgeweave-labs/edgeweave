"""make check-clean: a repository may register an exact private address that is a fixed protocol constant of a third-party part
(for example the address a cellular module uses on its own internal NAT link), with the files it may appear in and the reason.

The registration lives in tools/check_clean.toml as `[[allowed_address]]` tables with `address`, `paths` (globs relative to the
root) and `reason`. It silences the "private network address" rule only, only for that exact address and only in those files;
an entry that is malformed is an error, an entry that matches nothing is a problem (it must be removed), and deny-list words
can never be registered. The tests build every address from octets so that this file does not trip over the rule itself."""
import unittest

from tests.test_check_clean import TmpCase, ip, run_main

MODEM = ip(192, 168, 10, 2)
OTHER = ip(10, 1, 2, 3)


def entry(address=MODEM, paths=('fw/modem.c', 'tests/test_modem.py'), reason="the module's fixed internal NAT address (AT command constant)"):
    out = ["[[allowed_address]]"]
    if address is not None:
        out.append('address = "%s"' % address)
    if paths is not None:
        out.append("paths = [%s]" % ", ".join('"%s"' % p for p in paths))
    if reason is not None:
        out.append('reason = "%s"' % reason)
    return "\n".join(out) + "\n"


class AllowedAddressTests(TmpCase):
    def write(self, rel, text):
        p = self.tree / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def policy(self, *entries):
        p = self.tmp / "policy.toml"
        p.write_text("allowed_emails = []\npublic_submodule_urls = []\n\n" + "\n".join(entries), encoding="utf-8")
        return str(p)

    def run_check(self, policy):
        return run_main("--root", str(self.tree), "--no-history", "--policy", policy)

    def test_a_registered_address_passes_in_its_files(self):
        self.write("fw/modem.c", 'at("AT+ECNETCFG=\\"nat\\",1,\\"%s\\"");\n' % MODEM)
        self.write("tests/test_modem.py", "REPLY = '+ECNETCFG: \"nat\",1,\"%s\"'\n" % MODEM)
        rc, out, err = self.run_check(self.policy(entry()))
        self.assertEqual(rc, 0, out + err)
        self.assertIn("check-clean: ok", out)

    def test_the_same_address_in_another_file_still_fails(self):
        self.write("fw/modem.c", 'at("%s");\n' % MODEM)
        self.write("docs/setup.md", "connect to %s\n" % MODEM)
        rc, out, _ = self.run_check(self.policy(entry(paths=("fw/modem.c",))))
        self.assertEqual(rc, 1)
        self.assertIn("docs/setup.md:1: private network address", out)
        self.assertNotIn("fw/modem.c:1: private network address", out)

    def test_another_private_address_in_a_registered_file_still_fails(self):
        self.write("fw/modem.c", 'at("%s");\nhost = "%s";\n' % (MODEM, OTHER))
        rc, out, _ = self.run_check(self.policy(entry(paths=("fw/*.c",))))
        self.assertEqual(rc, 1)
        self.assertIn("fw/modem.c:2: private network address", out)
        self.assertNotIn("fw/modem.c:1: private network address", out)

    def test_an_entry_that_matches_nothing_is_a_problem(self):
        self.write("fw/modem.c", "nothing here\n")
        rc, out, err = self.run_check(self.policy(entry(paths=("fw/modem.c",))))
        self.assertEqual(rc, 1, out + err)
        self.assertIn("allowed_address", out)
        self.assertIn("matches nothing", out)

    def test_malformed_entries_are_errors(self):
        self.write("a.txt", "hello\n")
        bad = {
            "no reason": entry(reason=None),
            "empty reason": entry(reason="  "),
            "no paths": entry(paths=None),
            "empty paths": entry(paths=()),
            "a path glob that covers every file": entry(paths=("**",)),
            "another catch-all glob": entry(paths=("*",)),
            "a public address": entry(address=ip(192, 0, 2, 1)),
            "a network instead of one address": entry(address=ip(192, 168, 10, 0) + "/24"),
            "a word instead of an address": entry(address="someword"),
            "no address": entry(address=None),
        }
        for why, text in bad.items():
            rc, out, err = self.run_check(self.policy(text))
            self.assertEqual(rc, 1, why)
            self.assertIn("allowed_address", err, why)

    def test_a_registration_never_silences_other_rules(self):
        key = "-----BEGIN " + "RSA PRIVATE KEY-----"
        self.write("fw/modem.c", 'at("%s");\n%s\n' % (MODEM, key))
        rc, out, _ = self.run_check(self.policy(entry(paths=("fw/modem.c",))))
        self.assertEqual(rc, 1)
        self.assertIn("fw/modem.c:2: private key", out)
        self.assertNotIn("fw/modem.c:1: private network address", out)


class RepositoryPolicyTests(unittest.TestCase):
    def test_the_platform_policy_parses_and_each_entry_has_a_reason(self):
        from tests.test_check_clean import C
        pol = C.load_policy()
        self.assertIn("allowed_address", pol)
        for e in pol["allowed_address"]:
            self.assertTrue(e["reason"].strip())
            self.assertTrue(e["paths"])


if __name__ == "__main__":
    unittest.main()
