"""Which tests are still to be done, and how long each sample has left."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from custody.rules import Custody, Status


class Urgency(StrEnum):
    LATE = "late"
    SOON = "soon"
    WAITING = "waiting"


@dataclass(frozen=True, slots=True)
class Waiting:
    """A requested test that nobody has done yet."""

    sample: Custody
    test: str
    due: datetime | None
    urgency: Urgency


def waiting(samples: Iterable[Custody], now: datetime) -> list[Waiting]:
    """The tests still to do, most urgent first. Tests without a limit come last.

    A test is due soon once three quarters of its holding time are gone. A fixed
    number of hours would warn all day about a 24-hour test and too late to plan
    for a 28-day one. Samples that were disposed of are left out.
    """
    found: list[Waiting] = []
    for sample in samples:
        if sample.status is Status.DISPOSED:
            continue
        for request in sample.requests:
            if request.tested_at is None:
                urgency = _urgency(sample.collected_at, request.due, now)
                found.append(Waiting(sample, request.test, request.due, urgency))
    dated = [(w.due, w) for w in found if w.due is not None]
    dated.sort(key=lambda pair: pair[0])
    return [w for _, w in dated] + [w for w in found if w.due is None]


def _urgency(collected: datetime, due: datetime | None, now: datetime) -> Urgency:
    if due is None:
        return Urgency.WAITING
    if now > due:
        return Urgency.LATE
    return Urgency.SOON if due - now <= (due - collected) / 4 else Urgency.WAITING
