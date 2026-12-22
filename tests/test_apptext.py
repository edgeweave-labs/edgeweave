"""An app's own words (hub/apptext.py): title, tile character and sentence come from app.toml, in the reader's language when the app has it,
and an app that says nothing is shown with its id. The workbench has no list of app names of its own."""
import tempfile
import unittest
from pathlib import Path

from hub import apptext
from hub.apphost import AppError, load_app
from plugins import sources
from plugins.gitsource import list_apps
from tests.paths import ROOT

RAW = {"id": "comfort", "name": "Comfort", "summary": "Temperature on every screen.", "i18n": {"zh-TW": {"name": "溫濕度", "summary": "把溫度顯示在每個螢幕上。"}}}
TOML = 'id = "%s"\n%s\n[needs.s]\nkind = "display.scene"\n%s\n'


class Words(unittest.TestCase):
    def test_the_reader_gets_their_language_and_the_main_words_otherwise(self):
        self.assertEqual(apptext.in_lang(RAW, "comfort", "zh-TW"), {"title": "溫濕度", "mark": "溫", "summary": "把溫度顯示在每個螢幕上。"})
        self.assertEqual(apptext.in_lang(RAW, "comfort", "en"), {"title": "Comfort", "mark": "C", "summary": "Temperature on every screen."})
        self.assertEqual(apptext.in_lang(RAW, "comfort"), apptext.in_lang(RAW, "comfort", "fr"))
        half = dict(RAW, i18n={"zh-TW": {"name": "溫濕度"}})
        self.assertEqual(apptext.in_lang(half, "comfort", "zh-TW")["summary"], "Temperature on every screen.")

    def test_an_app_that_says_nothing_is_shown_with_its_id(self):
        for raw in ({}, {"name": "  "}, {"name": 5, "mark": "ab", "summary": None, "i18n": []}, {"name": "x" * 41}):
            self.assertEqual(apptext.in_lang(raw, "room-temp", "zh-TW"), {"title": "room-temp", "mark": "R", "summary": ""})

    def test_a_row_for_one_reader_keeps_its_other_fields(self):
        row = {"id": "comfort", "tags": ["x"], "version": "abc", **apptext.declared(RAW)}
        out = apptext.localised(row, "comfort", "zh-TW")
        self.assertEqual(out, {"id": "comfort", "tags": ["x"], "version": "abc", "title": "溫濕度", "mark": "溫", "summary": "把溫度顯示在每個螢幕上。"})
        self.assertIn("i18n", row)

    def test_words_put_over_others_replace_only_what_they_say(self):
        got = apptext.filled({"name": "Old", "summary": "Old sentence"}, {"summary": "New sentence", "i18n": {"zh-TW": {"name": "新"}}})
        self.assertEqual(got, {"name": "Old", "mark": None, "summary": "New sentence", "i18n": {"zh-TW": {"name": "新"}}})


class Files(unittest.TestCase):
    def app(self, base, name, head="", tail=""):
        d = Path(base) / name
        d.mkdir()
        (d / "app.toml").write_text(TOML % (name, head, tail), encoding="utf-8")
        (d / "main.lua").write_text("", encoding="utf-8")
        return d

    def test_the_loader_reads_the_words_and_says_which_one_is_wrong(self):
        with tempfile.TemporaryDirectory() as t:
            spec = load_app(self.app(t, "a", 'name = "甲"', '[i18n.en]\nname = "A"'))
            self.assertEqual((spec["name"], spec["i18n"]), ("甲", {"en": {"name": "A"}}))
            for i, (head, tail, key) in enumerate([('name = 5', "", "name"), ('mark = "ab"', "", "mark"), ("", '[i18n.en]\ntitle = "A"', "i18n.en.title"),
                                                   ("", '[i18n.en]\nname = "%s"' % ("x" * 41), "i18n.en.name")]):
                with self.assertRaises(AppError) as e:
                    load_app(self.app(t, "b%d" % i, head, tail))
                self.assertIn(key + " ", str(e.exception))

    def test_a_source_lists_the_words(self):
        with tempfile.TemporaryDirectory() as t:
            self.app(t, "named", 'name = "Named"\nsummary = "One."')
            self.app(t, "plain")
            rows = {r["id"]: r for r in list_apps(sources.workspace_source(Path(t)))}
            self.assertEqual((rows["named"]["name"], rows["named"]["summary"]), ("Named", "One."))
            self.assertEqual((rows["plain"]["name"], rows["plain"]["summary"]), (None, ""))

    def test_the_apps_of_this_repository_have_a_title_and_a_sentence_in_both_languages(self):
        apps = sorted(p.parent for p in (ROOT / "examples").glob("*/app.toml"))
        self.assertTrue(apps)
        for d in apps:
            spec = load_app(d)
            words = {lang: apptext.in_lang(spec, d.name, lang) for lang in ("en", "zh-TW")}
            for lang, w in words.items():
                self.assertNotEqual(w["title"], d.name, (d.name, lang))
                self.assertTrue(w["summary"], (d.name, lang))
                self.assertLessEqual(len(w["summary"]), 100, (d.name, lang))
            self.assertNotEqual(words["en"]["title"], words["zh-TW"]["title"], d.name)
            self.assertNotEqual(words["en"]["summary"], words["zh-TW"]["summary"], d.name)
