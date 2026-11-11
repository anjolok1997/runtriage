"""Benchmark: inject known failures into a copy of the demo project and record diagnoses.

For each scenario: copy the project to a temp dir, commit a clean baseline with git,
apply the scenario's edits as a second commit (so git_changes can see them), run
`dbt build`, then diagnose. Results are written to JSON next to the expected answer.
"""
from __future__ import annotations

import csv
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import yaml

from . import rules
from .adapters.dbt import collect
from .models import Diagnosis


# ---------- scenario edits ----------
def _read_csv(path: Path) -> list[list[str]]:
    with path.open(newline="") as f:
        return list(csv.reader(f))


def _write_csv(path: Path, rows: list[list[str]]) -> None:
    with path.open("w", newline="") as f:
        csv.writer(f).writerows(rows)


def apply_edit(project: Path, edit: dict[str, Any]) -> None:
    op, path = edit["op"], project / edit["file"]
    if op == "replace":
        text = path.read_text()
        if edit["find"] not in text:
            raise ValueError(f"'{edit['find']}' not found in {edit['file']}")
        path.write_text(text.replace(edit["find"], edit["replace"], 1))
    elif op == "rename":
        path.rename(project / edit["new"])
    elif op == "csv_rename_column":
        rows = _read_csv(path)
        rows[0] = [edit["new"] if c == edit["old"] else c for c in rows[0]]
        _write_csv(path, rows)
    elif op == "csv_set":  # rows are 1-based data rows (header excluded)
        rows = _read_csv(path)
        col = rows[0].index(edit["column"])
        for r in edit["rows"]:
            rows[r][col] = edit["value"]
        _write_csv(path, rows)
    elif op == "csv_duplicate_rows":
        rows = _read_csv(path)
        rows += [list(rows[r]) for r in edit["rows"]]
        _write_csv(path, rows)
    else:
        raise ValueError(f"Unknown edit op: {op}")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def prepare(project_src: Path, scenario: dict[str, Any], workdir: Path) -> Path:
    project = workdir / "project"
    shutil.copytree(project_src, project, ignore=shutil.ignore_patterns("target", "logs", "*.duckdb", "*.wal"))
    _git(project, "init", "-q")
    _git(project, "-c", "user.email=bench@runtriage", "-c", "user.name=bench", "add", "-A")
    _git(project, "-c", "user.email=bench@runtriage", "-c", "user.name=bench", "commit", "-qm", "baseline")
    for edit in scenario["edits"]:
        apply_edit(project, edit)
    _git(project, "add", "-A")
    _git(project, "-c", "user.email=bench@runtriage", "-c", "user.name=bench", "commit", "-qm", f"scenario {scenario['id']}")
    return project


def run_dbt_build(project: Path) -> int:
    out = subprocess.run(["dbt", "build", "--profiles-dir", "."], cwd=project, capture_output=True, text=True, timeout=600)
    return out.returncode


# ---------- scoring ----------
def score(diagnosis: Diagnosis | None, expected: dict[str, Any]) -> dict[str, Any]:
    """Compare a diagnosis with the scenario's ground truth.

    TODO (yours): decide what counts as correct and implement it. Questions to settle:
    - Is the failure type alone enough, or must the model (and column) match too?
    - Should a correct symptom from the rules layer (needs_agent=True) count as partial credit?
    - How do you score evidence: must it mention the expected sources?
    Return a dict such as {"type_ok": bool, "model_ok": bool, "column_ok": bool, "score": float}.
    """
    raise NotImplementedError("Write the scoring: see the docstring.")


# ---------- runner ----------
def run_scenario(project_src: Path, scenario_path: Path) -> dict[str, Any]:
    scenario = yaml.safe_load(scenario_path.read_text())
    with tempfile.TemporaryDirectory() as tmp:
        project = prepare(project_src, scenario, Path(tmp))
        code = run_dbt_build(project)
        ctx = collect(project)
        diagnoses = rules.diagnose(ctx)
    top = diagnoses[0] if diagnoses else None
    result: dict[str, Any] = {
        "id": scenario["id"],
        "difficulty": scenario.get("difficulty"),
        "dbt_exit_code": code,
        "expected": scenario["expected"],
        "diagnosis": top.to_dict() if top else None,
        "all_diagnoses": len(diagnoses),
    }
    try:
        result["score"] = score(top, scenario["expected"])
    except NotImplementedError:
        result["score"] = None
    return result


def run_benchmark(scenarios_dir: str, project_dir: str, results_path: str) -> int:
    paths = sorted(Path(scenarios_dir).glob("*.yml"))
    results = []
    for p in paths:
        r = run_scenario(Path(project_dir), p)
        d = r["diagnosis"] or {}
        print(f"{r['id']:<22} expected {r['expected']['failure_type']:<24} got {d.get('failure_type', '-'):<24} "
              f"model {d.get('model', '-')!s:<14} conf {d.get('confidence', '-')}")
        results.append(r)
    Path(results_path).write_text(json.dumps(results, indent=2))
    print(f"\nWrote {len(results)} results to {results_path}. Scores: implement bench.score().")
    return 0
