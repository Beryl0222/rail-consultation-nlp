"""旅客来话的结构化解析。

输出保留每个识别结果在原话中的字符位置，便于坐席对照。解析只负责"旅客说了
什么"，不负责判定开行；候选消解在 session 模块完成。

特别处理：
- 全角车次（如 Ｋ４０５）经 NFKC 归一后识别，定位仍回到原文；
- "我朋友的返程也是 V208，那个不是我的"属于旅客主动排除，标 excluded；
- 转述的新车次只作为线索（hint），不能单独用来排除候选；
- 改期/改站消息只标注被改动的字段，已确认条件由会话层保留。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .materials import Materials
from .textutil import Normalized, Span, normalize

CODE_RE = re.compile(r"[A-Z]\d{1,4}")
NUMBER_DAY_RE = re.compile(r"(?<!\d)(\d{1,2})号")
MONTH_DAY_RE = re.compile(r"(\d{1,2})月(\d{1,2})日")
CHINESE_DAY_RE = re.compile(r"([零一二两三四五六七八九十]{1,3})号")
CHINESE_MONTH_DAY_RE = re.compile(r"([零一二两三四五六七八九十]{1,3})月([零一二两三四五六七八九十]{1,3})日")

CHINESE_NUMBERS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}


def chinese_to_int(text: str) -> int:
    """把“十、十二、二十、二十三”等简写转成整数。"""
    if text in CHINESE_NUMBERS:
        return CHINESE_NUMBERS[text]
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = CHINESE_NUMBERS.get(head, 1) if head else 1
        ones = CHINESE_NUMBERS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    total = 0
    for char in text:
        total = total * 10 + CHINESE_NUMBERS[char]
    return total

# 上车时点的口语标签 -> 时刻判定
TOD_MARKERS = (
    ("凌晨", "early"),
    ("上午", "morning"),
)

WEEKDAY_WORDS = {
    "周一": 0, "周二": 1, "周三": 2, "周四": 3,
    "周五": 4, "周六": 5, "周日": 6, "周天": 6,
}

# 排除与引用短语（在归一文本上匹配）
EXCLUSION_PATTERNS = (
    re.compile(r"那个不是我的"),
    re.compile(r"不是我的"),
    re.compile(r"(?P<code>[A-Z]\d{1,4}).{0,8}不要"),
    re.compile(r"不要.{0,8}(?P<code>[A-Z]\d{1,4})"),
    re.compile(r"(?P<tod>凌晨|上午|下午|晚上)那趟不要"),
    re.compile(r"(?P<tod>凌晨|上午|下午|晚上)的不要"),
)
RETURN_CLOSE_PATTERN = "回来那程先不问"
SECOND_LEG_PATTERN = re.compile(r"第[二2]趟")
BOARDING_PATTERNS = ("能直接上", "直接上车", "可以上吗", "能上车", "怎么上车")
CHANGE_PATTERNS = (
    re.compile(r"去程改(?P<tod>凌晨|上午|下午|晚上)"),
    re.compile(r"还是从(?P<station>.+?)上"),
)
DEST_UNCHANGED_PATTERN = "目的地不变"


@dataclass
class Mention:
    value: str
    kind: str  # code / station / service / day / tod
    span: Span
    excluded: bool = False
    hint_only: bool = False
    note: str | None = None


@dataclass
class TripSegment:
    """旅客描述的一段行程（按出现顺序）。"""

    role: str  # outbound / return / transfer
    board: Mention | None = None
    alight: Mention | None = None
    day: Mention | None = None
    tod: Mention | None = None
    code_mentions: list[Mention] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)  # 本程被改动的字段


@dataclass
class ParsedMessage:
    message_id: str
    raw: str
    codes: list[Mention]
    stations: list[Mention]
    services: list[Mention]
    days: list[Mention]
    tods: list[Mention]
    exclusions: list[Span]
    excluded_tods: list[str]
    boarding_question: bool
    segments: list[TripSegment]
    return_deferred: bool
    second_leg_reference: bool
    destination_unchanged: bool
    has_changes: bool


class MessageParser:
    def __init__(self, materials: Materials) -> None:
        self.materials = materials
        self._station_phrases = sorted(
            (
                (phrase, st.id)
                for st in materials.stations.values()
                for phrase in (st.name, *st.aliases)
            ),
            key=lambda pair: len(pair[0]),
            reverse=True,
        )
        self._service_phrases = sorted(
            ((svc.name, svc.id) for svc in materials.services.values()),
            key=lambda pair: len(pair[0]),
            reverse=True,
        )

    # ------------------------------------------------------------------

    def parse(self, message_id: str, text: str, at: datetime) -> ParsedMessage:
        norm = normalize(text)
        codes = self._codes(norm)
        stations = self._stations(norm)
        services = self._services(norm)
        days = self._days(norm, at)
        tods = self._tods(norm)
        exclusions, excluded_tods = self._exclusions(norm, codes)
        segments = self._segments(norm, codes, stations, days, tods)

        return ParsedMessage(
            message_id=message_id,
            raw=text,
            codes=codes,
            stations=stations,
            services=services,
            days=days,
            tods=tods,
            exclusions=exclusions,
            excluded_tods=excluded_tods,
            boarding_question=any(p in norm.text for p in BOARDING_PATTERNS),
            segments=segments,
            return_deferred=RETURN_CLOSE_PATTERN in norm.text,
            second_leg_reference=bool(SECOND_LEG_PATTERN.search(norm.text)),
            destination_unchanged=DEST_UNCHANGED_PATTERN in norm.text,
            has_changes=any(p.search(norm.text) for p in CHANGE_PATTERNS),
        )

    # -- 识别器 ---------------------------------------------------------

    def _codes(self, norm: Normalized) -> list[Mention]:
        mentions: list[Mention] = []
        for match in CODE_RE.finditer(norm.text):
            span = norm.slice_span(match.start(), match.end())
            # 转述语境：仅当代词紧邻“说/显示/通知”等来源时，新码才只作线索
            window = norm.text[max(0, match.start() - 6): match.start()]
            hint_only = any(
                word in window
                for word in ("群里又说", "群里说", "屏显", "通知", "说是", "显示")
            )
            mentions.append(
                Mention(match.group(0), "code", span, hint_only=hint_only,
                        note="转述的新码，仅作线索" if hint_only else None)
            )
        return mentions

    def _stations(self, norm: Normalized) -> list[Mention]:
        mentions: list[Mention] = []
        occupied: list[tuple[int, int]] = []
        for phrase, station_id in self._station_phrases:
            start = 0
            while True:
                pos = norm.text.find(phrase, start)
                if pos < 0:
                    break
                end = pos + len(phrase)
                if not any(a <= pos < b for a, b in occupied):
                    mentions.append(
                        Mention(station_id, "station", norm.slice_span(pos, end))
                    )
                    occupied.append((pos, end))
                start = end
        mentions.sort(key=lambda m: m.span.start)
        return mentions

    def _services(self, norm: Normalized) -> list[Mention]:
        mentions: list[Mention] = []
        # 旅客口语 -> 服务（service_id, 资料中的规范名）
        colloquial = {
            "订饭": ("meal", "订餐"),
            "能订饭": ("meal", "订餐"),
            "自行车能随车": ("bike", "自行车随身行"),
            "自行车随车": ("bike", "自行车随身行"),
            "带自行车": ("bike", "自行车随身行"),
        }
        occupied: list[tuple[int, int]] = []
        for word, (service_id, canonical) in colloquial.items():
            start = 0
            while True:
                pos = norm.text.find(word, start)
                if pos < 0:
                    break
                end = pos + len(word)
                if not any(a <= pos < b for a, b in occupied):
                    mentions.append(
                        Mention(service_id, "service",
                                norm.slice_span(pos, end),
                                note=f"口语“{word}”对应服务“{canonical}”")
                    )
                    occupied.append((pos, end))
                start = end
        for phrase, service_id in self._service_phrases:
            start = 0
            while True:
                pos = norm.text.find(phrase, start)
                if pos < 0:
                    break
                end = pos + len(phrase)
                if not any(a <= pos < b for a, b in occupied):
                    mentions.append(
                        Mention(service_id, "service", norm.slice_span(pos, end))
                    )
                    occupied.append((pos, end))
                start = end
        mentions.sort(key=lambda m: m.span.start)
        return mentions

    def _days(self, norm: Normalized, at: datetime) -> list[Mention]:
        mentions: list[Mention] = []
        occupied: list[tuple[int, int]] = []
        # 星期
        for word, weekday in WEEKDAY_WORDS.items():
            pos = norm.text.find(word)
            if pos >= 0:
                target = _next_weekday(at.date(), weekday)
                mentions.append(
                    Mention(target.isoformat(), "day",
                            norm.slice_span(pos, pos + len(word)),
                            note=f"{word}（以咨询时点 {at.date()} 推算）")
                )
                occupied.append((pos, pos + len(word)))

        def take(match, day_value, note=None):
            if any(match.start() < b and a < match.end() for a, b in occupied):
                return
            mentions.append(Mention(
                day_value, "day",
                norm.slice_span(match.start(), match.end()), note=note,
            ))
            occupied.append((match.start(), match.end()))

        # X月Y日：阿拉伯数字与中文数字
        for match in MONTH_DAY_RE.finditer(norm.text):
            take(match, f"{at.year:04d}-{int(match.group(1)):02d}-{int(match.group(2)):02d}")
        for match in CHINESE_MONTH_DAY_RE.finditer(norm.text):
            take(match, f"{at.year:04d}-{chinese_to_int(match.group(1)):02d}-"
                        f"{chinese_to_int(match.group(2)):02d}")
        # X号：阿拉伯数字与中文数字（如“二号”），按咨询所在月份理解
        for match in NUMBER_DAY_RE.finditer(norm.text):
            take(match, f"{at.year:04d}-{at.month:02d}-{int(match.group(1)):02d}",
                 note="“号”按咨询所在月份理解")
        for match in CHINESE_DAY_RE.finditer(norm.text):
            take(match, f"{at.year:04d}-{at.month:02d}-{chinese_to_int(match.group(1)):02d}",
                 note="“号”按咨询所在月份理解")
        mentions.sort(key=lambda m: m.span.start)
        return mentions

    def _tods(self, norm: Normalized) -> list[Mention]:
        mentions: list[Mention] = []
        for word, label in TOD_MARKERS:
            start = 0
            while True:
                pos = norm.text.find(word, start)
                if pos < 0:
                    break
                # 否定语境（“凌晨那趟不要/的不要”）不是时段选择，交给排除逻辑
                tail = norm.text[pos + len(word): pos + len(word) + 4]
                if not re.match(r"(那趟|的)?不要", tail):
                    mentions.append(
                        Mention(label, "tod", norm.slice_span(pos, pos + len(word)))
                    )
                start = pos + len(word)
        return mentions

    def _exclusions(
        self, norm: Normalized, codes: list[Mention]
    ) -> tuple[list[Span], list[str]]:
        spans: list[Span] = []
        excluded_tods: list[str] = []
        for pattern in EXCLUSION_PATTERNS:
            for match in pattern.finditer(norm.text):
                spans.append(norm.slice_span(match.start(), match.end()))
                groups = match.groupdict()
                if groups.get("code"):
                    for mention in codes:
                        if mention.value == groups["code"]:
                            mention.excluded = True
                            mention.note = "旅客主动排除"
                if groups.get("tod"):
                    label = dict(TOD_MARKERS).get(groups["tod"])
                    if label and label not in excluded_tods:
                        excluded_tods.append(label)
        # “那个不是我的”等声明：指向其前文最近的、带朋友/返程语境的码
        declaration = re.search(r"(朋友|返程|回来).{0,30}(不是我的)", norm.text)
        if declaration:
            candidates = [
                mention
                for mention in codes
                if mention.span.start < declaration.end()
            ]
            if candidates:
                target = candidates[-1]
                target.excluded = True
                target.note = "旅客声明该码对应的票不是本人行程"
        return spans, excluded_tods

    # -- 行程段切分 -----------------------------------------------------

    def _segments(
        self,
        norm: Normalized,
        codes: list[Mention],
        stations: list[Mention],
        days: list[Mention],
        tods: list[Mention],
    ) -> list[TripSegment]:
        text = norm.text
        segments: list[TripSegment] = []

        boundary = re.search(r"再换|换乘|转乘", text)
        return_pos = re.search(r"回来|返程", text)

        first_end = boundary.start() if boundary else len(text)
        first = TripSegment(role="outbound")
        first.day = _nearest_before(days, first_end)
        first.tod = _nearest_before(tods, first_end)
        first.board, first.alight = _board_alight(stations, first_end)
        first.code_mentions = [
            m for m in codes if m.span.start < first_end and not m.excluded
        ]
        for pattern in CHANGE_PATTERNS:
            match = pattern.search(text, 0, first_end)
            if match:
                first.changes.append(
                    "tod" if "tod" in match.groupdict() else "board"
                )
        segments.append(first)

        if boundary:
            transfer = TripSegment(role="transfer")
            # “再换 D61 去青甫”：段内车站是该程的下车站，上车站沿用去程下车站
            inside = [
                m for m in stations
                if boundary.end() <= m.span.start < len(text)
            ]
            transfer.alight = inside[-1] if inside else None
            transfer.board = first.alight
            transfer.day = first.day
            transfer.code_mentions = [
                m for m in codes
                if m.span.start >= boundary.end() and not m.excluded
            ]
            segments.append(transfer)

        # 只有返程语境里出现了车次（哪怕被旅客声明不是自己的），才建立返程段
        if return_pos and any(
            m.span.start >= return_pos.start() for m in codes
        ):
            ret = TripSegment(role="return")
            ret.code_mentions = [m for m in codes if m.excluded]
            segments.append(ret)

        return segments


def _nearest_before(mentions: list[Mention], pos: int) -> Mention | None:
    before = [m for m in mentions if m.span.start < pos]
    return before[-1] if before else None


def _board_alight(
    stations: list[Mention], hi: int, lo: int = 0
) -> tuple[Mention | None, Mention | None]:
    inside = [m for m in stations if lo <= m.span.start < hi]
    if not inside:
        return None, None
    # “从X上、到Y”按出现次序；默认前两个站为上、下车
    return inside[0], inside[-1] if len(inside) >= 2 else None


def _next_weekday(today, weekday: int):
    delta = (weekday - today.weekday()) % 7
    return today.fromordinal(today.toordinal() + delta)
