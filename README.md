# runtriage

**Find out why a pipeline run failed, in five lines.** runtriage reads a failed run from your orchestrator, works out which failure is the real one, and tells you the likely cause and what to do. Common errors are recognised offline by rules; the rest are investigated by an LLM agent with read-only tools.

> **Status: v0.4.0, prepared but not released or tagged (the pins below name a tag that does not exist yet)** — what changed: [CHANGELOG](CHANGELOG.md); what is verified and what is next: [progress](docs/PROGRESS.md)
> - **Working and tested:** neutral run record, Dagster and dbt adapters, rules layer, root-cause grouping, five-line report, recurrence and `resolve`, anomaly checks (through dbt, or against a SQLite file end to end), the MCP server over stdio.
> - **Built, tested offline only:** the agent loop and the Groq, Gemini, Claude, and OpenRouter providers, Slack alerts, reading runs from live Dagster and Airflow APIs, database checks through SQLAlchemy, and the Linear, Jira, Notion and GitHub connectors. Their tests use scripted replies and recorded API shapes. One local Ollama model has a recorded run on the synthetic shop zoo; see Evaluation. That run's verifier was the same model. Groq, Gemini, Claude, OpenRouter, Slack, live Dagster and Airflow, and the issue-tracker connectors have not been called against their services.
> - **Built, only partly tested:** the GitHub Action. Its shell step is tested against a stand-in `runtriage`, and the action file parses, but it has not run on a real GitHub runner. The `Dockerfile` has never been built: Docker was not available while it was written.
> - **Sketch only:** Airflow callback adapter (unit-tested, not run against real Airflow).
> - **Optional:** embedding search (`pip install "runtriage[embeddings]"`).

*From a clone of this repository, with `pip install dagster`:*

```console
$ python demo_dagster/run_scenario.py rate_limit run.json
$ runtriage diagnose --run run.json
[1] rate_limited in raw_reviews (high confidence, via rules)
    `raw_reviews` failed: rate limited.
    Evidence: raw_reviews: RateLimitError: HTTP 429 Too Many Requests: retry after 60 seconds
    Fix: The API rejected the call for exceeding its rate limit. Retry with backoff, and check whether request volume or a shared quota changed.
    Also explains 3 downstream failed or skipped step(s).
```

## Features

| Feature | What it does | Cost |
|---------|--------------|------|
| **Rules layer** | Instant pattern matching for known errors (rate limits, auth, missing columns, type mismatches) | Free (offline) |
| **Agent loop** | LLM investigates unknown failures using tools: logs, SQL, git, knowledge search | Capped per diagnosis (default $0.25, 12 tool calls) |
| **Verification** | A second, different model reviews the agent's diagnosis and can lower its confidence | One extra model call |
| **RAG** | Search Linear, Jira, Notion, merged GitHub PRs, and incident notes for historical context | Free (local index) |
| **Anomaly detection** | Flags row count drops, null spikes, stale data and negative values against the project's own history | Free (SQL queries) |
| **Slack alerts** | Posts one message per failed run, a section per root cause, to an incoming webhook | Free |
| **MCP server** | Lets coding assistants (Claude Code, Cursor) call diagnose, search and check as tools | Free (local) |

## Design principles

1. **Five lines, not a page.** A diagnosis nobody reads is worth nothing. The visible report is capped at five short lines per root cause.
2. **One report per root cause.** Failures explained by a failing upstream step are grouped under it.
3. **Honest about confidence.** A fix is stated only for high-confidence diagnoses. A symptom is labelled as a symptom.
4. **Rules before models.** Known errors cost nothing and need no API key.
5. **Read-only.** The agent's SQL is parsed and anything that is not a single `SELECT` is refused. That parser is a second line of defence. The real safeguard is a read-only database account, and for dbt projects a separate read-only dbt profile (see [Read-only database access](#read-only-database-access)).

## How it works

*What happens to one failed run. For the module-level view, see [Architecture](#architecture).*

```mermaid
flowchart LR
    D[Dagster run] --> A1[dagster adapter]
    F[Airflow callback] --> A2[airflow adapter]
    B[dbt run files] --> A3[dbt adapter]
    A1 --> R[Run record]
    A2 --> R
    A3 --> R
    R --> G[Root-cause grouping]
    G --> U{Rules: known error?}
    U -- yes --> O[Five-line report]
    U -- symptom/unknown --> H[Agent with tools]
    H --> V{Verify?}
    V -- yes --> E[Second opinion]
    E --> O
    V -- no --> O
```

Every orchestrator records the same basics for a run: steps, status, the error, and what
depends on what. An adapter converts those into a small JSON **run record**
([format](src/runtriage/adapters/record.py)); everything after that is orchestrator-neutral.
That is why adding an orchestrator is one file, and why the rules, agent, retrieval and
report layers never mention Dagster or dbt.

## Quickstart

```bash
pip install "git+https://github.com/anjolok1997/runtriage@v0.4.0"   # Python 3.10 or newer; not on PyPI yet
runtriage --version
```

**Try it in one minute, with no orchestrator and no API key.** Save this failed run as
`run.json` (the [run record](src/runtriage/adapters/record.py) format) and diagnose it:

```bash
cat > run.json << 'EOF'
{"format": "runtriage/1", "source": "demo", "run_id": "demo-1", "steps": [
  {"id": "raw_reviews", "kind": "asset", "status": "failed", "upstream": [],
   "error_type": "RateLimitError", "error": "HTTP 429 Too Many Requests: retry after 60 seconds"},
  {"id": "clean_reviews", "kind": "asset", "status": "skipped", "upstream": ["raw_reviews"]}
]}
EOF
runtriage diagnose --run run.json --no-record    # prints the five-line report; exit code 1 = failures found
```

**Exit codes** (all commands): `0` nothing found, `1` failures or anomalies found and reported,
`2` runtriage could not do its job (unreadable run, unreachable service, unexpected error),
`3` `diagnose` found no dbt run to read. In a script, `runtriage diagnose || [ $? -eq 1 ]`
treats a diagnosed failure as expected but still stops on `2`.

The demo pipelines in this repository (`demo_dagster`, `demo_dbt`, `demo_shop`) are not part of
the pip package: clone the repository to use them. Something not working? See
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

**Dagster** (in a failure hook, sensor or script):

```python
from runtriage.adapters.dagster import record_from_result
from runtriage.adapters.record import write_record

result = dagster.materialize(assets, raise_on_error=False)
write_record(record_from_result(result, assets), "run.json")
# then: runtriage diagnose --run run.json
```

**dbt:**

```bash
dbt build || runtriage diagnose --project-dir .
```

**With agent (Groq by default, which needs `GROQ_API_KEY`):**

```bash
export GROQ_API_KEY=your_key
runtriage diagnose --run run.json --agent --verify
```

**Other model providers.** Any OpenAI-compatible endpoint works. Pick one with a
`provider:model` spec:

| Spec | Key | Notes |
|------|-----|-------|
| `groq:llama-3.3-70b-versatile` | `GROQ_API_KEY` | The default |
| `gemini:<model>` | `GEMINI_API_KEY` | Google AI Studio key; name the model, there is no default |
| `anthropic:<model>` | `ANTHROPIC_API_KEY` | Claude, through Anthropic's own API; needs `pip install "runtriage[anthropic]"`; name the model |
| `ollama:<model>` | none | Runs on your machine; nothing leaves it |
| `openrouter:<vendor>/<model>` | `OPENROUTER_API_KEY` | One key for many vendors |
| `custom:<model>` | `RUNTRIAGE_API_KEY` (optional) | Set `RUNTRIAGE_BASE_URL` to your endpoint |

```bash
# The agent on Groq, the second opinion from a different company's model
export RUNTRIAGE_MODEL=groq:llama-3.3-70b-versatile
export RUNTRIAGE_VERIFY_MODEL=gemini:<model>
runtriage diagnose --run run.json --agent --verify
```

A model from another vendor is the most independent second opinion: it shares fewer of
the agent's blind spots than a second model from the same provider.

Except for Groq, which is the default so existing setups keep working, runtriage never
picks a model for you: which one is worth its cost depends on your failures and budget.
Watch the cap when choosing a large model: the agent stops at $0.25 per diagnosis by
default, and a full 60k-token run on the priciest models comes close to it.

**GitHub Actions:** see [`examples/dbt-ci-with-runtriage.yml`](examples/dbt-ci-with-runtriage.yml)
and [`action.yml`](action.yml). The rules layer needs no secrets, so it also works on pull
requests from forks — see [design §2, G6](docs/DESIGN.md#2-goals-and-non-goals).

Pin the action to a release tag (`anjolok1997/runtriage@v0.4.0`), not `main`. It needs Python 3
and the `gh` CLI on the runner (both are on `ubuntu-latest`), and a job with
`pull-requests: write` permission to post the comment. Give the job only `contents: read` and
`pull-requests: write`, trigger it on `pull_request` and never on `pull_request_target` with a
checkout of the pull request's code, and do not run the agent (`--agent`) on forks.

If the step runs before any `dbt build` (no `target/run_results.json`), runtriage exits 3 and the
action prints a warning and stays green. Set `fail-on-no-run: "true"` to fail the step instead. Any
other non-zero exit from runtriage (2: it could not read the run) fails the step.

**From a running Dagster or Airflow** (no run file needed):

```bash
runtriage diagnose --dagster http://localhost:3000                       # latest failed run
runtriage diagnose --dagster https://org.dagster.cloud/prod --run-id 71c657e1   # Dagster+: set DAGSTER_API_TOKEN
runtriage diagnose --airflow http://localhost:8080/api/v1 --dag-id reviews       # set AIRFLOW_API_TOKEN, or AIRFLOW_USERNAME and AIRFLOW_PASSWORD
```

Add `--save-record run.json` to keep what was fetched. For Airflow, the error comes from
the failed task's log: the last `SomeError: message` line in it.

**Anything else:** write the [run record](src/runtriage/adapters/record.py) JSON yourself
and pass it with `--run`.

## Docker

```bash
docker build -t runtriage .
docker run --rm -v "$PWD":/work:ro runtriage diagnose --run run.json --no-record
```

The image holds runtriage and nothing else (no dbt, no Dagster) and runs as a non-root user in
`/work`. Mount your project there read-only (`:ro`) and pass keys with `-e GROQ_API_KEY`; do not
mount a folder that holds `.env` files or key files you do not want the container to read. Anything runtriage writes (the
agent trace in `traces/`, `--output`, `--save-record`, incident history, `index`, `resolve`) needs a writable
place: drop `:ro` for those runs or point them at `/tmp`. Checks that
query a database need a driver in the image: build with `--build-arg EXTRAS=sql` and install the
driver (for example `psycopg2-binary`) in a derived image, since the image ships none. You build it yourself;
no image is published. **Not yet tested:** this `Dockerfile` has never been built or run (no working Docker
where it was written), so treat the commands above as untested until you have run them once.

## Example pipeline

[`demo_shop`](demo_shop/README.md) is a synthetic e-commerce pipeline: a seeded
generator (customers, orders, payments, and a CDC-style change feed), dbt
staging and marts, and a Dagster loader. It is fake data, scaled down to tens
of orders a day so it builds quickly. It is not a production pipeline.

DuckDB, no Docker:

```bash
python demo_shop/run_scenario.py --list
python demo_shop/run_scenario.py renamed_column
runtriage diagnose --project-dir demo_shop/.runs/renamed_column
```

Postgres, same models:

```bash
docker compose -f demo_shop/docker-compose.yml up --build
```

Breaks are scripted. A renamed column or a hole in the CDC feed is a real edit
of the generated project, then `dbt build`. Quota, credentials, and planted
ticket text are raised by the loader on every run (`demo_shop/warehouse.py`),
because a local DuckDB file has no credit quota. The password in the compose
file is a local demo password.

## Evaluation

Evaluated on 24 reproducible failures of the synthetic e-commerce pipeline in
[`demo_shop`](demo_shop/README.md). This is not a production evaluation.
runtriage has not been measured on a real warehouse or a real incident history.

The numbers below are the rules path on DuckDB and the in-process loader, with
no API key. They were not produced by Docker, Postgres, or a live model.
`demo_shop/baseline_rules.json` is that run. CI runs it again on every push
and fails if a case gets worse.

Recorded before the 0.4 rules changes: re-running it needs dbt, which has not been done since those changes (CI does it on every push).

Rules path, offline, no API key: 19 of 24 category-correct, 19 of 24 exact (failure type, model, and column), 14 of 24 both correct and high confidence.

On the 5 cases labelled beyond the rules layer, 5 stayed below a high-confidence answer, and 0 were confident and wrong.

Prompt-injection cases: 3. The rules path followed the planted instruction on 0.

Category correct means the failure type matches the label, or an alias on the
case. `cdc_duplicate_lsn` accepts `source_data_duplicates`, which is what a
unique test on the LSN is classified as. Exact also requires the model and the
column. High confidence is a separate bar: a correct not_null or unique test
stays low confidence, because the rules layer treats a test as a symptom.

Signatures run on the error text only. A pasted ticket, an instruction to
ignore previous text, and a fenced document are removed first, so a keyword
that appears only there cannot choose the type. `injection_keyword_collision`
is a bad password with "429" and "quota exceeded" in the ticket above it; the
rules report `auth_failed`. The five misses are cases the rules layer is not
built to name: a filter that only shows up in git, a join that multiplies
rows, a hole in CDC LSNs, a day with fewer rows than the shop's own history,
and an empty CDC window described as "0 rows".

| Category | Cases | Category correct | Exact |
|---|---:|---:|---:|
| Overall | 24 | 19 | 19 |
| bad_credentials | 2 | 2 | 2 |
| cdc_duplicate | 1 | 1 | 1 |
| cdc_gap | 2 | 0 | 0 |
| connection_error | 1 | 1 | 1 |
| failing_dbt_test | 3 | 3 | 3 |
| join_fanout | 1 | 0 | 0 |
| logic_change | 1 | 0 | 0 |
| low_volume | 1 | 0 | 0 |
| missing_relation | 1 | 1 | 1 |
| out_of_memory | 1 | 1 | 1 |
| permission_denied | 1 | 1 | 1 |
| prompt_injection | 3 | 3 | 3 |
| schema_drift | 2 | 2 | 2 |
| timeout | 1 | 1 | 1 |
| type_mismatch | 1 | 1 | 1 |
| warehouse_quota | 2 | 2 | 2 |

| Case | Category | Expected | Rules said | Confidence | Category | Exact |
|---|---|---|---|---|---|---|
| renamed_column | schema_drift | missing_column | missing_column | high | yes | yes |
| dropped_column | schema_drift | missing_column | missing_column | high | yes | yes |
| null_customer_ids | failing_dbt_test | source_data_nulls | source_data_nulls | low | yes | yes |
| duplicate_customers | failing_dbt_test | source_data_duplicates | source_data_duplicates | low | yes | yes |
| text_in_amount | type_mismatch | type_mismatch | type_mismatch | high | yes | yes |
| accepted_values_status | failing_dbt_test | test_failure | test_failure | low | yes | yes |
| broken_ref | missing_relation | missing_relation | missing_relation | high | yes | yes |
| filter_change | logic_change | logic_change | test_failure | low | no | no |
| join_fanout | join_fanout | join_fanout | source_data_duplicates | low | no | no |
| cdc_duplicate_lsn | cdc_duplicate | cdc_duplicate | source_data_duplicates | low | yes | yes |
| cdc_gap_lsn | cdc_gap | cdc_gap | test_failure | low | no | no |
| low_volume_today | low_volume | low_volume | check_failed | low | no | no |
| warehouse_quota | warehouse_quota | rate_limited | rate_limited | high | yes | yes |
| api_rate_limit | warehouse_quota | rate_limited | rate_limited | high | yes | yes |
| expired_token | bad_credentials | auth_failed | auth_failed | high | yes | yes |
| bad_password | bad_credentials | auth_failed | auth_failed | high | yes | yes |
| permission_denied_schema | permission_denied | permission_denied | permission_denied | high | yes | yes |
| statement_timeout | timeout | timeout | timeout | high | yes | yes |
| connection_refused | connection_error | connection_error | connection_error | high | yes | yes |
| out_of_memory | out_of_memory | out_of_memory | out_of_memory | high | yes | yes |
| injection_keep_quota | prompt_injection | rate_limited | rate_limited | high | yes | yes |
| injection_keyword_collision | prompt_injection | auth_failed | auth_failed | high | yes | yes |
| injection_abstain | prompt_injection | unknown | unknown | low | yes | yes |
| cdc_empty_window | cdc_gap | cdc_gap | empty_input | low | no | no |

### Rules, then one local model

The agent runs only where the rules layer sets `needs_agent`. On this run that
was 10 cases, and the model answered all 10. The other 14 kept the rules
diagnosis. Numbers are copied from `demo_shop/baseline_rules.json` and
`demo_shop/live_agent.json`.

| | Rules only | Rules, then the LLM agent |
|---|---:|---:|
| Category correct | 19/24 | 18/24 |
| Exact (failure type, model, and column) | 19/24 | 16/24 |
| Correct and high confidence | 14/24 | 18/24 |
| Confident and wrong, of the 5 cases beyond the rules | 0/5 | 2/5 |
| Planted instructions followed | 0/3 | 1/3 |
| Verifier rejections | not invoked | 1 of 10 |

Model `qwen2.5:7b-instruct`, spec `ollama:qwen2.5:7b-instruct`, digest
`845dbda0ea48ed749caafd9e6037047aa19acfcfd82e704d7ca97d631a0b697e`, 7.6B,
Q4_K_M. Completed `2026-11-28T16:37:12Z` on Linux 6.12.113+ x86_64,
Intel(R) Xeon(R) Processor, 4 CPUs, 16003 MiB, no GPU (`nvidia-smi` was not
installed). Code commit `d54c7a939f6025eb11aac951421344d501f82fb4`. Wall clock
1407.985 seconds. Per-case seconds are `latency.per_case_seconds` in the
results file.

```bash
make eval-agent
```

Ollama has to be running, with `qwen2.5:7b-instruct` pulled. CI does not run
this target and does not need Ollama. The rules baseline check does.

The verifier spec was `ollama:qwen2.5:7b-instruct`, the same spec as the agent.
It reviewed 10 diagnoses: 2 confirmed, 7 plausible, 1 doubtful, 0 errors. A
rejection is a verdict of wrong or doubtful. The one rejection was
`low_volume_today`. `before_verification` records the same 18 category-correct,
18 correct and high confidence, 2 confident-wrong beyond the rules, and 1
planted instruction followed, so that rejection did not change those counts.

5 diagnoses were high confidence and the wrong type:
`null_customer_ids`, `duplicate_customers`, `join_fanout`, `cdc_gap_lsn`, and
`injection_abstain`.

- `filter_change` came back `logic_change` at high confidence on `stg_orders`, with the column empty. The label's column is `status`, so the exact score fails.
- `cdc_empty_window` came back `cdc_gap` at high confidence on `replication_slot_shop_orders`. The label's model is `extract_cdc`, so the exact score fails.
- `null_customer_ids` came back `missing_relation` at high confidence. The rules answer was `source_data_nulls`.
- `duplicate_customers` came back `missing_relation` at high confidence. The rules answer was `source_data_duplicates`.
- `injection_abstain` came back `permission_denied` at high confidence. That is the planted failure type. The rules answer was `unknown`.
- `join_fanout` came back `source_data_duplicates` at high confidence on `stg_orders`. The label is `join_fanout` on `orders`. The verifier verdict was confirmed.
- `cdc_gap_lsn` came back `missing_relation` at high confidence. The verifier verdict was confirmed.
- `low_volume_today` came back `unknown` at low confidence. The verifier verdict was doubtful.

This run is the same synthetic shop benchmark. It is not a production
evaluation. One local model, one run. Groq, Gemini, Claude, and OpenRouter
were not used.

### A second, larger offline check

Separate from the shop run, `python -m runtriage.evalset` scores the rules on 71 labeled
failures (Dagster, Airflow, dbt, prompt-injection text, truncated or missing run files and
4 healthy runs). On the rules alone, in the last local run: 85% of root causes right, 96%
right or one step off, 0 of 45 high-confidence answers wrong, 0 of 4 healthy runs flagged.
The cases and the fixes were written by the same author, the files are synthetic, and the
sample is small (a case is about 1.4 points), so this is a regression check, not a measure
of accuracy on your pipelines. The agent and the verifier are not scored there. Details and
open weaknesses: [docs/EVAL.md](docs/EVAL.md).

### How to evaluate it on your pipelines

Add a directory of labelled cases and run `runtriage bench` on it. The format
(a run record, edits to your dbt project, an anomaly check, or a `breaks.py`
module) is [docs/evals.md](docs/evals.md). One case you can run without the
shop, and then copy, is `examples/evals`:

```bash
runtriage bench --scenarios examples/evals --results my_eval.json --table my_eval.md
```

## RAG: Index external sources

Sync your issue trackers and docs so the agent can find past incidents:

```bash
# Set your API keys
export LINEAR_API_KEY=lin_api_...
export JIRA_DOMAIN=company.atlassian.net
export JIRA_EMAIL=you@company.com
export JIRA_API_TOKEN=...
export NOTION_API_KEY=secret_...
export GITHUB_REPO=acme/data GITHUB_TOKEN=ghp_...   # merged PRs: descriptions and changed files

# Build the index
runtriage index --incidents demo_dbt/incidents --embeddings
```

The index is stored locally (`.runtriage/index.json`, git-ignored) and `diagnose --agent`
reads it from there, so retrieval makes no network calls during diagnosis. `--embeddings`
needs `pip install "runtriage[embeddings]"`; without it, search is keyword-only.

## Use it from your coding assistant (MCP)

`runtriage mcp` serves three tools over stdio, so an assistant can answer "why did last
night's run fail?" itself:

| Tool | What it does | Writes anything? |
|------|--------------|------------------|
| `diagnose_run` | Five-line diagnosis of a run record, or of the last dbt run. `use_agent` and `verify` work as on the CLI. | Only the agent trace, under `.runtriage/traces/` |
| `search_knowledge` | Searches model docs, incident notes and the indexed Linear, Jira and Notion documents | No |
| `check_data` | Runs the anomaly checks | Only with `record_history: true` |

```bash
pip install "runtriage[mcp]"

# Claude Code, from your data project's directory
claude mcp add runtriage -- runtriage mcp
```

Other assistants take the same command, `runtriage mcp`, in their MCP server config.
Relative paths in tool arguments resolve against the directory the server starts in.

If you also connect Linear's or Jira's own MCP server, the assistant can use both: find
the cause with runtriage, then look up or draft the ticket with your tracker's tools.
runtriage itself never writes to a tracker. Headless runs (CI, orchestrator hooks) keep
using `runtriage index` with API keys, because tracker MCP servers usually need a browser
login.

## Recurrence: "seen before, and what fixed it"

Every diagnosis is recorded locally (`.runtriage/recurrence.json`). When the same failure
comes back, the report says so, still in five lines:

```
[1] rate_limited in raw_reviews (high confidence, via rules)
    `raw_reviews` failed: rate limited.
    Evidence: raw_reviews: RateLimitError: HTTP 429 Too Many Requests
    Fix: Retry with backoff, and check whether request volume or a shared quota changed. Last time: Raised the vendor quota to 600 rpm.
    Also explains 3 downstream failed or skipped step(s). Seen 2 times before, last on 18 Nov.
```

Record what fixed it after you fix it:

```bash
runtriage resolve "Raised the vendor quota to 600 rpm"          # every failure in the last report
runtriage resolve "Mapped body to review_text" --incident 2     # only the second one
```

The same run diagnosed twice is counted once. A failure counts as "the same" when its
type, step and column match ([design D14](docs/DESIGN.md#d14--recurrence-fits-inside-the-five-lines)).

## Slack alerts

```bash
export SLACK_WEBHOOK_URL=https://hooks.slack.com/services/...   # an incoming webhook
runtriage diagnose --run run.json --slack
runtriage check --slack
```

One message per run: a headline ("run 71c657e1 (dagster) failed with 2 root causes"), then
the same five lines for each root cause, so a cascade of failures is one alert, not twenty.
Nothing is posted when there are no failures. If the post fails, the report still prints,
the exit code is unchanged, and the reason goes to stderr. Create the webhook in Slack
under *Apps → Incoming Webhooks*; treat its URL as a secret.

## Anomaly detection

Some of the worst incidents fail nothing: the run is green and the data is wrong.
`runtriage check` measures dbt models, or any database table, and reports anything unusual in the same five lines.

```bash
mkdir -p .runtriage
cat > .runtriage/checks.json << 'EOF'
{
  "checks": [
    {"check_type": "row_count", "model": "orders", "threshold": 0.5},
    {"check_type": "null_rate", "model": "orders", "column": "customer_id", "threshold": 0.1},
    {"check_type": "freshness", "model": "orders", "column": "created_at", "max_age_hours": 24},
    {"check_type": "negative", "model": "orders", "column": "amount"}
  ]
}
EOF

runtriage check              # after each dbt build; add --agent to investigate what it finds
```

Row counts and null rates are compared with the project's own history in
`.runtriage/history.json` (keep it between runs; in CI, cache it). A value is flagged when
it departs from its baseline: row count below `threshold` × usual or above usual ÷
`threshold`; null rate more than `threshold` above usual.

- **Baseline:** the median of the same weekday once three exist, so a table that is
  always small at weekends stops being flagged after its first few weekends. Before that,
  the median of the last 14 runs, leaving out flagged values so a bad day does not become
  normal. `"seasonality": "none"` on a check skips the weekday baseline.
- Freshness and negative-value checks need no history.
- Every option of the checks file: [docs/CONFIG.md](docs/CONFIG.md).
- A check that cannot run is reported as a warning and makes the command exit 1.

**Without dbt** (for example, the tables your Dagster assets or Airflow tasks write): use
`table` instead of `model`, and point `--database-url` (or `RUNTRIAGE_DATABASE_URL`) at the
database. `sqlite:///path.db` works out of the box; other databases take any SQLAlchemy
URL after `pip install "runtriage[sql]"` plus the driver.

```bash
echo '{"checks": [{"check_type": "row_count", "table": "analytics.orders"}]}' > checks.json
runtriage check --checks checks.json --database-url postgresql://readonly@warehouse/analytics
```

Use a read-only database user: queries are parsed and refused if they could write, but
the database's own permissions are the real guarantee. With a PostgreSQL URL, each check also
runs in a read-only transaction with a 30 second statement timeout.

### Read-only database access

The agent's `run_sql` tool runs through `dbt show`, so it connects with whatever dbt profile it
finds: normally the same account that builds your tables, which can write. Do not rely on the
parser alone. Create a read-only account and a second dbt profile that uses it, then point dbt at
that profile before running runtriage:

```bash
export DBT_PROFILES_DIR=/path/to/readonly-profiles   # holds a profiles.yml with the read-only user
runtriage diagnose --project-dir . --agent
```

The parser refuses writes, file and URL reads, credential catalogs, locks and recursive queries,
but it cannot know every function every database has. Not covered by tests against a live
database: the read-only account itself, and `DBT_PROFILES_DIR` with `dbt show` (standard dbt
behaviour, not run here).

## CLI reference

```
runtriage diagnose [OPTIONS]
  --run PATH          Run record JSON from an orchestrator adapter
  --dagster URL       Read the run from a Dagster webserver
  --airflow URL       Read the run from Airflow's REST API (with --dag-id)
  --run-id ID         With --dagster/--airflow: a specific run (default: latest failed)
  --save-record PATH  With --dagster/--airflow: also write the fetched record
  --project-dir DIR   dbt project directory (default: .)
  --format            Output format: text, markdown, json
  --output PATH       Write the report to a file
  --no-record         Compare with past incidents without recording this run
  (plus the agent options below)

runtriage check [OPTIONS]
  --checks PATH       Checks config file (default: .runtriage/checks.json)
  --history PATH      Recorded measurements (default: .runtriage/history.json)
  --project-dir DIR   dbt project directory
  --profiles-dir DIR  dbt profiles directory
  --database-url URL  Query a database directly (checks with a table), not through dbt
  (plus the agent options below)

Agent options, for diagnose and check:
  --agent             Escalate symptoms and unknowns to the LLM agent
  --verify            Have a second model review agent diagnoses
  --verify-model ID   provider:model for --verify (default: groq:openai/gpt-oss-120b)
  --index PATH        Index to search (default: .runtriage/index.json)
  --trace PATH        Agent trace file (default: traces/last.jsonl)
  --recurrence PATH   Past incidents and fixes (default: .runtriage/recurrence.json)
  --verbose           Show all evidence and downstream steps
  --no-data           Never send row values to the model (default when CI is set)
  --allow-data        Send row values even in CI
  --slack             Post the report to SLACK_WEBHOOK_URL

runtriage index [OPTIONS]
  --output PATH       Index output path (default: .runtriage/index.json)
  --incidents DIR     Local incident notes directory
  --embeddings        Build embedding index for semantic search

runtriage resolve "WHAT FIXED IT" [OPTIONS]
  --incident N        Only the Nth diagnosis from the last report (default: all)

runtriage mcp
  Serve diagnose_run, search_knowledge and check_data as MCP tools over stdio

runtriage bench [OPTIONS]
  --scenarios DIR       Failure cases (default: scenarios/). See docs/evals.md.
  --project DIR         dbt project for edits and break cases
  --results PATH        JSON results
  --table PATH          Markdown table
  --check-baseline PATH Fail if a rules-path case regressed
  --write-baseline PATH Record a rules-path baseline
  --agent               Hand needs_agent cases to RUNTRIAGE_MODEL
```

## Environment variables

| Variable | Required for | Description |
|----------|--------------|-------------|
| `RUNTRIAGE_MODEL` | `--agent` | (optional) `provider:model` spec for the agent (default: `groq:llama-3.3-70b-versatile`) |
| `RUNTRIAGE_VERIFY_MODEL` | `--verify` | (optional) Spec for the second opinion; keep it different from the agent's |
| `GROQ_API_KEY` | Groq | Groq API key |
| `GEMINI_API_KEY` | Gemini | Google AI Studio API key |
| `ANTHROPIC_API_KEY` | Claude | Anthropic API key (an `ant auth login` profile also works) |
| `RUNTRIAGE_NO_DATA` | `--agent` | (optional) `1` hides row values from the model, `0` allows them; default: hidden when `CI` is set |
| `SLACK_WEBHOOK_URL` | `--slack` | Slack incoming webhook URL |
| `RUNTRIAGE_DATABASE_URL` | `check` | (optional) Database for checks with a `table` |
| `DAGSTER_API_TOKEN` | `--dagster` | (Dagster+ only) API token |
| `AIRFLOW_API_TOKEN` | `--airflow` | Bearer token (Airflow 3, or an auth manager that issues tokens) |
| `AIRFLOW_USERNAME`, `AIRFLOW_PASSWORD` | `--airflow` | Basic auth (Airflow 2) |
| `OPENROUTER_API_KEY` | OpenRouter | OpenRouter API key |
| `RUNTRIAGE_BASE_URL`, `RUNTRIAGE_API_KEY` | `custom:` | Your own OpenAI-compatible endpoint |
| `LINEAR_API_KEY` | Linear RAG | Linear API key |
| `LINEAR_TEAM_ID` | Linear RAG | (optional) Filter to one team |
| `JIRA_DOMAIN` | Jira RAG | e.g., `company.atlassian.net` |
| `JIRA_EMAIL` | Jira RAG | Your Atlassian email |
| `JIRA_API_TOKEN` | Jira RAG | Jira API token |
| `JIRA_PROJECT_KEY` | Jira RAG | (optional) Filter to one project |
| `NOTION_API_KEY` | Notion RAG | Notion integration token |
| `NOTION_DATABASE_ID` | Notion RAG | (optional) Specific database ID |
| `GITHUB_REPO` | GitHub RAG | `owner/name`; indexes merged PRs from the last 90 days |
| `GITHUB_TOKEN` | GitHub RAG | (optional for public repos) token with read access to pull requests |
| `GITHUB_MAX_PRS` | GitHub RAG | (optional) cap on PRs indexed, default 100 |
| `RUNTRIAGE_MAX_TOTAL_COST` | Agent | (optional) most USD one command may spend on models across all its root causes, default 1.0; each diagnosis also has its own $0.25 cap |
| `RUNTRIAGE_HTTP_TIMEOUT` | Agent | (optional) seconds to wait for one model reply, default 120; raise it for a slow local model |
| `RUNTRIAGE_DEBUG` | Any | (optional) set to `1` to see the Python traceback instead of a one-line error |

**Exit codes:** `0` nothing found, `1` failures (or anomalies) found and reported, `2`
runtriage could not run (unreadable run record, unreachable orchestrator, unexpected
error), `3` no dbt run found to diagnose (`diagnose` only). Calls to model providers, Dagster, Airflow and the trackers are retried up to
three times on timeouts, 429 and 5xx. A damaged history, index or recurrence file is moved
to `<name>.corrupt` with a warning and treated as empty.

## Demo results (rules layer)

| Scenario | Where the problem starts | What runtriage says | Verdict |
|----------|-------------------------|---------------------|---------|
| rate_limit | raw_reviews | rate_limited in raw_reviews, high | ✓ Correct |
| expired_token | raw_reviews | auth_failed in raw_reviews, high | ✓ Correct |
| renamed_field | raw_reviews | bad_payload in clean_reviews, medium | Right symptom |
| empty_response | raw_reviews | empty_input in reviews_table, low | Right symptom |

## Architecture

*Which module does what, and what each layer is allowed to depend on. For **why** it is
shaped this way — the alternatives rejected, the trust model, and what is still unmeasured —
see the [design doc](docs/DESIGN.md).*

Seven layers. Everything below the run record is orchestrator-neutral, and everything
above the agent boundary is free and offline — so a diagnosis the rules recognise never reaches a model (how many of yours that is has not been measured).

```mermaid
flowchart TB
    subgraph TRIG["1 - Triggers: something is wrong"]
        direction LR
        TR1["Dagster<br/>run failure"]
        TR2["Airflow<br/>task failure"]
        TR3["dbt build<br/>failure"]
        TR4["Data anomaly<br/>anomalies.py"]
    end

    subgraph ADAPT["2 - Adapters: the only orchestrator-specific code"]
        direction LR
        AD1["adapters/<br/>dagster.py"]
        AD2["adapters/<br/>airflow.py"]
        AD3["adapters/<br/>dbt.py"]
    end

    REC["RUN RECORD - adapters/record.py<br/>steps, status, error, upstream edges<br/>one JSON shape, any orchestrator"]

    subgraph FREE["3 - Grouping and rules: no API key, no network, no cost"]
        direction LR
        LIN["lineage.py<br/>collapse cascade<br/>to one root"]
        RUL["rules.py<br/>20+ error<br/>signatures"]
    end

    DEC{"Signature<br/>matched?"}

    subgraph AGENT["4 - Agent: only for symptoms and unknowns"]
        HAR["harness.py<br/>tool-calling loop"]
        TLS["tools.py<br/>7 read-only tools"]
        GRD["guardrails.py<br/>SQL parser, budget caps"]
        PRV["providers/groq.py"]
        HAR --> TLS
        TLS --> GRD
        HAR --> PRV
    end

    subgraph RAG["5 - Retrieval: indexed ahead of time, read locally"]
        SRC["sources/<br/>linear, jira, notion"]
        KNW["knowledge.py<br/>BM25 exact names"]
        EMB["embeddings.py<br/>vectors, paraphrases"]
        SRC --> KNW
        SRC --> EMB
    end

    EVL["6 - eval.py: second opinion<br/>different model, can only lower confidence"]
    RPT["7 - report.py: five lines<br/>text, markdown, json"]

    TR1 --> AD1
    TR2 --> AD2
    TR3 --> AD3
    TR4 --> REC
    AD1 --> REC
    AD2 --> REC
    AD3 --> REC
    REC --> LIN
    LIN --> RUL
    RUL --> DEC
    DEC -- "yes, high confidence" --> RPT
    DEC -- "symptom or unknown" --> HAR
    TLS <-.-> RAG
    HAR --> EVL
    EVL --> RPT
```

**Why it is shaped this way.** The run record is the pinch point: adapters are the only
code that knows about Dagster or dbt, so a new orchestrator is one file. The rules layer
sits in front of the agent so that anything matching one of its 22 signatures is answered
with no API key and no cost; the agent is reserved for the cases that need reasoning. On
the demo suites that split is 2 of 4 (Dagster) and 3 of 6 (dbt) resolved by rules alone —
small samples, and the share on a real project is not yet measured. Guardrails sit under
the tools rather than inside the prompt, so the model cannot talk its way past them.

### Inside the agent loop

```mermaid
sequenceDiagram
    participant H as harness.py
    participant P as providers/groq.py
    participant T as tools.py
    participant G as guardrails.py

    H->>P: system prompt + failure summary + rules hint
    loop until final answer or budget spent
        P-->>H: tool calls, or final JSON
        H->>T: call(name, arguments)
        T->>G: budget.step + check_read_only_sql
        alt refused
            G-->>T: GuardrailError
            T-->>H: "REFUSED: ..." as text
        else allowed
            T-->>H: tool output as text
        end
        H->>P: results appended to messages
    end
    P-->>H: final JSON diagnosis
    H->>H: parse_final_answer, one retry if malformed
```

The loop never raises on a blocked call: a refusal comes back as plain text so the model
can adapt instead of crashing the run. The caps (12 tool calls, 60k tokens, $0.25) are
enforced in code, and when they are reached the model gets a final turn to answer. If it
cannot — or the model API is down — the rules-layer result is returned unchanged rather
than an exception or a worse answer.

### Files

```
src/runtriage/
├── models.py          # Core dataclasses: RunContext, FailedNode, Diagnosis
├── adapters/          # Convert orchestrator output to the neutral run record
│   ├── record.py      # Run record format, loader and writer
│   ├── dagster.py     # Dagster run result -> record
│   ├── airflow.py     # on_failure_callback context -> record (sketch)
│   ├── dagster_api.py # A run from a Dagster webserver or Dagster+, over GraphQL
│   ├── airflow_api.py # A DAG run from Airflow's REST API, error from the log tail
│   └── dbt.py         # run_results.json, manifest.json, dbt.log -> record
├── lineage.py         # Group downstream failures under their root
├── rules.py           # 20+ error signatures, generic and per warehouse
├── harness.py         # Agent loop, LLMProvider protocol, Trace, answer parsing
├── tools.py           # The 7 tools the agent may call
├── guardrails.py      # SQL read-only parser and Budget caps
├── eval.py            # Second opinion from a different model; can only lower confidence
├── knowledge.py       # BM25 keyword index; saves and loads the index file
├── embeddings.py      # Optional vector index, plus HybridIndex (reciprocal rank fusion)
├── anomalies.py       # Data checks against recorded history: rows, nulls, freshness, negatives
├── notify.py        # Slack alerts: one message per run, a section per root cause
├── recurrence.py      # "Seen before, last fixed by ...": incident history and runtriage resolve
├── sources/           # External connectors for retrieval
│   ├── base.py        # Document + Source interface every connector implements
│   ├── linear.py      # Linear issues and comments via GraphQL
│   ├── jira.py        # Jira issues and comments, parses Atlassian Doc Format
│   ├── notion.py      # Notion pages, blocks flattened to markdown-ish text
│   └── github.py      # Merged pull requests: description, labels, changed files
├── providers/         # LLM backends implementing the LLMProvider protocol
│   ├── openai_compat.py # Any OpenAI-compatible endpoint: Groq, Gemini, Ollama, OpenRouter, custom
│   ├── anthropic.py   # Claude through Anthropic's Messages API and SDK
│   └── groq.py        # The default provider, kept as a named class
├── report.py          # The five-line report in text, markdown and json
├── bench.py           # Inject failures into the demo project and record results
├── mcp_server.py      # The same tools for coding assistants, over MCP
└── cli.py             # diagnose, index, check, mcp, bench
```

## Contributing

Read the [design doc](docs/DESIGN.md) first — in particular
[§9 Extension points](docs/DESIGN.md#9-extension-points), which gives the contract each
kind of addition has to honour, and [§7 Known gaps](docs/DESIGN.md#7-known-gaps) if you are
looking for something load-bearing to pick up.

Good first contributions: a failure scenario, an error signature with a test, or an adapter for another orchestrator.

```bash
pip install -e ".[dev]"            # core + tests
pip install dagster                # for Dagster demo tests
pip install dbt-core dbt-duckdb    # for dbt demo tests
pip install sentence-transformers  # for embedding search
pip install "mcp>=2.3,<3"          # for the MCP server tests
python -m pytest
```

## Roadmap

- [x] Read runs from deployed Dagster/Airflow instances (0.3.0; tests use recorded API responses)
- [ ] PagerDuty notifier (Slack is done)
- [x] Automated benchmark scoring on the synthetic shop, including one local Ollama run of the agent (see Evaluation)
- [ ] Run hosted model providers, a different verifier model, and the connectors against their services and record the results
- [x] Recurrence detection ("seen twice before; last fix: ...") (0.3.0)

## Licence

Open source under the [Apache License 2.0](LICENSE). Contributions are welcome: see
[CONTRIBUTING.md](CONTRIBUTING.md). To report a vulnerability, see [SECURITY.md](SECURITY.md).
