from collections.abc import Iterator

import pytest

from custody.filemaker import FileMaker, FileMakerError, NoAnswer, NotUnique
from fake_filemaker import ACCOUNT, FakeFileMaker


@pytest.fixture
def client(server: FakeFileMaker) -> Iterator[FileMaker]:
    with FileMaker(server.url, "Lab Custody", *ACCOUNT, timeout=5) as client:
        yield client


def test_a_record_can_be_added_and_found(client: FileMaker) -> None:
    record_id = client.create("Entries", {"number": 1, "sample": "S-1"})
    client.create("Entries", {"number": 2, "sample": "S-2"})
    found = client.find("Entries", {"sample": "S-1"})
    assert [(r.record_id, r.fields) for r in found] == [(record_id, {"number": 1, "sample": "S-1"})]


def test_finding_nothing_is_not_an_error(client: FileMaker) -> None:
    assert client.find("Entries", {"sample": "S-9"}) == []


def test_one_login_serves_many_calls_and_ends_with_a_logout(server: FakeFileMaker) -> None:
    with FileMaker(server.url, "Lab Custody", *ACCOUNT) as client:
        for number in range(3):
            client.create("Entries", {"number": number, "sample": "S-1"})
        assert (server.logins, len(server.tokens)) == (1, 1)
    assert server.tokens == set()


def test_nothing_is_sent_when_nothing_is_asked(server: FakeFileMaker) -> None:
    with FileMaker(server.url, "Lab Custody", *ACCOUNT):
        pass
    assert server.calls == []


def test_an_expired_session_is_renewed_and_the_record_added_once(
    server: FakeFileMaker, client: FileMaker
) -> None:
    client.create("Entries", {"number": 1, "sample": "S-1"})
    server.tokens.clear()  # 15 quiet minutes later
    client.create("Entries", {"number": 2, "sample": "S-1"})
    assert server.logins == 2
    assert [row["number"] for row in server.records["Entries"]] == [1, 2]


@pytest.mark.parametrize("count", [0, 1, 4, 5, 6, 10])
def test_long_answers_are_read_page_by_page(
    server: FakeFileMaker, client: FileMaker, count: int
) -> None:
    server.records["Entries"] = [{"number": n, "sample": "S-1"} for n in range(count)]
    found = client.find("Entries", {"sample": "S-1"}, page_size=5)
    assert [r.fields["number"] for r in found] == list(range(count))


@pytest.mark.parametrize("name", ["S*1", "S@1", "#1", "a=b", '"S-1"', "S\\1", "<S>", "Tank 4?"])
def test_signs_that_mean_something_to_filemaker_are_found_as_they_are(
    client: FileMaker, name: str
) -> None:
    client.create("Entries", {"number": 1, "sample": name})
    client.create("Entries", {"number": 2, "sample": "SX1"})
    assert [r.fields["sample"] for r in client.find("Entries", {"sample": name})] == [name]


def test_upper_and_lower_case_are_kept_apart(client: FileMaker) -> None:
    client.create("Entries", {"number": 1, "sample": "S-1a"})
    client.create("Entries", {"number": 2, "sample": "S-1A"})
    assert [r.fields["number"] for r in client.find("Entries", {"sample": "S-1A"})] == [2]


@pytest.mark.parametrize("value", ["", "1..5", "//", "S-1\n"])
def test_a_value_that_can_not_be_written_plainly_is_refused(client: FileMaker, value: str) -> None:
    with pytest.raises(ValueError, match="can't look for"):
        client.find("Entries", {"sample": value})


def test_a_find_needs_something_to_look_for(client: FileMaker) -> None:
    with pytest.raises(ValueError, match="what to look for"):
        client.find("Entries", {})


def test_a_layout_name_with_a_slash_works(client: FileMaker) -> None:
    client.create("Lab/Samples", {"sample": "S-1"})
    assert len(client.find("Lab/Samples", {"sample": "S-1"})) == 1


def test_a_second_record_with_the_same_number_is_told_apart(client: FileMaker) -> None:
    client.create("Entries", {"number": 1, "sample": "S-1"})
    with pytest.raises(NotUnique) as caught:
        client.create("Entries", {"number": 1, "sample": "S-2"})
    assert caught.value.code == "504"


def test_other_errors_carry_their_code(client: FileMaker) -> None:
    with pytest.raises(FileMakerError, match="FileMaker error 105: Layout is missing"):
        client.find("Nope", {"sample": "S-1"})


def test_a_wrong_password_is_tried_once_and_not_repeated_in_the_message(
    server: FakeFileMaker,
) -> None:
    client = FileMaker(server.url, "Lab Custody", "lab", "hunter2")
    with pytest.raises(FileMakerError) as caught:
        client.find("Entries", {"sample": "S-1"})
    assert caught.value.code == "212"
    assert "hunter2" not in f"{caught.value!r} {client!r}"
    assert len(server.calls) == 1  # more could lock the account


@pytest.mark.parametrize("broken", ["html", "odd json"])
def test_an_answer_that_is_not_from_filemaker_is_named(
    server: FakeFileMaker, client: FileMaker, broken: str
) -> None:
    server.break_next = broken
    with pytest.raises(FileMakerError, match="not as FileMaker does"):
        client.find("Entries", {"sample": "S-1"})


def test_a_dropped_call_is_not_sent_again(server: FakeFileMaker, client: FileMaker) -> None:
    client.find("Entries", {"sample": "S-1"})  # logs in
    server.break_next = "save, hang up"
    with pytest.raises(NoAnswer, match="no answer from"):
        client.create("Entries", {"number": 1, "sample": "S-1"})
    # The record did get there, which is why the client must not add it again by itself.
    assert len(server.records["Entries"]) == 1


def test_a_logout_that_fails_is_let_go(server: FakeFileMaker) -> None:
    with FileMaker(server.url, "Lab Custody", *ACCOUNT, timeout=5) as client:
        client.find("Entries", {"sample": "S-1"})
        server.break_next = "hang up"


def test_a_server_that_is_not_there_gives_no_answer(server: FakeFileMaker) -> None:
    client = FileMaker("http://127.0.0.1:9", "Lab Custody", *ACCOUNT, timeout=2)
    with pytest.raises(NoAnswer):
        client.find("Entries", {"sample": "S-1"})


@pytest.mark.parametrize(
    ("address", "message"),
    [
        ("http://fms.example.com", "must use https"),
        ("ftp://127.0.0.1", "must use https"),
        ("fms.example.com", "must look like"),
        ("https://fms.example.com/fmi/data", "must look like"),
        ("https://lab:secret@fms.example.com", "must look like"),
    ],
)
def test_an_address_that_is_wrong_or_unsafe_is_refused(address: str, message: str) -> None:
    with pytest.raises(ValueError, match=message) as caught:
        FileMaker(address, "Lab Custody", *ACCOUNT)
    assert "secret" not in str(caught.value)


def test_a_normal_address_is_accepted() -> None:
    FileMaker("https://fms.example.com:8443/", "Lab Custody", *ACCOUNT)


@pytest.mark.parametrize("count", [0, 1, 4, 5, 6, 10])
def test_a_whole_table_is_read_page_by_page_and_in_order(
    server: FakeFileMaker, client: FileMaker, count: int
) -> None:
    server.records["Entries"] = [{"number": n} for n in reversed(range(count))]
    found = client.all("Entries", sort="number", page_size=5)
    assert [r.fields["number"] for r in found] == list(range(count))


def test_a_table_that_is_not_there_is_not_taken_for_an_empty_one(client: FileMaker) -> None:
    with pytest.raises(FileMakerError, match="Layout is missing"):
        client.all("Nope", sort="number")
