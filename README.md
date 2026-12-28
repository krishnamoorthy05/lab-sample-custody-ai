# lab-sample-custody-ai
lab sample tracking on FileMaker, with AI checks on results and Teams approvals

[![CI](https://github.com/krishnamoorthy05/lab-sample-custody-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/krishnamoorthy05/lab-sample-custody-ai/actions/workflows/ci.yml)

A test result is only worth something if you can show whose hands the sample passed through. This project keeps that record and checks it at every step.

**It is being built in small steps.** The custody rules and the log work today. FileMaker, the AI checks and Teams are still to come, and the [roadmap](#roadmap) shows where it stands. All data here is made up.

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

## Roadmap

- [x] Custody events and rules
- [x] A log that shows if an old entry was changed
- [ ] Storage on disk and a command line
- [ ] Holding times: warn before a sample is too old to test
- [ ] Test results with their limits
- [ ] FileMaker Data API client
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
