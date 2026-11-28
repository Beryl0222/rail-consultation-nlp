"""文本归一与原话定位测试。"""
import unittest

from raildesk.textutil import find_spans, normalize


class NormalizeTest(unittest.TestCase):
    def test_fullwidth_code_maps_to_halfwidth_with_original_span(self):
        raw = "票上写 Ｋ４０５、群里又说是V208"
        norm = normalize(raw)
        self.assertIn("K405", norm.text)
        spans = find_spans(norm, "K405")
        self.assertEqual(len(spans), 1)
        # 定位必须回到原文的全角字符
        self.assertEqual(spans[0].text, "Ｋ４０５")
        self.assertEqual(raw[spans[0].start:spans[0].end], "Ｋ４０５")

    def test_halfwidth_span_roundtrip(self):
        raw = "再换D61去青甫"
        norm = normalize(raw)
        spans = find_spans(norm, "D61")
        self.assertEqual(spans[0].text, "D61")
        self.assertEqual(raw[spans[0].start:spans[0].end], "D61")

    def test_fullwidth_comma_normalized(self):
        norm = normalize("蓬湾，青甫")
        self.assertIn(",", norm.text)


if __name__ == "__main__":
    unittest.main()
