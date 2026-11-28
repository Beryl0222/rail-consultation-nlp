"""公告条款解析、更正链与时点知识库测试。"""
import unittest
from datetime import datetime

from raildesk.materials import load_materials
from raildesk.notices import KnowledgeBase

MATERIALS = "materials"


class NoticeParseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = load_materials(MATERIALS)
        cls.kb = KnowledgeBase(cls.materials)

    def test_every_clause_is_parsed(self):
        # 演练资料的每一条公告都必须被提取器覆盖，未识别条款显式挂出即为失败
        self.assertEqual(
            self.kb.unparsed, [],
            [u.locator["text"] for u in self.kb.unparsed],
        )

    def test_code_facts_match_notice_wording(self):
        by_key = {
            (f.code, f.start_day, f.from_station, f.to_station): f.new_code
            for f in self.kb.code_facts
        }
        self.assertEqual(by_key[("K405", "2026-12-01", None, None)], "V208")
        self.assertEqual(by_key[("K405", "2026-12-02", None, None)], "V320")
        self.assertEqual(by_key[("K450", "2026-12-02", "C", "D")], "V208")
        self.assertEqual(by_key[("D61", "2026-12-02", None, None)], "S61")
        self.assertEqual(by_key[("D63", "2026-12-02", None, None)], "S63")

    def test_same_display_code_keeps_direction_scope(self):
        # V208 同时是 r10（灵川北->蓬湾）与 r12（蓬湾->灵川南）的屏显，
        # 方向限定必须保留，公告还声明不能用于灵川北方向。
        fact = next(
            f for f in self.kb.code_facts
            if f.code == "K450" and f.start_day == "2026-12-02"
        )
        self.assertEqual((fact.from_station, fact.to_station), ("C", "D"))
        kinds = [c["kind"] for c in self.kb.parsed["n1"].confirmations]
        self.assertIn("forbidden_direction", kinds)

    def test_service_and_transfer_facts(self):
        meals = [
            f for f in self.kb.service_facts if f.service_id == "meal"
        ]
        self.assertTrue(any(
            f.code == "K405" and f.start_day == "2026-12-01"
            and (f.from_station, f.to_station) == ("B", "C") and f.allowed
            for f in meals
        ))
        xfer = self.kb.transfer_facts
        self.assertTrue(any(
            f.station_id == "C" and f.day is None and f.min_minutes == 15
            for f in xfer
        ))
        self.assertTrue(any(
            f.station_id == "C" and f.day == "2026-12-02" and f.min_minutes == 16
            for f in xfer
        ))


class SupersessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = load_materials(MATERIALS)
        cls.kb = KnowledgeBase(cls.materials)

    def test_supersession_marks_only_overlapping_scope(self):
        marked = {f.id: f.superseded_by for f in self.kb.service_facts}
        # n4 只否定 12-01 K405 凌桥->蓬湾订餐
        self.assertEqual(marked["n2#s2"], "n4#s1")
        # 静音车厢、12-02 订餐、K450 静音均不受影响
        self.assertIsNone(marked["n2#s1"])
        self.assertIsNone(marked["n2#s4"])
        self.assertIsNone(marked["n2#s5"])
        # n5 只替代 K511 的屏显事实；n6 只替代通用换乘规则
        self.assertEqual(
            next(f for f in self.kb.code_facts
                 if f.code == "K511" and f.new_code == "V610").superseded_by,
            "n5#c1",
        )
        self.assertEqual(
            next(f for f in self.kb.transfer_facts if f.min_minutes == 15)
            .superseded_by,
            "n6#t1",
        )


class TimeScopedKnowledgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = load_materials(MATERIALS)
        cls.kb = KnowledgeBase(cls.materials)
        cls.before_n4 = datetime(2026, 12, 1, 11, 0)
        cls.after_n4 = datetime(2026, 12, 1, 16, 0)
        cls.before_n5 = datetime(2026, 12, 1, 11, 0)
        cls.after_n5 = datetime(2026, 12, 1, 16, 0)

    def test_old_fact_visible_before_correction_hidden_after(self):
        r10 = self.materials.runs["r10"]
        before = self.kb.service_status("meal", r10, "B", "C", self.before_n4)
        after = self.kb.service_status("meal", r10, "B", "C", self.after_n4)
        self.assertEqual(before.status, "yes")
        self.assertEqual([f.id for f in before.basis], ["n2#s2"])
        self.assertEqual(after.status, "no")
        self.assertEqual([f.id for f in after.basis], ["n4#s1"])

    def test_display_code_correction_visible_only_after_notice(self):
        r15 = self.materials.runs["r15"]
        code_before, basis_before = self.kb.display_code_for(r15, self.before_n5)
        code_after, basis_after = self.kb.display_code_for(r15, self.after_n5)
        self.assertEqual(code_before, "V610")
        self.assertEqual(code_after, "V611")
        self.assertEqual(basis_after.id, "n5#c1")

    def test_day_specific_transfer_rule_overrides_general(self):
        before = datetime(2026, 12, 1, 11, 0)
        after = datetime(2026, 12, 1, 16, 30)
        minutes_before, fact_before = self.kb.transfer_minutes(
            "C", "2026-12-02", before
        )
        minutes_after, fact_after = self.kb.transfer_minutes(
            "C", "2026-12-02", after
        )
        self.assertEqual(minutes_before, 15)
        self.assertEqual(fact_before.id, "n3#t1")
        self.assertEqual(minutes_after, 16)
        self.assertEqual(fact_after.id, "n6#t1")

    def test_unknown_service_is_not_promised(self):
        r11 = self.materials.runs["r11"]
        verdict = self.kb.service_status(
            "bike", r11, "B", "C", datetime(2026, 12, 1, 16, 0)
        )
        self.assertEqual(verdict.status, "unknown")
        self.assertEqual(verdict.basis, [])


if __name__ == "__main__":
    unittest.main()
