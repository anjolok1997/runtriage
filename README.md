# dbtriage

**Find out why a dbt run failed.** Run one command after `dbt build` fails. Common errors are explained instantly and offline by a rules layer; the rest go to an LLM agent that investigates with read-only tools, your project docs and your team's past incidents.

> **Status: v0.1, early.** The rules layer, collector, tools, guardrails, knowledge index, GitHub Action and benchmark work and are tested. The agent loop is not implemented yet (see [Roadmap](#roadmap)), so `--agent` currently falls back to rules-only results.

```console
$ dbt build          # something fails
$ dbtriage diagnose
[1] missing_column in stg_orders.customer_id  (confidence: high, via rules)
    `stg_orders` failed: missing column.
    evidence: Binder Error: Referenced column "customer_id" not found in FROM clause!
              Candidate bindings: "cust_id", "order_date"
    fix: Check whether the upstream source renamed or dropped `customer_id`. If it was renamed, map the new name in the staging model.
    also explains 11 downstream failed or skipped node(s): orders, customers, ...
    -> Fix proposed: review and apply.
```

## Why

When a dbt run fails, the on-call engineer opens the log, scrolls past the noise, works out which failure is the real one and which are downstream, checks lineage, queries upstream tables, and searches Slack for the last time this happened. dbtriage does that first pass for you.

- **No setup.** It reads the files dbt already writes (`target/run_results.json`, `target/manifest.json`, `logs/dbt.log`), so it works with any adapter.
- **Works without an API key.** Known error signatures for DuckDB, Postgres, BigQuery, Snowflake and ClickHouse are matched offline, for free.
- **Finds the root, not the symptoms.** Failures explained by a failing ancestor are grouped under one diagnosis.
- **Honest about confidence.** A fix is proposed only for high-confidence diagnoses. A failing test is reported as a symptom that needs investigation, not as a cause.
- **Safe by design.** The agent's SQL goes through `dbt show` using your own profile, and a parser refuses anything that isn't a single `SELECT`. A no-data mode allows only aggregate queries, so row values never reach the model.

## Quickstart

```bash
pip install git+https://github.com/YOUR_GITHUB_USER/dbtriage
cd your-dbt-project
dbt build || dbtriage diagnose
```

Options: `--format text|markdown|json`, `--output FILE`, `--project-dir`, `--target-dir`, `--log`.

### In GitHub Actions

```yaml
- run: dbt build
- if: failure()
  uses: YOUR_GITHUB_USER/dbtriage@v0.1.0
```

The diagnosis is posted as a pull request comment and added to the job summary. The rules layer needs no secrets, so it also works on pull requests from forks. Full example: [`examples/dbt-ci-with-dbtriage.yml`](examples/dbt-ci-with-dbtriage.yml).

## How it works

```mermaid
flowchart LR
    A[dbt run fails] --> B[Collector<br/>run files, log, manifest]
    B --> C{Rules layer<br/>known error?}
    C -- yes --> E[Report<br/>cause, evidence, fix]
    C -- symptom or unknown --> D[Agent harness<br/>tools + retrieval]
    D --> E
    E --> F[Terminal / PR comment]
```

| Module | What it does |
|---|---|
| `collector.py` | Parses dbt's artifacts, detects parse errors and stale results, groups cascades by lineage |
| `rules.py` | Error signatures per adapter; failing tests mapped to likely causes |
| `knowledge.py` | BM25 search over model docs (from the manifest) and an `incidents/` folder of past incident notes |
| `tools.py` | Agent tools: failure summary, logs, lineage, model SQL, git diff, read-only SQL, knowledge search |
| `guardrails.py` | Read-only SQL check, step cap, token and cost budget |
| `harness.py` | Provider interface, system prompt, structured-answer validation, trace log, agent loop (to do) |
| `report.py` | Text, markdown and JSON output, with confidence routing |

## Benchmark

`dbtriage bench` copies the [demo dbt project](demo/) (DuckDB, runs anywhere), injects a known failure from [`scenarios/`](scenarios/), commits it with git so the change is visible, runs `dbt build` and records the diagnosis next to the ground truth.

Current results, **rules layer only**:

| Scenario | Difficulty | Expected | Rules layer says | Notes |
|---|---|---|---|---|
| renamed_column | easy | missing_column in stg_orders | missing_column in stg_orders, high | Correct |
| null_ids | medium | source_data_nulls in raw_customers | source_data_nulls in stg_customers, low | Symptom found; root is one level upstream |
| duplicate_customers | medium | source_data_duplicates in raw_customers | source_data_duplicates in stg_customers, low | Symptom found; root is one level upstream |
| text_in_amount | easy | type_mismatch in stg_payments | type_mismatch in **orders**, high | **Confidently wrong about the location**: stg_payments is a view, so the error only surfaces when orders is built |
| filter_change | hard | logic_change in stg_orders | test_failure, low | Needs git: nothing errors, only a row-count test fails |
| broken_ref | easy | missing_relation in orders | missing_relation in orders, high | Correct, from the log (dbt fails before writing results) |

The scenarios the rules layer can't solve are the ones the agent is for. Scoring (`bench.score`) is not implemented yet.

## Incident notes

Put markdown files in an `incidents/` folder in your project. The agent searches them alongside your model docs. The notes in [`demo/incidents/`](demo/incidents/) are **synthetic**, written for the demo.

## Roadmap

- [ ] Agent loop (`harness.run_agent`) with a Mistral, OpenAI or Anthropic provider
- [ ] Benchmark scoring, and published agent results next to rules-only results
- [ ] Lower confidence when an error surfaces in a model built on views (the text_in_amount case)
- [ ] Embedding search alongside BM25 (Hugging Face model, hybrid scoring)
- [ ] Write a confirmed diagnosis back to `incidents/` (`dbtriage confirm`)
- [ ] Test proposed fixes in a scratch schema before suggesting them
- [ ] Triggers: dbt Cloud webhooks, Dagster sensor, Airflow callback. Notifiers: Slack, GitHub issues
- [ ] Context providers: Airbyte or Fivetran sync status, [whatbreaks](https://pypi.org/project/whatbreaks/) blast radius
- [ ] More scenarios, including cross-system and multi-cause failures

## Related tools

[Recce](https://github.com/DataRecce/recce), [whatbreaks](https://pypi.org/project/whatbreaks/) and PipeRider review a change **before** it merges: what could break, or what data changed. dbtriage works **after** a run fails: why it broke. They complement each other.

## Contributing

The easiest contribution is a new failure scenario: copy a file in `scenarios/`, describe the edit and the expected root cause, and run `dbtriage bench`. New error signatures for other adapters go in `rules.py` with a test in `tests/test_rules.py`.

```bash
pip install -e ".[dev]"
python scripts/generate_seeds.py   # regenerate demo data (deterministic)
python -m pytest
dbtriage bench
```

## Licence

Apache 2.0
