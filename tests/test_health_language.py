"""`weave device health` and the stability part of `weave device diagnose` speak the reader's language: every line of the report, in English without a Chinese character, in Chinese as before.
What the Hub stored (resets.jsonl: why a log could not be read, why a crash was not decoded) is Chinese text or a state; the command says it in the reader's language."""
import json
import os
import re
import subprocess
import sys
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest import mock

import contract
from cli import health
from hub import crashdecode, msg, nodehealth
from tests.support import ROOT
from tests.test_cli_i18n import clean_env
from tests.test_timeline import Fixture, at, checkin

CJK = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]")
NODE = "panel-1"
PANIC = ["W (1) lastpanic: task=ui cause=0 IllegalInstruction pc=0x42001234 app=1a2b3c4d", "W (2) lastpanic: bt 0x42001234"]


def in_language(lang):
    return mock.patch.dict(os.environ, clean_env(LANG=lang), clear=True)


def decoded(state, reason=None, **kw):
    return {"state": state, "reason": reason, "app": "1a2b3c4d", "elf": None, "addrs": ["0x42001234"], "frames": [], **kw}


DECODED = [None, decoded("ok", frames=[{"addr": "0x42001234", "func": "draw", "file": "a/ui.c", "line": 7, "inlined": True}, {"addr": "0x42001238", "func": "abort", "file": "b.c", "line": None}]),
           decoded("no_addr", "當機摘要裡沒有位址可以解"), decoded("no_app", "當機摘要沒有 app sha"), decoded("no_elf", "沒有 app=1a2b3c4d 的 ELF"), decoded("sha_mismatch", "存的 ELF 不符"),
           decoded("no_tool", "找不到"), decoded("failed", crashdecode.NO_FRAMES), decoded("failed", crashdecode.FAILED_WHY % "boom"),
           decoded("failed", crashdecode.FAILED_WHY % (crashdecode.TOOL_EXIT % (3, "bad ELF")))]
LOG_ERRORS = [nodehealth.NO_CAP % "sys.log", msg.NOT_CONNECTED, msg.WENT_AWAY, msg.NO_ANSWER % 15.0]
TRIAL = {"key": "t1", "at": 1.0, "version": "v2", "app": "1a2b", "reset": "power_on", "lines": 3, "omitted": 9, "file": "trials/t1.log", "tail": ["W (1) wifi: no ap", "E (2) boot: gave up"]}


def every_sentence():
    """All that the report can say, from its parts: (what, text) pairs."""
    out = []
    for r in list(contract.base()["enums"]["ResetReason"]) + ["unknown"]:
        out.append(("reset " + r, health.reason_text(r)))
    for i, d in enumerate(DECODED):
        entry = {"reset": "panic", "panic": PANIC, "decoded": d}
        out += [("crash %d" % i, health.what_crashed(entry)), ("why %d" % i, health.not_decoded(d))]
        out.append(("ota %d" % i, health.failure_sentence(None, entry)))
    for name in ("LoadProhibited", "StoreProhibited", "IntegerDivideByZero", "LoadStoreAlignment", "InstFetchProhibited", "InstructionFetchError", "LoadStoreError"):
        out.append((name, health.what_crashed({"panic": [PANIC[0].replace("IllegalInstruction", name)]})))
    out += [("error", health.read_error(t)) for t in LOG_ERRORS]
    out += [("no summary", health.failure_sentence("v2", {"reset": "brownout"})), ("no record", health.failure_sentence("v2", None)), ("trial", health.failure_sentence("v2", None, TRIAL)),
            ("trial without lines", health.failure_sentence("v2", None, {"tail": []}))]
    out.append(("fail", health.fail_causes([{"code": c, "count": 2, "avg_ms": 1500} for c in contract.base()["enums"]["FailCode"]])))
    lat = [{"kind": k, "count": 3, "phases": {p: {"p50": 50, "p90": 100, "max": 130} for p in health.PHASES}} for k in ("tap", "key", "swipe", "unlock")]
    out += [("lat", t) for t in health.render_lat(lat)]
    out += [("why", t) for t in health.render_lat_why([dict({"kind": "tap", "total": 4}, **dict.fromkeys(health.WHYS, 1))])]
    power = {"last": {"mv": 4000, "pct": 80, "vbus": True, "current_ma": 12}, "current_ma_avg": 11.0, "drain_pct_per_h": 1.5, "battery_hours": 2.0, "pairs": 1, "tier_share": [.1, .2, .3, .1], "asleep_share": .3}
    for p in (power, dict(power, drain_pct_per_h=None, last=dict(power["last"], vbus=False))):
        out += [("power", t) for t in health.render_power(p)]
    cause = [{"code": "wifi_no_ap", "count": 2, "avg_ms": 6000}]
    for failures in (2, 9):
        out += [("sync", t) for t in health.render_sync_failures({"last": {"at": 1.0, "failures": failures, "causes": cause}, "window": {"checkins": 2, "causes": cause}})]
    for reason, text in (("sleep_hint", "Hello"), ("replayed", None)):
        shown = {"last_show_app": "wall", "last_show_text": text}
        w = dict(shown, app="wall", consecutive_missed=4, held_reason={"reason": reason})
        out += [("wake", t) for t in health.render_wake_health({"node_missed_last": 1, "node_missed_max": 2, "schedules": [
            {"key": "panel-1/screen", "health": dict(shown, last_show_at=1.0, answered=1), "warning": w}, {"key": "x", "health": {}, "warning": None}]})]
    return out


class SentenceTests(unittest.TestCase):
    def test_no_sentence_of_the_report_is_chinese_in_english(self):
        with in_language("en_US.UTF-8"):
            for what, text in every_sentence():
                self.assertIsNone(CJK.search(text), "%s: %s" % (what, text))
                self.assertNotIn("cli.health.", text)
                self.assertNotRegex(text, r"\{\w*\}")                     # every place in the sentence was filled in

    def test_every_sentence_is_chinese_in_chinese(self):
        with in_language("en_US.UTF-8"):
            en = every_sentence()
        with in_language("zh_TW.UTF-8"):
            for (what, text), (_, other) in zip(every_sentence(), en):
                self.assertNotIn("cli.health.", text)
                if "p50" not in text and "/" not in text.split()[-1]:                 # the rows of a table are numbers
                    self.assertNotEqual(text, other, what)

    def test_a_stored_text_nobody_knows_is_shown_as_it_is(self):
        with in_language("en_US.UTF-8"):
            self.assertEqual(health.read_error("something new"), "something new")
            self.assertEqual(health.not_decoded({"state": "newer", "reason": "something new"}), "something new")
            self.assertEqual(health.not_decoded({"state": "failed", "reason": crashdecode.BAD_CHIP}), "This chip is not supported: there is no addr2line for it (the addresses are kept)")
            self.assertEqual(health.reason_text("newer"), "newer")


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.cleanup)
        ev = []
        for i, reset in enumerate(("power_on", "software", "panic")):
            ev += checkin(at("10:0%d:00" % i), node=NODE, reset=reset, boot=5 + 2 * i)
        self.fx.trace("09:59:00", ev)
        d = self.fx.dir / "nodes" / NODE
        d.mkdir(parents=True)
        self.entry = {"key": "boot-9/e1", "at": at("10:02:00"), "node": NODE, "reset": "panic", "boot": 9, "version": "v1", "slot": "ota_0", "log": ["I (1) last words", "=== boot #9 reset=panic ==="],
                      "boot_line_found": True, "panic": PANIC, "crash_same_image": False, "decoded": decoded("no_elf", "沒有 app=1a2b3c4d 的 ELF"), "trial_key": "t1"}
        self.write(self.entry)
        (d / "trials.jsonl").write_text(json.dumps(TRIAL) + "\n")

    def write(self, entry):
        (self.fx.dir / "nodes" / NODE / "resets.jsonl").write_text(json.dumps(entry, ensure_ascii=False) + "\n")

    def health(self, lang, *more, node=NODE):
        r = subprocess.run([sys.executable, str(ROOT / "bin" / "weave"), "device", "health", node, "--state-dir", str(self.fx.dir), "--since", "2026-11-20 00:00", *more],
                           capture_output=True, text=True, timeout=60, env=clean_env(LANG=lang))
        return r.returncode, r.stdout, r.stderr

    def test_the_command_follows_the_system_language(self):
        code, en, _ = self.health("en_US.UTF-8")
        self.assertEqual(code, 0)
        self.assertIsNone(CJK.search(en), en)
        self.assertIn("Reboots: 4 (2 seen, 2 missed in between)", en)
        self.assertIn("firmware crash (panic)", en)
        self.assertIn("ui crashed (ran an illegal instruction, IllegalInstruction), pc=0x42001234 (not decoded: There is no ELF file for app=1a2b3c4d", en)
        code, zh, _ = self.health("zh_TW.UTF-8")
        self.assertEqual(code, 0)
        for want in ("共 3 次 check-in", "重開機：4 次（看到 2 次，中間漏看 2 次）", "程式當機（panic）", "ui 當機（執行了不合法的指令，IllegalInstruction），pc=0x42001234（沒有解碼：沒有 app=1a2b3c4d 的 ELF",
                     "重開機前的最後 1 行 log："):
            self.assertIn(want, zh)

    def test_errors_and_their_exit_code(self):
        for lang, chinese in (("en_US.UTF-8", False), ("zh_TW.UTF-8", True)):
            code, _, err = self.health(lang, node="nobody")
            self.assertEqual((code, bool(CJK.search(err))), (1, chinese), err)

    def test_every_note_about_the_missing_log(self):
        cases = [{"log": [], "log_error": t} for t in LOG_ERRORS] + [{"log": []}, {"log": ["=== boot #9 x"]}, {"boot_line_found": False}, {"boot": 1}]
        for lang, chinese in (("en_US.UTF-8", False), ("zh_TW.UTF-8", True)):
            for kw in cases:
                self.write({**self.entry, "log_error": None, **kw})
                with in_language(lang):
                    r = health.build(self.fx.dir, NODE, at("00:00:00"), now=at("11:00:00"))
                    self.assertEqual(bool(CJK.search(r["last_abnormal"]["log_note"])), chinese, r["last_abnormal"]["log_note"])
                    if not chinese:
                        self.assertIsNone(CJK.search("\n".join(health.render(r))))

    def test_the_json_has_the_same_structure_and_the_codes_in_both(self):
        a, b = (json.loads(self.health(lang, "--json")[1]) for lang in ("en_US.UTF-8", "zh_TW.UTF-8"))
        self.assertNotEqual(a["last_abnormal"].pop("conclusion"), b["last_abnormal"].pop("conclusion"))
        for d in (a, b):
            d.pop("until")                                                       # the moment it ran
        self.assertEqual(a, b)                                                    # what was stored (decoded.reason too) stays as it is

    def test_the_bundle_of_diagnose(self):
        from cli import diagnose
        tmp = Path(tempfile.mkdtemp(prefix="edgeweave-lang-", dir="/var/tmp"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for lang, chinese in (("en_US.UTF-8", False), ("zh_TW.UTF-8", True)):
            with in_language(lang):
                r = diagnose.collect(self.fx.dir, tmp / "no-hub.json", NODE, at("00:00:00"), out=tmp / lang, now=at("11:00:00"), secrets_dir=tmp)
            self.assertEqual(r["rule"], "abnormal_reboot")
            for name in ("summary.md", "health.txt"):
                text = (tmp / lang / name).read_text()
                self.assertEqual(bool(CJK.search(text)), chinese, text)


if __name__ == "__main__":
    unittest.main()
