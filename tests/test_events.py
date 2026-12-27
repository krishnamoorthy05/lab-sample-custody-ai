from datetime import UTC, datetime
from typing import Any

import pytest

from custody import Action, Event

AT = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def make(action: Action, **fields: Any) -> Event:
    return Event(**{"sample_id": "S-1", "action": action, "at": AT, "by": "asha", **fields})


def test_a_time_without_a_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="time zone"):
        make(Action.STORED, place="Fridge 2", at=datetime(2026, 6, 1, 9, 0))


@pytest.mark.parametrize(
    ("action", "fields", "missing"),
    [
        (Action.COLLECTED, {"place": "Tank 4"}, "seal"),
        (Action.COLLECTED, {}, "place, seal"),
        (Action.RELEASED, {}, "to"),
        (Action.STORED, {}, "place"),
        (Action.OPENED, {}, "note"),
        (Action.SEALED, {}, "seal"),
        (Action.DISPOSED, {}, "note"),
    ],
)
def test_missing_details_are_named(action: Action, fields: dict[str, str], missing: str) -> None:
    with pytest.raises(ValueError, match=f"needs: {missing}$"):
        make(action, **fields)


def test_details_that_do_not_belong_are_refused() -> None:
    with pytest.raises(ValueError, match="does not take: damaged, seal"):
        make(Action.STORED, place="Fridge 2", seal="A1", damaged=True)


@pytest.mark.parametrize("value", ["", " ", "asha "])
def test_blank_or_padded_names_are_refused(value: str) -> None:
    with pytest.raises(ValueError, match="by is blank"):
        make(Action.STORED, place="Fridge 2", by=value)


def test_a_container_can_be_received_without_a_seal() -> None:
    assert make(Action.RECEIVED).seal is None
