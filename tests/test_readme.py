import re
from pathlib import Path

import pytest

README = Path(__file__).parent.parent / "README.md"


def test_the_readme_examples_print_what_the_readme_says(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pairs = re.findall(
        r"```python\n(.*?)```\s+```text\n(.*?)```", README.read_text(encoding="utf-8"), re.S
    )
    assert len(pairs) == 2
    names: dict[str, object] = {}  # shared, because the second example goes on from the first
    for code, output in pairs:
        exec(compile(code, "README.md", "exec"), names)
        assert capsys.readouterr().out == output
