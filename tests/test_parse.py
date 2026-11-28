"""旅客来话解析测试：日期、车站、排除项、转述线索与行程段。"""
import unittest
from datetime import datetime

from raildesk.materials import load_materials
from raildesk.parse import MessageParser

MATERIALS = "materials"
AT = datetime(2026, 12, 1, 10, 55)


class MessageParseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = load_materials(MATERIALS)
        cls.parser = MessageParser(cls.materials)

    def _parse(self, message_id):
        message = self.materials.messages[message_id]
        return self.parser.parse(message.id, message.text, message.time)

    def test_chinese_numeral_day_and_station_aliases(self):
        parsed = self._parse("m1")
        days = [m.value for m in parsed.days]
        self.assertIn("2026-12-02", days)
        station_ids = {m.value for m in parsed.stations}
        self.assertEqual(station_ids, {"B", "C", "E"})

    def test_weekday_resolves_to_run_start_day(self):
        parsed = self._parse("m6")
        # 周五相对 2026-12-01（周二）即 12-04，对应 K511 始发日
        self.assertIn("2026-12-04", [m.value for m in parsed.days])

    def test_fullwidth_old_code_and_forwarded_new_code(self):
        parsed = self._parse("m1")
        values = {m.value: m for m in parsed.codes}
        self.assertIn("K405", values)
        # 群里转述的 V208 只作线索
        hinted = [m for m in parsed.codes if m.value == "V208"]
        self.assertTrue(any(m.hint_only for m in hinted))

    def test_traveler_excludes_friends_return_ticket(self):
        parsed = self._parse("m1")
        excluded = [m for m in parsed.codes if m.excluded]
        self.assertTrue(excluded)
        self.assertEqual(excluded[0].value, "V208")
        self.assertIn("不是本人行程", excluded[0].note)

    def test_excluded_timeband_does_not_set_tod_condition(self):
        parsed = self._parse("m7")
        # “凌晨那趟不要”是否定，不应填充 tod，但要进入排除列表
        self.assertEqual([m.value for m in parsed.tods], [])
        self.assertEqual(parsed.excluded_tods, ["early"])

    def test_colloquial_service_words(self):
        parsed_meal = self._parse("m1")
        self.assertIn("meal", [m.value for m in parsed_meal.services])
        parsed_bike = self._parse("m7")
        self.assertIn("bike", [m.value for m in parsed_bike.services])

    def test_segments_outbound_transfer_and_return(self):
        parsed = self._parse("m1")
        roles = [s.role for s in parsed.segments]
        self.assertEqual(roles, ["outbound", "transfer", "return"])
        outbound = parsed.segments[0]
        transfer = parsed.segments[1]
        self.assertEqual((outbound.board.value, outbound.alight.value), ("B", "C"))
        # “再换 D61 去青甫”：下车站是青甫，上车站沿去程下车站蓬湾
        self.assertEqual(transfer.alight.value, "E")
        self.assertIn("D61", [m.value for m in transfer.code_mentions])

    def test_change_message_marks_only_changed_fields(self):
        parsed = self._parse("m4")
        self.assertTrue(parsed.has_changes)
        self.assertTrue(parsed.destination_unchanged)
        outbound = next(s for s in parsed.segments if s.role == "outbound")
        self.assertIn("tod", outbound.changes)

    def test_second_trip_reference_flag(self):
        # “第二趟还是照原计划”式引用（合成校验）
        parsed = self.parser.parse(
            "x", "第二趟还是照原计划", datetime(2026, 12, 1, 12, 0)
        )
        self.assertTrue(parsed.second_leg_reference)


if __name__ == "__main__":
    unittest.main()
