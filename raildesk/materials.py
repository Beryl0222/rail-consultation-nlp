"""交接资料的读取、校验与领域对象。

所有文件均为 UTF-8 JSONL，每行一个对象。业务记录编号只在所在文件内唯一，
因此对外引用一律带文件来源（如 notices/n1），行号绝不与业务主键混用。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

MATERIAL_FILES = (
    "stations",
    "services",
    "runs",
    "notices",
    "messages",
    "desk_events",
)


def _parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


# ---------------------------------------------------------------- 领域对象


@dataclass(frozen=True)
class Station:
    id: str
    name: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    issue: str


@dataclass(frozen=True)
class Stop:
    station_id: str
    arrival: datetime | None
    departure: datetime | None


@dataclass(frozen=True)
class Run:
    id: str
    start_day: str  # ISO 日期，车次适用日（始发日）
    old_code: str
    new_code: str
    stops: tuple[Stop, ...]

    def station_order(self, station_id: str) -> int:
        for index, stop in enumerate(self.stops):
            if stop.station_id == station_id:
                return index
        return -1

    def serves(self, station_id: str) -> bool:
        return self.station_order(station_id) >= 0

    def stop_at(self, station_id: str) -> Stop | None:
        for stop in self.stops:
            if stop.station_id == station_id:
                return stop
        return None

    def direction_word(self) -> str:
        return f"{self.stops[0].station_id}->{self.stops[-1].station_id}"


@dataclass(frozen=True)
class Notice:
    id: str
    published: datetime
    supersedes: str | None
    text: str


@dataclass(frozen=True)
class Message:
    id: str
    thread: str
    time: datetime
    speaker: str  # traveler / agent
    text: str


@dataclass(frozen=True)
class DeskEvent:
    id: str
    time: datetime
    kind: str  # sent / draft
    target: str
    text: str


@dataclass
class Materials:
    stations: dict[str, Station]
    services: dict[str, Service]
    runs: dict[str, Run]
    notices: dict[str, Notice]
    messages: dict[str, Message]
    desk_events: list[DeskEvent]
    source_dir: Path

    def notices_in_order(self) -> list[Notice]:
        return sorted(self.notices.values(), key=lambda n: (n.published, n.id))

    def thread_messages(self, thread: str) -> list[Message]:
        return sorted(
            (m for m in self.messages.values() if m.thread == thread),
            key=lambda m: (m.time, m.id),
        )

    def events_targeting(self, message_id: str) -> list[DeskEvent]:
        return sorted(
            (e for e in self.desk_events if e.target == message_id),
            key=lambda e: (e.time, e.id),
        )


# ---------------------------------------------------------------- 读取与校验


def _read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name} 第 {line_no} 行不是合法 JSON: {exc}") from exc
    return rows


def load_materials(directory: str | Path) -> Materials:
    """读取全部交接文件并做结构与引用校验。"""
    base = Path(directory)
    tables = {name: _read_jsonl(base / f"{name}.jsonl") for name in MATERIAL_FILES}

    stations = {
        row["id"]: Station(row["id"], row["name"], tuple(row["aliases"]))
        for row in tables["stations"]
    }
    services = {
        row["id"]: Service(row["id"], row["name"], row["issue"])
        for row in tables["services"]
    }
    runs = {
        row["id"]: Run(
            id=row["id"],
            start_day=row["start_day"],
            old_code=row["old_code"],
            new_code=row["new_code"],
            stops=tuple(
                Stop(
                    station_id=stop[0],
                    arrival=_parse_dt(stop[1]) if stop[1] else None,
                    departure=_parse_dt(stop[2]) if stop[2] else None,
                )
                for stop in row["stops"]
            ),
        )
        for row in tables["runs"]
    }
    notices = {
        row["id"]: Notice(
            id=row["id"],
            published=_parse_dt(row["published"]),
            supersedes=row["supersedes"],
            text=row["text"],
        )
        for row in tables["notices"]
    }
    messages = {
        row["id"]: Message(
            id=row["id"],
            thread=row["thread"],
            time=_parse_dt(row["time"]),
            speaker=row["speaker"],
            text=row["text"],
        )
        for row in tables["messages"]
    }
    desk_events = [
        DeskEvent(
            id=row["id"],
            time=_parse_dt(row["time"]),
            kind=row["kind"],
            target=row["target"],
            text=row["text"],
        )
        for row in tables["desk_events"]
    ]

    materials = Materials(
        stations=stations,
        services=services,
        runs=runs,
        notices=notices,
        messages=messages,
        desk_events=desk_events,
        source_dir=base,
    )
    validate_references(materials)
    return materials


def validate_references(materials: Materials) -> None:
    """校验班次经停站、公告 supersedes、工作台 target 的引用合法性。"""
    for run in materials.runs.values():
        for stop in run.stops:
            if stop.station_id not in materials.stations:
                raise ValueError(f"班次 {run.id} 引用了未知车站 {stop.station_id}")
    for notice in materials.notices.values():
        if notice.supersedes is not None and notice.supersedes not in materials.notices:
            raise ValueError(f"公告 {notice.id} 更正了未知公告 {notice.supersedes}")
    for event in materials.desk_events:
        if event.target not in materials.messages:
            raise ValueError(f"工作台动作 {event.id} 指向未知来话 {event.target}")
    # 经停时刻必须按日历时间单调，且首个时刻落在始发日。
    for run in materials.runs.values():
        moments = [
            value
            for stop in run.stops
            for value in (stop.arrival, stop.departure)
            if value is not None
        ]
        if moments != sorted(moments):
            raise ValueError(f"班次 {run.id} 经停时刻未按时间排列")
        if not moments or not moments[0].date().isoformat() == run.start_day:
            raise ValueError(f"班次 {run.id} 首个时刻不在始发日 {run.start_day}")
