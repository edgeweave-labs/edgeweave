"""The trace retention rule carries its own basis in the reference docs, not only in a commit message.

docs/reference/production-hub.md has a "## Trace retention" section that says:
- how big the trace gets for one device checking in every 15 minutes over 72 hours (and for the whole Hub),
  with numbers that agree with each other (KB per check-in x 288 check-ins = MB per 72 hours);
- how long traces are kept, matching TRACE_KEEP_S in hub/deploystate.py (one owner of the number);
- why the old LOG_KEEP = 7 existed and why it was replaced (it counted Hub starts, not time).
"""
import re
import unittest
from pathlib import Path

from hub import deploystate

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "reference" / "production-hub.md"
CHECKINS_72H = 72 * 60 // 15      # 288


def section():
    text = DOC.read_text(encoding="utf-8")
    m = re.search(r"^## Trace retention\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1) if m else None


class TraceRetentionDoc(unittest.TestCase):
    def setUp(self):
        self.sec = section()
        self.assertIsNotNone(self.sec, "docs/reference/production-hub.md needs a '## Trace retention' section")

    def test_one_device_every_15_minutes_for_72_hours_is_estimated(self):
        s = self.sec
        self.assertIn("every 15 minutes", s)
        self.assertIn("%d check-ins" % CHECKINS_72H, s)
        kb = re.search(r"([\d.]+) KB per check-in", s)
        self.assertIsNotNone(kb, "state the measured size of one check-in as '<n> KB per check-in'")
        dev = re.search(r"one device[^\n]*?([\d.]+) MB per 72 hours", s, re.I)
        self.assertIsNotNone(dev, "state one device's size as '... one device ... <n> MB per 72 hours' on one line")
        want = float(kb.group(1)) * CHECKINS_72H / 1024
        self.assertAlmostEqual(float(dev.group(1)), want, delta=max(0.1, want * 0.2),
                               msg="per-device 72 h size does not follow from KB per check-in x %d" % CHECKINS_72H)

    def test_whole_hub_size_over_the_retention_period_is_given(self):
        s = self.sec
        days = deploystate.TRACE_KEEP_S // 86400
        self.assertRegex(s, r"whole Hub[^\n]*?[\d.]+ MB per 72 hours")
        self.assertRegex(s, r"[\d.]+ MB per %d days" % days)

    def test_retention_period_matches_the_code(self):
        days = deploystate.TRACE_KEEP_S // 86400
        m = re.search(r"kept for (\d+) days", self.sec)
        self.assertIsNotNone(m, "say 'kept for <n> days'")
        self.assertEqual(int(m.group(1)), days, "doc and TRACE_KEEP_S disagree")
        self.assertIn("TRACE_KEEP_S", self.sec)

    def test_why_log_keep_7_existed_is_explained(self):
        s = self.sec
        self.assertRegex(s, r"LOG_KEEP\s*=\s*7")
        self.assertRegex(s, r"(?i)one (trace )?file per Hub start")
        self.assertRegex(s, r"(?i)no reason (was|is) recorded|not based on time|counted Hub starts")


if __name__ == "__main__":
    unittest.main()
