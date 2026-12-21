"""The version is written in several places; a release must not leave them disagreeing."""
import re
from pathlib import Path

import runtriage

ROOT = Path(__file__).resolve().parent.parent
PINNED = [
    ROOT / "README.md",
    ROOT / "docs" / "TROUBLESHOOTING.md",
    ROOT / "examples" / "dbt-ci-with-runtriage.yml",
]


def _pyproject_version() -> str:
    match = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    assert match, "no version in pyproject.toml"
    return match.group(1)


def test_package_version_matches_pyproject():
    assert runtriage.__version__ == _pyproject_version()


def test_pinned_tags_in_docs_and_examples_match_the_version():
    version = _pyproject_version()
    for path in PINNED:
        tags = re.findall(r"runtriage@v(\d+\.\d+\.\d+)", path.read_text())
        assert tags, f"{path.name} no longer pins a release tag"
        assert set(tags) == {version}, f"{path.name} pins {sorted(set(tags))}, version is {version}"


def test_changelog_has_a_section_for_the_version():
    changelog = (ROOT / "CHANGELOG.md").read_text()
    assert re.search(rf"^## {re.escape(_pyproject_version())}\b", changelog, re.M)
