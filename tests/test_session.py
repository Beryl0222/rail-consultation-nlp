"""会话状态机与候选消解测试（演练四个线程的预期行为）。"""
import unittest
from datetime import datetime

from raildesk.materials import load_materials
from raildesk.notices import KnowledgeBase
from raildesk.session import Session

MATERIALS = "materials"


class SessionHarness:
    def __init__(self):
        self.materials = load_materials(MATERIALS)
        self.kb = KnowledgeBase(self.materials)

    def replay(self, thread):
        session = Session(self.materials, self.kb, thread)
        responses = {}
        for message in self.materials.thread_messages(thread):
            responses[message.id] = session.handle(message)
        return session, responses


class ThreadOneTest(unittest.TestCase):
    """m1-m4：两程候选、凌晨确认、改上午后换乘重判。"""

    def setUp(self):
        self.h = SessionHarness()
        self.session, self.responses = self.h.replay("t1")

    def test_initial_message_keeps_two_outbound_candidates(self):
        response = self.responses["m1"]
        outbound = next(l for l in response.legs if l["role"] == "outbound")
        self.assertIsNone(outbound["confirmed_run"])
        self.assertEqual(
            sorted(c["run_id"] for c in outbound["candidates"]),
            ["r10", "r11"],
        )
        # 朋友的返程 V208 被标记排除
        return_leg = next(l for l in response.legs if l["role"] == "return")
        self.assertTrue(
            any(m["excluded"] for m in return_leg["code_mentions"])
        )

    def test_meal_answer_before_confirmation_uses_traveler_visible_info(self):
        items = self.responses["m1"].items
        answers = [i for i in items if i.kind == "answer"]
        self.assertTrue(any("订餐" in i.text for i in answers))
        # 追问只能用凌晨/上午这种旅客可辨别的信息，不能让旅客猜新车次
        asks = " ".join(i.text for i in items if i.kind == "ask")
        self.assertIn("凌晨", asks)
        self.assertIn("上午", asks)
        self.assertNotIn("V320", asks)
        self.assertNotIn("V208", asks)

    def test_ordinal_confirmation_follows_agent_option_order(self):
        # “前一个”在 m3 时点确认凌晨开行 r10（最终状态在 m4 改成 r11）
        m3 = self.responses["m3"]
        outbound = next(l for l in m3.legs if l["role"] == "outbound")
        self.assertEqual(outbound["confirmed_run"], "r10")
        self.assertEqual(outbound["tod"], "early")
        # 返程被旅客搁置
        self.assertTrue(self.session.legs["return"].closed)

    def test_morning_change_rejudges_only_transfer_and_offers_alternative(self):
        response = self.responses["m4"]
        outbound = next(l for l in response.legs if l["role"] == "outbound")
        self.assertEqual(outbound["confirmed_run"], "r11")
        asks = [i for i in response.items if i.kind == "ask"]
        self.assertTrue(asks)
        # 原 D61/S61 接不上，替代方案是 D63/S63，且用时刻描述而非让旅客猜码
        text = " ".join(i.text for i in asks)
        self.assertIn("D63", text)
        self.assertIn("10:36", text)

    def test_midnight_run_uses_boarding_day_interpretation(self):
        # r10 始发 12-01 晚、凌桥上车已是 12-02 凌晨；旅客说二号要能匹配上
        response = self.responses["m1"]
        outbound = next(l for l in response.legs if l["role"] == "outbound")
        r10 = next(c for c in outbound["candidates"] if c["run_id"] == "r10")
        self.assertTrue(any("上车日" in note for note in r10["notes"]))


class ThreadTwoTest(unittest.TestCase):
    def test_shared_service_conclusion_answered_with_unconfirmed_note(self):
        h = SessionHarness()
        _, responses = h.replay("t2")
        items = responses["m5"].items
        answer = next(i for i in items if i.kind == "answer")
        self.assertIn("静音车厢", answer.text)
        self.assertIn("仍待您确认", answer.text)
        asks = [i for i in items if i.kind == "ask"]
        self.assertTrue(asks)


class ThreadThreeTest(unittest.TestCase):
    def test_weekday_boarding_confirms_run_and_original_ticket(self):
        h = SessionHarness()
        session, responses = h.replay("t3")
        self.assertEqual(session.legs["outbound"].confirmed.id, "r15")
        answer = next(i for i in responses["m6"].items if i.kind == "answer")
        self.assertIn("K511", answer.text)
        self.assertIn("灵川南", answer.text)
        # m6 发生在 n5 之前，屏显依据是 V610 事实
        self.assertTrue(
            any(b["notice_id"] == "n1" for b in answer.basis)
        )


class ThreadFourTest(unittest.TestCase):
    def test_excluded_early_run_leaves_morning_candidate(self):
        h = SessionHarness()
        session, responses = h.replay("t4")
        outbound = session.legs["outbound"]
        excluded = {c.run.id: c for c in outbound.candidates if c.excluded}
        self.assertIn("r10", excluded)  # 凌晨那趟被排除
        self.assertEqual(outbound.confirmed.id, "r11")
        # r12 虽是 V208，但票码 K405 与其叫法矛盾，不能直接拿来当候选
        r12 = next(c for c in outbound.candidates if c.run.id == "r12")
        self.assertTrue(r12.excluded)
        self.assertTrue(r12.conflicts)

    def test_unknown_bike_service_is_not_promised(self):
        h = SessionHarness()
        _, responses = h.replay("t4")
        item = responses["m7"].items[0]
        self.assertEqual(item.kind, "ask")
        self.assertIn("资料暂缺", item.text)
        self.assertIn("自行车随身行", item.text)


class ForwardedCodeTest(unittest.TestCase):
    def test_forwarded_new_code_is_hint_not_evidence(self):
        h = SessionHarness()
        session, _ = h.replay("t1")
        outbound = session.legs["outbound"]
        # m1 里 V208 是群里转述：候选保留线索标注，但不能据此排除 r11
        mentions = {m["value"]: m for m in outbound.code_mentions}
        self.assertTrue(mentions["V208"]["hint_only"])
        run_ids = {c.run.id for c in outbound.candidates}
        self.assertIn("r11", run_ids)


if __name__ == "__main__":
    unittest.main()
