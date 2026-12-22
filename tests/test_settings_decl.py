"""App 設定的宣告式寫法（app.toml 的 [settings.<key>]）：解析、預設值、驗證（Hub 與裝置共用同一份規則）。

- hub/settingsdecl.py 是規則的唯一定義；`weave deploy set` 與正式場的檢查都走它。
- 裝置端（firmware/ew_system/prov_settings.c）是同一份規則的 C 版本，用 tests/data/settings_vectors.json 的同一組向量交叉比對
  （裝置那一半在 tests/test_ew_settings.py）。
- 舊的 `key = value` 寫法照舊有效：值保留原意，不出現在設定頁。
"""
import json
import tempfile
import unittest
from pathlib import Path

from hub import msg
from hub import settingsdecl as SD
from hub.apphost import AppError, load_app
from tests.support import ROOT

VECTORS = json.loads((ROOT / "tests" / "data" / "settings_vectors.json").read_text(encoding="utf-8"))


def make_app(toml_text):
    d = Path(tempfile.mkdtemp(prefix="decl-", dir="/var/tmp"))
    app = d / "x"
    app.mkdir()
    (app / "app.toml").write_text('id = "x"\n' + toml_text, encoding="utf-8")
    (app / "main.lua").write_text("", encoding="utf-8")
    return app


class Parse(unittest.TestCase):
    def test_decl_parse_kinds_and_defaults(self):
        app = make_app("""
[settings.sort]
kind = "choice"
label = "排序"
options = ["到期日", "加入順序"]
default = "到期日"

[settings.keep]
kind = "choice"
label = "做完的保留"
options = ["當天", "7 天", "不留"]
default = "7 天"

[settings.sound]
kind = "toggle"
label = "提示音"
default = true

[settings.every]
kind = "number"
label = "多久更新"
min = 5
max = 60
step = 5
unit = "分鐘"
default = 30

[settings.title]
kind = "text"
label = "標題"
default = "我的"
""")
        spec = load_app(app)
        self.assertEqual(spec["settings"], {"sort": "到期日", "keep": "7 天", "sound": True, "every": 30, "title": "我的"})
        d = spec["decls"]
        self.assertEqual(list(d), ["sort", "keep", "sound", "every", "title"])       # 宣告的順序就是設定頁的順序
        self.assertEqual(d["sort"], {"kind": "choice", "label": "排序", "options": ["到期日", "加入順序"], "default": "到期日"})
        self.assertEqual((d["every"]["min"], d["every"]["max"], d["every"]["step"], d["every"]["unit"]), (5, 60, 5, "分鐘"))
        self.assertEqual(d["title"]["max_len"], SD.TEXT_MAX_DEFAULT)
        self.assertEqual(d["sound"]["default"], True)

    def test_plain_settings_still_load(self):
        """舊寫法：值保留原意、不出現在設定頁；和宣告式可以混著寫。"""
        app = make_app('interval_minutes = 15\n[settings]\nlayout = "card_grid"\nbig = 3\nflag = true\n[settings.limits]\nlo = 1\nhi = 2\n')
        spec = load_app(app)
        self.assertEqual(spec["settings"]["layout"], "card_grid")
        self.assertEqual(spec["settings"]["interval_minutes"], 15)
        self.assertEqual(spec["settings"]["limits"], {"lo": 1, "hi": 2})           # 沒有 kind 的子表是舊寫法的值，原樣
        self.assertEqual(spec["decls"], {})
        mixed = load_app(make_app('[settings]\nold = "a"\n[settings.new]\nkind = "toggle"\ndefault = false\n'))
        self.assertEqual(mixed["settings"], {"old": "a", "new": False})
        self.assertEqual(list(mixed["decls"]), ["new"])

    def test_every_app_in_the_repo_still_loads_unchanged(self):
        """repo 裡每一個 app.toml 的 [settings] 照舊解讀：沒有任何宣告、值一個字不變（現有 app 一行不改照跑）。"""
        import tomllib
        found = 0
        for p in sorted(ROOT.rglob("app.toml")):
            if "deps" in p.parts or "build" in p.parts:
                continue
            raw = tomllib.loads(p.read_text(encoding="utf-8")).get("settings", {})
            values, decls = SD.split_settings(raw)
            if p.parent.name in ("t_settings", "t_settings_user", "t_gear", "metalio-brief"):        # 宣告式設定的測試 app（tests/sysapps）與裝置範例 app：它們本來就有宣告
                self.assertTrue(decls, str(p))
                continue
            self.assertEqual(values, raw, str(p))
            self.assertEqual(decls, {}, str(p))
            found += 1
        self.assertGreater(found, 3)          # the platform keeps few apps of its own (the system apps and the device examples belong to a device product)
        for d in (ROOT / "examples" / "layout-demo", ROOT / "examples" / "comfort"):
            self.assertIsInstance(load_app(d)["settings"], dict)

    def test_bad_declarations_are_refused_with_a_reason(self):
        self.addCleanup(msg.reset, msg.use("zh-TW"))
        bad = [
            ('[settings.a]\nkind = "choice"\noptions = ["x"]\ndefault = "x"\n', "至少 2"),
            ('[settings.a]\nkind = "choice"\noptions = ["x", "y"]\ndefault = "z"\n', "預設值"),
            ('[settings.a]\nkind = "choice"\noptions = ["x", "x"]\ndefault = "x"\n', "重複"),
            ('[settings.a]\nkind = "toggle"\ndefault = "yes"\n', "bool"),
            ('[settings.a]\nkind = "number"\nmin = 5\nmax = 1\ndefault = 3\n', "min"),
            ('[settings.a]\nkind = "number"\nmin = 1\nmax = 9\ndefault = 30\n', "範圍"),
            ('[settings.a]\nkind = "number"\nmin = 1\nmax = 9\ndefault = 2.5\n', "整數"),
            ('[settings.a]\nkind = "text"\ndefault = 3\n', "文字"),
            ('[settings.a]\nkind = "toggle"\ndefault = true\ncolor = "red"\n', "不認得"),
            ('[settings._x]\nkind = "toggle"\ndefault = true\n', "名字"),
            ('[settings.a]\nkind = "toggle"\nlabel = ""\ndefault = true\n', "label"),
        ]
        for text, why in bad:
            with self.subTest(text=text):
                with self.assertRaises(AppError) as cm:
                    load_app(make_app(text))
                self.assertIn(why, str(cm.exception))

    def test_too_many_declared_items_are_refused(self):
        text = "".join('[settings.k%d]\nkind = "toggle"\ndefault = true\n' % i for i in range(SD.MAX_DECLS + 1))
        with self.assertRaises(AppError):
            load_app(make_app(text))


class Validate(unittest.TestCase):
    def test_vectors_agree(self):
        """同一組向量也在裝置端的 C 跑（tests/test_ew_settings.py）；這裡是 Python 的那一半。"""
        for v in VECTORS["cases"]:
            with self.subTest(v["name"]):
                decl = SD.parse_decl("k", v["decl"])
                ok, _ = SD.validate(decl, v["value"])
                self.assertEqual(ok, v["ok"], v)

    def test_weave_set_validates_choice_and_range(self):
        decl = SD.parse_decl("every", {"kind": "number", "min": 5, "max": 60, "step": 5, "default": 30})
        self.assertEqual(SD.validate(decl, 45)[0], True)
        self.assertEqual(SD.validate(decl, 61)[0], False)
        self.assertEqual(SD.validate(decl, True)[0], False)             # bool 不是數字
        self.assertEqual(SD.validate(decl, "45")[0], False)
        ch = SD.parse_decl("s", {"kind": "choice", "options": ["a", "b"], "default": "a"})
        self.assertEqual(SD.validate(ch, "b")[0], True)
        ok, why = SD.validate(ch, "c")
        self.assertFalse(ok)
        self.assertIn("a", why)                                          # 原因要說出有哪些選項
        self.assertIn("b", why)

    def test_the_update_interval_stays_a_positive_number(self):
        """app.toml refuses an interval_minutes of 0 or less; a change from outside must not bring one in."""
        spec = {"settings": {"interval_minutes": 15}, "decls": {}}
        self.assertEqual(SD.check_values(spec, {"interval_minutes": 0.5}), [])
        for v in (0, -5, float("nan"), float("inf")):
            self.assertEqual(len(SD.check_values(spec, {"interval_minutes": v})), 1, v)

    def test_check_values_uses_declarations_and_falls_back_to_plain_types(self):
        spec = load_app(make_app('plain = 3\n[settings]\nname = "x"\n[settings.mode]\nkind = "choice"\noptions = ["a", "b"]\ndefault = "a"\n'))
        self.assertEqual(SD.check_values(spec, {"mode": "b", "name": "y"}), [])
        bad = SD.check_values(spec, {"mode": "z", "name": 5, "nope": 1})
        self.assertEqual(len(bad), 3)
        self.assertTrue(any("nope" in b for b in bad))
        self.assertTrue(any("mode" in b for b in bad))

    def test_deploy_validation_goes_through_the_same_check(self):
        """正式場的 weave deploy set 用的 _validate_settings 就是 settingsdecl.check_values。"""
        from hub.deploy import Deployer
        spec = load_app(make_app('[settings.mode]\nkind = "choice"\noptions = ["a", "b"]\ndefault = "a"\n'))
        bad = Deployer._validate_settings(None, spec, {"mode": "q"})
        self.assertEqual(len(bad), 1)
        self.assertEqual(Deployer._validate_settings(None, spec, {"mode": "b"}), [])


if __name__ == "__main__":
    unittest.main()
