"""公告正文的条款级解析、事实知识库与时点快照。

公告是自由文本但格式固定。解析原则：

1. 每条公告按句号切句、按逗号/分号切条款，条款定位到原文字符位置；
2. 每条条款必须被某个提取器识别，识别不了的进入 ``unparsed`` 显式挂出，
   绝不静默丢弃，交给坐席人工核对；
3. ``supersedes`` 不做整份覆盖，只在"班次/区间/日期"作用域相交的事实上
   标记替代关系（n4、n6 都是限定更正），旧事实保留并可追溯；
4. 知识库按 ``published`` 时点提供可见快照，答复依据记录到事实 id。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .materials import Materials, Notice, Run
from .textutil import Normalized, Span, normalize

# ---------------------------------------------------------------- 事实类型


@dataclass
class CodeFact:
    """旧码在某始发日/方向上的屏显新码。"""

    id: str
    notice_id: str
    code: str
    start_day: str
    new_code: str
    from_station: str | None  # 方向限定，None 表示不限方向
    to_station: str | None
    forbidden_to: str | None  # "不能用于X方向"里的 X
    locator: dict
    superseded_by: str | None = None


@dataclass
class ServiceFact:
    """某车次某始发日、全程或某区间的在途服务安排。"""

    id: str
    notice_id: str
    service_id: str
    code: str
    start_day: str
    from_station: str | None  # None 表示全程
    to_station: str | None
    allowed: bool
    locator: dict
    superseded_by: str | None = None


@dataclass
class TransferFact:
    """某站同站换乘的最短接续时间。day 为 None 表示通用规则。"""

    id: str
    notice_id: str
    station_id: str
    day: str | None
    min_minutes: int
    late_applies: bool
    locator: dict
    superseded_by: str | None = None


@dataclass
class UnparsedClause:
    notice_id: str
    locator: dict
    reason: str


@dataclass
class ParsedNotice:
    notice_id: str
    code_facts: list[CodeFact] = field(default_factory=list)
    service_facts: list[ServiceFact] = field(default_factory=list)
    transfer_facts: list[TransferFact] = field(default_factory=list)
    unparsed: list[UnparsedClause] = field(default_factory=list)
    confirmations: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------- 解析器


class NoticeParser:
    def __init__(self, materials: Materials) -> None:
        self.materials = materials
        # 车站短语（名称+别名），长的优先，避免"北站"抢先于"灵川北"。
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

    # -- 基础工具 -------------------------------------------------------

    def _resolve_station(self, text: str) -> str | None:
        for phrase, station_id in self._station_phrases:
            if phrase in text:
                return station_id
        return None

    def _find_service(self, text: str) -> tuple[str, str] | None:
        """按服务名称在条款中的出现来识别，名称按长度降序避免短名误命中。"""
        for phrase, service_id in self._service_phrases:
            if phrase in text:
                return phrase, service_id
        return None

    def _day(self, notice: Notice, month: str, day: str) -> str:
        year = notice.published.year
        return f"{year:04d}-{int(month):02d}-{int(day):02d}"

    # -- 单条公告 -------------------------------------------------------

    def parse(self, notice: Notice) -> ParsedNotice:
        norm = normalize(notice.text)
        parsed = ParsedNotice(notice_id=notice.id)
        counter = {"c": 0, "s": 0, "t": 0}

        def next_id(prefix: str) -> str:
            counter[prefix] += 1
            return f"{notice.id}#{prefix}{counter[prefix]}"

        sentences = [s for s in re.split(r"。", norm.text) if s.strip()]
        # 重新计算每个句子在归一文本中的起点，便于切片回原文。
        cursor = 0
        for sentence in sentences:
            pos = norm.text.find(sentence, cursor)
            cursor = pos + len(sentence)
            clauses = [
                c.strip()
                for c in re.split(r"[，,；;]", sentence) if c.strip()
            ]
            self._parse_sentence(notice, norm, pos, clauses, parsed, next_id)
        return parsed

    def _span(self, norm: Normalized, base: int, clause: str) -> Span:
        pos = norm.text.find(clause.strip(), base)
        return norm.slice_span(pos, pos + len(clause.strip()))

    def _sub_span(self, norm: Normalized, clause: str, match: re.Match) -> Span:
        pos = norm.text.find(clause)
        return norm.slice_span(pos + match.start(), pos + match.end())

    def _parse_sentence(
        self,
        notice: Notice,
        norm: Normalized,
        base: int,
        clauses: list[str],
        parsed: ParsedNotice,
        next_id,
    ) -> None:
        head = clauses[0].strip()
        head_span = self._span(norm, base, head)
        head_loc = head_span.as_locator()
        tail = [c.strip() for c in clauses[1:] if c.strip()]

        # 0) 换乘规则（优先于改号判断，避免“同站”里的字符干扰）
        m = re.fullmatch(
            r"(\d+)月(\d+)日当天(.+?)同站换乘至少留(\d+)分钟", head
        )
        if m:
            late = any("晚班次也适用" in c for c in tail)
            parsed.transfer_facts.append(
                TransferFact(
                    next_id("t"), notice.id,
                    self._resolve_station(m.group(3)),
                    self._day(notice, m.group(1), m.group(2)),
                    int(m.group(4)), late,
                    self._sub_span(norm, head, m).as_locator(),
                )
            )
            for clause in tail:
                loc = self._span(norm, base, clause).as_locator()
                if "晚班次也适用" in clause:
                    parsed.confirmations.append(
                        {"clause": loc, "kind": "late_shift_applies"}
                    )
                else:
                    parsed.unparsed.append(
                        UnparsedClause(notice.id, loc, "换乘句附属条款未识别")
                    )
            return

        m = re.fullmatch(r"(.+?)同站换乘两程至少留(\d+)分钟", head)
        if m:
            parsed.transfer_facts.append(
                TransferFact(
                    next_id("t"), notice.id,
                    self._resolve_station(m.group(1)), None,
                    int(m.group(2)), False,
                    self._sub_span(norm, head, m).as_locator(),
                )
            )
            for clause in tail:
                loc = self._span(norm, base, clause).as_locator()
                if "跨站转乘不在本次服务范围" in clause:
                    parsed.confirmations.append(
                        {"clause": loc, "kind": "cross_station_out_of_scope"}
                    )
                else:
                    parsed.unparsed.append(
                        UnparsedClause(notice.id, loc, "换乘句附属条款未识别")
                    )
            return

        # 1) 改号句（允许一条条款里并列多次改号，如 n1 首句）
        if self._try_code_clause(notice, norm, head, head_loc, parsed, next_id):
            for clause in tail:
                loc = self._span(norm, base, clause).as_locator()
                if not self._try_code_clause(
                    notice, norm, clause, loc, parsed, next_id
                ):
                    self._parse_confirmation(notice, clause, loc, parsed) or \
                        parsed.unparsed.append(
                            UnparsedClause(notice.id, loc, "改号句附属条款未识别")
                        )
            return

        # 2) 服务安排（首条款带日期与车次，后续条款共享上下文）
        m = re.fullmatch(
            r"限定更正:?\s*(\d+)月(\d+)日始发的\s*([A-Z]\d+)\s*(.*)", head
        )
        if m:
            self._parse_service_sentence(
                notice, norm, base, head, tail, parsed, next_id,
                day=self._day(notice, m.group(1), m.group(2)),
                code=m.group(3), head_remainder=m.group(4).strip(),
            )
            return

        m = re.fullmatch(r"(\d+)月(\d+)日始发的\s*([A-Z]\d+)\s*(.*)", head)
        if m:
            self._parse_service_sentence(
                notice, norm, base, head, tail, parsed, next_id,
                day=self._day(notice, m.group(1), m.group(2)),
                code=m.group(3), head_remainder=m.group(4).strip(),
            )
            return

        m = re.fullmatch(r"([A-Z]\d+)\s*次\s*(.*)", head)
        if m:
            # n2 末句 "K450 次全程静音车厢继续使用。" 无日期：日期留空，
            # 作用域按车次匹配（查询时按车次不过滤日期）。
            self._parse_service_sentence(
                notice, norm, base, head, tail, parsed, next_id,
                day=None, code=m.group(1), head_remainder=m.group(2).strip(),
            )
            return

        # 4) 纯确认性条款
        if self._parse_confirmation(notice, head, head_loc, parsed):
            for clause in tail:
                loc = self._span(norm, base, clause).as_locator()
                if not self._parse_confirmation(notice, clause, loc, parsed):
                    parsed.unparsed.append(
                        UnparsedClause(notice.id, loc, "确认句附属条款未识别")
                    )
            return

        parsed.unparsed.append(
            UnparsedClause(notice.id, head_loc, "没有提取器匹配该条款")
        )
        for clause in tail:
            parsed.unparsed.append(
                UnparsedClause(
                    notice.id, self._span(norm, base, clause).as_locator(),
                    "没有提取器匹配该条款",
                )
            )

    def _try_code_clause(
        self, notice, norm, clause: str, locator: dict,
        parsed: ParsedNotice, next_id,
    ) -> bool:
        """识别一条改号条款，可在一条条款内提取多个改号事实。"""
        matched = False

        # a) 通用："X月Y日始发的 C 在新屏显示 N"（可并列多次）
        for m in re.finditer(
            r"(\d+)月(\d+)日始发的\s*([A-Z]\d+)\s*在新屏显示\s*([A-Z]\d+)",
            clause,
        ):
            parsed.code_facts.append(CodeFact(
                next_id("c"), notice.id, m.group(3),
                self._day(notice, m.group(1), m.group(2)),
                m.group(4), None, None, None,
                self._sub_span(norm, clause, m).as_locator(),
            ))
            matched = True

        # b) 同句式省略"在新屏"："X月Y日始发的 C 显示 N"
        for m in re.finditer(
            r"(\d+)月(\d+)日始发的\s*([A-Z]\d+)\s*显示\s*([A-Z]\d+)", clause
        ):
            parsed.code_facts.append(CodeFact(
                next_id("c"), notice.id, m.group(3),
                self._day(notice, m.group(1), m.group(2)),
                m.group(4), None, None, None,
                self._sub_span(norm, clause, m).as_locator(),
            ))
            matched = True

        # c) 方向限定："X月Y日 P开往Q 的 C 也显示 N"，禁向可在同条款逗号后
        m = re.fullmatch(
            r"(\d+)月(\d+)日(.+?)开往(.+?)的\s*([A-Z]\d+)\s*也?显示\s*([A-Z]\d+)"
            r"(?:，不能用于(.+?)方向)?",
            clause,
        )
        if m:
            forbidden = (
                self._resolve_station(m.group(7)) if m.group(7) else None
            )
            parsed.code_facts.append(CodeFact(
                next_id("c"), notice.id, m.group(5),
                self._day(notice, m.group(1), m.group(2)), m.group(6),
                self._resolve_station(m.group(3)),
                self._resolve_station(m.group(4)), forbidden,
                self._sub_span(norm, clause, m).as_locator(),
            ))
            if forbidden is not None:
                parsed.confirmations.append({
                    "clause": locator, "kind": "forbidden_direction",
                    "station": forbidden,
                })
            matched = True

        # d) 单独的 "不能用于X方向"（与 c 分处两个逗号条款时）
        m = re.fullmatch(r"不能用于(.+?)方向", clause)
        if m:
            parsed.confirmations.append({
                "clause": locator, "kind": "forbidden_direction",
                "station": self._resolve_station(m.group(1)),
            })
            return True

        # e) "C 次自X月Y日开行的班次改显示 N"
        m = re.fullmatch(
            r"([A-Z]\d+)\s*次自(\d+)月(\d+)日开行的班次改显示\s*([A-Z]\d+)",
            clause,
        )
        if m:
            parsed.code_facts.append(CodeFact(
                next_id("c"), notice.id, m.group(1),
                self._day(notice, m.group(2), m.group(3)),
                m.group(4), None, None, None,
                self._sub_span(norm, clause, m).as_locator(),
            ))
            matched = True

        # f) 屏显更正 "由 N1 修为 N2"
        m = re.fullmatch(
            r"(\d+)月(\d+)日\s*([A-Z]\d+)\s*对应的屏显由\s*([A-Z]\d+)"
            r"\s*修为\s*([A-Z]\d+)",
            clause,
        )
        if m:
            parsed.code_facts.append(CodeFact(
                next_id("c"), notice.id, m.group(3),
                self._day(notice, m.group(1), m.group(2)),
                m.group(5), None, None, None,
                self._sub_span(norm, clause, m).as_locator(),
            ))
            matched = True

        # g) 一车两码 "C1 与 C2 在X月Y日分别按 N1 与 N2 展示"
        m = re.fullmatch(
            r"([A-Z]\d+)\s*与\s*([A-Z]\d+)\s*在(\d+)月(\d+)日分别按\s*"
            r"([A-Z]\d+)\s*与\s*([A-Z]\d+)\s*展示",
            clause,
        )
        if m:
            day = self._day(notice, m.group(3), m.group(4))
            for old, new in ((m.group(1), m.group(5)), (m.group(2), m.group(6))):
                parsed.code_facts.append(CodeFact(
                    next_id("c"), notice.id, old, day, new, None, None, None,
                    self._sub_span(norm, clause, m).as_locator(),
                ))
            matched = True
        return matched

    def _parse_confirmation(
        self, notice, clause: str, locator: dict, parsed: ParsedNotice
    ) -> bool:
        if "实际开行与服务没有变化" in clause:
            parsed.confirmations.append(
                {"clause": locator, "kind": "no_operational_change"}
            )
            return True
        if clause == "次日始发班次的说明不变" or "说明不变" in clause:
            parsed.confirmations.append(
                {"clause": locator, "kind": "unchanged_confirmation"}
            )
            return True
        if "安排照常" in clause:
            parsed.confirmations.append(
                {"clause": locator, "kind": "arrangement_unchanged"}
            )
            return True
        if "晚班次也适用" in clause:
            parsed.confirmations.append(
                {"clause": locator, "kind": "late_shift_applies"}
            )
            return True
        return False

    def _redispatch(self, notice, norm, base, tail, parsed, next_id) -> None:
        """保留给句子内二次分发的占位；当前条款已在各规则内直接处理。"""
        return None

    def _parse_service_sentence(
        self,
        notice: Notice,
        norm: Normalized,
        base: int,
        head: str,
        tail: list[str],
        parsed: ParsedNotice,
        next_id,
        day: str | None,
        code: str,
        head_remainder: str,
    ) -> None:
        sequence = [part for part in [head_remainder, *tail] if part.strip()]
        for clause in sequence:
            if not clause.strip():
                continue
            loc = self._span(norm, base, clause).as_locator()
            found = self._find_service(clause)

            # 区间否定："从凌桥到蓬湾暂不接受订餐"
            m = re.search(r"从(.+?)到(.+?)暂不接受(.+)", clause)
            if m and found:
                parsed.service_facts.append(
                    ServiceFact(
                        next_id("s"), notice.id, found[1], code, day,
                        self._resolve_station(m.group(1)),
                        self._resolve_station(m.group(2)),
                        False,
                        self._sub_span(norm, clause, m).as_locator(),
                    )
                )
                continue

            # 区间肯定："凌桥至蓬湾可订餐" / "灵川北至蓬湾可订餐"
            m = re.search(r"(.+?)至(.+?)可(.+)", clause)
            if m and found:
                parsed.service_facts.append(
                    ServiceFact(
                        next_id("s"), notice.id, found[1], code, day,
                        self._resolve_station(m.group(1)),
                        self._resolve_station(m.group(2)),
                        True,
                        self._sub_span(norm, clause, m).as_locator(),
                    )
                )
                continue

            # 全程安排："全程静音车厢继续使用"
            m = re.search(r"全程(.+?)(继续使用|可使用|使用)", clause)
            if m and found:
                parsed.service_facts.append(
                    ServiceFact(
                        next_id("s"), notice.id, found[1], code, day,
                        None, None, True,
                        self._sub_span(norm, clause, m).as_locator(),
                    )
                )
                continue

            if "安排照常" in clause:
                parsed.confirmations.append(
                    {"clause": loc, "kind": "arrangement_unchanged",
                     "service": found[1] if found else None}
                )
                continue
            if clause == "次日始发班次的说明不变":
                parsed.confirmations.append(
                    {"clause": loc, "kind": "unchanged_confirmation"}
                )
                continue

            parsed.unparsed.append(
                UnparsedClause(notice.id, loc, "服务条款未识别")
            )


# ---------------------------------------------------------------- 知识库


@dataclass
class ServiceVerdict:
    """一次服务咨询的结论。"""

    status: str  # yes / no / unknown
    basis: list[ServiceFact]
    reason: str


class KnowledgeBase:
    def __init__(self, materials: Materials) -> None:
        self.materials = materials
        self.parser = NoticeParser(materials)
        self.parsed: dict[str, ParsedNotice] = {}
        self.code_facts: list[CodeFact] = []
        self.service_facts: list[ServiceFact] = []
        self.transfer_facts: list[TransferFact] = []
        self.unparsed: list[UnparsedClause] = []
        self._build()
        self._apply_supersessions()

    def _build(self) -> None:
        for notice in self.materials.notices_in_order():
            parsed = self.parser.parse(notice)
            self.parsed[notice.id] = parsed
            self.code_facts.extend(parsed.code_facts)
            self.service_facts.extend(parsed.service_facts)
            self.transfer_facts.extend(parsed.transfer_facts)
            self.unparsed.extend(parsed.unparsed)

    def _visible(self, facts: list, at: datetime) -> list:
        """at 时点可见的事实。

        被替代的事实不是永久消失：替代它的公告发布之前，旧事实仍然有效。
        因此一条事实在 at 可见，当且仅当：
        - 其所在公告已发布；且
        - 未被替代，或替代公告在 at 之后才发布。
        """
        visible = []
        for fact in facts:
            published = self.materials.notices[fact.notice_id].published
            if published > at:
                continue
            if fact.superseded_by is not None:
                newer_notice = fact.superseded_by.split("#", 1)[0]
                if self.materials.notices[newer_notice].published <= at:
                    continue
            visible.append(fact)
        return visible

    def _apply_supersessions(self) -> None:
        """按 supersedes 与作用域相交标记被替代的旧事实。"""
        for new in self.materials.notices_in_order():
            if not new.supersedes:
                continue
            old_id = new.supersedes
            new_parsed = self.parsed[new.id]
            for nf in new_parsed.code_facts:
                for of in self.code_facts:
                    if (
                        of.notice_id == old_id
                        and of.superseded_by is None
                        and of.code == nf.code
                        and of.start_day == nf.start_day
                        and of.from_station == nf.from_station
                        and of.to_station == nf.to_station
                    ):
                        of.superseded_by = nf.id
            for nf in new_parsed.service_facts:
                for of in self.service_facts:
                    if (
                        of.notice_id == old_id
                        and of.superseded_by is None
                        and of.service_id == nf.service_id
                        and of.code == nf.code
                        and of.start_day == nf.start_day
                        and self._scope_overlap(of, nf)
                    ):
                        of.superseded_by = nf.id
            for nf in new_parsed.transfer_facts:
                for of in self.transfer_facts:
                    if (
                        of.notice_id == old_id
                        and of.superseded_by is None
                        and of.station_id == nf.station_id
                        and (nf.day is None or of.day == nf.day or of.day is None)
                    ):
                        of.superseded_by = nf.id

    @staticmethod
    def _scope_overlap(old: ServiceFact, new: ServiceFact) -> bool:
        if old.from_station is None or new.from_station is None:
            return True  # 至少一方为全程，作用域相交
        return not (old.to_station == new.from_station or new.to_station == old.from_station)

    # -- 查询 -----------------------------------------------------------

    def display_code_for(
        self, run: Run, at: datetime
    ) -> tuple[str, CodeFact | None]:
        """返回该开行在 at 时点应展示的新码及依据事实（无公告则取班次资料）。"""
        candidates = [
            f
            for f in self._visible(self.code_facts, at)
            if f.code == run.old_code
            and f.start_day == run.start_day
            and self._direction_matches(f, run)
        ]
        if not candidates:
            return run.new_code, None
        winner = max(
            candidates,
            key=lambda f: self.materials.notices[f.notice_id].published,
        )
        return winner.new_code, winner

    @staticmethod
    def _direction_matches(fact: CodeFact, run: Run) -> bool:
        if fact.from_station is None:
            return True
        return (
            run.stops[0].station_id == fact.from_station
            and run.stops[-1].station_id == fact.to_station
        )

    def code_facts_for_code(self, code: str, at: datetime) -> list[CodeFact]:
        return [
            f
            for f in self._visible(self.code_facts, at)
            if f.code == code or f.new_code == code
        ]

    def service_status(
        self,
        service_id: str,
        run: Run,
        board_station: str,
        alight_station: str,
        at: datetime,
    ) -> ServiceVerdict:
        """判断某行程区间内的服务可否承诺。

        结论分三档：
        - yes:     有肯定安排覆盖所问区间，且无否定安排相交；
        - no:      存在与所问区间相交的否定安排；
        - unknown: 资料暂缺，无法承诺。
        """
        facts = [
            f
            for f in self._visible(self.service_facts, at)
            if f.service_id == service_id
            and f.code == run.old_code
            and (f.start_day is None or f.start_day == run.start_day)
        ]
        board_idx = run.station_order(board_station)
        alight_idx = run.station_order(alight_station)

        covering_yes: list[ServiceFact] = []
        blocking_no: list[ServiceFact] = []
        for fact in facts:
            if fact.from_station is None:
                covers = True
            else:
                u = run.station_order(fact.from_station)
                v = run.station_order(fact.to_station)
                covers = u <= board_idx and alight_idx <= v
            if not covers:
                continue
            if fact.allowed:
                covering_yes.append(fact)
            else:
                blocking_no.append(fact)

        if blocking_no:
            return ServiceVerdict(
                "no", blocking_no, "公告明确该区间暂不接受该服务"
            )
        if covering_yes:
            return ServiceVerdict(
                "yes", covering_yes, "公告肯定该区间的服务安排"
            )
        return ServiceVerdict("unknown", [], "公告与班次资料中没有该服务安排")

    def transfer_minutes(
        self, station_id: str, day: str, at: datetime
    ) -> tuple[int | None, TransferFact | None]:
        """某站某日同站换乘的最短接续分钟；无规则返回 (None, None)。"""
        visible = self._visible(self.transfer_facts, at)
        day_specific = [
            f for f in visible if f.station_id == station_id and f.day == day
        ]
        if day_specific:
            winner = max(
                day_specific,
                key=lambda f: self.materials.notices[f.notice_id].published,
            )
            return winner.min_minutes, winner
        general = [
            f for f in visible if f.station_id == station_id and f.day is None
        ]
        if general:
            winner = max(
                general,
                key=lambda f: self.materials.notices[f.notice_id].published,
            )
            return winner.min_minutes, winner
        return None, None

    def cross_station_supported(self) -> bool:
        """跨站转乘始终不在服务范围（n3 明示，规则本身不随更正变化）。"""
        return False
