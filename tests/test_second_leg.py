"""“第二趟还是照原计划”按此前实际给出的选项理解。"""
import unittest
from datetime import datetime

from raildesk.materials import Message, load_materials
from raildesk.notices import KnowledgeBase
from raildesk.session import Session


class SecondLegReferenceTest(unittest.TestCase):
    def test_second_trip_follows_previously_offered_option(self):
        materials = load_materials("materials")
        kb = KnowledgeBase(materials)
        session = Session(materials, kb, "synthetic")

        def say(mid, thread, time, speaker, text):
            return session.handle(Message(
                id=mid, thread=thread, time=datetime.fromisoformat(time),
                speaker=speaker, text=text,
            ))

        # 坐席先给两个第二程选项，旅客随后说“第二趟还是照原计划”
        say("x1", "synthetic", "2026-12-01T10:00", "traveler",
            "二号凌桥到蓬湾，K405，再换车去青甫。")
        say("x2", "synthetic", "2026-12-01T10:01", "agent",
            "第二程可以选凌晨的D61还是上午的D63？先按凌晨、上午的顺序看。")
        resp = say("x3", "synthetic", "2026-12-01T10:02", "traveler",
                   "第二趟还是照原计划。")
        # 不引入新车次、不臆测：仍在已出现的 D61/D63 范围内处理
        transfer = session.legs.get("transfer")
        self.assertIsNotNone(transfer)
        codes = {m["value"] for m in transfer.code_mentions}
        self.assertTrue(codes.issubset({"D61", "D63"}) or codes == set())
        # 响应中不要求旅客猜测屏显新码
        self.assertFalse(
            any("S61" in i.text or "S63" in i.text for i in resp.items)
        )


if __name__ == "__main__":
    unittest.main()
