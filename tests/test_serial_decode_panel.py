"""The USB panel on the devices page sends the crash block it caught to /api/serial/decode and shows the answer.

When there is no ELF (or any other reason the addresses cannot be turned into functions) the page says why in plain
words taken from T('usb.decode.<state>') and still lists every raw address, so the evidence is never lost.
The panel runs in node against the fake port and minimal DOM of tests/test_serial_monitor_js.py.
"""
import json
import unittest

import i18n
from hub import crashdecode
from tests.test_serial_monitor_js import NodeRun, PC, PC2, SHA, guru

STATES = [crashdecode.OK, crashdecode.NO_APP, crashdecode.NO_ELF, crashdecode.NO_TOOL,
          crashdecode.MISMATCH, crashdecode.FAILED, crashdecode.NO_ADDR]
CRASH = "\n".join(["ELF file SHA256: " + SHA, guru(), "Rebooting...", ""])

# Connect a board that prints `chunk`, give EW the api stub `reply`, and return the panel.
OPEN = r"""
const calls = [];
const port = fakePort([[%s, '~']]);
const panel = openPage({ requestPort: async () => port, getPorts: async () => [], addEventListener: () => {} }, true);
EW.toast = () => {};
EW.act = async fn => { try { return await fn(); } catch (e) { return null; } };
EW.api = async (path, body) => { calls.push({ path, body }); %s };
await button(panel, 'usb.connect').on.click();
await settle();
"""


class DecodePanel(NodeRun):
    def open_and_decode(self, chunk, reply):
        return self.run_js(OPEN % (json.dumps(chunk), reply) + r"""
            const b = button(panel, 'usb.decode');
            if (!b) return { button: false, calls, text: panel.textContent };
            await b.on.click();
            await settle();
            const box = byClass(panel, 'usb-decode');
            return { button: true, calls, shown: box ? box.textContent : null };
        """)

    def test_no_elf_is_said_in_plain_words_and_every_raw_address_is_listed(self):
        reply = {"ok": True, "state": "no_elf", "reason": "detail from the hub", "app": SHA, "elf": None,
                 "addrs": [PC, PC2], "frames": []}
        got = self.open_and_decode(CRASH, "return %s;" % json.dumps(reply))
        self.assertTrue(got["button"], "a caught crash offers the decode button")
        self.assertEqual(len(got["calls"]), 1)
        self.assertEqual(got["calls"][0]["path"], "/api/serial/decode")
        self.assertIn("Guru Meditation Error", got["calls"][0]["body"]["text"])
        self.assertIn(SHA, got["calls"][0]["body"]["text"])
        shown = got["shown"]
        self.assertIsNotNone(shown, "the answer is drawn in .usb-decode")
        self.assertIn("usb.decode.no_elf", shown)
        self.assertIn(PC, shown)
        self.assertIn(PC2, shown)

    def test_a_decoded_crash_shows_the_function_and_line(self):
        reply = {"ok": True, "state": "ok", "reason": None, "app": SHA, "elf": SHA, "addrs": [PC],
                 "frames": [{"addr": PC, "func": "app_main", "file": "main/main.c", "line": 10, "inlined": False}]}
        got = self.open_and_decode(CRASH, "return %s;" % json.dumps(reply))
        self.assertTrue(got["button"], "a caught crash offers the decode button")
        self.assertIn("app_main", got["shown"])
        self.assertIn("main/main.c:10", got["shown"])
        self.assertNotIn("usb.decode.no_elf", got["shown"])

    def test_a_failed_request_is_said_on_the_panel_not_only_in_a_toast(self):
        got = self.open_and_decode(CRASH, "throw new Error('the hub is not connected');")
        self.assertTrue(got["button"], "a caught crash offers the decode button")
        self.assertIsNotNone(got["shown"])
        self.assertIn("the hub is not connected", got["shown"])

    def test_an_empty_error_still_says_it_failed(self):
        got = self.open_and_decode(CRASH, "return { ok: false };")
        self.assertTrue(got["button"], "a caught crash offers the decode button")
        self.assertIn("usb.decode.failed", got["shown"])

    def test_no_crash_no_decode_button(self):
        got = self.open_and_decode("ESP-ROM:esp32s3-20210327\nELF file SHA256: %s\nI (300) main: ready\n" % SHA, "return {};")
        self.assertFalse(got["button"])
        self.assertEqual(got["calls"], [])


class DecodeWords(unittest.TestCase):
    def test_every_decode_state_has_a_sentence_in_both_languages(self):
        zh, en = i18n.catalog("zh-TW"), i18n.catalog("en")
        for key in ["usb.decode"] + ["usb.decode." + s for s in STATES]:
            self.assertTrue(zh.get(key), key)
            self.assertTrue(en.get(key), key)
            self.assertNotEqual(zh.get(key), en.get(key), key)
            self.assertNotIn("上線", zh.get(key))
            self.assertNotIn("_", zh.get(key), key)    # a sentence, not a state code


if __name__ == "__main__":
    unittest.main()
