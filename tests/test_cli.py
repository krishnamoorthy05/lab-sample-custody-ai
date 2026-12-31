import re
import shlex
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from custody import Store
from custody.cli import main

README = Path(__file__).parent.parent / "README.md"
Capture = pytest.CaptureFixture[str]


@pytest.fixture(autouse=True)
def in_a_new_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def run(line: str) -> int:
    return main(shlex.split(line))


def start() -> None:
    assert run("init") == 0
    assert run("collect S-1 --by asha --place Tank --seal A1 --at 2026-06-01T09:00Z") == 0


def test_the_readme_session_prints_what_the_readme_says(capsys: Capture) -> None:
    blocks = re.findall(r"```console\n(.*?)```", README.read_text(encoding="utf-8"), re.S)
    assert len(blocks) == 3
    steps = re.findall(r"\$ custody (.*)\n((?:(?!\$ ).*\n)*)", "".join(blocks))
    assert len(steps) == sum(block.count("$ ") for block in blocks)
    for command, expected in steps:
        assert run(command) == 0
        assert capsys.readouterr().out == expected


def test_a_whole_life_and_its_history(capsys: Capture) -> None:
    start()
    for line in (
        "open S-1 --by asha --note 'sulphur test' --at 2026-06-01T10:00Z",
        "seal S-1 --by asha --seal A2 --at 2026-06-01T11:00Z",
        "release S-1 --by asha --to ben --at 2026-06-01T12:00Z",
        "receive S-1 --by ben --no-seal --damaged --at 2026-06-01T13:00+00:00",
        "store S-1 --by ben --place 'Fridge 2' --at 2026-06-01T14:00Z",
        "dispose S-1 --by ben --note leaking --at 2026-06-01T15:00Z",
    ):
        assert run(line) == 0
    capsys.readouterr()
    assert run("history S-1") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "   1  2026-06-01 09:00+00:00  collected by asha at Tank, seal A1"
    assert out[4] == "   5  2026-06-01 13:00+00:00  received by ben, damaged"
    assert out[6].endswith("disposed by ben (leaking)")
    assert out[7:] == [
        "To check: seal missing, seal A2 was not on the container",
        "To check: damaged, container damaged on arrival",
    ]


def test_status_shows_all_samples_or_one(capsys: Capture) -> None:
    start()
    run("release S-1 --by asha --to ben --at 2026-06-01T10:00Z")
    run("collect S-2 --by chen --place Pier --seal C1 --at 2026-06-01T10:00Z")
    run("collect S-3 --by chen --place Pier --seal C2 --at 2026-06-01T10:00Z")
    run("dispose S-3 --by chen --note spilled --at 2026-06-01T11:00Z")
    capsys.readouterr()
    run("status")
    assert capsys.readouterr().out.splitlines() == [
        "S-1 is on its way to ben",
        "S-2 is held by chen at Pier",
        "S-3 was disposed of",
    ]
    run("status S-2")
    assert capsys.readouterr().out == "S-2 is held by chen at Pier\n"


def test_the_time_is_now_when_none_is_given() -> None:
    run("init")
    assert run("collect S-1 --by asha --place Tank --seal A1") == 0
    at = Store("custody.db").load().entries[0].event.at
    assert abs(datetime.now(UTC) - at) < timedelta(minutes=1)


def test_a_refused_step_says_why_and_fails(capsys: Capture) -> None:
    start()
    assert run("store S-1 --by ben --place Van") == 1
    assert capsys.readouterr().err == "Not done: ben doesn't hold the sample, asha does\n"
    assert run("store S-1 --by ' ' --place Van") == 1
    assert "by is blank" in capsys.readouterr().err


@pytest.mark.parametrize("line", ["history S-9", "status S-9"])
def test_an_unknown_sample_is_named(line: str, capsys: Capture) -> None:
    start()
    assert run(line) == 1
    assert "there is no sample S-9" in capsys.readouterr().err


def test_another_log_can_be_named(capsys: Capture) -> None:
    assert run("--log other.db init") == 0
    assert run("status") == 1
    assert "no log at custody.db" in capsys.readouterr().err


def test_verify_against_a_hash_noted_earlier(capsys: Capture) -> None:
    start()
    noted = Store("custody.db").load().head
    run("store S-1 --by asha --place Van --at 2026-06-01T10:00Z")
    capsys.readouterr()
    assert run(f"verify --seen {noted}") == 0
    assert "the hash you noted is there" in capsys.readouterr().out
    assert run(f"verify --seen {'ab' * 32}") == 1
    assert capsys.readouterr().err.startswith("This log can't be trusted.")


@pytest.mark.parametrize(
    ("at", "message"),
    [
        ("noon", "can't read 'noon'"),
        ("2026-06-01T09:00", "add the time zone"),
        ("2126-06-01T09:00Z", "in the future"),
    ],
)
def test_a_time_that_can_not_be_right_is_refused(at: str, message: str, capsys: Capture) -> None:
    start()
    with pytest.raises(SystemExit) as caught:
        run(f"store S-1 --by asha --place Van --at {at}")
    assert caught.value.code == 2
    assert message in capsys.readouterr().err


def test_a_receipt_must_say_something_about_the_seal(capsys: Capture) -> None:
    start()
    with pytest.raises(SystemExit):
        run("receive S-1 --by ben")
    assert "--seal --no-seal is required" in capsys.readouterr().err


def test_due_lists_what_is_late_soon_and_waiting(capsys: Capture) -> None:
    start()
    run("request S-1 --test ash --any-time --by mira --at 2026-06-01T10:00Z")
    run("request S-1 --test water --within 28d --by mira --at 2026-06-01T10:00Z")
    run("request S-1 --test density --within 90min --by mira --at 2026-06-01T10:00Z")
    run("request S-1 --test sulphur --within 3h --by mira --at 2026-06-01T10:00Z")
    capsys.readouterr()
    assert run("due --at 2026-06-01T11:30Z") == 0
    assert capsys.readouterr().out.splitlines() == [
        "late     S-1  density, 1 h over",
        "soon     S-1  sulphur, 30 min left",
        "waiting  S-1  water, 27 d 21 h left",
        "waiting  S-1  ash",
    ]
    assert run("due") == 0
    assert "late     S-1  water" in capsys.readouterr().out


def test_a_holding_time_that_can_not_be_read_is_refused(capsys: Capture) -> None:
    start()
    with pytest.raises(SystemExit):
        run("request S-1 --test ash --within 5w --by mira")
    assert "write it like 30min, 24h or 28d" in capsys.readouterr().err


def test_results_show_what_each_test_gave(capsys: Capture) -> None:
    start()
    for line in (
        "request S-1 --test sulphur --any-time --unit 'mass %' --min 0.1 --max 0.5 --by mira",
        "request S-1 --test ash --any-time --by mira",
        "request S-1 --test water --any-time --by mira",
        "open S-1 --by asha --note testing",
        "test S-1 --test sulphur --by asha",
        "test S-1 --test ash --by asha",
        "result S-1 --test sulphur --value '<0.05' --unit 'mass %' --by asha",
    ):
        assert run(line) == 0
    out = capsys.readouterr().out
    assert "sulphur requested by mira, 0.1 to 0.5 mass %" in out
    assert "To check: outside limits, sulphur is <0.05 mass %, and the limit is" in out
    assert run("results S-1") == 0
    assert capsys.readouterr().out.splitlines() == [
        "sulphur: <0.05 mass %, outside limits",
        "ash: no result yet",
        "water: not done yet",
    ]


def test_a_negative_result_is_not_taken_for_an_option(capsys: Capture) -> None:
    start()
    run("request S-1 --test pour-point --any-time --unit C --max -6 --by mira")
    run("open S-1 --by asha --note testing")
    run("test S-1 --test pour-point --by asha")
    assert run("result S-1 --test pour-point --value -9 --unit C --by asha") == 0
    capsys.readouterr()
    run("results S-1")
    assert capsys.readouterr().out == "pour-point: -9 C, within limits\n"
