# runtriage

**Find out why a pipeline run failed, in five lines.** runtriage reads a failed run from your orchestrator, works out which failure is the real one, and tells you the likely cause and what to do. Common errors are recognised offline by rules; the rest are investigated by an LLM agent with read-only tools.

> **Status: v0.2**
> - **Working:** neutral run record, Dagster/dbt adapters, rules layer, root-cause grouping, five-line report, agent loop with Groq, verification layer, RAG with Linear/Jira/Notion, data anomaly detection, GitHub Action.
> - **Sketch only:** Airflow adapter (unit-tested, not run against real Airflow).
> - **Optional:** embedding search (requires `sentence-transformers`).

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
| **Agent loop** | LLM investigates unknown failures using tools: logs, SQL, git, knowledge search | ~$0.001–0.02/diagnosis |
| **Verification** | Second opinion checks if agent diagnosis is plausible | ~$0.001/diagnosis |
| **RAG** | Search Linear, Jira, Notion, and incident notes for historical context | Free (local index) |
| **Anomaly detection** | Trigger on row count drops, null spikes, freshness violations | Free (SQL queries) |

## Design principles

1. **Five lines, not a page.** A diagnosis nobody reads is worth nothing. The visible report is capped at five short lines per root cause.
2. **One report per root cause.** Failures explained by a failing upstream step are grouped under it.
3. **Honest about confidence.** A fix is stated only for high-confidence diagnoses. A symptom is labelled as a symptom.
4. **Rules before models.** Known errors cost nothing and need no API key.
5. **Read-only.** The agent's SQL is parsed and anything that is not a single `SELECT` is refused.

## How it works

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

## Quickstart

```bash
pip install git+https://github.com/anjolok1997/runtriage
```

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

**With agent (requires `GROQ_API_KEY`):**

```bash
export GROQ_API_KEY=your_key
runtriage diagnose --run run.json --agent --verify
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

# Build the index
runtriage index --incidents demo_dbt/incidents --embeddings
```

The index is stored locally (`.runtriage/index.json`). No network calls during diagnosis.

## Anomaly detection

Trigger diagnosis on data quality issues, not just failed runs:

```bash
# Create a checks config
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

# Run checks
runtriage check --checks .runtriage/checks.json --stats historical_stats.json
```

## CLI reference

```
runtriage diagnose [OPTIONS]
  --run PATH          Run record JSON from an orchestrator adapter
  --project-dir DIR   dbt project directory (default: .)
  --agent             Escalate unresolved failures to the LLM agent
  --verify            Verify agent diagnoses with a second opinion
  --format            Output format: text, markdown, json
  --verbose           Show all evidence and downstream steps

runtriage index [OPTIONS]
  --output PATH       Index output path (default: .runtriage/index.json)
  --incidents DIR     Local incident notes directory
  --embeddings        Build embedding index for semantic search

runtriage check [OPTIONS]
  --checks PATH       Checks config file (default: .runtriage/checks.json)
  --stats PATH        Historical stats file for thresholds
  --project-dir DIR   dbt project directory

runtriage bench [OPTIONS]
  --scenarios DIR     Failure scenarios directory
  --project DIR       dbt project directory
  --results PATH      Output file for results
```

## Environment variables

| Variable | Required for | Description |
|----------|--------------|-------------|
| `GROQ_API_KEY` | `--agent` | Groq API key for LLM inference |
| `LINEAR_API_KEY` | Linear RAG | Linear API key |
| `LINEAR_TEAM_ID` | Linear RAG | (optional) Filter to one team |
| `JIRA_DOMAIN` | Jira RAG | e.g., `company.atlassian.net` |
| `JIRA_EMAIL` | Jira RAG | Your Atlassian email |
| `JIRA_API_TOKEN` | Jira RAG | Jira API token |
| `JIRA_PROJECT_KEY` | Jira RAG | (optional) Filter to one project |
| `NOTION_API_KEY` | Notion RAG | Notion integration token |
| `NOTION_DATABASE_ID` | Notion RAG | (optional) Specific database ID |

## Demo results (rules layer)

| Scenario | Where the problem starts | What runtriage says | Verdict |
|----------|-------------------------|---------------------|---------|
| rate_limit | raw_reviews | rate_limited in raw_reviews, high | ✓ Correct |
| expired_token | raw_reviews | auth_failed in raw_reviews, high | ✓ Correct |
| renamed_field | raw_reviews | bad_payload in clean_reviews, medium | Right symptom |
| empty_response | raw_reviews | empty_input in reviews_table, low | Right symptom |

## Architecture

```
src/runtriage/
├── adapters/          # Convert orchestrator output to neutral format
│   ├── record.py      # Run record format and loader
│   ├── dagster.py     # Dagster adapter
│   ├── airflow.py     # Airflow adapter (sketch)
│   └── dbt.py         # dbt adapter
├── sources/           # External source connectors for RAG
│   ├── linear.py      # Linear issues
│   ├── jira.py        # Jira issues
│   └── notion.py      # Notion pages
├── providers/         # LLM provider implementations
│   └── groq.py        # Groq (Llama/Mixtral)
├── rules.py           # Pattern matching for known errors
├── lineage.py         # Root-cause grouping
├── knowledge.py       # BM25 keyword search
├── embeddings.py      # Semantic search (optional)
├── anomalies.py       # Data quality checks
├── tools.py           # Agent tools and guardrails
├── guardrails.py      # SQL parsing, budget limits
├── eval.py            # Verification layer
├── harness.py         # Agent loop
├── report.py          # Five-line output
└── cli.py             # Command line interface
```

## Contributing

Good first contributions: a failure scenario, an error signature with a test, or an adapter for another orchestrator.

```bash
pip install -e ".[dev]"            # core + tests
pip install dagster                # for Dagster demo tests
pip install dbt-core dbt-duckdb    # for dbt demo tests
pip install sentence-transformers  # for embedding search
python -m pytest
```

## Roadmap

- [ ] OpenAI and Anthropic providers
- [ ] Read runs from deployed Dagster/Airflow instances
- [ ] Slack and PagerDuty notifiers
- [ ] GitHub connector for RAG
- [ ] Automated benchmark scoring
- [ ] Recurrence detection ("seen twice before; last fix: ...")

## Licence

Apache 2.0
