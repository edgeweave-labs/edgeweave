"""螢幕排程的純邏輯（hub/schedule.py）：時段解析、蓋滿 24 小時、跨午夜、交界、夾 next_wake、換頁。沒有 I/O。"""
import unittest

from hub import schedule as S

DAY_NIGHT = [{"start": "07:00", "end": "22:00", "pages": ["home-panel", "status board"]},
             {"start": "22:00", "end": "07:00", "pages": ["photo-frame"]}]


def at(h, m=0, s=0):
    return h * 60 + m, s


class ParseTests(unittest.TestCase):
    def test_clock_text_is_strict(self):
        self.assertEqual(S.parse_clock("07:00"), 420)
        self.assertEqual(S.parse_clock("7:05"), 425)
        self.assertEqual(S.parse_clock("24:00"), 1440)
        for bad in ("25:00", "07:60", "24:30", "0700", "7", "ab:cd", "", None, 7):
            with self.assertRaises(S.ScheduleError, msg=repr(bad)):
                S.parse_clock(bad)

    def test_slot_spec_from_the_command_line(self):
        self.assertEqual(S.parse_slot_spec("07:00-22:00=home-panel,status board"),
                         {"start": "07:00", "end": "22:00", "pages": ["home-panel", "status board"]})
        for bad in ("07:00-22:00", "07:00=home-panel", "07:00-08:00-09:00=x"):
            with self.assertRaises(S.ScheduleError, msg=bad):
                S.parse_slot_spec(bad)


class CoverageTests(unittest.TestCase):
    def test_day_and_night_cover_24_hours_and_sort_by_start(self):
        n = S.normalize(list(reversed(DAY_NIGHT)))
        self.assertEqual([(s["start"], s["end"]) for s in n], [("07:00", "22:00"), ("22:00", "07:00")])
        self.assertEqual(sum(s["length"] for s in n), S.DAY)

    def test_a_gap_is_refused_and_named(self):
        with self.assertRaises(S.ScheduleError) as cm:
            S.normalize([{"start": "07:00", "end": "21:00", "pages": ["a"]}, {"start": "22:00", "end": "07:00", "pages": ["b"]}])
        self.assertIn("21:00-22:00", "".join(cm.exception.reasons))

    def test_overlap_is_refused_and_named(self):
        with self.assertRaises(S.ScheduleError) as cm:
            S.normalize([{"start": "07:00", "end": "23:00", "pages": ["a"]}, {"start": "22:00", "end": "07:00", "pages": ["b"]}])
        self.assertIn("22:00-23:00", "".join(cm.exception.reasons))

    def test_a_gap_across_midnight_is_reported_as_one_range(self):
        with self.assertRaises(S.ScheduleError) as cm:
            S.normalize([{"start": "01:00", "end": "23:00", "pages": ["a"]}])
        self.assertEqual([r for r in cm.exception.reasons if "沒有蓋滿" in r][0].count("23:00-01:00"), 1)

    def test_one_slot_can_be_the_whole_day(self):
        for start, end in (("00:00", "24:00"), ("07:00", "07:00"), ("00:00", "00:00")):
            n = S.normalize([{"start": start, "end": end, "pages": ["a"]}])
            self.assertEqual(n[0]["length"], S.DAY, (start, end))

    def test_bad_fields_are_all_reported_not_just_the_first(self):
        with self.assertRaises(S.ScheduleError) as cm:
            S.normalize([{"start": "xx", "end": "07:00", "pages": ["a"]}, {"start": "07:00", "end": "22:00", "pages": []},
                         {"start": "22:00", "end": "07:00", "pages": ["a", "a"]}])
        self.assertEqual(len(cm.exception.reasons), 3)

    def test_nothing_to_schedule_is_refused(self):
        for bad in ([], None, "x"):
            with self.assertRaises(S.ScheduleError):
                S.normalize(bad)

    def test_the_stored_form_drops_the_working_fields(self):
        self.assertEqual(S.public(S.normalize(DAY_NIGHT)), [
            {"start": "07:00", "end": "22:00", "pages": ["home-panel", "status board"]}, {"start": "22:00", "end": "07:00", "pages": ["photo-frame"]}])


class WhichSlotTests(unittest.TestCase):
    def setUp(self):
        self.n = S.normalize(DAY_NIGHT)

    def test_slot_edges_start_inclusive_end_exclusive(self):
        self.assertEqual(S.slot_index_at(self.n, 6 * 60 + 59), 1)
        self.assertEqual(S.slot_index_at(self.n, 7 * 60), 0)
        self.assertEqual(S.slot_index_at(self.n, 21 * 60 + 59), 0)
        self.assertEqual(S.slot_index_at(self.n, 22 * 60), 1)

    def test_the_night_slot_crosses_midnight(self):
        for minute in (22 * 60, 23 * 60 + 59, 0, 3 * 60, 6 * 60 + 59):
            self.assertEqual(S.slot_index_at(self.n, minute), 1, minute)

    def test_seconds_to_the_next_boundary(self):
        self.assertEqual(S.seconds_to_boundary(self.n, *at(21, 0)), 3600)
        self.assertEqual(S.seconds_to_boundary(self.n, *at(21, 59, 30)), 30)
        self.assertEqual(S.seconds_to_boundary(self.n, *at(23, 0)), 8 * 3600)             # 跨午夜：到隔天 07:00
        self.assertEqual(S.seconds_to_boundary(self.n, *at(0, 0)), 7 * 3600)
        self.assertEqual(S.seconds_to_boundary(self.n, *at(6, 59, 59)), 1)
        self.assertEqual(S.seconds_to_boundary(self.n, *at(7, 0)), 15 * 3600)            # 剛好在交界上：已經是新時段

    def test_a_single_slot_has_no_boundary(self):
        one = S.normalize([{"start": "00:00", "end": "24:00", "pages": ["a"]}])
        self.assertIsNone(S.seconds_to_boundary(one, *at(12, 0)))

    def test_clamping_next_wake(self):
        self.assertEqual(S.clamp_wake(7200, 3600), 3600)
        self.assertEqual(S.clamp_wake(1800, 3600), 1800)           # 本來就比交界近：不動
        self.assertEqual(S.clamp_wake(7200, 0), 1)                 # 至少 1 秒
        self.assertEqual(S.clamp_wake(7200, None), 7200)           # 沒有交界：原樣
        self.assertIsNone(S.clamp_wake(None, 3600))                # 沒給就沒有

    def test_local_time_with_a_fixed_offset(self):
        epoch = 1_800_000_000            # 2027-01-15 08:00:00 UTC
        self.assertEqual(S.local_now(epoch, 0), (8 * 60, 0))
        self.assertEqual(S.local_now(epoch + 5, 480), (16 * 60, 5))
        self.assertEqual(S.local_now(epoch, -480), (0, 0))


class PagingTests(unittest.TestCase):
    def test_pages_wrap_around_both_ways(self):
        self.assertEqual([S.step_page(i, 3, 1) for i in range(3)], [1, 2, 0])
        self.assertEqual([S.step_page(i, 3, -1) for i in range(3)], [2, 0, 1])
        self.assertEqual(S.step_page(0, 1, 1), 0)

    def test_describe_marks_the_current_slot(self):
        out = S.describe(S.normalize(DAY_NIGHT), 1)
        self.assertIn("07:00-22:00", out[0])
        self.assertTrue(out[1].endswith("← 現在"))
        self.assertFalse(out[0].endswith("← 現在"))


if __name__ == "__main__":
    unittest.main()
