# runtriage

**Find out why a pipeline run failed, in five lines.** runtriage reads a failed run from your orchestrator, works out which failure is the real one, and tells you the likely cause and what to do. Common errors are recognised offline by rules; the rest are meant for an LLM agent that investigates with read-only tools.

> **Status: v0.1, early.**
> - **Works and tested:** the neutral run record, the Dagster adapter, the dbt adapter, the rules layer, root-cause grouping, the five-line report, agent tools and guardrails, the GitHub Action.
> - **Sketch only:** the Airflow adapter is unit-tested with stand-in objects and has not been run against a real Airflow install.
> - **Not written yet:** the agent loop (`harness.run_agent`) and benchmark scoring. `--agent` currently falls back to rules-only results.
>
> Orchestrator vendors sell far more capable versions of this (Dagster+ AI, Astronomer's Otto). This project is a small, open implementation you can read end to end, with its accuracy and report length measured in the open.

```console
$ python demo_dagster/run_scenario.py rate_limit run.json
$ runtriage diagnose --run run.json
[1] rate_limited in raw_reviews (high confidence, via rules)
    `raw_reviews` failed: rate limited.
    Evidence: raw_reviews: RateLimitError: HTTP 429 Too Many Requests: retry after 60 seconds
    Fix: The API rejected the call for exceeding its rate limit. Retry with backoff, and check whether request volume or a shared quota changed.
    Also explains 3 downstream failed or skipped step(s).
```

## Design principles

1. **Five lines, not a page.** A diagnosis nobody reads is worth nothing. The visible report is capped at five short lines per root cause (verdict, summary, one piece of evidence, action, blast radius). Everything else is behind `--verbose` or a collapsed section.
2. **One report per root cause.** Failures explained by a failing upstream step are grouped under it.
3. **Honest about confidence.** A fix is stated only for high-confidence diagnoses. A symptom is labelled as a symptom.
4. **Rules before models.** Known errors cost nothing and need no API key.
5. **Read-only.** The agent's SQL is parsed and anything that is not a single `SELECT` is refused.

## How it works

```mermaid
flowchart LR
    D[Dagster run] --> A1[dagster adapter]
    F[Airflow callback] --> A2[airflow adapter<br/>sketch]
    B[dbt run files] --> A3[dbt adapter]
    A1 --> R[Run record<br/>steps, status, error, upstream]
    A2 --> R
    A3 --> R
    R --> G[Root-cause grouping]
    G --> U{Rules: known error?}
    U -- yes --> O[Five-line report]
    U -- symptom or unknown --> H[Agent harness<br/>to be written]
    H --> O
```

Every orchestrator records the same basics for a run: steps, status, the error, and what depends on what. An adapter converts those into a small JSON **run record** ([format](src/runtriage/adapters/record.py)); everything after that is orchestrator-neutral.

| Module | What it does |
|---|---|
| `adapters/record.py` | The run record format and loader |
| `adapters/dagster.py` | Builds a record from a Dagster run result: failed steps, the underlying exception, the user-code location, the asset graph |
| `adapters/airflow.py` | Builds a record from an `on_failure_callback` context (sketch) |
| `adapters/dbt.py` | Reads `run_results.json`, `manifest.json` and `dbt.log`; detects parse errors |
| `lineage.py` | Groups cascades under their root failure |
| `rules.py` | Error signatures: generic (rate limit, credentials, timeout, connection, memory, missing field, empty input) and per warehouse (DuckDB, Postgres, BigQuery, Snowflake, ClickHouse) |
| `report.py` | Five-line text, markdown and JSON output |
| `tools.py`, `guardrails.py`, `knowledge.py`, `harness.py` | Agent tools, read-only and budget checks, BM25 search over docs and incident notes, provider interface and prompt |

## Quickstart

```bash
pip install git+https://github.com/YOUR_GITHUB_USER/runtriage
```

**Dagster** (in a failure hook, sensor or script):

```python
from runtriage.adapters.dagster import record_from_result
from runtriage.adapters.record import write_record

result = dagster.materialize(assets, raise_on_error=False)
write_record(record_from_result(result, assets), "run.json")
# then: runtriage diagnose --run run.json
```

Limits: single-key assets, in-process run results. Reading runs from a deployed Dagster instance is on the roadmap.

**dbt:**

```bash
dbt build || runtriage diagnose --project-dir .
```

**Anything else:** write the [run record](src/runtriage/adapters/record.py) JSON yourself and pass it with `--run`.

**GitHub Actions:** see [`examples/dbt-ci-with-runtriage.yml`](examples/dbt-ci-with-runtriage.yml). The rules layer needs no secrets, so it also works on pull requests from forks.

## Demo results (rules layer only)

Dagster demo ([`demo_dagster/`](demo_dagster/)): a four-asset pipeline that ingests reviews from a simulated API, cleans them, loads them and summarises them. The API is a stand-in that misbehaves on demand; it is not a real connector.

| Scenario | Where the problem starts | What the rules layer says | Verdict |
|---|---|---|---|
| rate_limit | raw_reviews | rate_limited in raw_reviews, high | Correct |
| expired_token | raw_reviews | auth_failed in raw_reviews, high | Correct |
| renamed_field | raw_reviews (the API renamed a field) | bad_payload in clean_reviews, medium, "cause probably upstream" | Right symptom, one step downstream of the cause |
| empty_response | raw_reviews (the API returned nothing) | empty_input in reviews_table, low, "cause probably upstream" | Right symptom, two steps downstream of the cause |

dbt demo ([`demo_dbt/`](demo_dbt/), run with `runtriage bench`): 3 of 6 correct, 2 symptoms found one level downstream, 1 that needs git history. One is confidently wrong about the location: a type error raised in `orders` that originates in the view `stg_payments`.

The cases the rules cannot finish are the ones the agent is for. Scoring is not automated yet.

## Roadmap

- [ ] Agent loop with a Mistral, OpenAI or Anthropic provider
- [ ] Benchmark scoring for both demos: accuracy **and** visible report length
- [ ] Run the Airflow adapter against a real Airflow install, with a demo DAG
- [ ] Dagster: read runs from a deployed instance; multi-assets; captured logs
- [ ] A Dagster pipeline with dbt assets downstream of ingestion (cross-tool failures)
- [ ] Recurrence line from incident notes ("seen twice before; last fix: ...")
- [ ] Evidence providers for ingestion tools (Airbyte, Fivetran) and cloud jobs
- [ ] Embedding search alongside BM25
- [ ] Notifiers: Slack, ticket comment

## Contributing

Good first contributions: a failure scenario, an error signature with a test, or an adapter for another orchestrator (one file that returns a run record).

```bash
pip install -e ".[dev]"            # core + tests
pip install dagster                # for the Dagster demo tests
pip install dbt-core dbt-duckdb    # for the dbt demo tests (a separate environment avoids dependency conflicts)
python -m pytest
```

Incident notes in `demo_dbt/incidents/` are synthetic.

## Licence

Apache 2.0
