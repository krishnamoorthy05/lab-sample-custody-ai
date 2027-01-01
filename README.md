# lab-sample-custody-ai
lab sample tracking on FileMaker, with AI checks on results and Teams approvals

[![CI](https://github.com/krishnamoorthy05/lab-sample-custody-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/krishnamoorthy05/lab-sample-custody-ai/actions/workflows/ci.yml)

A test result is only worth something if you can show whose hands the sample passed through. This project keeps that record and checks it at every step.

**It is being built in small steps.** The custody rules, the log, the `custody` command, the holding times and the test results work today. A FileMaker client is there but not joined to the log yet. The AI checks and Teams are still to come, and the [roadmap](#roadmap) shows where it stands. All data here is made up.

## What works now

Each thing that happens to a sample is one event: collected, released, received, stored, opened, sealed or disposed. From those events the library works out who holds the sample, where it is and which seal it carries.

```python
from datetime import datetime, timezone

from custody import Action, Event, replay


def at(hour, minute=0):
    return datetime(2026, 6, 1, hour, minute, tzinfo=timezone.utc)


history = [
    Event(sample_id="S-1", action=Action.COLLECTED, at=at(9), by="asha", place="Tank 4", seal="A1"),
    Event(sample_id="S-1", action=Action.RELEASED, at=at(10), by="asha", to="ben"),
    Event(
        sample_id="S-1",
        action=Action.RECEIVED,
        at=at(12, 30),
        by="ben",
        place="Lab desk",
        seal="B7",
    ),
]

sample = replay(history)
print(f"{sample.sample_id} is {sample.status} by {sample.holder} at {sample.place}")
for finding in sample.findings:
    print(f"To check: {finding.kind}, {finding.detail}")
```

```text
S-1 is held by ben at Lab desk
To check: seal mismatch, expected seal A1, found B7
```

## How it decides

The rules treat two kinds of problem differently:

- **A gap in the record is refused.** If Ben releases a sample that he never received, a step is missing, and that step has to go in first.
- **A bad event is recorded and flagged.** A wrong seal, a missing seal, damage or the wrong person at the door did happen. Refusing to record it would only hide it, so it stays on the sample as a finding for a person to look at.

Three smaller rules follow from that:

- Between release and receipt, nobody holds the sample, and the record says so.
- An open container can't change hands until it has a new seal, and a seal number is never used twice on one sample.
- Every time needs a time zone, because samples travel.

## A log that shows changes

A custody record is only useful if nobody can quietly fix it afterwards. The log keeps the events of every sample in order, and each entry carries a hash of itself and of the entry before it.

Here somebody changes the third entry to hide the wrong seal from the example above:

```python
from dataclasses import replace

from custody import Log, LogError, verify

log = Log()
for event in history:
    log.append(event)

entries = list(log.entries)
entries[2] = replace(entries[2], event=replace(entries[2].event, seal="A1"))

try:
    verify(entries)
except LogError as error:
    print(error)
```

```text
entry 3: its contents don't match its hash
```

**What it can't show on its own:** somebody who can write to the whole log can work out every hash again, or cut entries off the end. So keep a copy of `log.head` where they can't reach it, like a printed report. `verify(entries, seen=...)` then catches both, up to the moment that the copy was made.

The log shows that something changed. It doesn't stop the change, and it doesn't say who made it.

## From the command line

The `custody` command keeps the log in one SQLite file, `custody.db` unless you name another with `--log`.

```console
$ custody init
Started a new log in custody.db
$ custody collect S-1 --by asha --place "Tank 4" --seal A1 --at 2026-06-01T09:00Z
Entry 1: S-1 collected by asha at Tank 4, seal A1
$ custody release S-1 --by asha --to ben --at 2026-06-01T10:00Z
Entry 2: S-1 released by asha to ben
$ custody receive S-1 --by ben --place "Lab desk" --seal B7 --at 2026-06-01T12:30Z
Entry 3: S-1 received by ben at Lab desk, seal B7
To check: seal mismatch, expected seal A1, found B7
$ custody status
S-1 is held by ben at Lab desk (1 to check)
$ custody verify
3 entries checked: every hash follows from the one before
Last hash: 0dffc8f4b69cf38b30d5f20403872ae37013758b25ea2275140be8e193dfa01b
```

Leave out `--at` and the time is now. `custody --help` lists the other commands, and `custody history S-1` shows everything that happened to one sample.

A few things it is careful about:

- **Two people at once:** each entry is checked and added in one database transaction, so two people can't both write the same next entry.
- **Typing mistakes:** a wrong file name is an error and not a new, empty log. A time in the future is refused, because every later step would then look too early.
- **Missing seals:** `receive` wants either `--seal` or `--no-seal`, so a forgotten option doesn't end up on record as a missing seal.

It doesn't check who is typing. `--by` is taken at its word, so anyone who can write to the file can record a step in another person's name.

## Holding times

Many tests only count if they are done soon enough after the sample was taken. So a test is asked for together with its limit, and `custody due` shows what is running out. This goes on from the session above, with a made-up limit of 24 hours:

```console
$ custody request S-1 --test sulphur --within 24h --by mira --at 2026-06-01T13:00Z
Entry 4: S-1 sulphur requested by mira, within 1 d
$ custody due --at 2026-06-02T07:00Z
soon     S-1  sulphur, 2 h left
$ custody open S-1 --by ben --note "for sulphur" --at 2026-06-02T10:25Z
Entry 5: S-1 opened by ben (for sulphur)
$ custody test S-1 --test sulphur --by ben --at 2026-06-02T10:30Z
Entry 6: S-1 sulphur tested by ben
To check: too old, sulphur was tested 1 h 30 min after its limit
```

- **The clock starts when the sample is collected**, not when the test is asked for or the sample arrives.
- **The limit is part of the log.** If the lab changes its limits later, old samples are still judged by the limit that they were given.
- **"Soon" means the last quarter** of the holding time. A fixed number of hours would warn all day about a 24-hour test and too late to plan for a 28-day one.
- **A late test is recorded and flagged**, like any other bad event.

The tool has no list of real limits. Take each one from the test method that your lab follows.

## Test results

A test can be asked for with a unit and limits, and its result is held against them. The session goes on, again with made-up limits:

```console
$ custody request S-1 --test density --any-time --unit kg/m3 --max 991.0 --by mira --at 2026-06-02T11:00Z
Entry 7: S-1 density requested by mira, at most 991.0 kg/m3
$ custody test S-1 --test density --by ben --at 2026-06-02T11:30Z
Entry 8: S-1 density tested by ben
$ custody result S-1 --test density --value 999.4 --unit kg/m3 --by ben --at 2026-06-02T12:00Z
Entry 9: S-1 density reported by ben: 999.4 kg/m3
To check: outside limits, density is 999.4 kg/m3, and the limit is at most 991.0 kg/m3
$ custody result S-1 --test density --value 989.4 --unit kg/m3 --by ben --note "typing mistake" --at 2026-06-02T12:10Z
Entry 10: S-1 density reported by ben: 989.4 kg/m3 (typing mistake)
To check: result changed, density was 999.4 kg/m3, now 989.4 kg/m3 (typing mistake)
$ custody results S-1
sulphur: no result yet
density: 989.4 kg/m3, within limits
```

- **A result can be corrected but not erased.** A second result needs a reason, both values stay in the log, and the change is flagged. A failed test that turns into a pass is exactly what somebody should look at.
- **"<0.01" is a result too.** Labs write it when there was too little to measure. Against a maximum of 0.50 it passes, but "<1" could be on either side, so it is flagged as impossible to judge and not counted as a pass.
- **Numbers keep their digits.** 0.50 stays 0.50, and a value right on the limit is within it.
- **Units have to match.** A result in another unit is refused and not converted.

A result can come in after the sample has moved on or been disposed of, because the paperwork often does. Only plain numbers work for now, so a result like "clear and bright" has no place yet.

## The FileMaker client

Many labs already keep their samples in FileMaker, so the log will be able to live there too. The first half of that is done: a small client for the FileMaker Data API that logs in, finds records and adds them.

```python
from custody.filemaker import FileMaker

with FileMaker("https://fms.example.com", "Lab Custody", account, password) as filemaker:
    filemaker.create("Entries", {"sample": "S-1", "number": 1})
    records = filemaker.find("Entries", {"sample": "S-1"})
```

- **It can't change or delete a record**, because entries in the log never change.
- **A dropped connection is not tried again.** The record may have been saved before the line went dead, and a second try could add it twice. The error says so, and the next step will look before it adds.
- **An expired session is renewed.** FileMaker ends one after 15 quiet minutes and turns the next call away, so here a second try is safe.
- **Sample names are searched as plain text.** In a FileMaker find, `*`, `@` and `#` stand for other characters, and a sample called `S*1` would match more than itself. FileMaker also takes S-1a and S-1A for the same, so the client compares the answers once more.
- **The password only travels over https**, except to a server on the same computer.

**Not tried against a real FileMaker Server.** The tests talk over HTTP to a [stand-in](tests/fake_filemaker.py) that was written from the [Claris guide](https://help.claris.com/en/data-api-guide/). The project still needs no packages besides Python itself.

## Roadmap

- [x] Custody events and rules
- [x] A log that shows if an old entry was changed
- [x] Storage on disk and a command line
- [x] Holding times: warn before a sample is too old to test
- [x] Test results with their limits
- [x] FileMaker Data API client
- [ ] Samples and events kept in FileMaker
- [ ] Odd results spotted by statistics
- [ ] AI review of odd results, in plain words
- [ ] Approval cards in Microsoft Teams
- [ ] Custody report to print or send
- [ ] Measured accuracy and a full walkthrough

## Development

You need Python 3.11 or newer.

```bash
git clone https://github.com/krishnamoorthy05/lab-sample-custody-ai
cd lab-sample-custody-ai
python -m pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy
pytest --cov
```

## License

[MIT](LICENSE)
