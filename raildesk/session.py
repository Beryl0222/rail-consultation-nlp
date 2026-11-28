"""会话状态机：候选开行消解、追问与答复生成。

关键规则（对应演练要求）：
- 号码以始发日为准；跨午夜中途站上车时，旅客说的日期可能是上车日，
  两种口径都接受并在候选上注明；
- 旧码、新码、方向、上下车站、时点共同决定身份；转述的新码只作线索，
  只有旅客确认的开行证据才能排除候选；
- 旅客主动排除的码、应延续的前文对象、仍未填上的条件都显式标出；
- 两种解读导向不同答复时，用旅客能辨别的信息（凌晨/上午、上车日、车站）
  追问，不让旅客猜新车次；
- 改日期或站点时只重判被改动部分及受影响的换乘，已确认条件保留；
- 开行确认后才承诺订餐、静音等服务；若所有候选的服务结论一致，可先答并
  说明仍未确认的行程项。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .materials import Materials, Message, Run
from .notices import CodeFact, KnowledgeBase, ServiceVerdict
from .parse import MessageParser, ParsedMessage, TripSegment
from .transfer import evaluate_transfer

# 按上车时刻划分的口语时段
TOD_RANGES = (
    ("early", range(0, 6)),
    ("morning", range(6, 12)),
    ("afternoon", range(12, 18)),
    ("evening", range(18, 24)),
)
TOD_WORDS = {"early": "凌晨", "morning": "上午", "afternoon": "下午", "evening": "晚上"}
ORDINALS = {"前一个": 1, "第一个": 1, "后一个": 2, "第二个": 2}


@dataclass
class Candidate:
    run: Run
    matched_on: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    display_code: str | None = None
    code_basis: CodeFact | None = None
    excluded: bool = False
    exclude_reason: str | None = None


@dataclass
class ServiceQuestion:
    service_id: str
    span: dict


@dataclass
class LegState:
    role: str
    board: str | None = None
    alight: str | None = None
    day: str | None = None
    tod: str | None = None
    candidates: list[Candidate] = field(default_factory=list)
    confirmed: Run | None = None
    pending_conditions: list[str] = field(default_factory=list)
    service_questions: list[ServiceQuestion] = field(default_factory=list)
    closed: bool = False  # 旅客明确表示本程先不问
    code_mentions: list[dict] = field(default_factory=list)
    excluded_tods: list[str] = field(default_factory=list)
    exclusion_locs: list[dict] = field(default_factory=list)


@dataclass
class Commitment:
    kind: str  # service / transfer
    text: str
    run_ids: list[str]
    basis_fact_ids: list[str]
    service_id: str | None = None
    allowed: bool | None = None


@dataclass
class AnswerRecord:
    answer_id: str
    time: datetime
    target_message_id: str
    desk_event_id: str | None
    text: str
    leg_roles: list[str]
    commitments: list[Commitment]
    basis_fact_ids: list[str]
    basis_run_ids: list[str]


@dataclass
class ResponseItem:
    kind: str  # ask / answer / note
    text: str
    basis: list[dict]
    quotes: list[dict]


@dataclass
class SessionResponse:
    message_id: str
    items: list[ResponseItem]
    legs: list[dict]
    unresolved: list[str]


class Session:
    def __init__(self, materials: Materials, kb: KnowledgeBase, thread: str) -> None:
        self.materials = materials
        self.kb = kb
        self.thread = thread
        self.parser = MessageParser(materials)
        self.legs: dict[str, LegState] = {}
        self.option_history: list[dict] = []  # 坐席给过的选项（保序）
        self.answers: list[AnswerRecord] = []
        self._answer_seq = 0

    # ================================================================
    # 主入口
    # ================================================================

    def handle(self, message: Message) -> SessionResponse:
        parsed = self.parser.parse(message.id, message.text, message.time)

        # 记录坐席历史选项（agent 消息），保序
        if message.speaker == "agent":
            self._record_options(message, parsed)
            return SessionResponse(message.id, [], self._leg_views(), [])

        self._apply_message(parsed, message.time)
        return self._build_response(parsed, message)

    # ----------------------------------------------------------------

    def _record_options(self, message: Message, parsed: ParsedMessage) -> None:
        # “是X，还是Y”式选项问句，按出现次序记录旅客可辨别的时段标签
        tods = [m.value for m in parsed.tods]
        if "还是" in message.text and len(tods) >= 2:
            self.option_history.append(
                {"message_id": message.id, "time": message.time, "tods": tods}
            )

    def _apply_message(self, parsed: ParsedMessage, at: datetime) -> None:
        if parsed.return_deferred:
            ret = self._leg("return")
            ret.closed = True
            ret.candidates = []
            ret.confirmed = None
            ret.pending_conditions = []

        # 跨程继承：换乘段缺日期时沿用来话中去程日期，缺上车站时沿用来话下车站
        outbound_segment = next(
            (s for s in parsed.segments if s.role == "outbound"), None
        )
        for segment in parsed.segments:
            leg = self._leg(segment.role)
            if segment.role == "transfer" and outbound_segment is not None:
                if segment.day is None and outbound_segment.day:
                    segment.day = outbound_segment.day
                if segment.board is None and outbound_segment.alight:
                    segment.board = outbound_segment.alight
            self._merge_segment(leg, segment, parsed, at)

        # 时段排除（如“凌晨那趟不要”）作用于去程，保留原话定位
        if parsed.excluded_tods:
            outbound = self._leg("outbound")
            for tod in parsed.excluded_tods:
                if tod not in outbound.excluded_tods:
                    outbound.excluded_tods.append(tod)
            for span in parsed.exclusions:
                loc = span.as_locator()
                if not any(e["start"] == loc["start"] for e in outbound.exclusion_locs):
                    outbound.exclusion_locs.append(loc)

        # 服务问题只挂一次，目标为去程（旅客问的是自己那趟车）
        if parsed.services:
            target = self._leg_for_question()
            for svc in parsed.services:
                target.service_questions.append(
                    ServiceQuestion(svc.value, svc.span.as_locator())
                )

        # 旅客确认："前一个/后一个" 按坐席给过的选项次序理解
        for word, ordinal in ORDINALS.items():
            if word in parsed.raw and self.option_history:
                latest = self.option_history[-1]
                if len(latest["tods"]) >= ordinal:
                    chosen = latest["tods"][ordinal - 1]
                    outbound = self._leg("outbound")
                    outbound.tod = chosen
                    outbound.pending_conditions = [
                        c for c in outbound.pending_conditions if c != "tod"
                    ]

        # 各程重算候选与确认状态：换乘程依赖去程，去程未确认时不自行确认
        for leg in list(self.legs.values()):
            if leg.closed:
                continue
            # 没有任何行程要素与号码线索的空段（如只有返程措辞）不参与判断
            if not (leg.board or leg.alight or leg.day or leg.code_mentions):
                continue
            if leg.role == "transfer":
                outbound = self.legs.get("outbound")
                if outbound is None or outbound.confirmed is None:
                    self._resolve(leg, at)
                    leg.confirmed = None
                    continue
            self._resolve(leg, at)

    def _leg_for_question(self) -> LegState:
        if "outbound" in self.legs and not self.legs["outbound"].closed:
            return self.legs["outbound"]
        for leg in self.legs.values():
            if not leg.closed:
                return leg
        return self._leg("outbound")

    def _leg(self, role: str) -> LegState:
        if role not in self.legs:
            self.legs[role] = LegState(role=role)
        return self.legs[role]

    def _merge_segment(
        self, leg: LegState, segment: TripSegment, parsed: ParsedMessage, at: datetime
    ) -> None:
        # 改程消息：只更新被改动字段，其余已确认条件保留
        if parsed.has_changes and leg.confirmed is not None:
            for changed in segment.changes:
                if changed == "tod" and segment.tod:
                    leg.tod = segment.tod.value
                if changed == "board" and segment.board:
                    leg.board = segment.board.value
            # 去程改动后，原确认失效，需要按新条件重判
            leg.confirmed = None
            leg.candidates = []
        else:
            if segment.board:
                leg.board = segment.board.value
            if segment.alight:
                leg.alight = segment.alight.value
            if segment.day:
                leg.day = segment.day.value
            if segment.tod:
                leg.tod = segment.tod.value

        # 号码线索跨消息累积（保留旅客每次原话定位），不覆盖历史
        for mention in segment.code_mentions:
            payload = {
                "value": mention.value,
                "locator": mention.span.as_locator(),
                "excluded": mention.excluded,
                "hint_only": mention.hint_only,
                "note": mention.note,
            }
            if not any(
                existing["locator"]["start"] == payload["locator"]["start"]
                and existing["value"] == payload["value"]
                for existing in leg.code_mentions
            ):
                leg.code_mentions.append(payload)
        if not leg.pending_conditions:
            missing = []
            if leg.day is None:
                missing.append("day")
            if leg.board is None:
                missing.append("board")
            if leg.alight is None:
                missing.append("alight")
            leg.pending_conditions = missing

    # ================================================================
    # 候选消解
    # ================================================================

    def _resolve(self, leg: LegState, at: datetime) -> None:
        active: list[Candidate] = []
        excluded_codes = {
            m["value"] for m in leg.code_mentions if m["excluded"]
        }
        mentioned_codes = {m["value"] for m in leg.code_mentions}
        hint_codes = {m["value"] for m in leg.code_mentions if m["hint_only"]}

        for run in self.materials.runs.values():
            candidate = self._score_run(run, leg, at, mentioned_codes, hint_codes)
            if candidate is None:
                continue
            # 旅客确认的票码（非转述线索）与本开行两种叫法都不一致：
            # 该候选不参与确认，但保留并标注矛盾，等待旅客确认开行证据。
            hard_codes = mentioned_codes - hint_codes - excluded_codes
            run_codes = {run.old_code, candidate.display_code}
            if hard_codes and not (hard_codes & run_codes):
                candidate.excluded = True
                candidate.exclude_reason = (
                    f"旅客确认的票码 {'、'.join(sorted(hard_codes))} "
                    f"与本开行叫法（{run.old_code}/{candidate.display_code}）不一致，"
                    "待旅客确认证据"
                )
            if run.old_code in excluded_codes or candidate.display_code in excluded_codes:
                candidate.excluded = True
                candidate.exclude_reason = "旅客主动排除该车次"
            actual_tod = self._run_tod(run, leg)
            if actual_tod in leg.excluded_tods:
                candidate.excluded = True
                candidate.exclude_reason = (
                    f"旅客主动排除{TOD_WORDS[actual_tod]}开行"
                )
            # 旅客明确的时段偏好：不符则排除（与“主动排除”区分记录）
            elif leg.tod and actual_tod is not None and actual_tod != leg.tod:
                candidate.excluded = True
                candidate.exclude_reason = (
                    f"旅客所问为{TOD_WORDS[leg.tod]}开行，该班为"
                    f"{TOD_WORDS[actual_tod]}开行"
                )
            active.append(candidate)

        # 被排除的候选不参与确认，但保留在列表里供坐席查看原话与依据
        viable = [c for c in active if not c.excluded]
        leg.candidates = active
        if len(viable) == 1:
            leg.confirmed = viable[0].run
            leg.pending_conditions = []
        elif len(viable) > 1:
            if leg.tod:
                narrowed = [c for c in viable if self._run_tod(c.run, leg) == leg.tod]
                if len(narrowed) == 1:
                    leg.confirmed = narrowed[0].run
                    leg.pending_conditions = []
                    return
            leg.confirmed = None
            distinct_tods = {self._run_tod(c.run, leg) for c in viable}
            if len(distinct_tods) > 1 and "tod" not in leg.pending_conditions:
                leg.pending_conditions.append("tod")
        else:
            # 没有可用候选：按实际缺失的行程条件重新列出，不臆测旅客意图
            leg.confirmed = None
            missing = []
            if leg.day is None:
                missing.append("day")
            if leg.board is None:
                missing.append("board")
            if leg.alight is None:
                missing.append("alight")
            if leg.tod is None:
                missing.append("tod")
            leg.pending_conditions = missing

    def _score_run(
        self,
        run: Run,
        leg: LegState,
        at: datetime,
        mentioned_codes: set[str],
        hint_codes: set[str],
    ) -> Candidate | None:
        display, code_fact = self.kb.display_code_for(run, at)
        candidate = Candidate(run=run, display_code=display, code_basis=code_fact)

        # 1) 车站与方向
        if leg.board and not run.serves(leg.board):
            return None
        if leg.alight and not run.serves(leg.alight):
            return None
        if leg.board and leg.alight:
            if run.station_order(leg.board) >= run.station_order(leg.alight):
                return None
            candidate.matched_on.append(
                f"方向 {leg.board}->{leg.alight} 与经停次序一致"
            )
        elif leg.board:
            candidate.matched_on.append(f"经停上车站 {leg.board}")

        # 2) 日期：始发日口径 + 跨午夜上车日口径
        if leg.day:
            board_day = self._board_day(run, leg.board)
            if run.start_day == leg.day:
                candidate.matched_on.append(f"始发日为 {leg.day}")
            elif board_day == leg.day:
                candidate.notes.append(
                    f"旅客所说 {leg.day} 是中途站上车日（该班始发日为 {run.start_day}，跨午夜）"
                )
                candidate.matched_on.append(f"上车日为 {leg.day}")
            else:
                return None

        # 3) 时段：与旅客所述时段不符的候选先软标注，由 _resolve 统一决定
        #    是否因“主动排除”而排除，避免候选直接消失、坐席无原话可对。
        if leg.tod and leg.board:
            actual = self._run_tod(run, leg)
            if actual is not None:
                if actual == leg.tod:
                    candidate.matched_on.append(
                        f"上车时刻属于{TOD_WORDS[leg.tod]}"
                    )
                else:
                    candidate.notes.append(
                        f"上车时刻属于{TOD_WORDS[actual]}，"
                        f"与旅客所说{TOD_WORDS[leg.tod]}不符"
                    )

        # 4) 号码：旧码或当前屏显新码命中；转述新码只作线索，矛盾不直接排除
        if mentioned_codes:
            run_codes = {run.old_code, display}
            hit = mentioned_codes & run_codes
            if hit:
                candidate.matched_on.append(
                    "号码命中：" + "、".join(sorted(hit))
                )
            non_hint = mentioned_codes - hint_codes
            for code in sorted(non_hint - run_codes):
                candidate.conflicts.append({
                    "code": code,
                    "reason": "票面/旅客确认的码与本开行当前的旧码/屏显不一致，"
                              "需旅客确认开行证据后才能排除",
                })
            for code in hint_codes:
                if code not in run_codes:
                    candidate.notes.append(
                        f"转述的新码 {code} 与本开行当前屏显 {display} 不一致，"
                        "仅作线索，不能据此排除"
                    )
        return candidate

    @staticmethod
    def _run_tod(run: Run, leg: LegState) -> str | None:
        if not leg.board:
            return None
        stop = run.stop_at(leg.board)
        moment = stop.departure or stop.arrival
        if moment is None:
            return None
        hour = moment.hour
        for label, hours in TOD_RANGES:
            if hour in hours:
                return label
        return None

    @staticmethod
    def _board_day(run: Run, board: str | None) -> str | None:
        if not board:
            return None
        stop = run.stop_at(board)
        moment = stop.departure or stop.arrival
        return moment.date().isoformat() if moment else None

    # ================================================================
    # 答复/追问生成
    # ================================================================

    def _active_legs(self) -> list[LegState]:
        # 换乘程在去程未确认前不独立追问；被声明先不问的返程同样排除，
        # 避免就旅客已明确搁置的行程发出补充提示。
        active = []
        for leg in self.legs.values():
            if leg.closed:
                continue
            if leg.role == "transfer":
                outbound = self.legs.get("outbound")
                if outbound is None or outbound.confirmed is None:
                    continue
            # 只有“被旅客声明不是本人行程”的排除码、没有任何行程要素的程，
            # 属于别人的票/已搁置返程，不产生追问。
            if not (leg.board or leg.alight or leg.day or leg.tod):
                own_codes = [m for m in leg.code_mentions if not m["excluded"]]
                if not own_codes:
                    continue
            active.append(leg)
        return active

    def _build_response(
        self, parsed: ParsedMessage, message: Message
    ) -> SessionResponse:
        items: list[ResponseItem] = []
        at = message.time
        unresolved: list[str] = []

        for leg in self._active_legs():
            viable = [c for c in leg.candidates if not c.excluded]
            if not viable:
                unresolved.append(f"{leg.role} 没有匹配开行")
                continue
            if leg.confirmed is None:
                unresolved.append(
                    f"{leg.role} 待确认：" + "、".join(leg.pending_conditions)
                )

        # 登车类问题（“能直接上吗”）：确认开行后按原票回答，屏显新码不影响
        if parsed.boarding_question:
            boarding = self._answer_boarding(parsed, at)
            if boarding:
                items.append(boarding)

        # 服务问题：同一服务在一次来话中只答复一次
        asked_legs = [leg for leg in self._active_legs() if leg.service_questions]
        answered_services: set[str] = set()
        for leg in asked_legs:
            for question in leg.service_questions:
                if question.service_id in answered_services:
                    continue
                answered_services.add(question.service_id)
                items.extend(
                    self._answer_service(leg, question, parsed, at)
                )
            leg.service_questions.clear()

        # 换乘判断（去程已确认且存在换乘程）
        if "transfer" in self.legs:
            transfer_item = self._answer_transfer(parsed, at)
            if transfer_item:
                items.append(transfer_item)

        # 仍需追问的行程条件（用旅客可辨别的信息，不问新车次）；同义追问只留一条
        seen_asks: set[str] = set()
        for leg in self._active_legs():
            if leg.confirmed is not None:
                continue
            ask = self._ask_for(leg, parsed)
            if ask and ask.text not in seen_asks:
                seen_asks.add(ask.text)
                items.append(ask)

        if not items:
            items.append(ResponseItem(
                "note", "已记录您的行程，暂无待答问题。", [], []
            ))
        return SessionResponse(message.id, items, self._leg_views(), unresolved)

    def _answer_boarding(self, parsed: ParsedMessage, at: datetime):
        leg = self._leg_for_question()
        viable = [c for c in leg.candidates if not c.excluded]
        if not viable:
            return ResponseItem(
                "ask", "现有资料里找不到符合您上车站和日期的开行，请确认车票信息。",
                [], [],
            )
        quotes = [m["locator"] for m in leg.code_mentions]
        basis = []
        if len(viable) == 1:
            candidate = viable[0]
            run = candidate.run
            board_name = self._station_name(leg.board or run.stops[0].station_id)
            if candidate.code_basis:
                basis.append({
                    "fact_id": candidate.code_basis.id,
                    "notice_id": candidate.code_basis.notice_id,
                    "locator": candidate.code_basis.locator,
                })
            text = (
                f"请按原票的 {run.old_code} 次开行（{run.start_day} 始发）"
                f"从{board_name}上车；屏显新码 {candidate.display_code} "
                "只是同一开行的新叫法，不影响凭原票登车。"
            )
            return ResponseItem("answer", text, basis, quotes)
        # 多候选且未确认：先追问，不让旅客猜新码
        return self._ask_for(
            leg, parsed, prefix="需要先确认您实际乘坐的开行才能回复登车方式。"
        )

    def _answer_service(
        self, leg: LegState, question: ServiceQuestion,
        parsed: ParsedMessage, at: datetime,
    ) -> list[ResponseItem]:
        viable = [c for c in leg.candidates if not c.excluded]
        if not viable:
            return [ResponseItem(
                "ask",
                "现有资料里找不到符合您上车站和日期的开行，请确认车票信息。",
                [], [q.span for q in parsed.services],
            )]

        verdicts: list[tuple[Candidate, ServiceVerdict]] = []
        for candidate in viable:
            board = leg.board or candidate.run.stops[0].station_id
            alight = leg.alight or candidate.run.stops[-1].station_id
            verdict = self.kb.service_status(
                question.service_id, candidate.run, board, alight, at
            )
            verdicts.append((candidate, verdict))

        statuses = {v.status for _, v in verdicts}
        svc_name = self.materials.services[question.service_id].name
        basis = [
            {
                "fact_id": f.id,
                "notice_id": f.notice_id,
                "locator": f.locator,
            }
            for _, verdict in verdicts for f in verdict.basis
        ]
        quotes = [question.span] + [
            c.code_basis.locator
            for c, _ in verdicts if c.code_basis
        ]

        if len(statuses) == 1:
            status = statuses.pop()
            shared_note = ""
            if leg.confirmed is None:
                shared_note = self._unconfirmed_note(leg)
            yes_word = {
                "meal": "可以订餐",
                "quiet": "有静音车厢安排",
                "bike": "可以办理自行车随身行",
            }.get(question.service_id, f"可以{svc_name}")
            if status == "yes":
                text = f"{yes_word}。" + shared_note
            elif status == "no":
                text = f"该行程暂不接受{svc_name}。" + shared_note
            else:
                text = (
                    f"关于{svc_name}的安排资料暂缺，目前无法承诺，"
                    "请留下联系方式，核实后回复。" + shared_note
                )
            return [ResponseItem(
                "answer" if status != "unknown" else "ask", text, basis, quotes
            )]

        # 结论随候选不同而不同：先追问，不让旅客猜新车次
        return [self._ask_for(leg, parsed, prefix=(
            f"不同开行的{svc_name}安排不同，需要先确认您的行程。"
        ))]

    def _answer_transfer(self, parsed: ParsedMessage, at: datetime):
        outbound = self.legs.get("outbound")
        transfer = self.legs.get("transfer")
        if outbound is None or transfer is None:
            return None
        if outbound.closed or transfer.closed:
            return None
        viable_first = [c for c in outbound.candidates if not c.excluded]
        viable_second = [c for c in transfer.candidates if not c.excluded]
        if not viable_first or not viable_second:
            return ResponseItem(
                "ask",
                "换乘方案需要先确认两程分别是哪次开行，暂无法判断接续是否成立。",
                [], [],
            )

        # 去程不唯一时，逐组合判断；全部可行才直接答复
        results = [
            (c1, c2, evaluate_transfer(c1.run, c2.run, self.kb, at))
            for c1 in viable_first for c2 in viable_second
        ]
        basis = []
        for _, _, verdict in results:
            if verdict.basis:
                basis.append({
                    "fact_id": verdict.basis.id,
                    "notice_id": verdict.basis.notice_id,
                    "locator": verdict.basis.locator,
                })
        quotes = [
            m["locator"] for leg in (outbound, transfer) for m in leg.code_mentions
        ]

        if all(v.feasible for _, _, v in results):
            verdict = results[0][2]
            text = (
                f"在{self._station_name(verdict.transfer_station)}同站换乘，"
                f"接续 {verdict.gap_minutes} 分钟，满足至少 "
                f"{verdict.required_minutes} 分钟的要求。"
            )
            return ResponseItem("answer", text, basis, quotes)

        # 存在接不上的组合：若去程已确认，给出可行替代并请旅客确认第二程
        if outbound.confirmed is not None:
            first = outbound.confirmed
            feasible_seconds: list[Candidate] = []
            for c2 in viable_second:
                verdict = evaluate_transfer(first, c2.run, self.kb, at)
                if verdict.feasible:
                    feasible_seconds.append(c2)
            # 去程已确认时，也扫描全部班次寻找可接续的替代第二程
            if not feasible_seconds:
                for run in self.materials.runs.values():
                    if any(c.run.id == run.id for c in viable_second):
                        continue
                    verdict = evaluate_transfer(first, run, self.kb, at)
                    if verdict.feasible and transfer.alight and run.serves(
                        transfer.alight
                    ):
                        alt = Candidate(run=run)
                        alt.notes.append("原第二程接不上时的可接续替代班次")
                        feasible_seconds.append(alt)
            if feasible_seconds:
                options = "、".join(
                    self._describe_run(c.run) for c in feasible_seconds
                )
                return ResponseItem(
                    "ask",
                    "按您现在的去程，原来说的第二程时间上接不上；"
                    f"能接上的是 {options}，请确认是否改乘这一趟。",
                    basis, quotes,
                )
            return ResponseItem(
                "ask",
                "按您现在的去程，现有班次中没有能接上的同站换乘，"
                "跨站转乘不在服务范围，请确认后续行程。",
                basis, quotes,
            )
        return ResponseItem(
            "ask",
            "不同去程对应的换乘接续时间不同，请先确认去程是凌晨还是上午的班次。",
            basis, quotes,
        )

    def _ordered_tods(self, candidates: list[Candidate], leg: LegState) -> list[str]:
        order = [label for label, _ in TOD_RANGES]
        tods = {self._run_tod(c.run, leg) for c in candidates}
        return sorted((t for t in tods if t), key=order.index)

    def _ask_for(self, leg: LegState, parsed: ParsedMessage, prefix: str = ""):
        viable = [c for c in leg.candidates if not c.excluded]
        tods = self._ordered_tods(viable, leg)
        quotes = [m["locator"] for m in leg.code_mentions] + [
            c.code_basis.locator for c in viable if c.code_basis
        ]
        if len(tods) > 1 and leg.tod is None:
            words = [TOD_WORDS[t] for t in tods]
            return ResponseItem(
                "ask",
                prefix + f"您说的是{words[0]}出发，还是{words[1]}出发？"
                f"（按{'、'.join(words)}的顺序给您列选项，不用记屏显新车次）",
                [], quotes,
            )
        missing_words = {
            "day": "乘车日期", "board": "上车站", "alight": "下车站",
            "tod": "凌晨还是上午的班次",
        }
        missing = [missing_words.get(c, c) for c in leg.pending_conditions]
        if missing:
            return ResponseItem(
                "ask",
                prefix + "还需您补充：" + "、".join(missing) + "。",
                [], quotes,
            )
        return None

    def _unconfirmed_note(self, leg: LegState) -> str:
        viable = [c for c in leg.candidates if not c.excluded]
        tods = self._ordered_tods(viable, leg)
        if len(tods) > 1:
            words = "/".join(TOD_WORDS[t] for t in tods)
            return (
                f"两种开行（{words}）结论一致，"
                "可先按此安排；具体是哪次开行仍待您确认。"
            )
        return "具体开行仍待确认，但当前所有可能行程的结论一致。"

    # ================================================================
    # 工作台历史答复接入与视图
    # ================================================================

    def ingest_desk_answers(self, reconstruction) -> None:
        """把工作台已发送/待核对动作登记为答复记录。

        reconstruction 由 corrections 模块提供：依据答复时点的公告，
        还原每条答复的承诺与依据事实，保证之后能从答复查到依据。
        """
        for record in reconstruction:
            self.answers.append(record)

    def record_answer(
        self, message: Message, text: str, commitments: list[Commitment],
        desk_event_id: str | None = None,
    ) -> AnswerRecord:
        self._answer_seq += 1
        basis_fact_ids = sorted({f for c in commitments for f in c.basis_fact_ids})
        basis_run_ids = sorted({r for c in commitments for r in c.run_ids})
        record = AnswerRecord(
            answer_id=f"a{self._answer_seq}",
            time=message.time,
            target_message_id=message.id,
            desk_event_id=desk_event_id,
            text=text,
            leg_roles=[leg.role for leg in self.legs.values() if not leg.closed],
            commitments=commitments,
            basis_fact_ids=basis_fact_ids,
            basis_run_ids=basis_run_ids,
        )
        self.answers.append(record)
        return record

    def _station_name(self, station_id: str | None) -> str:
        if station_id is None:
            return "?"
        return self.materials.stations[station_id].name

    def _describe_run(self, run: Run) -> str:
        first = self.materials.stations[run.stops[0].station_id].name
        last = self.materials.stations[run.stops[-1].station_id].name
        board = run.stops[0].departure
        return (
            f"{run.old_code}（{run.start_day} {board.strftime('%H:%M')} "
            f"{first}开，到{last}）"
        )

    def _leg_views(self) -> list[dict]:
        views = []
        for role, leg in self.legs.items():
            views.append({
                "role": role,
                "board": leg.board,
                "alight": leg.alight,
                "day": leg.day,
                "tod": leg.tod,
                "closed": leg.closed,
                "confirmed_run": leg.confirmed.id if leg.confirmed else None,
                "pending_conditions": leg.pending_conditions,
                "candidates": [
                    {
                        "run_id": c.run.id,
                        "old_code": c.run.old_code,
                        "display_code": c.display_code,
                        "excluded": c.excluded,
                        "exclude_reason": c.exclude_reason,
                        "matched_on": c.matched_on,
                        "notes": c.notes,
                        "conflicts": c.conflicts,
                        "code_basis": (
                            {"fact_id": c.code_basis.id,
                             "notice_id": c.code_basis.notice_id,
                             "locator": c.code_basis.locator}
                            if c.code_basis else None
                        ),
                    }
                    for c in leg.candidates
                ],
                "code_mentions": leg.code_mentions,
                "excluded_tods": leg.excluded_tods,
                "exclusion_locs": leg.exclusion_locs,
            })
        return views
