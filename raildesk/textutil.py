"""原文保留的文本工具。

资料要求保留原始全角、简写和标点，因此任何匹配都不在原文上直接改写，
而是先做 NFKC 归一得到检索串，同时维护"归一位置 -> 原文位置"的映射，
使每个匹配都能回到旅客原话或公告原文的字符位置。
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Span:
    """原文中的一个片段，位置均针对未归一的原始字符串。"""

    text: str
    start: int
    end: int

    def as_locator(self) -> dict:
        return {"text": self.text, "start": self.start, "end": self.end}


@dataclass(frozen=True)
class Normalized:
    """归一后的文本及位置映射。

    map_to_orig[i] 给出归一文本第 i 个字符在原文中的下标。
    本业务资料中的全角字符（含全角字母数字）NFKC 后均为一对一展开，
    映射长度与归一文本一致；这里仍按字符逐个映射以保证稳健。
    """

    raw: str
    text: str
    map_to_orig: tuple[int, ...]

    def slice_span(self, norm_start: int, norm_end: int) -> Span:
        start = self.map_to_orig[norm_start]
        end = self.map_to_orig[norm_end - 1] + 1
        return Span(self.raw[start:end], start, end)


def normalize(raw: str) -> Normalized:
    """NFKC 归一（全角转半角等），保留到原文的字符映射。"""
    out_chars: list[str] = []
    mapping: list[int] = []
    for index, char in enumerate(raw):
        folded = unicodedata.normalize("NFKC", char)
        for part in folded:
            out_chars.append(part)
            mapping.append(index)
    return Normalized(raw=raw, text="".join(out_chars), map_to_orig=tuple(mapping))


def find_spans(norm: Normalized, needle: str) -> list[Span]:
    """在归一文本中查找 needle 的全部出现，返回原文片段。"""
    spans: list[Span] = []
    start = 0
    while True:
        pos = norm.text.find(needle, start)
        if pos < 0:
            return spans
        spans.append(norm.slice_span(pos, pos + len(needle)))
        start = pos + len(needle)
