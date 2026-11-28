"""命令行入口：供坐席把公告和新的文字咨询交给项目处理。

子命令：
  notices    列出公告解析出的条款事实与未识别条款
  thread     回放某个咨询线程，输出每条来话的原话定位、候选公告与追问/答复
  correct    分析一条更正公告对已发答复的影响（补发/补问/无需补发）
  trace      从一条已发答复回查它当时依据的公告条款与开行
  check      整体自检：资料引用、未识别条款、线程未决项
"""
from __future__ import annotations

import argparse
import json
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path

from .corrections import analyze_correction, reconstruct_answers
from .materials import Materials, load_materials
from .notices import KnowledgeBase
from .session import Session


def _default_json(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if is_dataclass(value):
        return asdict(value)
    raise TypeError(f"不可序列化的类型 {type(value)!r}")


def _emit(payload, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=_default_json))
    else:
        print(_render_text(payload))


def _render_text(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=_default_json)


# ---------------------------------------------------------------- 子命令


def cmd_notices(materials: Materials, kb: KnowledgeBase, args) -> None:
    out = []
    for notice in materials.notices_in_order():
        parsed = kb.parsed[notice.id]
        out.append({
            "notice_id": notice.id,
            "published": notice.published,
            "supersedes": notice.supersedes,
            "code_facts": [asdict(f) for f in parsed.code_facts],
            "service_facts": [asdict(f) for f in parsed.service_facts],
            "transfer_facts": [asdict(f) for f in parsed.transfer_facts],
            "confirmations": parsed.confirmations,
            "unparsed": [asdict(u) for u in parsed.unparsed],
        })
    _emit(out, args.json)


def _build_sessions(materials: Materials, kb: KnowledgeBase) -> dict[str, Session]:
    sessions: dict[str, Session] = {}
    for thread in sorted({m.thread for m in materials.messages.values()}):
        session = Session(materials, kb, thread)
        for message in materials.thread_messages(thread):
            session.handle(message)
        sessions[thread] = session
    # 接入工作台历史答复（依据按发送时点还原）
    answers = reconstruct_answers(materials, kb)
    for session in sessions.values():
        session.ingest_desk_answers(
            [a for a in answers
             if materials.messages[a.target_message_id].thread == session.thread]
        )
    return sessions


def cmd_thread(materials: Materials, kb: KnowledgeBase, args) -> None:
    sessions = _build_sessions(materials, kb)
    if args.thread not in sessions:
        raise SystemExit(f"未知线程 {args.thread}；现有：{sorted(sessions)}")
    session = sessions[args.thread]
    payload = {
        "thread": args.thread,
        "legs": _leg_payload(session),
        "answers": [asdict(a) for a in session.answers],
        "messages": _message_payload(materials, kb, session),
    }
    _emit(payload, args.json)


def _message_payload(materials: Materials, kb: KnowledgeBase,
                     session: Session) -> list[dict]:
    rows = []
    # 重新回放以收集每条消息的响应
    replay = Session(materials, kb, session.thread)
    for message in materials.thread_messages(session.thread):
        response = replay.handle(message)
        rows.append({
            "message_id": message.id,
            "speaker": message.speaker,
            "time": message.time,
            "text": message.text,
            "response_items": [asdict(item) for item in response.items],
            "unresolved": response.unresolved,
            "legs_after": _leg_payload(replay),
        })
    return rows


def _leg_payload(session: Session) -> list[dict]:
    return session._leg_views()


def cmd_correct(materials: Materials, kb: KnowledgeBase, args) -> None:
    sessions = _build_sessions(materials, kb)
    all_answers = [a for s in sessions.values() for a in s.answers]
    impacts = analyze_correction(args.notice, materials, kb, all_answers)
    payload = {
        "notice_id": args.notice,
        "published": materials.notices[args.notice].published,
        "impacts": [asdict(impact) for impact in impacts],
    }
    _emit(payload, args.json)


def cmd_trace(materials: Materials, kb: KnowledgeBase, args) -> None:
    sessions = _build_sessions(materials, kb)
    answer = None
    for session in sessions.values():
        for record in session.answers:
            if record.answer_id == args.answer or (
                args.desk_event and record.desk_event_id == args.desk_event
            ):
                answer = record
                break
    if answer is None:
        raise SystemExit(f"找不到答复 {args.answer or args.desk_event}")

    def fact_lookup(fact_id: str) -> dict:
        notice_id = fact_id.split("#")[0]
        notice = materials.notices[notice_id]
        for collection in (
            kb.parsed[notice_id].code_facts,
            kb.parsed[notice_id].service_facts,
            kb.parsed[notice_id].transfer_facts,
        ):
            for fact in collection:
                if fact.id == fact_id:
                    return {
                        "fact_id": fact_id,
                        "notice_id": notice_id,
                        "notice_published": notice.published,
                        "notice_text": notice.text,
                        "clause_locator": fact.locator,
                        "superseded_by": getattr(fact, "superseded_by", None),
                    }
        return {"fact_id": fact_id, "notice_id": notice_id}

    payload = {
        "answer": asdict(answer),
        "basis_facts": [fact_lookup(fid) for fid in answer.basis_fact_ids],
        "basis_runs": [
            asdict(materials.runs[rid]) for rid in answer.basis_run_ids
        ],
    }
    _emit(payload, args.json)


def cmd_check(materials: Materials, kb: KnowledgeBase, args) -> None:
    sessions = _build_sessions(materials, kb)
    payload = {
        "unparsed_clauses": [asdict(u) for u in kb.unparsed],
        "threads": {
            thread: {
                "unresolved": [
                    condition
                    for leg in session.legs.values()
                    for condition in leg.pending_conditions
                    if not leg.closed and leg.confirmed is None
                ],
                "confirmed_runs": {
                    role: leg.confirmed.id
                    for role, leg in session.legs.items()
                    if leg.confirmed is not None
                },
                "closed_legs": [
                    role for role, leg in session.legs.items() if leg.closed
                ],
            }
            for thread, session in sorted(sessions.items())
        },
    }
    _emit(payload, args.json)


# ---------------------------------------------------------------- 装配


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="raildesk", description="改号窗口内的铁路咨询与答复更正处理"
    )
    parser.add_argument(
        "--materials", default="materials",
        help="JSONL 资料目录（默认 ./materials）",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("notices", help="查看公告条款解析结果")

    p_thread = sub.add_parser("thread", help="回放咨询线程")
    p_thread.add_argument("thread")

    p_correct = sub.add_parser("correct", help="分析更正公告的影响")
    p_correct.add_argument("notice")

    p_trace = sub.add_parser("trace", help="回查已发答复的依据")
    p_trace.add_argument("--answer")
    p_trace.add_argument("--desk-event")

    sub.add_parser("check", help="整体自检")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    materials = load_materials(Path(args.materials))
    kb = KnowledgeBase(materials)
    {
        "notices": cmd_notices,
        "thread": cmd_thread,
        "correct": cmd_correct,
        "trace": cmd_trace,
        "check": cmd_check,
    }[args.command](materials, kb, args)


if __name__ == "__main__":
    main()
