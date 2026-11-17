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

**GitHub Actions:** see [`examples/dbt-ci-with-runtriage.yml`](examples/dbt-ci-with-runtriage.yml)
and [`action.yml`](action.yml). The rules layer needs no secrets, so it also works on pull
requests from forks — see [design §2, G6](docs/DESIGN.md#2-goals-and-non-goals).

**Anything else:** write the [run record](src/runtriage/adapters/record.py) JSON yourself
and pass it with `--run`.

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

*Which module does what, and what each layer is allowed to depend on. For **why** it is
shaped this way — the alternatives rejected, the trust model, and what is still unmeasured —
see the [design doc](docs/DESIGN.md).*

Seven layers. Everything below the run record is orchestrator-neutral, and everything
above the agent boundary is free and offline — so most diagnoses never reach a model.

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

    EVL["6 - eval.py: second opinion<br/>raises or lowers confidence"]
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
sits in front of the agent so that anything matching one of its 21 signatures is answered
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
can adapt instead of crashing the run. Budget caps (12 steps, 60k tokens, $0.25) are
checked before every model call *and* every tool call, and running out produces a
low-confidence diagnosis rather than an exception.

### Files

```
src/runtriage/
├── models.py          #  94  Core dataclasses: RunContext, FailedNode, Diagnosis
├── adapters/          #      Convert orchestrator output to the neutral run record
│   ├── record.py      #      Run record format, loader and writer
│   ├── dagster.py     #      Dagster run result -> record
│   ├── airflow.py     #      on_failure_callback context -> record (sketch)
│   └── dbt.py         #      run_results.json, manifest.json, dbt.log -> record
├── lineage.py         #  42  Group downstream failures under their root
├── rules.py           # 183  20+ error signatures, generic and per warehouse
├── harness.py         # 198  Agent loop, LLMProvider protocol, Trace, answer parsing
├── tools.py           # 162  The 7 tools the agent may call
├── guardrails.py      #  58  SQL read-only parser and Budget caps
├── eval.py            # 144  Verification layer: second opinion on a diagnosis
├── knowledge.py       #  90  BM25 keyword index over docs and incidents
├── embeddings.py      # 194  Optional vector index, plus HybridIndex that fuses both
├── anomalies.py       # 266  Data quality triggers: row count, nulls, freshness
├── sources/           #      External connectors for retrieval
│   ├── base.py        #      Document + Source interface every connector implements
│   ├── linear.py      #      Linear issues and comments via GraphQL
│   ├── jira.py        #      Jira issues and comments, parses Atlassian Doc Format
│   └── notion.py      #      Notion pages, blocks flattened to markdown-ish text
├── providers/         #      LLM backends implementing the LLMProvider protocol
│   └── groq.py        #      Groq: Llama and Mixtral, with per-token cost accounting
├── report.py          #  97  The five-line report in text, markdown and json
├── bench.py           # 132  Inject failures into the demo project and record results
└── cli.py             # 252  diagnose, index, check, bench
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
