"""The command line speaks one language chosen by EDGEWEAVE_LANG / LC_ALL / LANG (English by default), from the shared catalogs
(i18n/<lang>/cli.json), with the words of docs/reference/glossary.md. Help and the human text of `weave deploy` are checked in both languages."""
import argparse
import os
import re
import subprocess
import sys
import time
import unittest
from unittest import mock

import i18n
from tests.support import ROOT

WEAVE = [sys.executable, str(ROOT / "bin" / "weave")]
RETIRED = {
    "zh-TW": ["正式場", "模擬場", "小專案", "節點", "真機", "未登記", "上一版", "服務能力", "等它醒來換上", "目前場地"],
    "en": ["production field", "mini project", "mini-project", "real device", "unregistered", "go live"],
}


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if k not in ("EDGEWEAVE_LANG", "LC_ALL", "LC_MESSAGES", "LANG")}
    env.update(PYTHONDONTWRITEBYTECODE="1", **extra)
    return env


def weave(*args, **env):
    return subprocess.run(WEAVE + list(args), capture_output=True, text=True, env=clean_env(**env), cwd=ROOT, timeout=60)


def every_parser(ap, prefix=("weave",)):
    """(name, parser) of the top parser and every sub-parser, recursively."""
    yield " ".join(prefix), ap
    for act in ap._actions:
        if isinstance(act, argparse._SubParsersAction):
            for name, sp in act.choices.items():
                yield from every_parser(sp, prefix + (name,))


def help_texts(lang):
    with mock.patch.dict(os.environ, clean_env(EDGEWEAVE_LANG=lang), clear=True):
        from cli import main
        return {name: sp.format_help() for name, sp in every_parser(main.parser())}


class HelpTests(unittest.TestCase):
    def test_every_subcommand_has_help_in_both_languages_without_retired_words(self):
        en, zh = help_texts("en"), help_texts("zh-TW")
        self.assertEqual(sorted(en), sorted(zh))
        self.assertGreater(len(en), 40)                         # the parser really was walked: weave, its commands and their sub-commands
        for lang, texts in (("en", en), ("zh-TW", zh)):
            for name, text in texts.items():
                for word in RETIRED[lang]:
                    self.assertNotIn(word, text, "%s (%s) still says %r" % (name, lang, word))
        for name in en:
            if name != "weave" and not name.startswith("weave device ") and not name.startswith("weave deploy"):
                self.assertNotRegex(en[name], r"[一-鿿]", "%s: English help holds Chinese" % name)

    def test_the_two_languages_really_differ(self):
        en, zh = help_texts("en"), help_texts("zh-TW")
        self.assertIn("single entry point", en["weave"])
        self.assertIn("唯一的操作入口", zh["weave"])
        self.assertIn("Install apps on devices of the live Hub", en["weave"])
        self.assertIn("把 App 安裝到線上 Hub 的裝置", zh["weave"])
        self.assertNotRegex(en["weave sim"], r"[一-鿿]")

    def test_help_exits_zero_in_both_languages_through_the_real_command(self):
        for lang in ("en", "zh-TW"):
            for args in (["--help"], ["deploy", "--help"], ["device", "--help"], ["config", "--help"], ["ui", "--help"]):
                r = weave(*args, EDGEWEAVE_LANG=lang)
                self.assertEqual(r.returncode, 0, (lang, args, r.stderr))
                self.assertIn("usage: weave", r.stdout)

    def test_language_follows_the_locale_variables_and_defaults_to_english(self):
        zh_marker, en_marker = "唯一的操作入口", "single entry point"
        r = weave("--help")
        self.assertIn(en_marker, r.stdout)                                           # nothing set: English
        self.assertIn(zh_marker, weave("--help", LANG="zh_TW.UTF-8").stdout)
        self.assertIn(en_marker, weave("--help", LANG="zh_TW.UTF-8", LC_ALL="en_US.UTF-8").stdout)    # LC_ALL wins over LANG
        self.assertIn(en_marker, weave("--help", LANG="C").stdout)
        self.assertIn(zh_marker, weave("--help", LANG="C", EDGEWEAVE_LANG="zh-TW").stdout)            # the explicit variable wins

    def test_machine_output_stays_stable_while_the_text_follows_the_language(self):
        r = weave("config", "--json", EDGEWEAVE_LANG="zh-TW")
        self.assertEqual(r.returncode, 0, r.stderr)
        import json
        data = json.loads(r.stdout)
        self.assertEqual([s["key"] for s in data["settings"]][:2], ["plugins", "workspace"])          # keys are never translated
        self.assertIn("完整輸出", weave("config", EDGEWEAVE_LANG="zh-TW").stdout)
        self.assertIn("Full output", weave("config", EDGEWEAVE_LANG="en").stdout)


class CatalogUseTests(unittest.TestCase):
    def test_every_key_the_cli_asks_for_exists_and_no_retired_word_is_in_the_catalog(self):
        used = set()
        for p in list((ROOT / "cli").glob("*.py")) + [ROOT / "vibe" / "cli.py", ROOT / "workbench" / "session.py"]:
            used |= set(re.findall(r'\bT\(\s*"(cli\.[a-zA-Z0-9_.\-]*[a-zA-Z0-9_])"', p.read_text(encoding="utf-8")))
        self.assertGreater(len(used), 200)
        for lang in i18n.LANGS:
            cat = i18n.catalog(lang)
            self.assertEqual(sorted(k for k in used if k not in cat), [], lang)
            for k, v in cat.items():
                if k.startswith("cli."):
                    for word in RETIRED.get(lang, []):
                        self.assertNotIn(word, v, "%s (%s)" % (k, lang))


def deployment(**kw):
    now = time.time()
    d = {"app": "clock", "short": "ab12cd34", "subject": "", "state": "waiting_wake", "headline": "(hub text)",
         "targets": [{"node": "badge-1", "kind": "device", "kind_label": "(hub label)", "state": "waiting_wake", "asleep": True, "link": "overdue",
                      "next_wake_at": now + 600, "wake_in_seconds": 600, "last_update": now - 120,
                      "evidence": {"sha256": "f" * 64, "sha256_verified": True, "real_device": False, "node_id": "0x1", "boot_id": "b1", "at": now - 60, "png": "x.png"}}],
         "permissions": {"uses": ["read"], "labels": {"read": "read data"}}, "settings": {"overrides": {"interval_minutes": 30}}, "previous": "11223344"}
    d.update(kw)
    return d


class DeployTextTests(unittest.TestCase):
    def render(self, lang, d=None):
        from cli import deploy
        with mock.patch.dict(os.environ, clean_env(EDGEWEAVE_LANG=lang), clear=True):
            return "\n".join(deploy.lines_deployment(d or deployment(), time.time()))

    def test_status_of_an_installed_app_in_english(self):
        out = self.render("en")
        for want in ("version ab12cd34 (no description)", "badge-1 (Physical device)", "Updates when the device wakes (about ",
                     "asleep, next wake", "[has not woken at the expected time]", "last update 2 min ago", "[not a physical-device result]",
                     "Permissions: read data", "Setting overrides: interval_minutes=30", "Previous version: 11223344 (weave deploy rollback clock)"):
            self.assertIn(want, out)
        self.assertNotRegex(out.replace("(hub text)", ""), r"[一-鿿]")

    def test_status_of_an_installed_app_in_traditional_chinese(self):
        out = self.render("zh-TW")
        for want in ("版本 ab12cd34（無說明）", "badge-1 (實體裝置)", "裝置醒來後更新（約 ", "睡眠中，下次醒來", "[超過預期時間還沒醒]", "最後更新 2 分鐘前",
                     "【不是實體裝置的結果】", "權限：read data", "設定覆寫：interval_minutes=30", "上一個版本：11223344"):
            self.assertIn(want, out)
        for word in RETIRED["zh-TW"]:
            self.assertNotIn(word, out)

    def test_device_kinds_and_states_come_from_the_codes_not_from_the_hub_text(self):
        from cli import deploy
        for lang, names in (("en", ["Simulated device", "Host build of the device firmware, not a physical device", "Physical device", "Device not added yet"]),
                            ("zh-TW", ["模擬裝置", "主機版裝置韌體，不是實體裝置", "實體裝置", "還沒加入的裝置"])):
            with mock.patch.dict(os.environ, clean_env(EDGEWEAVE_LANG=lang), clear=True):
                got = [deploy.kind_label({"kind": k, "kind_label": "(hub)"}) for k in ("sim", "fw-host", "device", "unknown")]
                self.assertEqual(got, names)
                self.assertEqual(deploy.kind_label({"kind": "future", "kind_label": "(hub)"}), "(hub)")      # a kind this CLI does not know shows the Hub's label

    def test_the_wake_time_is_part_of_the_waiting_state(self):
        from cli import deploy
        at = time.mktime((2026, 11, 24, 7, 0, 0, 0, 0, -1))
        with mock.patch.dict(os.environ, clean_env(EDGEWEAVE_LANG="en"), clear=True):
            self.assertEqual(deploy.state_label("waiting_wake", at), "Updates when the device wakes (about 07:00)")
            self.assertEqual(deploy.state_label("waiting_wake"), "Updates when the device wakes")
        with mock.patch.dict(os.environ, clean_env(EDGEWEAVE_LANG="zh-TW"), clear=True):
            self.assertEqual(deploy.state_label("waiting_wake", at), "裝置醒來後更新（約 07:00）")

    def test_devices_list_and_schedule_lines(self):
        from cli import deploy
        node = {"name": "e1", "kind": "device", "kind_label": "x", "online": False, "link": "sleeping", "sleepy": True, "next_wake_at": None,
                "board": "m1", "caps": [{"label": "(hub)", "kind": "display.scene", "id": "screen", "used_by": "clock"}]}
        with mock.patch.dict(os.environ, clean_env(EDGEWEAVE_LANG="en"), clear=True):
            out = "\n".join(deploy.lines_nodes([node], time.time()))
            self.assertIn("Physical device", out)
            self.assertIn("model m1", out)
            self.assertIn("Screen (screen)  currently used by clock", out)
            self.assertEqual(deploy.lines_nodes([], 0), ["No device has connected to the live Hub yet."])
        with mock.patch.dict(os.environ, clean_env(EDGEWEAVE_LANG="zh-TW"), clear=True):
            self.assertIn("螢幕（screen）　現在由 clock 使用", "\n".join(deploy.lines_nodes([node], time.time())))

    def test_the_old_subcommand_names_still_work_next_to_the_new_ones(self):
        from cli import deploy
        self.assertEqual(deploy.ALIASES, {"devices": "nodes", "device-kind": "node-kind"})
        for sub in ("devices", "device-kind", "nodes", "node-kind"):
            self.assertIn(sub, deploy.SUBCOMMANDS)


if __name__ == "__main__":
    unittest.main()
