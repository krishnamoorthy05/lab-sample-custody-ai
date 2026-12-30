import re
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from custody import Action, Custody, CustodyError, Event, FindingKind, Status, replay

START = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def step(hour: float, action: Action, by: str, **fields: Any) -> Event:
    at = START + timedelta(hours=hour)
    return Event(**{"sample_id": "S-1", "action": action, "at": at, "by": by, **fields})


COLLECTED = step(0, Action.COLLECTED, "asha", place="Tank 4", seal="A1")
RELEASED = step(1, Action.RELEASED, "asha", to="ben")
RECEIVED = step(3, Action.RECEIVED, "ben", place="Lab desk", seal="A1")


def test_a_clean_history_from_collection_to_disposal() -> None:
    history = [
        COLLECTED,
        RELEASED,
        RECEIVED,
        step(4, Action.STORED, "ben", place="Fridge 2"),
        step(20, Action.OPENED, "ben", note="sulphur test"),
        step(21, Action.SEALED, "ben", seal="A2"),
        step(500, Action.DISPOSED, "ben", note="kept 20 days, client agreed"),
    ]
    end = replay(history)
    assert end.status is Status.DISPOSED
    assert end.holder is None
    assert end.seals_used == {"A1", "A2"}
    assert end.findings == ()


def test_nobody_holds_a_sample_on_its_way() -> None:
    state = replay([COLLECTED, RELEASED])
    assert (state.status, state.holder, state.expected_receiver, state.place) == (
        Status.IN_TRANSIT,
        None,
        "ben",
        None,
    )


def test_an_earlier_state_is_left_as_it_was() -> None:
    before = Custody.begin(COLLECTED)
    before.apply(RELEASED)
    assert before.holder == "asha"


@pytest.mark.parametrize(
    ("receipt", "kind", "detail"),
    [
        ({"seal": "B7"}, FindingKind.SEAL_MISMATCH, "expected seal A1, found B7"),
        ({}, FindingKind.SEAL_MISSING, "seal A1 was not on the container"),
        ({"seal": "A1", "damaged": True, "note": "lid cracked"}, FindingKind.DAMAGED, "lid"),
        ({"seal": "A1", "by": "chen"}, FindingKind.WRONG_RECEIVER, "to ben, received by chen"),
    ],
)
def test_a_bad_receipt_is_recorded_with_a_finding(
    receipt: dict[str, Any], kind: FindingKind, detail: str
) -> None:
    event = step(3, Action.RECEIVED, **{"by": "ben", **receipt})
    state = replay([COLLECTED, RELEASED, event])
    assert state.status is Status.HELD
    assert state.holder == event.by
    assert [f.kind for f in state.findings] == [kind]
    assert detail in state.findings[0].detail


def test_findings_stay_after_later_events() -> None:
    history = [
        COLLECTED,
        RELEASED,
        step(3, Action.RECEIVED, "chen", damaged=True),
        step(4, Action.STORED, "chen", place="Fridge 2"),
    ]
    assert [f.kind for f in replay(history).findings] == [
        FindingKind.WRONG_RECEIVER,
        FindingKind.SEAL_MISSING,
        FindingKind.DAMAGED,
    ]


@pytest.mark.parametrize(
    ("history", "message"),
    [
        ([], "no events"),
        ([RELEASED], "event 1 (released): the first event must be collected"),
        ([COLLECTED, COLLECTED], "event 2 (collected): the sample was already collected"),
        ([COLLECTED, RECEIVED], "asha hasn't released"),
        ([COLLECTED, step(1, Action.RELEASED, "ben", to="chen")], "ben doesn't hold"),
        ([COLLECTED, step(1, Action.RELEASED, "asha", to="asha")], "already holds"),
        ([COLLECTED, RELEASED, step(2, Action.STORED, "ben", place="Van")], "receipt first"),
        ([COLLECTED, step(-1, Action.STORED, "asha", place="Van")], "earlier than the last"),
        ([COLLECTED, step(1, Action.SEALED, "asha", seal="A2")], "already carries seal A1"),
        (
            [COLLECTED, step(1, Action.OPENED, "asha", note="x"), RELEASED],
            "seal the container before",
        ),
        (
            [COLLECTED, *[step(1, Action.OPENED, "asha", note="x")] * 2],
            "already open",
        ),
        (
            [
                COLLECTED,
                step(1, Action.OPENED, "asha", note="x"),
                step(2, Action.SEALED, "asha", seal="A1"),
            ],
            "seal A1 was used",
        ),
        (
            [COLLECTED, step(1, Action.DISPOSED, "asha", note="spilled"), RELEASED],
            "disposed of",
        ),
        ([COLLECTED, step(1, Action.STORED, "asha", place="Van", sample_id="S-2")], "S-2, not S-1"),
    ],
)
def test_a_step_that_leaves_a_gap_is_refused(history: list[Event], message: str) -> None:
    with pytest.raises(CustodyError, match=re.escape(message)):
        replay(history)


def test_order_is_judged_on_real_time_across_time_zones() -> None:
    kolkata = timezone(timedelta(hours=5, minutes=30))
    # 14:35 in Kolkata is 09:05 UTC, five minutes after collection.
    later = step(
        0, Action.STORED, "asha", place="Van", at=datetime(2026, 6, 1, 14, 35, tzinfo=kolkata)
    )
    assert replay([COLLECTED, later]).place == "Van"


def test_the_hour_that_a_clock_change_repeats_is_kept_in_order() -> None:
    class Berlin(tzinfo):  # stands in for a real zone, which Windows may not have installed
        def utcoffset(self, at: datetime | None) -> timedelta:
            assert at is not None
            return timedelta(hours=1 if at.fold else 2)

        def dst(self, at: datetime | None) -> timedelta:
            return timedelta(0)

        def tzname(self, at: datetime | None) -> str:
            return "Berlin"

    # On 25 October 2026 the clock goes from 03:00 back to 02:00.
    berlin = Berlin()
    first = datetime(2026, 10, 25, 2, 50, tzinfo=berlin)
    second = datetime(2026, 10, 25, 2, 10, tzinfo=berlin, fold=1)  # 20 minutes later
    history = [
        step(0, Action.COLLECTED, "asha", place="Tank 4", seal="A1", at=first),
        step(0, Action.STORED, "asha", place="Van", at=second),
    ]
    assert replay(history).updated_at.isoformat() == "2026-10-25T02:10:00+01:00"
    with pytest.raises(CustodyError, match="earlier than the last"):
        replay(
            [history[0], step(0, Action.STORED, "asha", place="Van", at=first.replace(minute=40))]
        )
