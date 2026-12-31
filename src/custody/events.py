"""The things that can happen to a sample, one record for each."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from custody.results import number, reported


class Action(StrEnum):
    COLLECTED = "collected"
    RELEASED = "released"
    RECEIVED = "received"
    STORED = "stored"
    OPENED = "opened"
    SEALED = "sealed"
    DISPOSED = "disposed"
    REQUESTED = "requested"
    TESTED = "tested"
    REPORTED = "reported"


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
    Action.REQUESTED: frozenset({"test"}),
    Action.TESTED: frozenset({"test"}),
    Action.REPORTED: frozenset({"test", "value"}),
}
_OPTIONAL: dict[Action, frozenset[str]] = {
    Action.RECEIVED: frozenset({"place", "seal", "damaged"}),
    Action.REQUESTED: frozenset({"within_minutes", "unit", "at_least", "at_most"}),
    Action.REPORTED: frozenset({"unit"}),
}

_TEN_YEARS = 10 * 366 * 24 * 60  # in minutes


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    """One step in a sample's history.

    ``by`` and ``to`` are compared exactly, so use one fixed ID for each person.
    ``seal`` is the number read off the container at that moment, not the number
    that was expected. ``within_minutes`` is the holding time of a requested test,
    counted from collection. Without it the test can wait as long as it likes.
    ``at_least`` and ``at_most`` are the limits for its result. Those two and ``value``
    are text, so that a number keeps the digits it was written with.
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
    test: str | None = None
    within_minutes: int | None = None
    unit: str | None = None
    at_least: str | None = None
    at_most: str | None = None
    value: str | None = None

    def __post_init__(self) -> None:
        offset = self.at.utcoffset()
        if offset is None:
            raise ValueError("the time of an event needs a time zone")
        # Keep the offset and drop the zone's rules. Python compares two times in the
        # same zone by the clock on the wall, which runs twice through one hour a year.
        object.__setattr__(self, "at", self.at.replace(tzinfo=timezone(offset), fold=0))
        for name in ("sample_id", "by", "to", "place", "seal", "note", "test", "unit"):
            value = getattr(self, name)
            if value is not None and (not value or value != value.strip()):
                raise ValueError(f"{name} is blank or has spaces around it: {value!r}")
        if self.within_minutes is not None and not 0 < self.within_minutes <= _TEN_YEARS:
            raise ValueError("a holding time is between 1 minute and 10 years")
        low = None if self.at_least is None else number(self.at_least)
        high = None if self.at_most is None else number(self.at_most)
        if low is not None and high is not None and low > high:
            raise ValueError(f"no result can be over {low} and under {high}")
        if (low is not None or high is not None) and self.unit is None:
            raise ValueError("a limit needs a unit")
        if self.value is not None:
            reported(self.value)
        optional = ("to", "place", "seal", "note", *_LATER_KINDS)
        given = {name for name in optional if getattr(self, name)}
        if self.damaged:
            given.add("damaged")
        required = _REQUIRED[self.action]
        if missing := required - given:
            raise ValueError(f"{self.action} needs: {', '.join(sorted(missing))}")
        allowed = required | _OPTIONAL.get(self.action, frozenset()) | {"note"}
        if extra := given - allowed:
            raise ValueError(f"{self.action} does not take: {', '.join(sorted(extra))}")

    def as_dict(self) -> dict[str, Any]:
        """The event in plain JSON types. The log's hashes are made from this.

        The fields that came later are left out when empty, so that entries from
        before they existed keep their hashes.
        """
        data: dict[str, Any] = {
            "sample_id": self.sample_id,
            "action": self.action.value,
            "at": self.at.isoformat(),
            "by": self.by,
            "to": self.to,
            "place": self.place,
            "seal": self.seal,
            "damaged": self.damaged,
            "note": self.note,
        }
        later = {name: getattr(self, name) for name in _LATER_KINDS}
        return data | {name: value for name, value in later.items() if value is not None}

    @classmethod
    def from_dict(cls, data: Any) -> Event:
        """Read back what ``as_dict`` wrote. Anything else raises ``ValueError``."""
        if not isinstance(data, dict) or data.keys() - _LATER_KINDS.keys() != _KINDS.keys():
            raise ValueError("an event has the wrong fields")
        for name, kind in (_KINDS | _LATER_KINDS).items():
            # type() and not isinstance(), because True would pass for a whole number.
            if name in data and type(data[name]) not in kind:
                raise ValueError(f"{name} holds the wrong kind of value: {data[name]!r}")
        return cls(
            **{**data, "action": Action(data["action"]), "at": datetime.fromisoformat(data["at"])}
        )


_TEXT, _TEXT_OR_NONE = (str,), (str, type(None))
_KINDS: dict[str, tuple[type, ...]] = {
    "sample_id": _TEXT,
    "action": _TEXT,
    "at": _TEXT,
    "by": _TEXT,
    "to": _TEXT_OR_NONE,
    "place": _TEXT_OR_NONE,
    "seal": _TEXT_OR_NONE,
    "damaged": (bool,),
    "note": _TEXT_OR_NONE,
}
_LATER_KINDS: dict[str, tuple[type, ...]] = {
    "test": _TEXT,
    "within_minutes": (int,),
    "unit": _TEXT,
    "at_least": _TEXT,
    "at_most": _TEXT,
    "value": _TEXT,
}
