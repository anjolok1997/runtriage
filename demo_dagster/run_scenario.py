"""Run the demo pipeline under one scenario and write the run record.

    python demo_dagster/run_scenario.py rate_limit run.json
    runtriage diagnose --run run.json
"""
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main(scenario: str, out: str) -> None:
    os.environ["SCENARIO"] = scenario
    import dagster as dg

    from pipeline import ASSETS
    from runtriage.adapters.dagster import record_from_result
    from runtriage.adapters.record import write_record

    logging.getLogger("dagster").setLevel(logging.CRITICAL)
    result = dg.materialize(ASSETS, raise_on_error=False)
    write_record(record_from_result(result, ASSETS), out)
    print(f"scenario={scenario} success={result.success} record={out}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "ok", sys.argv[2] if len(sys.argv) > 2 else "run.json")
