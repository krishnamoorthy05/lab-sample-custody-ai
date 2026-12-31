import json
import sqlite3
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from custody import Action, CustodyError, Event, FindingKind, LogError, Store, StoreError

FIRST = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def step(hour: int, action: Action, by: str, sample_id: str = "S-1", **fields: Any) -> Event:
    at = FIRST + timedelta(hours=hour)
    return Event(sample_id=sample_id, action=action, at=at, by=by, **fields)


COLLECTED = step(0, Action.COLLECTED, "asha", place="Réservoir 4", seal="A1")
RELEASED = step(1, Action.RELEASED, "asha", to="ben")
RECEIVED = step(3, Action.RECEIVED, "ben", seal="B7", damaged=True, note="lid cracked")

REQUESTED = step(2, Action.REQUESTED, "mira", test="sulphur", within_minutes=60)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    # Characters that mean something in a URI. Windows doesn't allow "?" in a file name.
    name = "lab #1 50%41.db" if sys.platform == "win32" else "lab #1? 50%41.db"
    store = Store.create(tmp_path / name)
    for event in (COLLECTED, RELEASED, RECEIVED):
        store.record(event)
    yield store


def edit(store: Store, sql: str, *values: object) -> None:
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(sql, values)


def test_what_was_recorded_is_read_back(store: Store) -> None:
    log = Store(store.path).load()
    assert [entry.event for entry in log.entries] == [COLLECTED, RELEASED, RECEIVED]
    assert log.sample("S-1").holder == "ben"


def test_the_time_zone_of_an_event_is_kept(store: Store) -> None:
    kolkata = timezone(timedelta(hours=5, minutes=30))
    at = datetime(2026, 6, 2, 9, 0, tzinfo=kolkata)
    store.record(step(0, Action.COLLECTED, "asha", "S-2", place="Tank 5", seal="C1"))
    store.record(Event(sample_id="S-2", action=Action.STORED, at=at, by="asha", place="Van"))
    assert store.load().entries[-1].event.at.isoformat() == "2026-06-02T09:00:00+05:30"


def test_only_new_findings_come_back_with_an_event(store: Store) -> None:
    done = store.record(step(4, Action.STORED, "ben", place="Fridge 2"))
    assert done.entry.number == 4
    assert done.findings == ()
    assert [f.kind for f in done.sample.findings] == [
        FindingKind.SEAL_MISMATCH,
        FindingKind.DAMAGED,
    ]


def test_a_refused_event_leaves_the_file_as_it_was(store: Store) -> None:
    head = store.load().head
    with pytest.raises(CustodyError):
        store.record(step(5, Action.STORED, "asha", place="Van"))
    assert store.load().head == head


def test_people_writing_at_once_do_not_split_the_chain(store: Store) -> None:
    events = [
        step(0, Action.COLLECTED, "asha", f"T-{n}", place="Tank", seal=f"T{n}") for n in range(24)
    ]
    with ThreadPoolExecutor(8) as pool:
        numbers = [
            done.entry.number for done in pool.map(Store(store.path, wait=30).record, events)
        ]
    assert sorted(numbers) == list(range(4, 28))
    assert len(store.load().entries) == 27


def test_a_writer_that_waits_too_long_is_told(store: Store) -> None:
    with closing(sqlite3.connect(store.path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(StoreError, match="locked"):
            Store(store.path, wait=0).record(step(4, Action.STORED, "ben", place="Fridge 2"))


def test_an_edit_made_straight_in_the_file_shows(store: Store) -> None:
    hidden = {**RECEIVED.as_dict(), "seal": "A1"}
    edit(store, "UPDATE entries SET event = ? WHERE number = 3", json.dumps(hidden))
    with pytest.raises(LogError, match="entry 3: its contents"):
        store.load()
    with pytest.raises(LogError):  # and nothing more is added on top of it
        store.record(step(4, Action.STORED, "ben", place="Fridge 2"))


def test_a_row_deleted_from_the_file_shows(store: Store) -> None:
    edit(store, "DELETE FROM entries WHERE number = 2")
    with pytest.raises(LogError, match="entry 2"):
        store.load()


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        "{}",
        json.dumps({**RELEASED.as_dict(), "by": 5}),
        json.dumps({**RELEASED.as_dict(), "damaged": 0}),
        json.dumps({**RELEASED.as_dict(), "action": "lost"}),
        json.dumps({**RELEASED.as_dict(), "at": "yesterday"}),
        json.dumps({**RELEASED.as_dict(), "extra": None}),
        json.dumps({**RELEASED.as_dict(), "test": None}),
        json.dumps({**REQUESTED.as_dict(), "within_minutes": True}),
    ],
)
def test_a_row_that_makes_no_sense_is_named(store: Store, text: str) -> None:
    edit(store, "UPDATE entries SET event = ? WHERE number = 2", text)
    with pytest.raises(LogError, match="entry 2: it can't be read"):
        store.load()


def test_a_mistyped_name_does_not_start_a_new_log(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="no log at"):
        Store(tmp_path / "labb.db").record(COLLECTED)
    assert list(tmp_path.iterdir()) == []


def test_an_existing_file_is_never_overwritten(store: Store) -> None:
    with pytest.raises(StoreError, match="already exists"):
        Store.create(store.path)
    assert len(store.load().entries) == 3


def test_a_log_can_not_be_created_in_a_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="can't create"):
        Store.create(tmp_path / "missing" / "lab.db")


def test_other_files_are_not_taken_for_a_log(tmp_path: Path) -> None:
    text = tmp_path / "notes.txt"
    text.write_text("these are only notes, and long enough to have a header" * 20)
    with pytest.raises(StoreError, match="can't use"):
        Store(text).load()
    other = tmp_path / "other.db"
    with closing(sqlite3.connect(other)) as db, db:
        db.execute("CREATE TABLE entries (number INTEGER)")
    with pytest.raises(StoreError, match="not a custody log"):
        Store(other).load()


def test_a_log_from_a_newer_version_is_refused(store: Store) -> None:
    edit(store, "PRAGMA user_version = 4")
    with pytest.raises(StoreError, match="log version 4"):
        store.load()


@pytest.mark.parametrize("old", [1, 2])
def test_an_older_log_opens_and_is_marked_when_something_is_added(store: Store, old: int) -> None:
    def version() -> int:
        with closing(sqlite3.connect(store.path)) as db:
            return int(db.execute("PRAGMA user_version").fetchone()[0])

    edit(store, f"PRAGMA user_version = {old}")
    assert len(store.load().entries) == 3
    assert version() == old
    store.record(REQUESTED)
    assert version() == 3
    assert store.load().entries[-1].event == REQUESTED
