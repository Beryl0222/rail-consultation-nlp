"""新公告对已发答复的影响分析。

两份能力：
1. ``reconstruct_answers``：把工作台历史动作（desk_events）还原成带依据的
   答复记录——依据按答复"发送时点"可见的公告计算，使每条历史答复都能回查
   到当时所依据的事实。为还原发送时点的状态，对每个线程只回放 target 之前
   （含）的消息构建快照，不复用线程结束后的最终状态；
2. ``analyze_correction``：新公告进来时，逐条核对历史答复中的服务承诺、
   登车说法与换乘建议，输出"无需补发 / 可直接补发 / 需补问"，并保留旧依据
   链。改号但服务和换乘判断相同的答复无需补发；曾发出的说法不会被覆盖，
   更正只产生新的更正建议。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .materials import Materials
from .notices import KnowledgeBase
from .session import AnswerRecord, Commitment, Session
from .transfer import evaluate_transfer


@dataclass
class CommitmentImpact:
    commitment: Commitment
    old_basis_fact_ids: list[str]
    new_basis_fact_ids: list[str]
    changed: bool
    action: str  # none / resend / ask
    detail: str


@dataclass
class CorrectionImpact:
    notice_id: str
    answer_id: str
    desk_event_id: str
    target_message_id: str
    answer_text: str
    impacts: list[CommitmentImpact]
    overall_action: str  # none / resend / ask
    summary: str


# 答复原文里的服务关键词（含口语）到 service_id
SERVICE_KEYWORDS = {
    "meal": ("订餐", "订饭", "饭"),
    "quiet": ("静音",),
    "bike": ("自行车",),
}


# ---------------------------------------------------------------- 答复还原


def reconstruct_answers(
    materials: Materials,
    kb: KnowledgeBase,
    sessions: dict[str, Session] | None = None,
) -> list[AnswerRecord]:
    """按发送时点的公告，还原工作台历史答复的承诺与依据。"""
    records: list[AnswerRecord] = []
    seq = 0
    for event in sorted(materials.desk_events, key=lambda e: (e.time, e.id)):
        message = materials.messages[event.target]
        seq += 1
        # 时点快照：只回放答复 target 之前（含）的消息
        snapshot = Session(materials, kb, message.thread)
        for prior in materials.thread_messages(message.thread):
            if prior.time > event.time:
                break
            snapshot.handle(prior)

        answer = AnswerRecord(
            answer_id=f"hist{seq}",
            time=event.time,
            target_message_id=message.id,
            desk_event_id=event.id,
            text=event.text,
            leg_roles=[leg.role for leg in snapshot.legs.values()],
            commitments=_reconstruct_commitments(event, materials, kb, snapshot),
            basis_fact_ids=[],
            basis_run_ids=[],
        )
        answer.basis_fact_ids = sorted({
            fid for c in answer.commitments for fid in c.basis_fact_ids
        })
        answer.basis_run_ids = sorted({
            rid for c in answer.commitments for rid in c.run_ids
        })
        records.append(answer)
    return records


def _reconstruct_commitments(
    event, materials: Materials, kb: KnowledgeBase, session: Session
) -> list[Commitment]:
    at = event.time
    text = event.text
    commitments: list[Commitment] = []

    # 服务类承诺：按答复原文出现的服务关键词识别，只挂去程/返程，不挂换乘段
    for service_id, keywords in SERVICE_KEYWORDS.items():
        if not any(word in text for word in keywords):
            continue
        service_committed = False
        for leg in session.legs.values():
            if leg.role == "transfer" or leg.confirmed is None:
                continue
            run = leg.confirmed
            board = leg.board or run.stops[0].station_id
            alight = leg.alight or run.stops[-1].station_id
            verdict = kb.service_status(service_id, run, board, alight, at)
            commitments.append(Commitment(
                kind="service",
                text=f"{materials.services[service_id].name}：{verdict.reason}",
                run_ids=[run.id],
                basis_fact_ids=[f.id for f in verdict.basis],
                service_id=service_id,
                allowed=(verdict.status == "yes"),
            ))
            service_committed = True
        # 开行尚未确认但答复承诺了服务（h2：两种开行都有静音车厢）：
        # 对每个仍可能的候选分别记录依据，保证更正时能逐条核对。
        if not service_committed:
            for leg in session.legs.values():
                if leg.role == "transfer":
                    continue
                for candidate in leg.candidates:
                    if candidate.excluded:
                        continue
                    run = candidate.run
                    board = leg.board or run.stops[0].station_id
                    alight = leg.alight or run.stops[-1].station_id
                    verdict = kb.service_status(
                        service_id, run, board, alight, at
                    )
                    commitments.append(Commitment(
                        kind="service",
                        text=f"{materials.services[service_id].name}（候选 {run.id}）：{verdict.reason}",
                        run_ids=[run.id],
                        basis_fact_ids=[f.id for f in verdict.basis],
                        service_id=service_id,
                        allowed=(verdict.status == "yes"),
                    ))

    # 登车类承诺（h3：按原票开行上车，不受屏显新码影响）。
    # 必须是明确的登车动作，“票上车次需再确认”这类措辞不算登车承诺。
    if "直接上" in text or re.search(r"从.{1,6}上车", text):
        for leg in session.legs.values():
            viable = [c for c in leg.candidates if not c.excluded]
            if not viable:
                continue
            candidate = viable[0]
            run = candidate.run
            display, code_fact = kb.display_code_for(run, at)
            commitments.append(Commitment(
                kind="boarding",
                text=f"凭原票 {run.old_code} 登车，屏显 {display} 为同一开行",
                run_ids=[run.id],
                basis_fact_ids=[code_fact.id] if code_fact else [],
            ))
            break

    # 换乘类承诺
    if "换乘" in text:
        outbound = session.legs.get("outbound")
        transfer = session.legs.get("transfer")
        if outbound is not None and outbound.confirmed is not None:
            first = outbound.confirmed
            seconds = (
                [c.run for c in transfer.candidates if not c.excluded]
                if transfer is not None else []
            )
            for second in seconds:
                verdict = evaluate_transfer(first, second, kb, at)
                if verdict.basis is not None or verdict.feasible:
                    commitments.append(Commitment(
                        kind="transfer",
                        text=verdict.reason,
                        run_ids=[first.id, second.id],
                        basis_fact_ids=(
                            [verdict.basis.id] if verdict.basis else []
                        ),
                    ))
    return commitments


# ---------------------------------------------------------------- 更正分析


def analyze_correction(
    notice_id: str,
    materials: Materials,
    kb: KnowledgeBase,
    answers: list[AnswerRecord],
) -> list[CorrectionImpact]:
    """分析某条（更正）公告对历史答复的影响。"""
    notice = materials.notices[notice_id]
    parsed = kb.parsed[notice_id]
    impacts: list[CorrectionImpact] = []

    for answer in answers:
        if answer.time >= notice.published:
            continue  # 只分析公告发布前发出的答复
        item_impacts: list[CommitmentImpact] = []
        for commitment in answer.commitments:
            impact = _evaluate_commitment(
                commitment, parsed.code_facts, parsed.service_facts,
                parsed.transfer_facts, materials, kb, notice.published,
            )
            if impact is not None:
                item_impacts.append(impact)

        if not item_impacts and _notice_touches_answer(answer, parsed, materials):
            # 公告作用域相交但结论不变（典型：仅改号）
            item_impacts.append(CommitmentImpact(
                commitment=Commitment(
                    kind="note", text=answer.text,
                    run_ids=answer.basis_run_ids,
                    basis_fact_ids=answer.basis_fact_ids,
                ),
                old_basis_fact_ids=answer.basis_fact_ids,
                new_basis_fact_ids=answer.basis_fact_ids,
                changed=False,
                action="none",
                detail="仅涉及屏显号码或作用域外条款，服务、登车与换乘判断相同，无需补发",
            ))
        if not item_impacts:
            continue

        actions = {i.action for i in item_impacts}
        overall = "ask" if "ask" in actions else ("resend" if "resend" in actions else "none")
        impacts.append(CorrectionImpact(
            notice_id=notice_id,
            answer_id=answer.answer_id,
            desk_event_id=answer.desk_event_id,
            target_message_id=answer.target_message_id,
            answer_text=answer.text,
            impacts=item_impacts,
            overall_action=overall,
            summary="；".join(f"{i.action}: {i.detail}" for i in item_impacts),
        ))
    return impacts


def _notice_touches_answer(answer: AnswerRecord, parsed, materials: Materials) -> bool:
    """公告作用域（车次/车站/日期）是否与答复涉及的开行相交。"""
    answer_runs = [materials.runs[rid] for rid in answer.basis_run_ids]
    if not answer_runs:
        return False
    for fact in parsed.code_facts:
        for run in answer_runs:
            if fact.code == run.old_code and (
                fact.start_day == run.start_day or fact.from_station is not None
            ):
                return True
    for fact in parsed.service_facts:
        for run in answer_runs:
            if fact.code == run.old_code and (
                fact.start_day is None or fact.start_day == run.start_day
            ):
                return True
    for fact in parsed.transfer_facts:
        for run in answer_runs:
            if run.serves(fact.station_id) and (
                fact.day is None or fact.day == run.start_day
            ):
                return True
    return False


def _evaluate_commitment(
    commitment, code_facts, service_facts, transfer_facts,
    materials: Materials, kb: KnowledgeBase, published,
) -> CommitmentImpact | None:
    runs = [materials.runs[rid] for rid in commitment.run_ids]

    if commitment.kind == "service":
        return _evaluate_service(
            commitment, runs, service_facts, materials, kb, published
        )
    if commitment.kind == "boarding":
        return _evaluate_boarding(commitment, runs, code_facts, kb, published)
    if commitment.kind == "transfer":
        return _evaluate_transfer(
            commitment, runs, transfer_facts, kb, published
        )
    return None


def _evaluate_service(
    commitment, runs, new_service_facts, materials, kb, published
) -> CommitmentImpact | None:
    relevant = [
        f for f in new_service_facts
        if f.service_id == commitment.service_id
        and any(f.code == run.old_code for run in runs)
    ]
    if not relevant:
        return None
    run = runs[0]
    board = run.stops[0].station_id
    alight = run.stops[-1].station_id
    # 直接取公告发布时点可见的该服务事实，区分“明确否定(no)”与“资料暂缺(unknown)”
    visible = kb._visible(kb.service_facts, published)
    visible = [
        f for f in visible
        if f.service_id == commitment.service_id
        and f.code == run.old_code
        and (f.start_day is None or f.start_day == run.start_day)
    ]
    if not visible:
        new_status, new_ids = "unknown", []
    else:
        new_status = "no" if any(not f.allowed for f in visible) else "yes"
        new_ids = [f.id for f in visible]
    changed = new_status != ("yes" if commitment.allowed else "no")
    if not changed:
        return CommitmentImpact(
            commitment, commitment.basis_fact_ids, new_ids, False,
            "none", "服务结论未变，原答复继续有效",
        )
    if new_status == "unknown":
        return CommitmentImpact(
            commitment, commitment.basis_fact_ids, new_ids, True,
            "ask", "更正后该服务安排资料不足，需要向旅客补问/核实后再答复",
        )
    svc = materials.services[commitment.service_id].name
    word = "可以" if new_status == "yes" else "暂不接受"
    return CommitmentImpact(
        commitment, commitment.basis_fact_ids, new_ids, True,
        "resend", f"服务结论已改变：{svc}{word}，可直接补发更正说明",
    )


def _evaluate_boarding(commitment, runs, new_code_facts, kb, published):
    relevant = [
        f for f in new_code_facts
        if any(f.code == run.old_code and f.start_day == run.start_day
               for run in runs)
    ]
    if not relevant:
        return None
    # 登车说法只依赖“同一开行”这一事实；改号公告若未声明开行变化，则结论不变
    return CommitmentImpact(
        commitment, commitment.basis_fact_ids,
        [f.id for f in relevant], False,
        "none", "仅屏显号码更正，实际开行不变，凭原票登车的说法继续有效，无需补发",
    )


def _evaluate_transfer(
    commitment, runs, new_transfer_facts, kb, published
) -> CommitmentImpact | None:
    relevant = [
        f for f in new_transfer_facts
        if any(run.serves(f.station_id) for run in runs)
    ]
    if not relevant:
        return None
    first, second = runs[0], runs[1]
    verdict = evaluate_transfer(first, second, kb, published)
    new_ids = [verdict.basis.id] if verdict.basis else []
    if verdict.feasible:
        return CommitmentImpact(
            commitment, commitment.basis_fact_ids, new_ids, False,
            "none", "换乘判断未变，原换乘建议继续有效",
        )
    return CommitmentImpact(
        commitment, commitment.basis_fact_ids, new_ids, True,
        "resend",
        f"换乘留时规则已变：{verdict.reason}，原换乘建议不再成立，可直接补发更正并给出可行替代",
    )
