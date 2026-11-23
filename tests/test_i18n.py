"""The catalogs: same keys and same placeholders in every language; language choice rules."""
import re
import unittest

import i18n

PLACEHOLDER = re.compile(r"\{(\w+)\}")


class CatalogTests(unittest.TestCase):
    def test_every_language_has_the_same_keys(self):
        en = i18n.catalog("en")
        for lang in i18n.LANGS:
            cat = i18n.catalog(lang)
            self.assertEqual(sorted(set(en) - set(cat))[:10], [], "missing in %s" % lang)
            self.assertEqual(sorted(set(cat) - set(en))[:10], [], "only in %s" % lang)

    def test_same_placeholders_in_every_language(self):
        en = i18n.catalog("en")
        for lang in i18n.LANGS:
            for k, v in i18n.catalog(lang).items():
                self.assertEqual(sorted(PLACEHOLDER.findall(v)), sorted(PLACEHOLDER.findall(en.get(k, ""))), "%s %s" % (lang, k))

    def test_missing_key_shows_the_key_and_params_fill_in(self):
        self.assertEqual(i18n.t("no.such.key"), "no.such.key")
        self.assertEqual(i18n.t("no.such.key", "zh-TW", x=1), "no.such.key")


class LanguageChoiceTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(i18n.normalize("zh_TW.UTF-8"), "zh-TW")
        self.assertEqual(i18n.normalize("zh-Hant-TW"), "zh-TW")
        self.assertEqual(i18n.normalize("en_US.UTF-8"), "en")
        self.assertIsNone(i18n.normalize("C"))
        self.assertIsNone(i18n.normalize("fr_FR"))
        self.assertIsNone(i18n.normalize(""))

    def test_pick_from_accept_language(self):
        self.assertEqual(i18n.pick("zh-TW,zh;q=0.9,en;q=0.8"), "zh-TW")
        self.assertEqual(i18n.pick("fr, en;q=0.5"), "en")
        self.assertEqual(i18n.pick("en;q=0.4, zh-HK;q=0.9"), "zh-TW")
        self.assertEqual(i18n.pick(["de", "zh-TW"]), "zh-TW")
        self.assertEqual(i18n.pick(""), "en")
        self.assertEqual(i18n.pick(None), "en")

    def test_cli_language_follows_the_locale_variables(self):
        self.assertEqual(i18n.cli_lang({}), "en")
        self.assertEqual(i18n.cli_lang({"LANG": "zh_TW.UTF-8"}), "zh-TW")
        self.assertEqual(i18n.cli_lang({"LANG": "zh_TW.UTF-8", "LC_ALL": "en_US.UTF-8"}), "en")      # LC_ALL wins
        self.assertEqual(i18n.cli_lang({"LANG": "C"}), "en")
        self.assertEqual(i18n.cli_lang({"LANG": "fr_FR.UTF-8"}), "en")
        self.assertEqual(i18n.cli_lang({"LANG": "en_US.UTF-8", "EDGEWEAVE_LANG": "zh-TW"}), "zh-TW")


if __name__ == "__main__":
    unittest.main()
