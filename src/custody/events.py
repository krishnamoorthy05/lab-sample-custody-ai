"""The things that can happen to a sample, one record for each."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum


class Action(StrEnum):
    COLLECTED = "collected"
    RELEASED = "released"
    RECEIVED = "received"
    STORED = "stored"
    OPENED = "opened"
    SEALED = "sealed"
    DISPOSED = "disposed"


# Fields that an action must carry. RECEIVED is the odd one out: its seal may be
# missing, because a container that arrives without one is a fact worth recording.
_REQUIRED: dict[Action, frozenset[str]] = {
    Action.COLLECTED: frozenset({"place", "seal"}),
    Action.RELEASED: frozenset({"to"}),
    Action.RECEIVED: frozenset(),
    Action.STORED: frozenset({"place"}),
    Action.OPENED: frozenset({"note"}),
    Action.SEALED: frozenset({"seal"}),
    Action.DISPOSED: frozenset({"note"}),
}
_OPTIONAL: dict[Action, frozenset[str]] = {
    Action.RECEIVED: frozenset({"place", "seal", "damaged"}),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    """One step in a sample's history.

    ``by`` and ``to`` are compared exactly, so use one fixed ID for each person.
    ``seal`` is the number read off the container at that moment, not the number
    that was expected.
    """

    sample_id: str
    action: Action
    at: datetime
    by: str
    to: str | None = None
    place: str | None = None
    seal: str | None = None
    damaged: bool = False
    note: str | None = None

    def __post_init__(self) -> None:
        if self.at.utcoffset() is None:
            raise ValueError("the time of an event needs a time zone")
        for name in ("sample_id", "by", "to", "place", "seal", "note"):
            value = getattr(self, name)
            if value is not None and (not value or value != value.strip()):
                raise ValueError(f"{name} is blank or has spaces around it: {value!r}")
        given = {name for name in ("to", "place", "seal", "note") if getattr(self, name)}
        if self.damaged:
            given.add("damaged")
        required = _REQUIRED[self.action]
        if missing := required - given:
            raise ValueError(f"{self.action} needs: {', '.join(sorted(missing))}")
        allowed = required | _OPTIONAL.get(self.action, frozenset()) | {"note"}
        if extra := given - allowed:
            raise ValueError(f"{self.action} does not take: {', '.join(sorted(extra))}")
