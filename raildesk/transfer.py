"""换乘是否仍成立的判断。

规则来源（公告条款，见 notices 模块）：
- 只支持同站换乘；跨站转乘不在服务范围（n3 明示，不随更正变化）；
- 同站接续须满足公告规定的最短留时，按"到达日"取当天专用规则，
  没有当天规则时取通用规则；
- 单段服务可行不能替代换乘判断：换乘不成立时，后续行程条件标为未确认。
"""
from __future__ import annotations

from dataclasses import dataclass

from .materials import Run
from .notices import KnowledgeBase, TransferFact
from datetime import datetime


@dataclass
class TransferVerdict:
    feasible: bool
    reason: str
    gap_minutes: int | None
    required_minutes: int | None
    transfer_station: str | None
    basis: TransferFact | None
    arrival_day: str | None


def evaluate_transfer(
    first: Run,
    second: Run,
    kb: KnowledgeBase,
    at: datetime,
) -> TransferVerdict:
    """判断 first 下车后能否同站换乘 second。"""
    common = [
        stop.station_id
        for stop in first.stops
        if second.serves(stop.station_id)
    ]
    if not common:
        return TransferVerdict(
            False, "两程没有共同车站，跨站转乘不在服务范围",
            None, None, None, None, None,
        )
    # 取第一程到达的、第二程也停靠的站（第一程上的共同站）
    station_id = next(
        stop.station_id for stop in first.stops if stop.station_id in common
    )
    first_stop = first.stop_at(station_id)
    second_stop = second.stop_at(station_id)
    arrival = first_stop.arrival
    departure = second_stop.departure
    if arrival is None or departure is None:
        return TransferVerdict(
            False, "经停时刻缺失，无法判断接续", None, None,
            station_id, None, None,
        )
    gap = int((departure - arrival).total_seconds() // 60)
    if gap < 0:
        return TransferVerdict(
            False, "第二程在该站的开出早于第一程到达，时间上接不上",
            gap, None, station_id, None, arrival.date().isoformat(),
        )
    arrival_day = arrival.date().isoformat()
    required, basis = kb.transfer_minutes(station_id, arrival_day, at)
    if required is None:
        return TransferVerdict(
            False, f"{station_id} 站没有公告换乘留时规则，无法确认接续",
            gap, None, station_id, None, arrival_day,
        )
    if gap < required:
        return TransferVerdict(
            False,
            f"同站接续仅 {gap} 分钟，少于公告要求的至少 {required} 分钟",
            gap, required, station_id, basis, arrival_day,
        )
    return TransferVerdict(
        True,
        f"同站接续 {gap} 分钟，满足至少 {required} 分钟的公告要求",
        gap, required, station_id, basis, arrival_day,
    )
