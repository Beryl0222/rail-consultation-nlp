"""换乘判断测试：同站留时、跨午夜到达日、跨站不支持、更正前后。"""
import unittest
from datetime import datetime

from raildesk.materials import load_materials
from raildesk.notices import KnowledgeBase
from raildesk.transfer import evaluate_transfer

MATERIALS = "materials"


class TransferTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = load_materials(MATERIALS)
        cls.kb = KnowledgeBase(cls.materials)
        cls.before_n6 = datetime(2026, 12, 1, 11, 0)
        cls.after_n6 = datetime(2026, 12, 1, 16, 30)

    def test_early_connection_meets_15_minutes_before_correction(self):
        verdict = evaluate_transfer(
            self.materials.runs["r10"], self.materials.runs["r13"],
            self.kb, self.before_n6,
        )
        self.assertTrue(verdict.feasible)
        self.assertEqual(verdict.gap_minutes, 15)
        self.assertEqual(verdict.required_minutes, 15)
        self.assertEqual(verdict.basis.id, "n3#t1")
        # 到达蓬湾是 12-02，规则按到达日选取
        self.assertEqual(verdict.arrival_day, "2026-12-02")

    def test_same_connection_fails_after_16_minute_correction(self):
        verdict = evaluate_transfer(
            self.materials.runs["r10"], self.materials.runs["r13"],
            self.kb, self.after_n6,
        )
        self.assertFalse(verdict.feasible)
        self.assertEqual(verdict.required_minutes, 16)
        self.assertEqual(verdict.basis.id, "n6#t1")

    def test_morning_connection_meets_new_rule(self):
        verdict = evaluate_transfer(
            self.materials.runs["r11"], self.materials.runs["r14"],
            self.kb, self.after_n6,
        )
        self.assertTrue(verdict.feasible)
        self.assertEqual(verdict.gap_minutes, 16)
        self.assertEqual(verdict.required_minutes, 16)

    def test_missed_second_train_is_infeasible(self):
        verdict = evaluate_transfer(
            self.materials.runs["r11"], self.materials.runs["r13"],
            self.kb, self.after_n6,
        )
        self.assertFalse(verdict.feasible)
        self.assertIn("接不上", verdict.reason)

    def test_cross_station_transfer_out_of_scope(self):
        # r15 是灵川南->灵川北方向，与 D 系列无共同车站
        verdict = evaluate_transfer(
            self.materials.runs["r15"], self.materials.runs["r13"],
            self.kb, self.after_n6,
        )
        self.assertFalse(verdict.feasible)
        self.assertIn("跨站转乘不在服务范围", verdict.reason)


if __name__ == "__main__":
    unittest.main()
