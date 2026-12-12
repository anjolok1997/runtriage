"""The GitHub Action must publish a diagnosis and fail on a real crash."""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def _diagnose_script(project_dir: str) -> str:
    action = yaml.safe_load((ROOT / "action.yml").read_text())
    script = next(step["run"] for step in action["runs"]["steps"] if step["name"] == "Diagnose")
    return script.replace("${{ inputs.project-dir }}", project_dir)


def _run(tmp_path: Path, exit_code: int, write_report: bool, fail_on_no_run: str = "false"):
    project = tmp_path / "project"
    project.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "runtriage"
    write = "1" if write_report else "0"
    stub.write_text(
        "#!/bin/sh\n"
        "out=\n"
        "prev=\n"
        'for arg in "$@"; do\n'
        '  if [ "$prev" = "--output" ]; then out=$arg; fi\n'
        "  prev=$arg\n"
        "done\n"
        f'if [ "{write}" = 1 ]; then printf "%s\\n" "### runtriage diagnosis" > "$out"; fi\n'
        f"exit {int(exit_code)}\n"
    )
    stub.chmod(0o755)
    summary = tmp_path / "summary.md"
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["GITHUB_STEP_SUMMARY"] = str(summary)
    env["PROJECT_DIR"] = str(project)  # the action passes inputs through the environment
    env["FAIL_ON_NO_RUN"] = fail_on_no_run
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", _diagnose_script(str(project))],
        cwd=work, env=env, capture_output=True, text=True,
    )
    return result, summary


@pytest.mark.parametrize("exit_code, write_report, action_code", [
    (0, True, 0),
    (1, True, 0),
    (2, False, 2),
    (2, True, 2),  # a crash must not publish a report, even if a file was left behind
    (1, False, 1),
])
def test_action_treats_only_diagnosis_exit_codes_as_success(tmp_path, exit_code, write_report, action_code):
    result, summary = _run(tmp_path, exit_code, write_report)
    output = result.stdout + result.stderr
    assert result.returncode == action_code
    assert "No such file" not in output
    if action_code == 0:
        assert "### runtriage diagnosis" in summary.read_text()
        assert "::error::" not in output
    elif exit_code not in (0, 1):
        assert f"exit code {exit_code}" in output
        assert not summary.exists()
    else:
        assert "did not write runtriage.md" in output
        assert not summary.exists()


def test_action_warns_but_passes_when_there_is_no_run_yet(tmp_path):
    """Exit 3 = no dbt run found: a misplaced step must not turn a green build red by default."""
    result, summary = _run(tmp_path, 3, False)
    output = result.stdout + result.stderr
    assert result.returncode == 0
    assert "::warning" in output and "no dbt run" in output.lower()
    assert "::error::" not in output
    assert not summary.exists()


def test_action_can_be_told_to_fail_when_there_is_no_run(tmp_path):
    result, _ = _run(tmp_path, 3, False, fail_on_no_run="true")
    assert result.returncode == 3
    assert "::error::" in result.stdout + result.stderr
