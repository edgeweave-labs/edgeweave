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


HOME = [{"start": "07:00", "end": "18:00", "pages": ["photo-frame"]},
        {"start": "18:00", "end": "01:00", "pages": ["home-panel", "status board"]},
        {"start": "01:00", "end": "07:00", "pages": [], "freeze": True}]


class FreezeSlotTests(unittest.TestCase):
    """凍結時段：不指定頁面（命令列 =freeze），時段照樣要蓋滿 24 小時；交界、next_wake 的夾法和一般時段一樣。"""

    def test_the_command_line_spells_a_frozen_slot_as_freeze(self):
        self.assertEqual(S.parse_slot_spec("01:00-07:00=freeze"), {"start": "01:00", "end": "07:00", "pages": [], "freeze": True})
        self.assertEqual(S.parse_slot_spec("07:00-18:00=photo-frame"), {"start": "07:00", "end": "18:00", "pages": ["photo-frame"]})

    def test_freeze_is_a_reserved_word_not_an_app_name_and_cannot_mix_with_pages(self):
        with self.assertRaises(S.ScheduleError):
            S.parse_slot_spec("01:00-07:00=freeze,photo-frame")
        with self.assertRaises(S.ScheduleError):
            S.normalize([{"start": "00:00", "end": "24:00", "pages": ["freeze"]}])
        with self.assertRaises(S.ScheduleError):
            S.normalize([{"start": "01:00", "end": "07:00", "pages": ["a"], "freeze": True}, {"start": "07:00", "end": "01:00", "pages": ["b"]}])

    def test_a_frozen_slot_counts_toward_covering_24_hours_like_any_other(self):
        n = S.normalize(HOME)
        self.assertEqual(sum(s["length"] for s in n), S.DAY)
        self.assertEqual([bool(s["freeze"]) for s in n], [True, False, False])      # 依起點排序：01:00 凍結、07:00 相框、18:00 儀表板
        with self.assertRaises(S.ScheduleError) as cm:                    # 凍結時段不能少掉：01:00-07:00 沒人管 → 整份拒絕
            S.normalize(HOME[:2])
        self.assertIn("01:00-07:00", "".join(cm.exception.reasons))
        with self.assertRaises(S.ScheduleError) as cm:                    # 凍結和別的時段重疊也一樣
            S.normalize([HOME[0], HOME[1], {"start": "00:00", "end": "07:00", "pages": [], "freeze": True}])
        self.assertIn("00:00-01:00", "".join(cm.exception.reasons))

    def test_a_schedule_where_everything_is_frozen_is_refused(self):
        with self.assertRaises(S.ScheduleError) as cm:
            S.normalize([{"start": "00:00", "end": "24:00", "pages": [], "freeze": True}])
        self.assertIn("凍結", "".join(cm.exception.reasons))

    def test_the_stored_form_marks_only_frozen_slots(self):
        pub = S.public(S.normalize(HOME))
        self.assertEqual(pub[0], {"start": "01:00", "end": "07:00", "pages": [], "freeze": True})
        self.assertNotIn("freeze", pub[1])                             # 一般時段的存法不變：舊的狀態檔照舊讀得進來
        self.assertEqual(S.normalize(pub), S.normalize(HOME))          # 存起來再讀回來是同一份

    def test_the_boundary_before_a_frozen_slot_and_the_end_of_it(self):
        n = S.normalize(HOME)
        self.assertEqual(S.slot_index_at(n, 60), 0)
        self.assertEqual(S.slot_index_at(n, 6 * 60 + 59), 0)
        self.assertEqual(S.seconds_to_boundary(n, *at(0, 30)), 30 * 60)           # 00:30 離凍結開始 30 分鐘
        self.assertEqual(S.seconds_to_boundary(n, *at(1, 0)), 6 * 3600)           # 凍結開始：離 07:00 整整 6 小時
        self.assertEqual(S.seconds_to_boundary(n, *at(2, 0)), 5 * 3600)
        self.assertEqual(S.clamp_wake(2 * 86400, S.seconds_to_boundary(n, *at(2, 0))), 5 * 3600)   # 睡到時段結束

    def test_describe_says_frozen(self):
        out = S.describe(S.normalize(HOME), 0)
        self.assertIn("凍結", out[0])
        self.assertTrue(out[0].endswith("← 現在"))


if __name__ == "__main__":
    unittest.main()
