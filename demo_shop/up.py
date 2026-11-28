"""Generate synthetic data and build the shop. Used by Docker and by hand.

    python demo_shop/up.py                  # DuckDB, in this directory's parent layout
    SHOP_TARGET=postgres python demo_shop/up.py
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import generate  # noqa: E402


def _wait_for_postgres() -> None:
    host = os.environ.get("SHOP_PGHOST", "localhost")
    port = int(os.environ.get("SHOP_PGPORT", "5432"))
    for _ in range(60):
        try:
            with socket.create_connection((host, port), timeout=2):
                return
        except OSError:
            time.sleep(1)
    raise SystemExit(f"postgres at {host}:{port} did not accept connections")


def main() -> None:
    target = os.environ.get("SHOP_TARGET", "duckdb")
    generate.write(ROOT)
    if target == "postgres":
        _wait_for_postgres()
    out = subprocess.run(["dbt", "build", "--profiles-dir", ".", "--target", target], cwd=ROOT, check=False)
    if out.returncode != 0:
        raise SystemExit(out.returncode)
    print(f"shop build ok (target={target})")


if __name__ == "__main__":
    main()
