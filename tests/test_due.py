import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custody import (
    Action,
    Custody,
    CustodyError,
    Event,
    FindingKind,
    Status,
    Urgency,
    replay,
    waiting,
)
from custody.rules import describe_length

START = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
DAY = 24 * 60


def step(hour: float, action: Action, by: str = "asha", **fields: Any) -> Event:
    at = START + timedelta(hours=hour)
    return Event(**{"sample_id": "S-1", "action": action, "at": at, "by": by, **fields})


COLLECTED = step(0, Action.COLLECTED, place="Tank 4", seal="A1")
OPENED = step(20, Action.OPENED, note="testing")


def ask(hour: float, test: str = "sulphur", within: int | None = DAY, by: str = "mira") -> Event:
    return step(hour, Action.REQUESTED, by, test=test, within_minutes=within)


def did(hour: float, test: str = "sulphur", by: str = "asha") -> Event:
    return step(hour, Action.TESTED, by, test=test)


def test_the_clock_starts_at_collection_and_not_at_the_request() -> None:
    state = replay([COLLECTED, ask(10)])
    assert state.requests[0].due == START + timedelta(days=1)


def test_a_test_done_exactly_at_the_limit_is_in_time() -> None:
    state = replay([COLLECTED, ask(1), OPENED, did(24)])
    assert state.findings == ()
    assert state.requests[0].tested_at == START + timedelta(hours=24)


def test_a_late_test_is_recorded_with_a_finding() -> None:
    state = replay([COLLECTED, ask(1), OPENED, did(25.5)])
    assert [f.kind for f in state.findings] == [FindingKind.TOO_OLD]
    assert state.findings[0].detail == "sulphur was tested 1 h 30 min after its limit"


def test_a_test_without_a_limit_is_never_late() -> None:
    state = replay([COLLECTED, ask(1, within=None), OPENED, did(9000)])
    assert state.findings == ()


def test_a_request_can_arrive_on_the_way_and_out_of_order() -> None:
    history = [
        COLLECTED,
        step(1, Action.RELEASED, to="ben"),
        ask(6),
        # Taken in before the request was written down, but recorded after it.
        step(5, Action.RECEIVED, "ben", seal="A1"),
    ]
    state = replay(history)
    assert (state.status, state.holder) == (Status.HELD, "ben")
    assert state.updated_at == START + timedelta(hours=5)


def test_a_repeat_test_can_be_asked_for_once_the_first_is_done() -> None:
    state = replay([COLLECTED, ask(1), OPENED, did(21), ask(22), did(30)])
    assert [r.tested_at is not None for r in state.requests] == [True, True]
    assert len(state.findings) == 1  # the sample didn't get any younger


@pytest.mark.parametrize(
    ("history", "message"),
    [
        ([ask(1)], "the first event must be collected"),
        ([COLLECTED, ask(-1)], "collected after that time"),
        ([COLLECTED, ask(1), ask(2)], "sulphur is already waiting"),
        ([COLLECTED, ask(1), did(2)], "still closed with seal A1"),
        ([COLLECTED, OPENED, did(21)], "nobody has asked for sulphur"),
        ([COLLECTED, ask(1), OPENED, did(21), did(22)], "nobody has asked for sulphur"),
        ([COLLECTED, ask(1), OPENED, did(21, by="mira")], "mira doesn't hold the sample"),
        ([COLLECTED, step(1, Action.DISPOSED, note="spilled"), ask(2)], "disposed of"),
    ],
)
def test_a_step_that_leaves_a_gap_is_refused(history: list[Event], message: str) -> None:
    with pytest.raises(CustodyError, match=re.escape(message)):
        replay(history)


@pytest.mark.parametrize("minutes", [-5, 0, 10**12])
def test_a_holding_time_has_to_make_sense(minutes: int) -> None:
    with pytest.raises(ValueError, match="between 1 minute and 10 years"):
        ask(1, within=minutes)


def sample(name: str, *later: Event) -> Custody:
    events = [COLLECTED, *later]
    return replay([Event(**{**fields(e), "sample_id": name}) for e in events])


def fields(event: Event) -> dict[str, Any]:
    return {name: getattr(event, name) for name in Event.__dataclass_fields__}


@pytest.mark.parametrize(
    ("hour", "urgency"),
    [
        (17.9, Urgency.WAITING),
        (18, Urgency.SOON),
        (24, Urgency.SOON),
        (24.1, Urgency.LATE),
    ],
)
def test_a_test_is_due_soon_in_the_last_quarter(hour: float, urgency: Urgency) -> None:
    found = waiting([sample("S-1", ask(1))], START + timedelta(hours=hour))
    assert [w.urgency for w in found] == [urgency]


def test_the_list_puts_the_most_urgent_first_and_leaves_out_what_is_over() -> None:
    samples = [
        sample("S-1", ask(1, "ash", None), ask(1, "water", 28 * DAY)),
        sample("S-2", ask(1, "sulphur", DAY), ask(1, "density", 2 * DAY)),
        sample("S-3", ask(1), OPENED, did(21)),
        sample("S-4", ask(1), step(2, Action.DISPOSED, note="spilled")),
    ]
    found = waiting(samples, START + timedelta(hours=30))
    assert [(w.sample.sample_id, w.test, w.urgency) for w in found] == [
        ("S-2", "sulphur", Urgency.LATE),
        ("S-2", "density", Urgency.WAITING),
        ("S-1", "water", Urgency.WAITING),
        ("S-1", "ash", Urgency.WAITING),
    ]


@pytest.mark.parametrize(
    ("minutes", "text"),
    [
        (0.5, "less than 1 min"),
        (45, "45 min"),
        (60, "1 h"),
        (90, "1 h 30 min"),
        (DAY, "1 d"),
        (DAY + 5, "1 d"),
        (2 * DAY + 4 * 60 + 9, "2 d 4 h"),
    ],
)
def test_lengths_of_time_read_well(minutes: float, text: str) -> None:
    assert describe_length(timedelta(minutes=minutes)) == text
