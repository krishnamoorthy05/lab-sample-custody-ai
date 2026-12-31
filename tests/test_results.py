import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custody import Action, CustodyError, Event, FindingKind, Status, Verdict, replay
from custody.results import describe_limits, judge

START = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
UNIT = "mass %"


def step(hour: float, action: Action, by: str = "asha", **fields: Any) -> Event:
    at = START + timedelta(hours=hour)
    return Event(**{"sample_id": "S-1", "action": action, "at": at, "by": by, **fields})


def after_a_test(**limits: str) -> list[Event]:
    """A sulphur test that was asked for with these limits, and done."""
    unit = {"unit": UNIT} if limits else {}
    return [
        step(0, Action.COLLECTED, place="Tank 4", seal="A1"),
        step(1, Action.REQUESTED, "mira", test="sulphur", **unit, **limits),
        step(2, Action.OPENED, note="testing"),
        step(3, Action.TESTED, test="sulphur"),
    ]


def result(hour: float, value: str, **fields: Any) -> Event:
    return step(
        hour, Action.REPORTED, **{"test": "sulphur", "value": value, "unit": UNIT, **fields}
    )


@pytest.mark.parametrize(
    ("value", "at_least", "at_most", "verdict"),
    [
        ("0.50", None, "0.50", Verdict.WITHIN),
        ("0.51", None, "0.50", Verdict.OUTSIDE),
        ("0.5000000000001", None, "0.5", Verdict.OUTSIDE),
        ("-5", "-6", "-4", Verdict.WITHIN),
        ("-7", "-6", None, Verdict.OUTSIDE),
        ("60", "60", None, Verdict.WITHIN),
        ("59.9", "60", None, Verdict.OUTSIDE),
        ("3", None, None, Verdict.NO_LIMITS),
        # Too small to measure
        ("<0.01", None, "0.50", Verdict.WITHIN),
        ("<0.50", None, "0.50", Verdict.WITHIN),
        ("<1", None, "0.50", Verdict.UNCLEAR),
        ("<5", "10", None, Verdict.OUTSIDE),
        ("<10", "10", None, Verdict.OUTSIDE),
        ("<20", "10", None, Verdict.UNCLEAR),
        # Too large to measure
        (">100", "60", None, Verdict.WITHIN),
        (">60", "60", None, Verdict.WITHIN),
        (">50", "60", None, Verdict.UNCLEAR),
        (">100", None, "100", Verdict.OUTSIDE),
        (">50", None, "100", Verdict.UNCLEAR),
        # One side is clear and the other isn't
        ("<20", "10", "30", Verdict.UNCLEAR),
        (">40", "10", "30", Verdict.OUTSIDE),
    ],
)
def test_a_value_is_judged_by_its_limits(
    value: str, at_least: str | None, at_most: str | None, verdict: Verdict
) -> None:
    assert judge(value, at_least, at_most) is verdict


def test_a_good_result_is_kept_as_it_was_written() -> None:
    state = replay([*after_a_test(at_most="0.50"), result(4, "0.470")])
    kept = state.requests[0].result
    assert kept is not None
    assert (kept.value, kept.unit, kept.verdict) == ("0.470", UNIT, Verdict.WITHIN)
    assert state.findings == ()


@pytest.mark.parametrize(
    ("value", "kind", "detail"),
    [
        (
            "0.62",
            FindingKind.OUTSIDE_LIMITS,
            "sulphur is 0.62 mass %, and the limit is at most 0.50",
        ),
        ("<1", FindingKind.UNCLEAR, "sulphur is <1 mass %, and the limit is at most 0.50"),
    ],
)
def test_a_result_that_does_not_pass_is_flagged(value: str, kind: FindingKind, detail: str) -> None:
    state = replay([*after_a_test(at_most="0.50"), result(4, value)])
    assert [(f.kind, f.detail) for f in state.findings] == [(kind, f"{detail} mass %")]


def test_a_correction_needs_a_reason_and_leaves_both_values_on_record() -> None:
    history = [*after_a_test(at_most="0.50"), result(4, "0.62")]
    with pytest.raises(CustodyError, match="add a note to correct it"):
        replay([*history, result(5, "0.26")])
    state = replay([*history, result(5, "0.26", note="digits swapped")])
    kept = state.requests[0].result
    assert kept is not None and kept.verdict is Verdict.WITHIN
    assert [f.kind for f in state.findings] == [
        FindingKind.OUTSIDE_LIMITS,
        FindingKind.RESULT_CHANGED,
    ]
    assert state.findings[1].detail == ("sulphur was 0.62 mass %, now 0.26 mass % (digits swapped)")


def test_a_result_can_come_after_the_sample_is_gone() -> None:
    history = [
        *after_a_test(),
        step(4, Action.DISPOSED, note="used up"),
        result(9, "0.4", by="ben"),
    ]
    state = replay(history)
    assert state.status is Status.DISPOSED
    assert state.requests[0].result is not None


def test_a_result_does_not_hold_up_steps_that_happened_before_it() -> None:
    state = replay([*after_a_test(), result(9, "0.4"), step(5, Action.SEALED, seal="A2")])
    assert state.seal == "A2"


def test_results_go_to_repeat_tests_in_order() -> None:
    history = [
        *after_a_test(),
        step(4, Action.REQUESTED, "mira", test="sulphur"),
        step(5, Action.TESTED, test="sulphur"),
        result(6, "0.1"),
        result(7, "0.2"),
        result(8, "0.3", note="corrects the second"),
    ]
    results = [request.result for request in replay(history).requests]
    assert [r and r.value for r in results] == ["0.1", "0.3"]


@pytest.mark.parametrize(
    ("event", "message"),
    [
        (result(4, "0.4", test="ash"), "ash was not done on this sample"),
        (result(2.5, "0.4"), "earlier than the test"),
        (result(4, "0.4", unit="mg/kg"), "asked for in mass %, but the result has mg/kg"),
        (result(4, "0.4", unit=None), "asked for in mass %, but the result has no unit"),
    ],
)
def test_a_result_that_does_not_fit_is_refused(event: Event, message: str) -> None:
    with pytest.raises(CustodyError, match=re.escape(message)):
        replay([*after_a_test(at_most="0.50"), event])


def test_a_correction_can_not_be_earlier_than_what_it_corrects() -> None:
    with pytest.raises(CustodyError, match="earlier than the result that it corrects"):
        replay([*after_a_test(), result(5, "0.4"), result(4, "0.3", note="typo")])


def test_a_test_that_was_only_asked_for_has_no_result_to_report() -> None:
    with pytest.raises(CustodyError, match="was not done"):
        replay([*after_a_test()[:2], result(4, "0.4")])


@pytest.mark.parametrize("value", ["", "abc", "1e5", "1,5", ".5", "<<1", "< 1", "nan", "1\n", "٣"])
def test_a_value_must_be_a_plain_number(value: str) -> None:
    with pytest.raises(ValueError, match="not a plain number"):
        result(4, value)


@pytest.mark.parametrize(
    ("limits", "message"),
    [
        ({"at_least": "5", "at_most": "4", "unit": UNIT}, "no result can be over 5 and under 4"),
        ({"at_most": "4"}, "a limit needs a unit"),
        ({"at_most": "<4", "unit": UNIT}, "not a plain number"),
    ],
)
def test_limits_that_make_no_sense_are_refused(limits: dict[str, str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        step(1, Action.REQUESTED, test="sulphur", **limits)


def test_a_limit_of_zero_counts_as_a_limit() -> None:
    state = replay([*after_a_test(at_most="0"), result(4, "1")])
    assert [f.kind for f in state.findings] == [FindingKind.OUTSIDE_LIMITS]


def test_limits_read_well() -> None:
    assert describe_limits("1", "2", UNIT) == "1 to 2 mass %"
    assert describe_limits("1", None, UNIT) == "at least 1 mass %"
    assert describe_limits(None, None, UNIT) == ""


def test_a_result_survives_the_trip_through_json() -> None:
    event = result(4, "<0.010", note="below what we can measure")
    assert Event.from_dict(event.as_dict()) == event
