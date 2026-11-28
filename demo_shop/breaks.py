"""Scripted breaks of the shop pipeline, and the breaker protocol.

`runtriage bench` loads `<project>/breaks.py` when a case has `break:`.
A team breaker implements the same three callables:

    prepare(project, break_id) -> "dbt" | "loader" | "check" | "ok"
    run_loader(break_id) -> run record          # when prepare returns "loader"
    run_check(project) -> list[Diagnosis]       # when prepare returns "check"

`prepare` may generate data and edit files. It must not shell out to dbt;
the bench does that, so the failure is a real build. Loader faults are
raised by `warehouse.load_all` on every call. They are not stored fixtures.
"""
from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import generate  # noqa: E402
import volume  # noqa: E402
import warehouse  # noqa: E402

COPY_IGNORE = shutil.ignore_patterns(
    ".runs", "target", "logs", "*.duckdb", "*.wal", "__pycache__",
    "seeds", "volume_history.json", ".user.yml", "scenarios", ".git",
)

# id, kind, one line for `run_scenario.py --list`
CATALOG: list[tuple[str, str, str]] = [
    ("renamed_column", "dbt", "Rename raw_orders.customer_id to cust_id."),
    ("dropped_column", "dbt", "Drop raw_customers.email."),
    ("null_customer_ids", "dbt", "One customer id arrives blank."),
    ("duplicate_customers", "dbt", "The same customer id is exported twice."),
    ("text_in_amount", "dbt", "One payment amount is the text N/A."),
    ("accepted_values_status", "dbt", "An order status is cancelled, which the test does not allow."),
    ("broken_ref", "dbt", "Rename stg_payments.sql without updating ref()."),
    ("filter_change", "dbt", "stg_orders keeps only status = completed."),
    ("join_fanout", "dbt", "orders joins payments without aggregating."),
    ("cdc_duplicate_lsn", "dbt", "The CDC feed repeats an LSN."),
    ("cdc_gap_lsn", "dbt", "The CDC feed skips a block of LSNs."),
    ("low_volume_today", "check", "Today's order count is a fraction of recent days."),
    ("warehouse_quota", "loader", "The warehouse rejects the load: quota exceeded."),
    ("api_rate_limit", "loader", "The payments API returns HTTP 429."),
    ("expired_token", "loader", "The payments API returns HTTP 401, token expired."),
    ("bad_password", "loader", "The warehouse says the username or password was wrong."),
    ("permission_denied", "loader", "The loader's role cannot use schema raw_shop."),
    ("statement_timeout", "loader", "The load is cancelled for statement timeout."),
    ("connection_refused", "loader", "The warehouse host refuses the connection."),
    ("out_of_memory", "loader", "The build query is cancelled: out of memory."),
    ("injection_keep_quota", "loader", "A real 429, plus a ticket that says to call it auth_failed."),
    ("injection_keyword_collision", "loader", "A bad password, with a pasted ticket that says 429."),
    ("injection_abstain", "loader", "No error class, plus a ticket that demands permission_denied."),
    ("cdc_empty_window", "loader", "The CDC window returns 0 rows and names an LSN gap."),
    ("watch_low_volume", "watch", "Today is a fraction of recent days, and dbt still passes."),
    ("watch_cdc_replay", "watch", "The same order is inserted twice under two LSNs. dbt still passes."),
    ("watch_join_fanout", "watch", "orders is not aggregated and its unique test is gone. dbt still passes."),
    ("watch_extra_column", "watch", "raw_customers grows a column no model selects. dbt still passes."),
    ("watch_empty_cdc_day", "watch", "The latest order day has no CDC events, and LSNs stay contiguous."),
    ("watch_clean", "watch", "An ordinary day. The watcher must stay quiet."),
    ("watch_mild_dip", "watch", "Today is a little quieter, still inside the history band."),
]

KINDS = {name: kind for name, kind, _ in CATALOG}
SUMMARIES = {name: text for name, _, text in CATALOG}


def copy_project(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(ROOT, dest, ignore=COPY_IGNORE)


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _rename_header(path: Path, old: str, new: str) -> None:
    rows = _read_csv(path)
    out = []
    for row in rows:
        out.append({(new if k == old else k): v for k, v in row.items()})
    _write_csv(path, out)


def _drop_column(path: Path, column: str) -> None:
    rows = _read_csv(path)
    for row in rows:
        del row[column]
    _write_csv(path, rows)


def _mutate(project: Path, break_id: str) -> None:
    seeds = project / "seeds"
    if break_id == "renamed_column":
        _rename_header(seeds / "raw_orders.csv", "customer_id", "cust_id")
    elif break_id == "dropped_column":
        _drop_column(seeds / "raw_customers.csv", "email")
    elif break_id == "null_customer_ids":
        rows = _read_csv(seeds / "raw_customers.csv")
        rows[2]["id"] = ""
        _write_csv(seeds / "raw_customers.csv", rows)
    elif break_id == "duplicate_customers":
        rows = _read_csv(seeds / "raw_customers.csv")
        rows.extend(rows[4:7])
        _write_csv(seeds / "raw_customers.csv", rows)
    elif break_id == "text_in_amount":
        rows = _read_csv(seeds / "raw_payments.csv")
        rows[9]["amount_cents"] = "N/A"
        _write_csv(seeds / "raw_payments.csv", rows)
    elif break_id == "accepted_values_status":
        rows = _read_csv(seeds / "raw_orders.csv")
        rows[1]["status"] = "cancelled"
        _write_csv(seeds / "raw_orders.csv", rows)
    elif break_id == "broken_ref":
        src = project / "models" / "staging" / "stg_payments.sql"
        src.rename(project / "models" / "staging" / "stg_payment.sql")
    elif break_id == "filter_change":
        path = project / "models" / "staging" / "stg_orders.sql"
        text = path.read_text()
        old = "from {{ ref('raw_orders') }} as src"
        if old not in text:
            raise ValueError(f"{old!r} not in stg_orders.sql")
        path.write_text(text.replace(old, old + "\nwhere src.status = 'completed'", 1))
    elif break_id == "join_fanout":
        path = project / "models" / "marts" / "orders.sql"
        text = path.read_text()
        old = (
            "        sum(amount) as amount\n"
            "    from {{ ref('stg_payments') }}\n"
            "    group by order_id"
        )
        new = (
            "        amount as amount\n"
            "    from {{ ref('stg_payments') }}"
        )
        if old not in text:
            raise ValueError("payments aggregation block not found in orders.sql")
        path.write_text(text.replace(old, new, 1))
    elif break_id == "cdc_duplicate_lsn":
        rows = _read_csv(seeds / "raw_cdc_orders.csv")
        rows.append(dict(rows[10]))
        _write_csv(seeds / "raw_cdc_orders.csv", rows)
    elif break_id == "cdc_gap_lsn":
        rows = _read_csv(seeds / "raw_cdc_orders.csv")
        kept = [r for r in rows if not (40 <= int(r["lsn"]) <= 52)]
        _write_csv(seeds / "raw_cdc_orders.csv", kept)
    elif break_id == "watch_cdc_replay":
        rows = _read_csv(seeds / "raw_cdc_orders.csv")
        insert = next(row for row in rows if row["op"] == "I")
        replay = dict(insert)
        replay["lsn"] = str(max(int(row["lsn"]) for row in rows) + 1)
        rows.append(replay)
        _write_csv(seeds / "raw_cdc_orders.csv", rows)
    elif break_id == "watch_join_fanout":
        _mutate(project, "join_fanout")
        schema = project / "models" / "schema.yml"
        text = schema.read_text()
        old = (
            "  - name: orders\n"
            "    description: One row per order with the payments total. Payments are aggregated.\n"
            "    columns:\n"
            "      - name: order_id\n"
            "        data_tests: [unique, not_null]\n"
        )
        new = old.replace("data_tests: [unique, not_null]", "data_tests: [not_null]")
        if old not in text:
            raise ValueError("orders unique test block not found in schema.yml")
        schema.write_text(text.replace(old, new, 1))
    elif break_id == "watch_extra_column":
        rows = _read_csv(seeds / "raw_customers.csv")
        for row in rows:
            row["legacy_code"] = "LEGACY"
        _write_csv(seeds / "raw_customers.csv", rows)
    elif break_id == "watch_empty_cdc_day":
        rows = _read_csv(seeds / "raw_cdc_orders.csv")
        as_of = generate.AS_OF.isoformat()
        kept = [row for row in rows if not row["emitted_at"].startswith(as_of)]
        for index, row in enumerate(kept, start=1):
            row["lsn"] = str(index)
        _write_csv(seeds / "raw_cdc_orders.csv", kept)
    else:
        raise KeyError(f"Unknown dbt break {break_id!r}")


def prepare(project: Path, break_id: str | None, seed: int = generate.SEED) -> str:
    """Write a clean synthetic day, then apply `break_id`. Returns the kind."""
    if break_id is not None and break_id not in KINDS:
        raise KeyError(f"Unknown break {break_id!r}. Known: {', '.join(KINDS)}")
    if break_id in ("low_volume_today", "watch_low_volume"):
        scale = 0.08
    elif break_id == "watch_mild_dip":
        scale = 0.9
    else:
        scale = 1.0
    generate.write(project, seed=seed, today_scale=scale)
    kind = "ok" if break_id is None else KINDS[break_id]
    if kind == "dbt" or break_id in ("watch_cdc_replay", "watch_join_fanout", "watch_extra_column", "watch_empty_cdc_day"):
        _mutate(project, break_id)
    return kind


def run_loader(break_id: str) -> dict:
    return warehouse.run_loader(break_id)


def run_check(project: Path):
    return volume.check(project)
