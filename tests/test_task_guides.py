"""Execute the single documented example as a standalone, offline script."""
from pathlib import Path
import re
import subprocess
import sys

import pytest


DOCS = Path(__file__).resolve().parents[1] / "docs"
OFFLINE = """
import sys
def guard(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.bind"}:
        raise RuntimeError("The example needs to run offline")
sys.addaudithook(guard)
"""


@pytest.mark.parametrize("slug, expected", [
    ("ndjson-conflicts", "conflict [1, 2]"),
    ("sqlite-null", "SQLite UPSERT OK"),
    ("asyncio-timeout", "TaskGroup cleanup OK"),
])
def test_guide_example(slug, expected, tmp_path):
    document = (DOCS / f"{slug}.md").read_text(encoding="utf-8")
    blocks = re.findall(r"^```python\n(.*?)^```$", document, flags=re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1
    assert "assert " in blocks[0]
    # Isolated mode skips environment options (including PYTHONOPTIMIZE).
    # The timeout is a failure guard for a broken cancellation example.
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-X", "utf8", "-"],
        input=OFFLINE + blocks[0], encoding="utf-8", cwd=tmp_path,
        capture_output=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected
    assert not list(tmp_path.iterdir())
