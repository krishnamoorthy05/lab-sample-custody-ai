"""The ``custody`` command."""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from custody.due import waiting
from custody.events import Action, Event
from custody.filemaker import FileMaker
from custody.filemaker_store import FileMakerStore
from custody.log import LogError
from custody.results import describe_limits, with_unit
from custody.rules import Custody, CustodyError, Status, describe_length
from custody.store import Keeper, Store, StoreError

_COMMANDS: dict[str, tuple[Action, str]] = {
    "collect": (Action.COLLECTED, "a sample was taken and sealed"),
    "release": (Action.RELEASED, "the holder handed it over or sent it"),
    "receive": (Action.RECEIVED, "somebody took it in"),
    "store": (Action.STORED, "the holder put it somewhere"),
    "open": (Action.OPENED, "the holder broke the seal"),
    "seal": (Action.SEALED, "the holder put a new seal on"),
    "dispose": (Action.DISPOSED, "the holder got rid of it"),
    "request": (Action.REQUESTED, "somebody asked for a test"),
    "test": (Action.TESTED, "the holder did a test that was asked for"),
    "result": (Action.REPORTED, "the result of a test came in"),
}
_CLOCK_DRIFT = timedelta(minutes=5)


def _time(text: str) -> datetime:
    try:
        at = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"can't read {text!r} as a time") from None
    if at.utcoffset() is None:
        raise argparse.ArgumentTypeError("add the time zone, like 2026-06-01T09:00+05:30")
    # A wrong year would block every later event, because time can't go back.
    if at > datetime.now(UTC) + _CLOCK_DRIFT:
        raise argparse.ArgumentTypeError(f"{text} is in the future")
    return at


def _minutes(text: str) -> int:
    match = re.fullmatch(r"(\d{1,6})\s*(min|h|d)", text)
    if match is None:
        raise argparse.ArgumentTypeError(f"can't read {text!r}; write it like 30min, 24h or 28d")
    return int(match[1]) * {"min": 1, "h": 60, "d": 24 * 60}[match[2]]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="custody", description="Keep the chain of custody of lab samples."
    )
    place = parser.add_mutually_exclusive_group()
    place.add_argument("--log", default="custody.db", help="the log file (default: %(default)s)")
    place.add_argument(
        "--filemaker",
        action="store_true",
        help="use the log in FileMaker, as the CUSTODY_FILEMAKER_ variables say",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    commands.add_parser("init", help="start a new log")

    for name, (action, text) in _COMMANDS.items():
        command = commands.add_parser(name, help=text, description=f"Record that {text}.")
        command.add_argument("sample")
        command.add_argument("--by", required=True, help="who did it")
        command.add_argument("--at", type=_time, help="when, with a time zone (default: now)")
        if action is Action.RELEASED:
            command.add_argument("--to", required=True, help="who should receive it")
        if action in (Action.COLLECTED, Action.RECEIVED, Action.STORED):
            command.add_argument("--place", required=action is not Action.RECEIVED)
        if action in (Action.COLLECTED, Action.SEALED):
            command.add_argument("--seal", required=True, help="the number on the seal")
        if action is Action.RECEIVED:
            # Asked for either way, so a forgotten option isn't taken for a missing seal.
            seal = command.add_mutually_exclusive_group(required=True)
            seal.add_argument("--seal", help="the number read off the container")
            seal.add_argument("--no-seal", action="store_true", help="it came without a seal")
            command.add_argument("--damaged", action="store_true")
        if action in (Action.REQUESTED, Action.TESTED, Action.REPORTED):
            command.add_argument("--test", required=True, help="the name of the test")
        if action is Action.REQUESTED:
            time = command.add_mutually_exclusive_group(required=True)
            time.add_argument(
                "--within",
                type=_minutes,
                metavar="TIME",
                help="holding time from collection, like 30min, 24h or 28d",
            )
            time.add_argument("--any-time", action="store_true", help="it has no holding time")
            command.add_argument("--min", metavar="NUMBER", help="the lowest result that passes")
            command.add_argument("--max", metavar="NUMBER", help="the highest result that passes")
        if action is Action.REPORTED:
            command.add_argument(
                "--value",
                required=True,
                help='the number, or "<0.01" if it was too small to measure',
            )
        if action in (Action.REQUESTED, Action.REPORTED):
            command.add_argument("--unit", help="the unit of the result and its limits")
        command.add_argument("--note", required=action in (Action.OPENED, Action.DISPOSED))

    status = commands.add_parser("status", help="where each sample is now")
    status.add_argument("sample", nargs="?")
    history = commands.add_parser("history", help="everything that happened to a sample")
    history.add_argument("sample")
    due = commands.add_parser("due", help="tests still to do, most urgent first")
    due.add_argument("--at", type=_time, help="look from this time instead of now")
    results = commands.add_parser("results", help="the tests of a sample and what they gave")
    results.add_argument("sample")
    verify = commands.add_parser("verify", help="check that no old entry was changed")
    verify.add_argument("--seen", metavar="HASH", help="a last hash that you noted earlier")
    return parser


def _describe(event: Event) -> str:
    text = f"{event.action} by {event.by}"
    if event.test:
        text = f"{event.test} {text}"
    if event.within_minutes:
        text += f", within {describe_length(timedelta(minutes=event.within_minutes))}"
    if limits := describe_limits(event.at_least, event.at_most, event.unit):
        text += f", {limits}"
    if event.value:
        text += f": {with_unit(event.value, event.unit)}"
    if event.to:
        text += f" to {event.to}"
    if event.place:
        text += f" at {event.place}"
    if event.seal:
        text += f", seal {event.seal}"
    if event.damaged:
        text += ", damaged"
    if event.note:
        text += f" ({event.note})"
    return text


def _where(sample: Custody) -> str:
    match sample.status:
        case Status.IN_TRANSIT:
            text = f"{sample.sample_id} is on its way to {sample.expected_receiver}"
        case Status.DISPOSED:
            text = f"{sample.sample_id} was disposed of"
        case _:
            place = f" at {sample.place}" if sample.place else ""
            text = f"{sample.sample_id} is held by {sample.holder}{place}"
    if sample.findings:
        text += f" ({len(sample.findings)} to check)"
    return text


@contextmanager
def _keeper(args: argparse.Namespace) -> Iterator[Keeper]:
    if not args.filemaker:
        yield Store(args.log)
        return
    # From the environment, because a password typed in a command stays in its history.
    names = [f"CUSTODY_FILEMAKER_{name}" for name in ("SERVER", "DATABASE", "ACCOUNT", "PASSWORD")]
    if missing := [name for name in names if not os.environ.get(name)]:
        raise StoreError(f"set {', '.join(missing)} first")
    with FileMaker(*(os.environ[name] for name in names)) as client:
        yield FileMakerStore(client)


def _run(args: argparse.Namespace) -> None:
    if args.command == "init":
        if args.filemaker:
            raise StoreError("the table is made in FileMaker Pro; docs/filemaker.md says how")
        Store.create(args.log)
        print(f"Started a new log in {args.log}")
        return
    with _keeper(args) as keeper:
        _use(keeper, args)


def _use(keeper: Keeper, args: argparse.Namespace) -> None:
    if args.command in _COMMANDS:
        given = vars(args)
        event = Event(
            sample_id=args.sample,
            action=_COMMANDS[args.command][0],
            at=args.at or datetime.now().astimezone().replace(microsecond=0),
            by=args.by,
            to=given.get("to"),
            place=given.get("place"),
            seal=given.get("seal"),
            damaged=given.get("damaged", False),
            note=args.note,
            test=given.get("test"),
            within_minutes=given.get("within"),
            unit=given.get("unit"),
            at_least=given.get("min"),
            at_most=given.get("max"),
            value=given.get("value"),
        )
        done = keeper.record(event)
        print(f"Entry {done.entry.number}: {event.sample_id} {_describe(event)}")
        for finding in done.findings:
            print(f"To check: {finding.kind}, {finding.detail}")
        return

    if args.command == "verify":
        log = keeper.load(seen=args.seen)
        against = ", and the hash you noted is there" if args.seen else ""
        count = len(log.entries)
        entries = "1 entry" if count == 1 else f"{count} entries"
        print(f"{entries} checked: every hash follows from the one before{against}")
        print(f"Last hash: {log.head}")
        return

    log = keeper.load()
    if args.command == "due":
        now = args.at or datetime.now(UTC)
        for item in waiting(log.samples.values(), now):
            text = f"{item.urgency:<7}  {item.sample.sample_id}  {item.test}"
            if item.due is not None:
                left = describe_length(abs(item.due - now))
                text += f", {left} {'over' if item.due < now else 'left'}"
            print(text)
        return

    if args.sample is not None and args.sample not in log.samples:
        raise StoreError(f"there is no sample {args.sample} in this log")
    if args.command == "results":
        for request in log.sample(args.sample).requests:
            if request.result:
                value = with_unit(request.result.value, request.result.unit)
                print(f"{request.test}: {value}, {request.result.verdict}")
            else:
                print(f"{request.test}: {'no result yet' if request.tested_at else 'not done yet'}")
        return

    if args.command == "history":
        for entry in log.entries:
            if entry.event.sample_id == args.sample:
                at = entry.event.at.isoformat(sep=" ", timespec="minutes")
                print(f"{entry.number:>4}  {at}  {_describe(entry.event)}")
        for finding in log.sample(args.sample).findings:
            print(f"To check: {finding.kind}, {finding.detail}")
        return

    for sample in log.samples.values():
        if args.sample in (None, sample.sample_id):
            print(_where(sample))


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        _run(args)
    except LogError as error:
        print(f"This log can't be trusted. {error}", file=sys.stderr)
        return 1
    except (CustodyError, StoreError, ValueError) as error:
        print(f"Not done: {error}", file=sys.stderr)
        return 1
    return 0
