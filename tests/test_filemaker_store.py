import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from custody import Action, CustodyError, Event, FindingKind, LogError, StoreError
from custody.filemaker import FileMaker
from custody.filemaker_store import FileMakerStore
from fake_filemaker import ACCOUNT, FakeFileMaker

FIRST = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def step(hour: int, action: Action, by: str, sample_id: str = "S-1", **fields: Any) -> Event:
    at = FIRST + timedelta(hours=hour)
    return Event(sample_id=sample_id, action=action, at=at, by=by, **fields)


COLLECTED = step(0, Action.COLLECTED, "asha", place="Réservoir 4", seal="A1")
RELEASED = step(1, Action.RELEASED, "asha", to="ben")
RECEIVED = step(3, Action.RECEIVED, "ben", seal="B7")
STORED = step(4, Action.STORED, "ben", place="Fridge 2")


@pytest.fixture
def client(server: FakeFileMaker) -> Iterator[FileMaker]:
    with FileMaker(server.url, "Lab Custody", *ACCOUNT, timeout=5) as client:
        yield client


@pytest.fixture
def store(client: FileMaker) -> FileMakerStore:
    store = FileMakerStore(client)
    for event in (COLLECTED, RELEASED):
        store.record(event)
    return store


def rows(server: FakeFileMaker) -> list[dict[str, Any]]:
    return server.records["Entries"]


def test_an_empty_table_is_an_empty_log(client: FileMaker) -> None:
    assert FileMakerStore(client).load().entries == ()


def test_what_was_recorded_is_read_back(store: FileMakerStore) -> None:
    done = store.record(RECEIVED)
    assert [f.kind for f in done.findings] == [FindingKind.SEAL_MISMATCH]
    log = store.load()
    assert [entry.event for entry in log.entries] == [COLLECTED, RELEASED, RECEIVED]
    assert log.head == done.entry.hash


def test_a_refused_event_is_not_sent(server: FakeFileMaker, store: FileMakerStore) -> None:
    with pytest.raises(CustodyError, match="on its way to ben"):
        store.record(STORED)
    assert len(rows(server)) == 2


def test_the_order_comes_from_the_numbers_and_not_from_the_table(
    server: FakeFileMaker, store: FileMakerStore
) -> None:
    rows(server).reverse()
    assert [entry.number for entry in store.load().entries] == [1, 2]


def test_people_recording_at_once_do_not_split_the_chain(
    server: FakeFileMaker, store: FileMakerStore
) -> None:
    def collect(n: int) -> int:
        event = step(0, Action.COLLECTED, "asha", f"T-{n}", place="Tank", seal=f"T{n}")
        with FileMaker(server.url, "Lab Custody", *ACCOUNT) as client:
            return FileMakerStore(client, tries=50).record(event).entry.number

    with ThreadPoolExecutor(5) as pool:
        numbers = list(pool.map(collect, range(10)))
    assert sorted(numbers) == list(range(3, 13))
    assert len(store.load().entries) == 12


def test_the_loser_of_a_race_is_checked_against_the_new_log(
    server: FakeFileMaker, client: FileMaker, store: FileMakerStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Somebody else takes the sample in between our look at the log and our entry.
    create = client.create

    def too_late(layout: str, fields: Any) -> str:
        monkeypatch.undo()
        with FileMaker(server.url, "Lab Custody", *ACCOUNT) as other:
            FileMakerStore(other).record(RECEIVED)
        return create(layout, fields)

    monkeypatch.setattr(client, "create", too_late)
    with pytest.raises(CustodyError, match="ben hasn't released the sample"):
        store.record(step(3, Action.RECEIVED, "chen", seal="A1"))
    assert len(rows(server)) == 3


@pytest.mark.parametrize("broken", ["save, hang up", "hang up, don't save"])
def test_a_dropped_connection_adds_the_entry_exactly_once(
    server: FakeFileMaker, store: FileMakerStore, broken: str
) -> None:
    server.break_next = broken
    done = store.record(RECEIVED)
    assert done.entry.number == 3
    assert [f.kind for f in done.findings] == [FindingKind.SEAL_MISMATCH]
    assert [row["number"] for row in rows(server)] == [1, 2, 3]
    assert store.load().head == done.entry.hash


def test_when_the_server_stays_away_the_message_says_that_it_may_be_there(
    server: FakeFileMaker, client: FileMaker, store: FileMakerStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = client.create

    def then_down(layout: str, fields: Any) -> str:
        server.break_next = "save, hang up"
        try:
            return create(layout, fields)
        finally:
            server.break_next = "hang up"

    monkeypatch.setattr(client, "create", then_down)
    with pytest.raises(StoreError, match="entry 3 may or may not be in the log"):
        store.record(RECEIVED)


def test_a_line_that_keeps_dropping_ends_with_the_same_warning(
    server: FakeFileMaker, client: FileMaker, store: FileMakerStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = client.create

    def dropped(layout: str, fields: Any) -> str:
        server.break_next = "hang up, don't save"
        return create(layout, fields)

    monkeypatch.setattr(client, "create", dropped)
    with pytest.raises(StoreError, match="may or may not be in the log"):
        FileMakerStore(client, tries=2).record(RECEIVED)


def test_giving_up_after_losing_every_race(
    client: FileMaker, store: FileMakerStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = {"number": 1, "previous": "", "hash": "", "event": ""}
    create = client.create
    monkeypatch.setattr(client, "create", lambda layout, _: create(layout, taken))
    with pytest.raises(StoreError, match="others kept adding"):
        FileMakerStore(client, tries=3).record(RECEIVED)


def test_an_edit_made_in_filemaker_shows(server: FakeFileMaker, store: FileMakerStore) -> None:
    rows(server)[0]["event"] = json.dumps({**COLLECTED.as_dict(), "by": "chen"})
    with pytest.raises(LogError, match="entry 1: its contents"):
        store.load()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"event": "gone"}, "entry 2: it can't be read"),
        ({"number": ""}, "entry 1: '' is not an entry number"),
        ({"number": 7}, "entry 2: found number 7"),
    ],
)
def test_a_record_that_makes_no_sense_is_named(
    server: FakeFileMaker, store: FileMakerStore, change: dict[str, Any], message: str
) -> None:
    rows(server)[1].update(change)
    with pytest.raises(LogError, match=message):
        store.load()


def test_a_field_that_is_not_on_the_layout_is_named(
    server: FakeFileMaker, store: FileMakerStore
) -> None:
    for row in rows(server):
        del row["hash"]
    with pytest.raises(StoreError, match="no field called hash"):
        store.load()


def test_filemaker_errors_come_out_as_store_errors(client: FileMaker) -> None:
    with pytest.raises(StoreError, match="can't read the log: FileMaker error 105"):
        FileMakerStore(client, "Nope").load()


def test_a_server_that_is_down_from_the_start_leaves_no_doubt(
    server: FakeFileMaker, store: FileMakerStore
) -> None:
    server.break_next = "hang up"
    with pytest.raises(StoreError, match="can't read the log: no answer"):
        store.record(RECEIVED)


def test_an_error_while_adding_is_passed_on(
    client: FileMaker, store: FileMakerStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    create = client.create
    monkeypatch.setattr(client, "create", lambda _, fields: create("Nope", fields))
    with pytest.raises(StoreError, match="can't add to the log: FileMaker error 105"):
        store.record(RECEIVED)
