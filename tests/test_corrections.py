"""更正影响分析与历史答复依据回查测试。"""
import unittest

from raildesk.corrections import analyze_correction, reconstruct_answers
from raildesk.materials import load_materials
from raildesk.notices import KnowledgeBase

MATERIALS = "materials"


class CorrectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.materials = load_materials(MATERIALS)
        cls.kb = KnowledgeBase(cls.materials)
        cls.answers = reconstruct_answers(cls.materials, cls.kb)

    def _answer(self, desk_event_id):
        return next(
            a for a in self.answers if a.desk_event_id == desk_event_id
        )

    def test_historical_answers_keep_point_in_time_basis(self):
        h1 = self._answer("h1")
        # h1 发送于 11:00，订餐依据是当时有效的 n2#s2，换乘依据 n3#t1
        self.assertIn("n2#s2", h1.basis_fact_ids)
        self.assertIn("n3#t1", h1.basis_fact_ids)
        self.assertEqual(sorted(h1.basis_run_ids), ["r10", "r13"])

    def test_n4_requires_resending_meal_promise_but_keeps_quiet_answer(self):
        impacts = {i.target_message_id: i for i in
                   analyze_correction("n4", self.materials, self.kb, self.answers)}
        h1 = impacts["m3"]
        self.assertEqual(h1.overall_action, "resend")
        service_impact = next(
            i for i in h1.impacts if i.commitment.kind == "service"
        )
        self.assertEqual(service_impact.action, "resend")
        self.assertEqual(service_impact.old_basis_fact_ids, ["n2#s2"])
        self.assertEqual(service_impact.new_basis_fact_ids, ["n4#s1"])
        # h2 的静音车厢不受 n4 影响，无需补发
        h2 = impacts["m5"]
        self.assertEqual(h2.overall_action, "none")

    def test_n5_code_only_correction_needs_no_resend(self):
        impacts = analyze_correction(
            "n5", self.materials, self.kb, self.answers
        )
        h3 = next(i for i in impacts if i.target_message_id == "m6")
        self.assertEqual(h3.overall_action, "none")
        # 旧依据仍可回查，新依据链指向 n5
        boarding = h3.impacts[0]
        self.assertEqual(boarding.old_basis_fact_ids, ["n1#c4"])
        self.assertEqual(boarding.new_basis_fact_ids, ["n5#c1"])

    def test_n6_invalidates_transfer_advice(self):
        impacts = analyze_correction(
            "n6", self.materials, self.kb, self.answers
        )
        h1 = next(i for i in impacts if i.target_message_id == "m3")
        self.assertEqual(h1.overall_action, "resend")
        transfer_impact = next(
            i for i in h1.impacts if i.commitment.kind == "transfer"
        )
        self.assertTrue(transfer_impact.changed)
        self.assertEqual(transfer_impact.new_basis_fact_ids, ["n6#t1"])

    def test_answers_after_notice_are_not_reconsidered(self):
        # 更正分析只覆盖公告发布之前的答复
        for notice_id in ("n4", "n5", "n6"):
            for impact in analyze_correction(
                notice_id, self.materials, self.kb, self.answers
            ):
                answer = self._answer(impact.desk_event_id)
                self.assertLess(
                    answer.time, self.materials.notices[notice_id].published
                )

    def test_trace_chain_includes_superseded_facts(self):
        h1 = self._answer("h1")
        # 旧事实保留 superseded_by 标记，可从答复查到“当时依据、后来被谁替代”
        fact_ids = set(h1.basis_fact_ids)
        supersessions = {
            f.id: f.superseded_by
            for f in (self.kb.service_facts + self.kb.transfer_facts)
            if f.id in fact_ids
        }
        self.assertEqual(supersessions["n2#s2"], "n4#s1")
        self.assertEqual(supersessions["n3#t1"], "n6#t1")


if __name__ == "__main__":
    unittest.main()
