"""The log kept in a FileMaker table, one record for each entry.

SQLite locks the file while an entry is checked and added. The Data API has nothing
like that, so the table itself has to refuse a second entry with the same number.
``docs/filemaker.md`` says how to set that up. Two things rest on it:

* Two people who record at once both try the same number. One gets in, and the other
  reads the log again, checks the event once more and takes the next number.
* When the connection drops, the same entry can be sent again. If the first one did get
  there, the second is refused, and the log shows that the entry is already in it.
"""

from __future__ import annotations

from custody.events import Event
from custody.filemaker import FileMaker, FileMakerError, NoAnswer, NotUnique, Record
from custody.log import Entry, Log, LogError
from custody.store import Recorded, StoreError, read_event, write_event

_FIELDS = ("number", "previous", "hash", "event")


class FileMakerStore:
    def __init__(self, client: FileMaker, layout: str = "Entries", *, tries: int = 8) -> None:
        """``tries`` is how often to start over when others keep getting in first."""
        self._client = client
        self._layout = layout
        self._tries = tries

    def load(self, *, seen: str | None = None) -> Log:
        """Read and check the whole log. ``seen`` is explained in ``verify``."""
        try:
            records = self._client.all(self._layout, sort="number")
        except FileMakerError as error:
            raise StoreError(f"can't read the log: {error}") from error
        entries = [_entry(place, record) for place, record in enumerate(records, start=1)]
        return Log(entries, seen=seen)

    def record(self, event: Event) -> Recorded:
        """Add one event, or raise. ``StoreError`` says so if it may be in the log."""
        unsure: Recorded | None = None
        for _ in range(self._tries):
            try:
                log = self.load()
            except StoreError as error:
                if unsure is None:
                    raise
                raise StoreError(f"{_maybe(unsure)}: {error}") from error
            if unsure is not None and _holds(log, unsure.entry):
                return unsure
            # Checked again each time, because the log may have grown since the last try.
            done = Recorded.add(log, event)
            try:
                self._client.create(self._layout, _fields(done.entry))
            except NotUnique:
                continue
            except NoAnswer:
                unsure = done
                continue
            except FileMakerError as error:
                raise StoreError(f"can't add to the log: {error}") from error
            return done
        if unsure is not None:
            raise StoreError(_maybe(unsure))
        raise StoreError("others kept adding entries first; try again")


def _maybe(unsure: Recorded) -> str:
    return (
        f"the connection dropped, and entry {unsure.entry.number} may or may not be in the log;"
        " look at the history before you record it again"
    )


def _holds(log: Log, entry: Entry) -> bool:
    return entry in log.entries[entry.number - 1 : entry.number]


def _fields(entry: Entry) -> dict[str, str | int]:
    return {
        "number": entry.number,
        "previous": entry.previous,
        "hash": entry.hash,
        "event": write_event(entry.event),
    }


def _entry(place: int, record: Record) -> Entry:
    if missing := [name for name in _FIELDS if name not in record.fields]:
        raise StoreError(f"the layout has no field called {', '.join(missing)}")
    number = record.fields["number"]
    if type(number) is not int:
        raise LogError(place, f"{number!r} is not an entry number")
    return Entry(
        number,
        str(record.fields["previous"]),
        read_event(place, record.fields["event"]),
        str(record.fields["hash"]),
    )
