"""Runs the web page's logic tests (tests/js/*.test.mjs, Node's built-in runner) as part of
pytest, so the one documented command covers everything (FR-034, D51).

Node is installed in the backend image for this. If it's missing, this test FAILS rather
than skipping: a skip would look like coverage while the page tests never ran.
"""

import shutil
import subprocess
from pathlib import Path

TESTS = sorted(str(p) for p in (Path(__file__).parent / "js").glob("*.test.mjs"))


def test_the_page_logic_tests_pass():
    assert TESTS, "no page tests found under tests/js"
    node = shutil.which("node")
    assert node, "Node is not installed; the backend image installs it for these tests (D51)"
    result = subprocess.run([node, "--test", *TESTS], capture_output=True, text=True, timeout=120)
    summary = [line for line in result.stdout.splitlines() if line.startswith(("# tests", "# pass", "# fail", "not ok"))]
    assert result.returncode == 0, "page tests failed:\n" + "\n".join(summary) + "\n" + result.stderr[-2000:]
    assert "# fail 0" in summary
