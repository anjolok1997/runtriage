"""Break the shop pipeline and leave something runtriage can diagnose.

    python demo_shop/run_scenario.py --list
    python demo_shop/run_scenario.py renamed_column
    runtriage diagnose --project-dir demo_shop/.runs/renamed_column

    python demo_shop/run_scenario.py warehouse_quota run.json
    runtriage diagnose --run run.json

Loader faults run in-process. Pass --dagster to materialize demo_shop/pipeline.py
instead (needs Dagster installed). Data and SQL breaks always run dbt in a copy
under demo_shop/.runs/, so the tracked project files stay clean.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import breaks  # noqa: E402


def _dbt() -> str:
    found = shutil.which("dbt")
    if not found:
        raise SystemExit("dbt is not on PATH. pip install -e \".[dbt]\"")
    return found


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _run_dbt(project: Path) -> int:
    out = subprocess.run([_dbt(), "build", "--profiles-dir", ".", "--target", "duckdb"], cwd=project)
    return out.returncode


def _dagster_record(break_id: str, out: Path) -> None:
    os.environ["SHOP_BREAK"] = break_id
    os.environ.setdefault("SHOP_TARGET", "duckdb")
    import dagster as dg

    from pipeline import extract_shop, shop_dbt
    from runtriage.adapters.dagster import record_from_result
    from runtriage.adapters.record import write_record

    # Data must exist or shop_dbt fails for the wrong reason. Loader faults
    # raise in extract_shop before dbt.
    breaks.prepare(ROOT, None)
    result = dg.materialize([extract_shop, shop_dbt], raise_on_error=False)
    write_record(record_from_result(result, [extract_shop, shop_dbt]), out)
    print(f"break={break_id} success={result.success} record={out}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Apply one scripted break of the shop pipeline.")
    parser.add_argument("break_id", nargs="?", help="Break id. See --list.")
    parser.add_argument("out", nargs="?", help="Where to write a loader run record.")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--dagster", action="store_true", help="Run a loader fault through Dagster.")
    args = parser.parse_args(argv)
    if args.list or not args.break_id:
        for name, kind, text in breaks.CATALOG:
            print(f"{name:<28} {kind:<8} {text}")
        return
    kind = breaks.KINDS[args.break_id]
    if kind == "loader":
        out = Path(args.out or "run.json")
        if args.dagster:
            _dagster_record(args.break_id, out)
            return
        from runtriage.adapters.record import write_record

        write_record(breaks.run_loader(args.break_id), out)
        print(f"break={args.break_id} record={out}")
        print(f"runtriage diagnose --run {out}")
        return

    dest = ROOT / ".runs" / args.break_id
    breaks.copy_project(dest)
    _git(dest, "init", "-q")
    breaks.prepare(dest, None)
    _git(dest, "-c", "user.email=shop@runtriage", "-c", "user.name=shop", "add", "-A")
    _git(dest, "-c", "user.email=shop@runtriage", "-c", "user.name=shop", "commit", "-qm", "baseline")
    breaks.prepare(dest, args.break_id)
    _git(dest, "add", "-A")
    _git(dest, "-c", "user.email=shop@runtriage", "-c", "user.name=shop", "commit", "-qm", args.break_id)
    code = _run_dbt(dest)
    print(f"break={args.break_id} dbt_exit={code} project={dest}")
    print(f"runtriage diagnose --project-dir {dest}")
    if kind == "check" and code == 0:
        found = breaks.run_check(dest)
        print(f"volume check diagnoses: {len(found)}")


if __name__ == "__main__":
    main()
