"""The sentences of the Hub (hub/msg.py): every message code used by the code exists in both catalogs with the same placeholders,
the language comes from the RPC's `lang`, and stored sentences survive a round trip."""
import json
import re
import string
import unittest
from pathlib import Path

import i18n
from hub import msg
from tests.support import ROOT

CODE_USE = re.compile(r"""(?:msg\.[MT]\(\s*|\b_m\(\s*)"([a-z_.0-9-]+)\"""")
HUB_FILES = ("deploy.py", "deployplan.py", "deployschedule.py", "deploystate.py", "schedule.py", "simcheck.py", "auth.py", "client.py", "molt_release.py", "settingsdecl.py", "apphost.py",
             "apppack.py", "crashdecode.py", "../plugins/gitsource.py", "../plugins/appsource.py")


def fields(text):
    return {f for _, f, _, _ in string.Formatter().parse(text) if f}


class CatalogTests(unittest.TestCase):
    def test_every_code_the_hub_uses_has_a_sentence_in_both_languages(self):
        used = {}
        for name in HUB_FILES:
            for m in CODE_USE.finditer((ROOT / "hub" / name).read_text(encoding="utf-8")):
                key = m.group(1)
                if name == "simcheck.py" and "msg." not in m.group(0):
                    key = "simcheck." + key
                used[key] = name
        en, zh = i18n.catalog("en"), i18n.catalog("zh-TW")
        self.assertGreater(len(used), 80)
        for key in sorted(used):
            if key.endswith(".") or key in ("evidence.", "kindlabel.", "perm."):      # a prefix that the code completes
                continue
            self.assertIn("hub." + key, en, "%s (%s)" % (key, used[key]))
            self.assertIn("hub." + key, zh, "%s (%s)" % (key, used[key]))

    def test_both_languages_have_the_same_keys_and_placeholders(self):
        en = json.loads((ROOT / "i18n" / "en" / "hub.json").read_text(encoding="utf-8"))
        zh = json.loads((ROOT / "i18n" / "zh-TW" / "hub.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(en), sorted(zh))
        for k in en:
            self.assertEqual(fields(en[k]), fields(zh[k]), k)
            self.assertNotRegex(en[k], r"[一-鿿]", k)


class LanguageTests(unittest.TestCase):
    def test_the_default_is_english_and_use_switches_the_task(self):
        self.assertEqual(msg.current(), "en")
        self.assertEqual(msg.M("check.cannot"), "Cannot install")
        token = msg.use("zh-TW")
        try:
            self.assertEqual(msg.M("check.cannot"), "不能安裝")
        finally:
            msg._lang.reset(token)
        token = msg.use("fr")                               # not supported: English
        try:
            self.assertEqual(msg.current(), "en")
        finally:
            msg._lang.reset(token)

    def test_parameters_may_be_named_key_or_lang(self):
        self.assertIn("speed", msg.M("settings.unknown", key="speed", have=["a", "b"]))

    def test_lists_are_joined_with_the_separator_of_the_language(self):
        self.assertEqual(msg.say(msg.T("check.ok", app="a", short="1", targets=["x", "y"]), "en"), "Ready to install: version 1 of a on x, y")
        self.assertIn("x、y", msg.say(msg.T("check.ok", app="a", short="1", targets=["x", "y"]), "zh-TW"))

    def test_a_stored_sentence_is_put_into_words_when_it_is_asked_for(self):
        tr = msg.T("fault.streak", n=3, why=msg.T("fault.runtime_error", msg="boom"))
        stored = json.loads(json.dumps(msg.dump(tr)))
        self.assertEqual(msg.say(msg.load(stored), "en"), "3 errors in a row, the last one: Error while running: boom")
        self.assertEqual(msg.say(msg.load(stored), "zh-TW"), "連續出錯 3 次，最後一次：執行時出錯：boom")
        self.assertEqual(msg.dump(ValueError("x")), "x")
        self.assertEqual(msg.load("plain text"), "plain text")


if __name__ == "__main__":
    unittest.main()
