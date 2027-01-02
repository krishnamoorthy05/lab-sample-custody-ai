from collections.abc import Iterator
from threading import Thread

import pytest

from fake_filemaker import FakeFileMaker


@pytest.fixture
def server() -> Iterator[FakeFileMaker]:
    with FakeFileMaker() as fake:
        Thread(target=fake.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        yield fake
        fake.shutdown()
