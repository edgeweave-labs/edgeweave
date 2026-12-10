"""Every word the USB panel shows comes from T(), and zh-TW never says 上線.

- a key built at run time (T('prefix.' + x)) escapes the "every key exists" check of test_wording, so its prefix must be one
  of the registered DYNAMIC prefixes; the USB panel itself names each of its keys literally, so the existence check covers them;
- the zh-TW sentences of the panel are read from the real catalog (not from a copy in the test) and never say 上線;
- the panel, drawn in node with a T() that marks its output, shows no bare word: every piece of visible text is a marked key
  that exists in both catalogs (the log, the facts values and the crash block are the board's own text and are left out).
"""
import json
import re
import subprocess
import unittest

import i18n
from tests.support import ROOT
from tests.test_serial_monitor_js import FAKE_PAGE, FAKE_PORT, NODE, SERIAL, STATIC, SHA, guru
from tests.test_wording import DYNAMIC, js_code

RUNTIME_KEY = re.compile(r"""\bT\(\s*['"]([\w.]+\.)['"]\s*\+""")
LITERAL_KEY = re.compile(r"""\bT\(\s*['"](usb\.[\w.]+)['"]\s*\)""")
MARKED_PAGE = FAKE_PAGE.replace("globalThis.T = k => k;", "globalThis.T = k => '\\u27e6' + k + '\\u27e7';")


class RuntimeKeys(unittest.TestCase):
    def test_every_runtime_key_uses_a_registered_prefix(self):
        stray = []
        for js in sorted(STATIC.glob("*.js")):
            for m in RUNTIME_KEY.finditer(js_code(js.name)):
                if not any(m.group(1).startswith(p) for p in DYNAMIC):
                    stray.append("%s: T('%s' + ...)" % (js.name, m.group(1)))
        self.assertEqual(stray, [], "keys built at run time are never checked; name them literally or register the prefix")

    def test_the_usb_panel_names_every_key_literally(self):
        code = js_code("devices.js") + js_code("serial.js")
        built = re.search(r"""\bT\(\s*['"]usb\.['"]\s*\+[^)]*\)""", code)
        self.assertIsNone(built, "the panel builds a usb key at run time: %s" % (built and built.group(0)))
        used = set(LITERAL_KEY.findall(code))
        for lang in i18n.LANGS:
            keys = {k for k in i18n.catalog(lang) if k.startswith("usb.")}
            self.assertEqual(sorted(keys - used), [], "usb.* sentences of %s the panel never asks for by name" % lang)
            self.assertEqual(sorted(used - keys), [], "usb.* keys missing in %s" % lang)


class ZhWords(unittest.TestCase):
    def test_the_zh_usb_sentences_never_say_go_live(self):
        zh = {k: v for k, v in i18n.catalog("zh-TW").items() if k.startswith("usb.")}
        self.assertGreaterEqual(len(zh), 12)
        self.assertEqual(sorted(k for k, v in zh.items() if "上線" in v), [])


class PanelShowsOnlyCatalogText(unittest.TestCase):
    def visible(self, setup):
        self.assertIsNotNone(NODE, "node")
        body = r"""
            const panel = await (async () => { %s })();
            const skip = new Set(['usb-log', 'usb-facts', 'usb-crash']);
            const out = [];
            const walk = n => {
              if (!n) return;
              if (n.tag && String(n.className || '').split(' ').some(c => skip.has(c))) return;
              if (!n.tag) { out.push(n.textContent); return; }
              if (n.own) out.push(n.own);
              (n.kids || []).forEach(walk);
            };
            walk(panel);
            return out;
        """ % setup
        prog = "const SERIAL_PATH = %s, PAGE_PATH = %s;\n%s\n%s\n(async () => {\n%s\n})().then(r => process.stdout.write(JSON.stringify(r)));" % (
            json.dumps(str(SERIAL)), json.dumps(str(STATIC / "devices.js")), FAKE_PORT, MARKED_PAGE, body)
        ran = subprocess.run([NODE, "-"], input=prog, capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr[-1500:])
        return json.loads(ran.stdout)

    def assert_only_keys(self, texts, label):
        self.assertTrue(texts, label)
        cats = [i18n.catalog(lang) for lang in i18n.LANGS]
        for t in texts:
            rest = re.sub(r"⟦([\w.]+)⟧", "", t)
            self.assertIsNone(re.search(r"[A-Za-z一-鿿]", rest), "%s: bare text %r" % (label, t))
            for key in re.findall(r"⟦([\w.]+)⟧", t):
                for cat in cats:
                    self.assertIn(key, cat, "%s: %s" % (label, key))

    def test_unsupported_browsers(self):
        for serial, secure in (("null", "true"), ("{}", "false")):
            self.assert_only_keys(self.visible("return openPage(%s, %s);" % (serial, secure)), "serial=%s secure=%s" % (serial, secure))

    def test_connected_and_reconnecting(self):
        chunk = "\n".join(["ELF file SHA256: " + SHA, guru(), "Rebooting...", ""])
        setup = """
            const port = fakePort([[%s]]);
            const panel = openPage({ requestPort: async () => port, getPorts: async () => [], addEventListener: () => {} }, true);
            await all(panel).find(x => x.tag === 'button' && x.textContent === '\\u27e6usb.connect\\u27e7').on.click();
            await settle();
            return panel;
        """ % json.dumps(chunk)
        texts = self.visible(setup)
        self.assertIn("⟦usb.reconnecting⟧", texts)
        self.assert_only_keys(texts, "connected")


if __name__ == "__main__":
    unittest.main()
