"""裝置頁的 USB 紀錄是唯讀的。純函式在 workbench/static/serial.js，node 與瀏覽器跑同一份。

畫面上的字只走 T()，鍵在兩種語言的 ui.json。重開機只用 resetSteps() 的 setSignals。

The session and the panel are run in node against a fake port and a minimal DOM, so no browser site is needed.
"""
import json
import re
import shutil
import subprocess
import unittest

import i18n
from tests.support import ROOT

STATIC = ROOT / "workbench" / "static"
SERIAL = STATIC / "serial.js"
NODE = shutil.which("node")
SHA = "ab" * 32
PC, SP, PC2 = "0x42001234", "0x3fca1230", "0x4200abcd"

ZH = {
    "usb.title": "USB 連線",
    "usb.connect": "連接 USB 板子",
    "usb.reboot": "重開機",
    "usb.save": "存成檔案",
    "usb.reconnecting": "重新連線中",
    "usb.need_chrome": "需要電腦版 Chrome 或 Edge",
    "usb.need_https": "要用 HTTPS 或本機網址才能開序列埠",
    "usb.pause": "暫停捲動",
    "usb.resume": "繼續捲動",
    "usb.empty": "還沒有紀錄。連接板子後，開機訊息會出現在這裡。",
    "usb.sha": "ELF file SHA256",
    "usb.mac": "MAC",
}
EN = {
    "usb.title": "USB connection",
    "usb.connect": "Connect a USB board",
    "usb.reboot": "Restart",
    "usb.save": "Save as a file",
    "usb.reconnecting": "Reconnecting",
    "usb.need_chrome": "Needs desktop Chrome or Edge",
    "usb.need_https": "Serial needs HTTPS or a local address",
    "usb.pause": "Pause scrolling",
    "usb.resume": "Resume scrolling",
    "usb.empty": "No log yet. Connect the board and the boot messages show up here.",
    "usb.sha": "ELF file SHA256",
    "usb.mac": "MAC",
}


def guru(extra=""):
    return "\n".join([
        "Guru Meditation Error: Core  0 panic'ed (LoadProhibited). Exception was unhandled.",
        "PC      : " + PC,
        "Backtrace: %s:%s %s:0x3fca1260" % (PC, SP, PC2),
        extra,
    ]).strip()


class UsbWords(unittest.TestCase):
    def test_both_catalogs_have_the_usb_sentences(self):
        zh, en = i18n.catalog("zh-TW"), i18n.catalog("en")
        for key, text in ZH.items():
            self.assertEqual(zh.get(key), text, key)
            self.assertNotIn("上線", text)
        for key, text in EN.items():
            self.assertEqual(en.get(key), text, key)


class UsbMarkup(unittest.TestCase):
    def test_the_devices_page_loads_the_panel(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn("/serial.js", html)
        self.assertLess(html.index("/serial.js"), html.index("/devices.js"))
        self.assertIn(".usb-panel", (STATIC / "devices.css").read_text(encoding="utf-8"))
        page = (STATIC / "devices.js").read_text(encoding="utf-8")
        self.assertIn("usb-panel", page)
        self.assertRegex(page, r"""T\(\s*['"]usb\.connect['"]\s*\)""")
        self.assertIn("resetSteps", page)


class SerialScript(unittest.TestCase):
    def js(self, expr, **data):
        self.assertTrue(SERIAL.is_file(), "workbench/static/serial.js")
        self.assertIsNotNone(NODE, "node")
        prog = "const S = require(%s); const D = %s; process.stdout.write(JSON.stringify((%s)));" % (
            json.dumps(str(SERIAL)), json.dumps(data), expr)
        ran = subprocess.run([NODE, "-"], input=prog, capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stderr[-1500:])
        return json.loads(ran.stdout)

    def test_reset_is_an_rts_pulse_and_the_browser_gate_hides_the_button(self):
        steps = self.js("S.resetSteps()")
        self.assertEqual(steps, [
            {"dataTerminalReady": False, "requestToSend": True},
            {"dataTerminalReady": False, "requestToSend": False},
        ])
        self.assertTrue(all(step["dataTerminalReady"] is False for step in steps))
        self.assertEqual(self.js("S.BAUD"), 115200)
        self.assertEqual(self.js("S.MAX_LINES"), 5000)
        self.assertEqual(self.js("S.panelMode({serial:false, secure:true})"), "need_chrome")
        self.assertEqual(self.js("S.panelMode({serial:true, secure:false})"), "need_https")
        self.assertEqual(self.js("S.panelMode({serial:false, secure:false})"), "need_chrome")
        self.assertEqual(self.js("S.panelMode({serial:true, secure:true})"), "ready")
        self.assertFalse(self.js("S.showConnect('need_chrome')"))
        self.assertFalse(self.js("S.showConnect('need_https')"))
        self.assertTrue(self.js("S.showConnect('ready')"))

    def test_the_buffer_keeps_the_last_5000_lines_and_picks_the_same_port(self):
        lines = ["L%d" % i for i in range(4998)]
        got = self.js("S.pushLines(D.lines, D.more)", lines=lines, more=["a", "b", "c"])
        self.assertEqual(len(got), 5000)
        self.assertEqual(got[0], "L1")
        self.assertEqual(got[-3:], ["a", "b", "c"])
        saved = {"usbVendorId": 12346, "usbProductId": 4097, "serialNumber": "ABC"}
        infos = [
            {"usbVendorId": 12346, "usbProductId": 4097, "serialNumber": "ZZZ"},
            {"usbVendorId": 12346, "usbProductId": 4097, "serialNumber": "ABC"},
        ]
        self.assertEqual(self.js("S.pickPort(D.saved, D.infos)", saved=saved, infos=infos), 1)
        self.assertEqual(self.js("S.pickPort(D.saved, D.infos)",
                                  saved={"usbVendorId": 1, "usbProductId": 2, "serialNumber": None},
                                  infos=[{"usbVendorId": 9, "usbProductId": 9, "serialNumber": None},
                                         {"usbVendorId": 1, "usbProductId": 2, "serialNumber": "x"}]), 1)
        self.assertEqual(self.js("S.pickPort(D.saved, D.infos)", saved=saved,
                                  infos=[{"usbVendorId": 1, "usbProductId": 2, "serialNumber": "ABC"}]), -1)
        self.assertFalse(self.js("S.shouldFollow(true)"))
        self.assertTrue(self.js("S.shouldFollow(false)"))

    def test_the_crash_payload_keeps_the_block_the_sha_and_the_rom_line(self):
        text = "\n".join([
            "ESP-ROM:esp32s3-20210327",
            "I (1) boot: hello",
            "ELF file SHA256: " + SHA,
            guru(),
            "Rebooting...",
            "I (100) edgeweave: EdgeWeave started",
        ])
        got = self.js("S.crashPayload(D.text)", text=text)
        self.assertIsInstance(got, str)
        self.assertIn("Guru Meditation Error", got)
        self.assertIn(SHA, got)
        self.assertIn("ESP-ROM:esp32s3-20210327", got)
        self.assertNotIn("EdgeWeave started", got)
        self.assertNotIn("boot: hello", got)
        open_ended = "ELF file SHA256: %s\n%s\nI (9) still here\n" % (SHA, guru())
        self.assertIn("still here", self.js("S.crashPayload(D.text)", text=open_ended))
        nxt = guru() + "\nESP-ROM:esp32s3-20210327\nI (0) boot: next\n"
        self.assertNotIn("boot: next", self.js("S.crashPayload(D.text)", text="ELF file SHA256: %s\n%s" % (SHA, nxt)))
        self.assertIsNone(self.js("S.crashPayload(D.text)", text="I (1) boot: hello\n"))
        self.assertEqual(self.js("S.lastSha(D.text)", text=text), SHA)
        self.assertEqual(self.js("S.lastMac(D.text)", text="base mac address: AA:BB:CC:DD:EE:FF\n"), "aa:bb:cc:dd:ee:ff")
        self.assertIsNone(self.js("S.lastMac(D.text)", text="no mac here"))

    def test_format_decode_shows_the_function_or_the_plain_reason(self):
        ok = {"state": "ok", "reason": None, "addrs": [PC, PC2], "frames": [
            {"addr": PC, "func": "app_main", "file": "main/main.c", "line": 10, "inlined": False},
            {"addr": PC2, "func": "panic_abort", "file": "panic.c", "line": 2, "inlined": False},
        ]}
        shown = self.js("S.formatDecode(D.d)", d=ok)
        self.assertIn("app_main", shown)
        self.assertIn("main.c", shown)
        self.assertIn("10", shown)
        self.assertLess(shown.find("app_main"), shown.find("panic_abort"))
        self.assertIn(PC, shown[:shown.find("panic_abort")])
        missing = {"state": "no_elf", "reason": "這一版公告時沒有存符號檔", "addrs": [PC], "frames": []}
        plain = self.js("S.formatDecode(D.d)", d=missing)
        self.assertIn("這一版公告時沒有存符號檔", plain)
        self.assertIn(PC, plain)
        failed = {"ok": False, "error": "the hub is not connected", "addrs": [PC, PC2], "frames": []}
        shown_failed = self.js("S.formatDecode(D.d)", d=failed)
        self.assertIn("the hub is not connected", shown_failed)
        self.assertIn(PC, shown_failed)
        self.assertIn(PC2, shown_failed)
        saved = self.js("S.logDownload(D.lines)", lines=["a", "b"])
        self.assertTrue(str(saved["name"]).endswith(".log"))
        self.assertEqual(str(saved["body"]).strip().splitlines(), ["a", "b"])

    def test_the_script_is_read_only(self):
        self.assertTrue(SERIAL.is_file(), "workbench/static/serial.js")
        serial = SERIAL.read_text(encoding="utf-8")
        page = (STATIC / "devices.js").read_text(encoding="utf-8")
        for name, src in (("serial.js", serial), ("devices.js", page)):
            self.assertIsNone(re.search(r"\.writable|\.write\s*\(", src), name)
            self.assertNotIn("esptool", src)
        self.assertIn("setSignals", serial)
        self.assertIn("getPorts", serial)
        self.assertRegex(serial, r"""addEventListener\(\s*['"]connect['"]""")
        self.assertNotIn("hub.devices", serial)
        self.assertNotIn("/api/devices", serial)
        code = re.sub(r"/\*.*?\*/", "", serial, flags=re.S)
        code = re.sub(r"(^|\s)//.*$", r"\1", code, flags=re.M)
        self.assertIsNone(re.search(r"[\u4e00-\u9fff]", code))


# A scripted SerialPort: every entry of `streams` is one `readable`; "!" errors that stream (the port then offers the next),
# "~" keeps it open until the reader is cancelled. After the last stream the device is gone and `readable` is null.
FAKE_PORT = r"""
const tick = () => new Promise(r => setImmediate(r));
const settle = async () => { for (let i = 0; i < 20; i++) await tick(); };
function fakePort(streams) {
  const port = { opened: [], closes: 0, signals: [], at: 0,
    getInfo: () => ({ usbVendorId: 12346, usbProductId: 4097 }),
    async open(o) { port.opened.push(o.baudRate); },
    async close() { port.closes++; },
    async setSignals(s) { port.signals.push(s); },
    get readable() {
      const chunks = streams[port.at];
      if (!chunks) return null;
      let i = 0, wake = null;
      return { getReader: () => ({
        async read() {
          const c = chunks[i++];
          if (c === '!') { port.at++; throw new Error('framing'); }
          if (c === '~') return new Promise(r => { wake = r; });
          if (c === undefined) { port.at++; return { done: true }; }
          return { value: new TextEncoder().encode(c), done: false };
        },
        async cancel() { port.at = streams.length; if (wake) wake({ done: true }); },
        releaseLock() {},
      }) };
    } };
  return port;
}
"""

# Just enough DOM for devices.js to draw the panel: the page list itself (draw) is stubbed out.
FAKE_PAGE = r"""
function el(tag) {
  const node = { tag, nodeType: 1, kids: [], on: {}, attrs: {}, style: {}, dataset: {}, className: '', disabled: false, own: '',
    append(...k) { node.kids.push(...k); },
    replaceChildren(...k) { node.kids = k; node.own = ''; },
    setAttribute(k, v) { node.attrs[k] = v; },
    addEventListener(k, f) { node.on[k] = f; },
    remove() {},
    get textContent() { return node.own + node.kids.map(k => k.textContent).join(''); },
    set textContent(v) { node.own = String(v); node.kids = []; } };
  return node;
}
function h(tag, attrs, ...kids) {
  const node = el(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (k !== 'style') node.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    node.append(kid.nodeType ? kid : { textContent: String(kid), kids: [] });
  }
  return node;
}
const all = n => [n].concat(...(n.kids || []).map(all));
const byClass = (n, c) => all(n).find(x => String(x.className || '').split(' ').includes(c));
const button = (n, label) => all(n).find(x => x.tag === 'button' && x.textContent === label);
function openPage(serial, secure) {
  globalThis.window = globalThis;
  Object.defineProperty(globalThis, 'navigator', { value: serial ? { serial } : {}, configurable: true });
  globalThis.isSecureContext = secure;
  globalThis.document = { createElement: el, body: el('body') };
  globalThis.setInterval = () => 0;
  globalThis.T = k => k;
  globalThis.EW = { h, icon: () => el('i'), store: {} };
  globalThis.Serial = require(SERIAL_PATH);
  require(PAGE_PATH);
  window.Devs.Page.draw = () => {};
  const main = el('main');
  window.Devs.Page.render(main);
  return byClass(main, 'usb-panel');
}
"""


class NodeRun(unittest.TestCase):
    def run_js(self, body):
        self.assertTrue(SERIAL.is_file(), "workbench/static/serial.js")
        self.assertIsNotNone(NODE, "node")
        prog = "const SERIAL_PATH = %s, PAGE_PATH = %s;\n%s\n%s\n(async () => {\n%s\n})().then(r => process.stdout.write(JSON.stringify(r)));" % (
            json.dumps(str(SERIAL)), json.dumps(str(STATIC / "devices.js")), FAKE_PORT, FAKE_PAGE, body)
        ran = subprocess.run([NODE, "-"], input=prog, capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr[-1500:])
        self.assertTrue(ran.stdout, "the script never finished")
        return json.loads(ran.stdout)


class SerialSession(NodeRun):
    def test_reading_survives_a_recoverable_error_and_an_ended_port_is_closed(self):
        got = self.run_js("""
            const S = require(SERIAL_PATH);
            const port = fakePort([['one ', '!'], ['two']]);
            let text = '', ended = 0;
            await S.session(port, t => { text += t; }, () => { ended++; }).start();
            return { text, ended, closes: port.closes, opened: port.opened };
        """)
        self.assertEqual(got, {"text": "one two", "ended": 1, "closes": 1, "opened": [115200]})

    def test_reboot_pulses_rts_and_closing_by_hand_is_not_a_lost_board(self):
        got = self.run_js("""
            const S = require(SERIAL_PATH);
            const port = fakePort([['~']]);
            let ended = 0;
            const sess = S.session(port, () => {}, () => { ended++; });
            const running = sess.start();
            await settle();
            await sess.reboot();
            await sess.close();
            await running;
            return { signals: port.signals, ended, closes: port.closes };
        """)
        self.assertEqual(got["signals"], [
            {"dataTerminalReady": False, "requestToSend": True},
            {"dataTerminalReady": False, "requestToSend": False},
        ])
        self.assertEqual((got["ended"], got["closes"]), (0, 1))


class DevicesPagePanel(NodeRun):
    def test_an_unsupported_browser_gets_a_sentence_and_no_button(self):
        for serial, secure, key in (("null", "true", "usb.need_chrome"), ("{}", "false", "usb.need_https")):
            got = self.run_js("""
                const panel = openPage(%s, %s);
                return { found: !!panel, text: panel ? panel.textContent : '', buttons: panel ? all(panel).filter(x => x.tag === 'button').length : -1 };
            """ % (serial, secure))
            self.assertTrue(got["found"], key)
            self.assertIn(key, got["text"])
            self.assertEqual(got["buttons"], 0, key)

    def test_connect_shows_the_log_and_the_same_board_is_taken_back(self):
        chunk = "\n".join(["base mac address: AA:BB:CC:DD:EE:FF", "ELF file SHA256: " + SHA, guru(), "Rebooting...", ""])
        got = self.run_js("""
            const first = fakePort([[%s]]), again = fakePort([['back again\\n', '~']]);
            let onConnect = null;
            const panel = openPage({ requestPort: async () => first, getPorts: async () => [again],
                                     addEventListener: (k, f) => { if (k === 'connect') onConnect = f; } }, true);
            const reboot = button(panel, 'usb.reboot');
            const before = { empty: byClass(panel, 'usb-log').textContent, rebootOff: reboot.disabled };
            await button(panel, 'usb.connect').on.click();
            await settle();
            const lost = { log: byClass(panel, 'usb-log').textContent, facts: byClass(panel, 'usb-facts').textContent,
                           crash: byClass(panel, 'usb-crash').textContent, text: panel.textContent, rebootOff: reboot.disabled };
            await onConnect();
            await settle();
            const back = { log: byClass(panel, 'usb-log').textContent, text: panel.textContent, rebootOff: reboot.disabled, opened: again.opened };
            return { before, lost, back };
        """ % json.dumps(chunk))
        self.assertEqual(got["before"], {"empty": "usb.empty", "rebootOff": True})
        self.assertIn("Guru Meditation Error", got["lost"]["log"])
        self.assertIn(SHA, got["lost"]["facts"])
        self.assertIn("aa:bb:cc:dd:ee:ff", got["lost"]["facts"])
        self.assertIn("Guru Meditation Error", got["lost"]["crash"])
        self.assertIn("usb.reconnecting", got["lost"]["text"])
        self.assertTrue(got["lost"]["rebootOff"])
        self.assertIn("back again", got["back"]["log"])
        self.assertNotIn("usb.reconnecting", got["back"]["text"])
        self.assertFalse(got["back"]["rebootOff"])
        self.assertEqual(got["back"]["opened"], [115200])

    def test_pause_holds_the_scroll_and_save_downloads_the_lines(self):
        got = self.run_js("""
            const port = fakePort([['one\\ntwo\\n', '~']]);
            const panel = openPage({ requestPort: async () => port, getPorts: async () => [], addEventListener: () => {} }, true);
            const log = byClass(panel, 'usb-log');
            log.scrollHeight = 50;
            await button(panel, 'usb.pause').on.click();
            log.scrollTop = 7;
            await button(panel, 'usb.connect').on.click();
            await settle();
            const paused = { log: log.textContent, top: log.scrollTop };
            await button(panel, 'usb.resume').on.click();
            const resumed = log.scrollTop;
            let blob = null, saved = null;
            URL.createObjectURL = b => { blob = b; return 'blob:log'; };
            URL.revokeObjectURL = () => {};
            document.body.append = a => { a.click = () => { saved = a.attrs; }; };
            await button(panel, 'usb.save').on.click();
            return { paused, resumed, href: saved.href, name: saved.download, body: await blob.text() };
        """)
        self.assertEqual(got["paused"], {"log": "one\ntwo", "top": 7})
        self.assertEqual(got["resumed"], 50)
        self.assertEqual(got["href"], "blob:log")
        self.assertRegex(got["name"], r"\.log$")
        self.assertEqual(got["body"], "one\ntwo\n")

    def test_a_crash_block_is_sent_for_decoding_and_the_frames_are_shown(self):
        chunk = "\n".join(["base mac address: AA:BB:CC:DD:EE:FF", "ELF file SHA256: " + SHA, guru(), "Rebooting...", ""])
        got = self.run_js("""
            const calls = [];
            globalThis.fetch = async (url, opt) => {
              calls.push({ url, method: opt.method, wb: opt.headers['X-Weave-Wb'], text: JSON.parse(opt.body).text });
              return { json: async () => ({ ok: true, state: 'ok', reason: null, addrs: [%s, %s],
                frames: [{ addr: %s, func: 'app_main', file: 'main/main.c', line: 10 },
                         { addr: %s, func: 'panic_abort', file: 'panic.c', line: 2 }] }) };
            };
            const port = fakePort([[%s]]);
            const panel = openPage({ requestPort: async () => port, getPorts: async () => [], addEventListener: () => {} }, true);
            await button(panel, 'usb.connect').on.click();
            await settle();
            const dec = byClass(panel, 'usb-decoded');
            return { calls, decoded: dec ? dec.textContent : '(missing)', crash: byClass(panel, 'usb-crash').textContent };
        """ % (json.dumps(PC), json.dumps(PC2), json.dumps(PC), json.dumps(PC2), json.dumps(chunk)))
        self.assertEqual(len(got["calls"]), 1, got["calls"])
        call = got["calls"][0]
        self.assertTrue(call["url"].startswith("/api/serial/decode"), call)
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["wb"], "1")
        self.assertIn("Guru Meditation Error", call["text"])
        self.assertIn(SHA, call["text"])
        self.assertIn("Guru Meditation Error", got["crash"])
        lines = got["decoded"].splitlines()
        self.assertTrue(lines and PC in lines[0] and "app_main" in lines[0] and "main.c" in lines[0] and "10" in lines[0], got["decoded"])
        self.assertLess(got["decoded"].find("app_main"), got["decoded"].find("panic_abort"))

    def test_when_decoding_has_no_symbols_the_plain_reason_and_the_raw_address_are_shown(self):
        chunk = "\n".join(["ELF file SHA256: " + SHA, guru(), "Rebooting...", ""])
        got = self.run_js("""
            globalThis.fetch = async () => ({ json: async () => ({ ok: true, state: 'no_elf', reason: '這一版公告時沒有存符號檔', app: null, elf: null, addrs: [%s], frames: [] }) });
            const port = fakePort([[%s]]);
            const panel = openPage({ requestPort: async () => port, getPorts: async () => [], addEventListener: () => {} }, true);
            await button(panel, 'usb.connect').on.click();
            await settle();
            const dec = byClass(panel, 'usb-decoded');
            return { decoded: dec ? dec.textContent : '(missing)' };
        """ % (json.dumps(PC), json.dumps(chunk)))
        self.assertIn("這一版公告時沒有存符號檔", got["decoded"])
        self.assertIn(PC, got["decoded"])
