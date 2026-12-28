"""A log of events in which an old entry can't be changed without it showing.

Each entry carries a hash of its own contents and of the entry before it, so a
change anywhere breaks the chain from that point on.

The chain alone has a limit. Someone who can write to the whole log can rebuild
every hash after a change, or cut entries off the end, and it will still add up.
To catch that, keep a copy of ``Log.head`` somewhere they can't reach, such as a
printed report or an email, and pass it to ``verify`` as ``seen``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass

from custody.events import Event
from custody.rules import Custody

START = "0" * 64
"""Stands in for the previous hash of the first entry."""


class LogError(ValueError):
    """The log was changed. ``number`` is the first entry that doesn't add up.

    It is None when the entries agree with each other but not with a hash that
    was noted earlier, because then nothing shows where the change was made.
    """

    def __init__(self, number: int | None, reason: str) -> None:
        super().__init__(reason if number is None else f"entry {number}: {reason}")
        self.number = number


@dataclass(frozen=True, slots=True)
class Entry:
    number: int
    previous: str
    event: Event
    hash: str

    @classmethod
    def make(cls, number: int, previous: str, event: Event) -> Entry:
        return cls(number, previous, event, _digest(number, previous, event))


def _digest(number: int, previous: str, event: Event) -> str:
    # JSON with fixed key order and spacing gives the same bytes on every machine,
    # and its quoting keeps "ab" + "c" apart from "a" + "bc".
    contents = {
        "number": number,
        "previous": previous,
        "sample_id": event.sample_id,
        "action": event.action.value,
        "at": event.at.isoformat(),
        "by": event.by,
        "to": event.to,
        "place": event.place,
        "seal": event.seal,
        "damaged": event.damaged,
        "note": event.note,
    }
    text = json.dumps(contents, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def verify(entries: Iterable[Entry], *, seen: str | None = None) -> None:
    """Raise ``LogError`` at the first entry that was changed, moved or removed.

    ``seen`` is a head that was noted earlier. The log may have grown since then,
    so it only has to match the log as it stood after one of its entries.
    """
    previous = START
    found = seen is None or seen == START
    for number, entry in enumerate(entries, start=1):
        if entry.number != number:
            raise LogError(number, f"found number {entry.number} in its place")
        if entry.previous != previous:
            raise LogError(number, "it doesn't follow from the entry before it")
        if entry.hash != _digest(entry.number, entry.previous, entry.event):
            raise LogError(number, "its contents don't match its hash")
        previous = entry.hash
        found = found or entry.hash == seen
    if not found:
        raise LogError(None, "the hash noted earlier is not in this log")


class Log:
    """The events of every sample, in the order they were recorded."""

    def __init__(self, entries: Iterable[Entry] = (), *, seen: str | None = None) -> None:
        """Open a log, checking its hashes and then the custody rules."""
        self._entries: list[Entry] = []
        self._samples: dict[str, Custody] = {}
        given = tuple(entries)
        verify(given, seen=seen)
        for entry in given:
            self._samples[entry.event.sample_id] = self._next_state(entry.event)
            self._entries.append(entry)

    @property
    def entries(self) -> tuple[Entry, ...]:
        return tuple(self._entries)

    @property
    def head(self) -> str:
        """The hash of the last entry. Keep a copy of it outside the log."""
        return self._entries[-1].hash if self._entries else START

    def append(self, event: Event) -> Entry:
        """Record an event, or raise ``CustodyError`` and leave the log as it was."""
        state = self._next_state(event)
        entry = Entry.make(len(self._entries) + 1, self.head, event)
        self._samples[event.sample_id] = state
        self._entries.append(entry)
        return entry

    def sample(self, sample_id: str) -> Custody:
        """Where one sample stands now. Raises ``KeyError`` for an unknown ID."""
        return self._samples[sample_id]

    def _next_state(self, event: Event) -> Custody:
        state = self._samples.get(event.sample_id)
        return Custody.begin(event) if state is None else state.apply(event)
