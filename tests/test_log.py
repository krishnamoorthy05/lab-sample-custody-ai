from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from custody import Action, CustodyError, Entry, Event, Log, LogError, Status, verify
from custody.log import START

FIRST = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def step(hour: int, action: Action, by: str, sample_id: str = "S-1", **fields: Any) -> Event:
    at = FIRST + timedelta(hours=hour)
    return Event(sample_id=sample_id, action=action, at=at, by=by, **fields)


EVENTS = [
    step(0, Action.COLLECTED, "asha", place="Tank 4", seal="A1"),
    step(1, Action.RELEASED, "asha", to="ben"),
    step(3, Action.RECEIVED, "ben", place="Lab desk", seal="B7"),
    step(4, Action.STORED, "ben", place="Fridge 2"),
]


def build(events: list[Event]) -> Log:
    log = Log()
    for event in events:
        log.append(event)
    return log


def test_a_log_adds_up_and_can_be_opened_again() -> None:
    log = build(EVENTS)
    again = Log(log.entries, seen=log.head)
    assert again.entries == log.entries
    assert again.head == log.head
    assert again.sample("S-1") == log.sample("S-1")
    assert again.sample("S-1").place == "Fridge 2"


def test_the_first_entry_starts_the_chain_and_the_next_follows_it() -> None:
    first, second, *_ = build(EVENTS).entries
    assert first.previous == START
    assert second.previous == first.hash


def test_an_empty_log_is_fine() -> None:
    assert Log().head == START
    verify([], seen=START)


def test_samples_share_one_log_and_keep_their_own_state() -> None:
    log = build(EVENTS[:2])
    log.append(step(0, Action.COLLECTED, "chen", "S-2", place="Tank 5", seal="C1"))
    assert log.sample("S-1").status is Status.IN_TRANSIT
    assert log.sample("S-2").holder == "chen"
    with pytest.raises(KeyError):
        log.sample("S-3")


def test_a_refused_event_leaves_the_log_as_it_was() -> None:
    log = build(EVENTS)
    head, state = log.head, log.sample("S-1")
    with pytest.raises(CustodyError, match="asha doesn't hold"):
        log.append(step(5, Action.STORED, "asha", place="Van"))
    assert (len(log.entries), log.head, log.sample("S-1")) == (4, head, state)


@pytest.mark.parametrize(
    "change",
    [
        {"sample_id": "S-9"},
        {"at": FIRST},
        {"by": "chen"},
        {"place": "Lab desk 2"},
        {"seal": "A1"},
        {"damaged": True},
        {"note": "seal was fine"},
        {"action": Action.COLLECTED},
    ],
)
def test_changing_any_detail_of_an_entry_shows(change: dict[str, Any]) -> None:
    entries = list(build(EVENTS).entries)
    entries[2] = replace(entries[2], event=replace(entries[2].event, **change))
    with pytest.raises(LogError, match="contents don't match") as caught:
        verify(entries)
    assert caught.value.number == 3


def test_changing_who_a_sample_was_released_to_shows() -> None:
    entries = list(build(EVENTS).entries)
    entries[1] = replace(entries[1], event=replace(entries[1].event, to="chen"))
    with pytest.raises(LogError, match="entry 2"):
        verify(entries)


def fix_own_hash(entries: list[Entry]) -> list[Entry]:
    changed = Entry.make(3, entries[2].previous, replace(entries[2].event, seal="A1"))
    return [*entries[:2], changed, entries[3]]


@pytest.mark.parametrize(
    ("tamper", "number"),
    [
        (lambda e: [e[0], *e[2:]], 2),
        (lambda e: e[1:], 1),
        (lambda e: [e[0], e[2], e[1], e[3]], 2),
        (lambda e: [*e[:2], e[1], *e[2:]], 3),
        (lambda e: [e[0], replace(e[2], number=2), replace(e[3], number=3)], 2),
        # The changed entry now agrees with itself, so the one after it gives it away.
        (fix_own_hash, 4),
    ],
    ids=["removed", "first removed", "swapped", "repeated", "renumbered", "rehashed"],
)
def test_moving_or_removing_entries_shows(
    tamper: Callable[[list[Entry]], list[Entry]], number: int
) -> None:
    with pytest.raises(LogError) as caught:
        verify(tamper(list(build(EVENTS).entries)))
    assert caught.value.number == number


def test_a_full_rewrite_only_shows_against_a_hash_kept_elsewhere() -> None:
    kept = build(EVENTS).head
    rewritten = build([*EVENTS[:2], replace(EVENTS[2], seal="A1"), EVENTS[3]])
    verify(rewritten.entries)  # the known limit of a chain on its own
    with pytest.raises(LogError, match="noted earlier") as caught:
        Log(rewritten.entries, seen=kept)
    assert caught.value.number is None


def test_a_cut_off_end_only_shows_against_a_hash_kept_elsewhere() -> None:
    log = build(EVENTS)
    verify(log.entries[:3])
    with pytest.raises(LogError, match="noted earlier"):
        verify(log.entries[:3], seen=log.head)


def test_a_hash_noted_earlier_still_matches_after_the_log_has_grown() -> None:
    log = build(EVENTS[:2])
    noted = log.head
    log.append(EVENTS[2])
    verify(log.entries, seen=noted)


def test_a_log_with_good_hashes_must_still_follow_the_custody_rules() -> None:
    entry = Entry.make(1, START, EVENTS[1])
    verify([entry])
    with pytest.raises(CustodyError, match="first event must be collected"):
        Log([entry])


def test_the_hash_does_not_change_between_versions() -> None:
    # If this fails, logs that people already keep would no longer verify.
    kolkata = timezone(timedelta(hours=5, minutes=30))
    event = Event(
        sample_id="S-1",
        action=Action.COLLECTED,
        at=datetime(2026, 6, 1, 14, 30, tzinfo=kolkata),
        by="asha",
        place="Réservoir 4",
        seal="A1",
    )
    assert (
        Entry.make(1, START, event).hash
        == "c615d4de0fe77345bcc7e4ab4c32904d70ab6cef1a156c04e0338324e8f6e486"
    )
