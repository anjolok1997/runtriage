# demo_shop

A synthetic e-commerce pipeline used as a live demo and as the project the
failure zoo breaks. Customers, orders, payments, and a CDC-style change feed
come from a seeded generator. Nothing in it is a real person or a real order.

Daily volumes are small on purpose (about 10 orders on a weekend day, about 25
on a weekday) so a DuckDB build finishes in seconds. The shape — quieter
weekends, a contiguous LSN stream, payments that sometimes split — is what the
breaks depend on.

This is not a production pipeline, and runtriage is not claiming results on one.

## DuckDB (no Docker)

From the repo root, with dbt installed (`pip install -e ".[dbt]"`):

```bash
python demo_shop/generate.py
cd demo_shop && dbt build
```

Break one thing and diagnose it. Tracked files are not edited; the broken
project is written under `demo_shop/.runs/<id>/`.

```bash
python demo_shop/run_scenario.py --list
python demo_shop/run_scenario.py renamed_column
runtriage diagnose --project-dir demo_shop/.runs/renamed_column

python demo_shop/run_scenario.py warehouse_quota run.json
runtriage diagnose --run run.json
```

`renamed_column` is a real edit of the generated seed, then a real `dbt build`.
`warehouse_quota` is a fault raised by the loader (`demo_shop/warehouse.py`):
a local DuckDB file has no credit quota, so quota, credentials, permission,
timeout, connection, memory, and planted ticket text are executed as code on
every run, using the wording those systems emit. They are not checked-in JSON.

## Postgres

Docker Compose starts Postgres 16 and runs the same dbt project against it.
The database password `shop` is a local demo password.

```bash
docker compose -f demo_shop/docker-compose.yml up --build
```

The image installs `dbt-postgres`. Without Docker, the same target is:

```bash
pip install "dbt-postgres>=1.9" "psycopg2-binary>=2.9"
SHOP_TARGET=postgres python demo_shop/up.py
```

Postgres has to be listening on `localhost:5432` with user `shop`, password
`shop`, database `shop`. Override with `SHOP_PGHOST`, `SHOP_PGPORT`,
`SHOP_PGUSER`, `SHOP_PGPASSWORD`, and `SHOP_PGDATABASE`.

## Dagster

`demo_shop/pipeline.py` is two assets: `extract_shop` (the loader boundary)
and `shop_dbt`. With Dagster installed:

```bash
python demo_shop/run_scenario.py --dagster warehouse_quota run.json
```

Or, from `demo_shop` after `python generate.py`:

```bash
dagster dev -f pipeline.py
```

`SHOP_BREAK` selects a loader fault. `SHOP_TARGET` selects duckdb or postgres.

## Breaks

`python demo_shop/run_scenario.py --list` prints every id. Data and SQL breaks
mutate the generated project and run dbt. The volume break builds a quiet day
and runs the same row-count check as `runtriage check`. Loader faults raise.

`demo_shop/breaks.py` is also the breaker protocol `runtriage bench` loads when
a case file sets `break:`. See that module's docstring.

## Score the breaks

The labelled set is `scenarios/zoo.yml`. What a case file must contain, and
how to point the same command at your own failures, is
[docs/evals.md](../docs/evals.md).

```bash
runtriage bench --scenarios demo_shop/scenarios --project demo_shop \
  --check-baseline demo_shop/baseline_rules.json
```

A green build can still be wrong. `runtriage watch .` (from this directory,
after `dbt build`) looks for a volume drop, a replayed CDC insert, a join
that multiplied rows, an undocumented column, and a day of orders with no
CDC events. The labelled set, including two clean days that must stay quiet:

```bash
runtriage bench --scenarios demo_shop/watch_cases --project demo_shop \
  --check-baseline demo_shop/baseline_watch.json
```
