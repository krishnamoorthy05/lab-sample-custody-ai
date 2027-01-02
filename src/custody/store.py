"""The log kept in one SQLite file.

SQLite is here for its locking. Two people recording at the same moment would
otherwise both write an entry that follows the same one, and the chain would
split. Each write reads, checks and extends the log in a single transaction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from custody.events import Event
from custody.log import Entry, Log, LogError
from custody.rules import Custody, Finding

# Marks the file as ours, so another program's database isn't taken for a log.
_APPLICATION_ID = 0x43535459  # "CSTY"
# Version 2 added test requests and version 3 their results. Older files are read as they
# are, and the first write marks the file with the new number, so an older copy of this
# tool says so instead of calling it damaged.
_VERSION = 3
_READABLE = (1, 2, 3)


class StoreError(Exception):
    """The place where the log is kept can't be used."""


@dataclass(frozen=True, slots=True)
class Recorded:
    """What one new event led to."""

    entry: Entry
    sample: Custody
    findings: tuple[Finding, ...]
    """Only the findings that this event brought up."""

    @classmethod
    def add(cls, log: Log, event: Event) -> Recorded:
        """Append the event to ``log`` and say what came of it."""
        before = log.samples.get(event.sample_id)
        entry = log.append(event)
        after = log.sample(event.sample_id)
        known = len(before.findings) if before else 0
        return cls(entry, after, after.findings[known:])


class Keeper(Protocol):
    """Anything that can keep a log: a file here, or a FileMaker database."""

    def load(self, *, seen: str | None = None) -> Log: ...

    def record(self, event: Event) -> Recorded: ...


class Store:
    def __init__(self, path: str | Path, *, wait: float = 5.0) -> None:
        """Point at a log file. ``wait`` is how long to wait for another writer."""
        self.path = Path(path)
        self._wait = wait

    @classmethod
    def create(cls, path: str | Path) -> Store:
        """Start an empty log. An existing file is never touched."""
        store = cls(path)
        try:
            store.path.touch(exist_ok=False)
        except FileExistsError:
            raise StoreError(f"{path} already exists") from None
        except OSError as error:
            raise StoreError(f"can't create {path}: {error.strerror}") from error
        with store._connect() as db:
            db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            db.execute(f"PRAGMA user_version = {_VERSION}")
            db.execute(
                "CREATE TABLE entries (number INTEGER PRIMARY KEY, previous TEXT NOT NULL,"
                " hash TEXT NOT NULL, event TEXT NOT NULL)"
            )
        return store

    def load(self, *, seen: str | None = None) -> Log:
        """Read and check the whole log. ``seen`` is explained in ``verify``."""
        with self._open() as db:
            return Log(_read(db), seen=seen)

    def record(self, event: Event) -> Recorded:
        """Add one event, or raise and leave the file as it was."""
        with self._open() as db:
            db.execute("BEGIN IMMEDIATE")
            done = Recorded.add(Log(_read(db)), event)
            entry = done.entry
            db.execute(
                "INSERT INTO entries (number, previous, hash, event) VALUES (?, ?, ?, ?)",
                (entry.number, entry.previous, entry.hash, write_event(event)),
            )
            db.execute(f"PRAGMA user_version = {_VERSION}")
            db.execute("COMMIT")
        return done

    @contextmanager
    def _open(self) -> Iterator[sqlite3.Connection]:
        if not self.path.is_file():
            raise StoreError(f"there is no log at {self.path}")
        with self._connect() as db:
            if db.execute("PRAGMA application_id").fetchone()[0] != _APPLICATION_ID:
                raise StoreError(f"{self.path} is not a custody log")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in _READABLE:
                raise StoreError(f"{self.path} has log version {version}, newer than {_VERSION}")
            yield db

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db: sqlite3.Connection | None = None
        try:
            # mode=rw stops SQLite from making a new file out of a mistyped name.
            address = f"{self.path.absolute().as_uri()}?mode=rw"
            db = sqlite3.connect(address, uri=True, timeout=self._wait, isolation_level=None)
            yield db
        except sqlite3.Error as error:
            raise StoreError(f"can't use {self.path}: {error}") from error
        finally:
            if db is not None:
                db.close()  # also undoes a transaction that wasn't committed


def _read(db: sqlite3.Connection) -> Iterator[Entry]:
    rows = db.execute("SELECT number, previous, hash, event FROM entries ORDER BY number")
    for place, (number, previous, digest, text) in enumerate(rows, start=1):
        yield Entry(number, previous, read_event(place, text), digest)


def write_event(event: Event) -> str:
    """The event as one line of plain ASCII, which every database keeps as it is."""
    return json.dumps(event.as_dict())


def read_event(place: int, text: Any) -> Event:
    """Read an event back. ``place`` is the entry to name when that fails."""
    try:
        return Event.from_dict(json.loads(text))
    except (TypeError, ValueError) as error:
        raise LogError(place, f"it can't be read: {error}") from error
