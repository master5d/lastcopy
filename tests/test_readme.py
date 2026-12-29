"""Keep the README, the specification and the security page true."""
import re
from pathlib import Path

import pytest

from lastcopy_names import cli, example

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("README.md", "SPEC.md", "SECURITY.md", "CONTRIBUTING.md")


def page(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_the_readme_shows_what_the_example_prints(tmp_path):
    disk = example.make(tmp_path / "lastcopy-demo")
    printed = cli.render(cli.check([disk], trust_local_origin=True)).replace("\\", "/")
    for base in {tmp_path.as_posix(), tmp_path.resolve().as_posix()}:
        printed = printed.replace(base + "/", "")
    blocks = re.findall(r"<!-- demo: \d+ -->\n```text\n(.*?)\n```", page("README.md"), re.S)
    assert blocks
    for block in blocks:
        assert block in printed, printed


def test_the_readme_lists_every_option():
    shown = set(re.findall(r"^\| `(--[a-z-]+)", page("README.md"), re.M))
    source = Path(cli.__file__).read_text(encoding="utf-8")
    assert shown == set(re.findall(r'add_argument\("(--[a-z-]+)"', source))


def test_the_specification_lists_every_precious_pattern():
    section = page("SPEC.md").split("## Ignored files that count as a loss")[1].split("Names that end")[0]
    assert tuple(re.findall(r"`([^`]+)`", section)) == cli.PRECIOUS
    folders = page("SPEC.md").split("are not searched for such names:")[1].split("##")[0]
    assert tuple(re.findall(r"`([^`]+)`", folders)) == cli.INSTALLED


@pytest.mark.parametrize("name", PAGES)
def test_links_lead_to_files_of_the_repository(name):
    own = "https://github.com/master5d/lastcopy/blob/main/"
    for target in re.findall(r"\]\(([^)#\s]+)", page(name)):
        assert target.startswith("https://") and not target.startswith(own) or (ROOT / target.removeprefix(own)).is_file(), target


def test_each_promise_names_a_test_that_exists():
    rows = [x for x in page("SPEC.md").splitlines() if x.startswith("| ") and not x.startswith(("| Promise", "| ---"))]
    named = re.findall(r"^\|.*\| `(test_\w+)` \|$", "\n".join(rows), re.M)
    tests = set(re.findall(r"^def (test_\w+)", (ROOT / "tests/test_lastcopy.py").read_text(encoding="utf-8"), re.M))
    assert rows and len(rows) == len(named) == len(set(named)), "a promise has no test of its own"
    assert set(named) == tests


def test_the_security_page_names_real_tests():
    named = set(re.findall(r"`(test_\w+)`", page("SECURITY.md")))
    tests = set(re.findall(r"^def (test_\w+)", (ROOT / "tests/test_known_limits.py").read_text(encoding="utf-8"), re.M))
    assert named == tests
