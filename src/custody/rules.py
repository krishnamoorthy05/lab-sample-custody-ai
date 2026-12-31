"""Who holds a sample now, and whether the next step may follow the last one.

Two kinds of problem are kept apart:

* A step that leaves a gap in the record, such as a release by someone who never
  received the sample, raises ``CustodyError``. The missing step goes in first.
* A step that did happen but should not have, such as a seal number that doesn't
  match, is recorded and leaves a ``Finding``. Refusing it would only hide it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum

from custody.events import Action, Event
from custody.results import Verdict, describe_limits, judge, with_unit


class CustodyError(ValueError):
    """The event can't follow the ones already on record."""


class Status(StrEnum):
    HELD = "held"
    IN_TRANSIT = "in transit"
    DISPOSED = "disposed"


class FindingKind(StrEnum):
    SEAL_MISMATCH = "seal mismatch"
    SEAL_MISSING = "seal missing"
    DAMAGED = "damaged"
    WRONG_RECEIVER = "wrong receiver"
    TOO_OLD = "too old"
    OUTSIDE_LIMITS = "outside limits"
    UNCLEAR = "can't be judged"
    RESULT_CHANGED = "result changed"


@dataclass(frozen=True, slots=True)
class Finding:
    """Something about a recorded event that a person has to look at."""

    kind: FindingKind
    at: datetime
    by: str
    detail: str


@dataclass(frozen=True, slots=True)
class Result:
    value: str
    unit: str | None
    at: datetime
    by: str
    verdict: Verdict


@dataclass(frozen=True, slots=True)
class Request:
    """A test that somebody wants done on a sample."""

    test: str
    due: datetime | None
    """The end of the holding time, or None for a test without one."""
    unit: str | None = None
    at_least: str | None = None
    at_most: str | None = None
    tested_at: datetime | None = None
    result: Result | None = None


@dataclass(frozen=True, slots=True)
class Custody:
    """Where a sample stands after its last event. Each event gives a new one."""

    sample_id: str
    status: Status
    holder: str | None
    expected_receiver: str | None
    place: str | None
    seal: str | None
    seals_used: frozenset[str]
    collected_at: datetime
    updated_at: datetime
    findings: tuple[Finding, ...] = ()
    requests: tuple[Request, ...] = ()

    @classmethod
    def begin(cls, event: Event) -> Custody:
        if event.action is not Action.COLLECTED:
            raise CustodyError(f"the first event must be collected, not {event.action}")
        assert event.seal is not None
        return cls(
            sample_id=event.sample_id,
            status=Status.HELD,
            holder=event.by,
            expected_receiver=None,
            place=event.place,
            seal=event.seal,
            seals_used=frozenset({event.seal}),
            collected_at=event.at,
            updated_at=event.at,
        )

    def apply(self, event: Event) -> Custody:
        """Return the state after ``event``, or raise ``CustodyError``."""
        if event.sample_id != self.sample_id:
            raise CustodyError(f"event is for {event.sample_id}, not {self.sample_id}")
        if event.action is Action.REPORTED:
            return self._report(event)
        if self.status is Status.DISPOSED:
            raise CustodyError("the sample was disposed of")
        if event.action is Action.COLLECTED:
            raise CustodyError("the sample was already collected")
        if event.action is Action.REQUESTED:
            return self._request(event)
        if event.at < self.updated_at:
            raise CustodyError("event is earlier than the last one on record")
        if event.action is Action.RECEIVED:
            return self._receive(event)
        if self.status is Status.IN_TRANSIT:
            raise CustodyError(
                f"the sample is on its way to {self.expected_receiver}; record its receipt first"
            )
        if event.by != self.holder:
            raise CustodyError(f"{event.by} doesn't hold the sample, {self.holder} does")

        now = replace(self, updated_at=event.at)
        match event.action:
            case Action.RELEASED:
                if self.seal is None:
                    raise CustodyError("seal the container before it changes hands")
                if event.to == self.holder:
                    raise CustodyError(f"{event.to} already holds the sample")
                return replace(
                    now,
                    status=Status.IN_TRANSIT,
                    holder=None,
                    expected_receiver=event.to,
                    place=None,
                )
            case Action.STORED:
                return replace(now, place=event.place)
            case Action.OPENED:
                if self.seal is None:
                    raise CustodyError("the container is already open")
                return replace(now, seal=None)
            case Action.SEALED:
                assert event.seal is not None
                if self.seal is not None:
                    raise CustodyError(f"the container already carries seal {self.seal}")
                if event.seal in self.seals_used:
                    raise CustodyError(f"seal {event.seal} was used on this sample before")
                return replace(now, seal=event.seal, seals_used=self.seals_used | {event.seal})
            case Action.TESTED:
                return now._test(event)
            case _:  # DISPOSED is all that is left
                return replace(now, status=Status.DISPOSED, holder=None, place=None)

    def _request(self, event: Event) -> Custody:
        # Paperwork from the office, not a step in the sample's journey. Anyone can send
        # it at any time, so it says nothing about the holder and doesn't move updated_at.
        assert event.test is not None
        if event.at < self.collected_at:
            raise CustodyError("the sample was collected after that time")
        if any(r.test == event.test and r.tested_at is None for r in self.requests):
            raise CustodyError(f"{event.test} is already waiting to be done")
        due = None
        if event.within_minutes is not None:
            due = self.collected_at + timedelta(minutes=event.within_minutes)
        request = Request(event.test, due, event.unit, event.at_least, event.at_most)
        return replace(self, requests=(*self.requests, request))

    def _test(self, event: Event) -> Custody:
        if self.seal is not None:
            raise CustodyError(f"the container is still closed with seal {self.seal}")
        asked = [r.test == event.test and r.tested_at is None for r in self.requests]
        if True not in asked:
            raise CustodyError(f"nobody has asked for {event.test}; record the request first")
        place = asked.index(True)
        request = self.requests[place]
        findings = self.findings
        if request.due is not None and event.at > request.due:
            late = describe_length(event.at - request.due)
            detail = f"{request.test} was tested {late} after its limit"
            findings += (Finding(FindingKind.TOO_OLD, event.at, event.by, detail),)
        done = replace(request, tested_at=event.at)
        return replace(self._with(place, done), findings=findings)

    def _report(self, event: Event) -> Custody:
        # Paperwork again. The sample may have moved on or be gone by the time that the
        # result is worked out, so this asks nothing about the holder.
        assert event.test is not None and event.value is not None
        tested = [
            place
            for place, request in enumerate(self.requests)
            if request.test == event.test and request.tested_at is not None
        ]
        if not tested:
            raise CustodyError(f"{event.test} was not done on this sample")
        # A test without a result comes first. When all have one, this corrects the latest.
        open_places = [place for place in tested if self.requests[place].result is None]
        place = open_places[0] if open_places else tested[-1]
        request = self.requests[place]
        old = request.result
        since = old.at if old else request.tested_at
        assert since is not None
        if event.at < since:
            before = "the result that it corrects" if old else "the test"
            raise CustodyError(f"the result is earlier than {before}")
        if request.unit is not None and event.unit != request.unit:
            given = event.unit or "no unit"
            raise CustodyError(
                f"{event.test} was asked for in {request.unit}, but the result has {given}"
            )
        if old and event.note is None:
            raise CustodyError(f"{event.test} already has a result; add a note to correct it")

        value = with_unit(event.value, event.unit)
        verdict = judge(event.value, request.at_least, request.at_most)
        found: list[Finding] = []
        if old:
            detail = (
                f"{event.test} was {with_unit(old.value, old.unit)}, now {value} ({event.note})"
            )
            found.append(Finding(FindingKind.RESULT_CHANGED, event.at, event.by, detail))
        kinds = {
            Verdict.OUTSIDE: FindingKind.OUTSIDE_LIMITS,
            Verdict.UNCLEAR: FindingKind.UNCLEAR,
        }
        if verdict in kinds:
            limits = describe_limits(request.at_least, request.at_most, request.unit)
            detail = f"{event.test} is {value}, and the limit is {limits}"
            found.append(Finding(kinds[verdict], event.at, event.by, detail))
        result = Result(event.value, event.unit, event.at, event.by, verdict)
        done = replace(request, result=result)
        return replace(self._with(place, done), findings=(*self.findings, *found))

    def _with(self, place: int, request: Request) -> Custody:
        requests = (*self.requests[:place], request, *self.requests[place + 1 :])
        return replace(self, requests=requests)

    def _receive(self, event: Event) -> Custody:
        if self.status is not Status.IN_TRANSIT:
            raise CustodyError(f"{self.holder} hasn't released the sample")
        found: list[Finding] = []

        def note(kind: FindingKind, detail: str) -> None:
            found.append(Finding(kind, event.at, event.by, detail))

        if event.by != self.expected_receiver:
            note(
                FindingKind.WRONG_RECEIVER,
                f"released to {self.expected_receiver}, received by {event.by}",
            )
        if event.seal is None:
            note(FindingKind.SEAL_MISSING, f"seal {self.seal} was not on the container")
        elif event.seal != self.seal:
            note(FindingKind.SEAL_MISMATCH, f"expected seal {self.seal}, found {event.seal}")
        if event.damaged:
            note(FindingKind.DAMAGED, event.note or "container damaged on arrival")
        return replace(
            self,
            status=Status.HELD,
            holder=event.by,
            expected_receiver=None,
            place=event.place,
            seal=event.seal,
            seals_used=self.seals_used | ({event.seal} if event.seal else set()),
            updated_at=event.at,
            findings=(*self.findings, *found),
        )


def describe_length(length: timedelta) -> str:
    """A length of time in its two largest units, such as "2 d 4 h", rounded down."""
    minutes = int(length.total_seconds() // 60)
    parts = [(minutes // 1440, "d"), (minutes // 60 % 24, "h"), (minutes % 60, "min")]
    while len(parts) > 1 and parts[0][0] == 0:
        parts.pop(0)
    return " ".join(f"{n} {unit}" for n, unit in parts[:2] if n) or "less than 1 min"


def replay(events: Iterable[Event]) -> Custody:
    """Work out the current state from a sample's whole history, oldest first."""
    state: Custody | None = None
    for number, event in enumerate(events, start=1):
        try:
            state = Custody.begin(event) if state is None else state.apply(event)
        except CustodyError as error:
            raise CustodyError(f"event {number} ({event.action}): {error}") from error
    if state is None:
        raise CustodyError("there are no events")
    return state
