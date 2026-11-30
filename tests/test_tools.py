"""Tool safety: git stays read-only, and tool failures come back as text."""
import subprocess
from pathlib import Path

import pytest

from runtriage.guardrails import Budget
from runtriage.knowledge import BM25Index
from runtriage.models import RunContext
from runtriage.tools import Toolbox


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "models").mkdir()
    (repo / "models" / "orders.sql").write_text("select 1\n")
    subprocess.run(["git", "add", "models/orders.sql"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "commit.gpgsign=false", "commit", "-qm", "init"], cwd=repo, check=True)
    (repo / "models" / "orders.sql").write_text("select 2\n")
    return repo


def _toolbox(project_dir: str) -> Toolbox:
    return Toolbox(RunContext(project_dir=project_dir), BM25Index([]), Budget())


def test_git_changes_reads_a_file_inside_the_project(tmp_path):
    repo = _repo(tmp_path)
    tb = _toolbox(str(repo))
    diff = tb.git_changes("models/orders.sql", base="HEAD")
    assert "select 2" in diff
    assert "select 2" in tb.call("git_changes", {"path": "models/../models/orders.sql", "base": "HEAD"})


def test_git_changes_refuses_options_and_paths_outside_the_project(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    leaked = tmp_path / "leaked.diff"
    outside = tmp_path / "outside.sql"
    outside.write_text("secret\n")
    tb = _toolbox(str(repo))

    def fail_if_git_runs(*args, **kwargs):
        raise AssertionError(f"git must not run for a refused request: {args[0]}")

    for arguments in (
        {"base": f"--output={leaked}"},
        {"base": f"--output={leaked}", "path": "models/orders.sql"},
        {"path": f"--output={leaked}"},
        {"base": "-o"},
        {"base": None},
        {"path": "../outside.sql"},
        {"path": "models/../../outside.sql"},
        {"path": str(outside)},
    ):
        monkeypatch.setattr("runtriage.tools.subprocess.run", fail_if_git_runs)
        result = tb.call("git_changes", arguments)
        assert result.startswith("REFUSED:"), result
        assert not leaked.exists()


def test_git_changes_refuses_a_symlink_that_leaves_the_project(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    outside = tmp_path / "secret.sql"
    outside.write_text("secret\n")
    (repo / "leak.sql").symlink_to(outside)

    def git_must_not_run(*args, **kwargs):
        raise AssertionError(args)

    monkeypatch.setattr("runtriage.tools.subprocess.run", git_must_not_run)
    result = _toolbox(str(repo)).call("git_changes", {"path": "leak.sql", "base": "HEAD"})
    assert result.startswith("REFUSED:")
    assert "secret" not in result


@pytest.mark.parametrize("error, snippet", [
    (subprocess.TimeoutExpired(["dbt", "show"], 120), "timed out after 120s"),
    (OSError("dbt crashed"), "OSError: dbt crashed"),
])
def test_run_sql_failures_are_returned_as_text(monkeypatch, error, snippet):
    def boom(*args, **kwargs):
        raise error

    monkeypatch.setattr("runtriage.tools.subprocess.run", boom)
    result = _toolbox("/tmp/proj").call("run_sql", {"sql": "select 1"})
    assert snippet in result
    assert not result.startswith("REFUSED:")


def test_a_refused_query_is_still_a_refusal():
    result = _toolbox("/tmp/proj").call("run_sql", {"sql": "drop table orders"})
    assert result.startswith("REFUSED:")


def test_bad_tool_arguments_are_still_reported_as_arguments():
    result = _toolbox("/tmp/proj").call("run_sql", {})
    assert result.startswith("Bad arguments")
