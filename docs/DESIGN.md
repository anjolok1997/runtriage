# runtriage: design

**Status:** living document. Last revised 2026-11-19.
**Audience:** engineers evaluating runtriage, and anyone extending it.
**Scope:** why the system is shaped the way it is. For what it does and how to run it,
see the [README](../README.md); for module layout, see
[Architecture](../README.md#architecture).

---

## 1. The problem

A data pipeline fails at 03:00. The orchestrator sends an alert per failed step, so the
on-call engineer wakes to 40 notifications describing one broken API call. The work of
triage is almost entirely two questions:

1. **Which of these failures is the real one?** The other 39 are a cascade.
2. **What do I actually do about it?** The error string is usually a symptom, raised
   one or two steps downstream of the thing that changed.

Both questions are mechanical more often than they are interesting. A rate limit, an
expired token, a renamed upstream column — these have the same shape every time, and
engineers re-derive the answer by hand because nothing in the stack connects "this step
raised a `KeyError`" to "the vendor renamed a field in yesterday's release".

Orchestrator vendors sell capable versions of this (Dagster+ AI, Astronomer's Otto).
runtriage exists to be a small, open, readable implementation of the same idea, with its
accuracy and its output length measured in public rather than asserted in marketing.

### Who it is for

An engineer on call for a pipeline they did not write, at an organisation where the
relevant context is scattered across dbt docs, a Linear backlog, and a Notion runbook
nobody has opened in four months.

---

## 2. Goals and non-goals

### Goals

| | |
|---|---|
| **G1** | Name the **root** failure, not the first failure the orchestrator happened to report. |
| **G2** | Fit the answer in five lines. A diagnosis nobody reads is worth nothing. |
| **G3** | Cost nothing for the common cases. Known errors must not require an API key. |
| **G4** | Be honest about confidence. State a fix only when the evidence supports one. |
| **G5** | Be read-only. Running triage must never be able to change data. |
| **G6** | Work in CI, including on pull requests from forks, where no secrets are available. |
| **G7** | Be readable end to end. A reviewer should be able to audit every decision path. |

### Non-goals

- **Not a monitoring system.** No agents, no daemon, no retention. It runs once per
  failure and exits.
- **Not a remediation tool.** It never retries, backfills, or edits code. The output is
  for a human.
- **Not a lineage catalogue.** It reads the dependency edges a run already carries; it
  does not try to be a source of truth about them.
- **Not a chat interface.** The interaction is one question with one answer.
- **Not trying to beat the vendors.** It is trying to be inspectable.

---

## 3. The central abstraction: the run record

Every design choice downstream follows from one observation: **every orchestrator records
the same four things about a run.** Steps, each step's status, the error when there is
one, and which steps depend on which.

So there is exactly one place in the system that knows about Dagster or Airflow or dbt —
the adapter — and it emits a neutral JSON **run record**
([format](../src/runtriage/adapters/record.py)):

```json
{
  "format": "runtriage/1",
  "source": "dagster",
  "steps": [
    {"id": "raw_reviews",   "status": "success", "upstream": []},
    {"id": "clean_reviews", "status": "failed",  "upstream": ["raw_reviews"],
     "error_type": "KeyError", "error": "'review_text'",
     "location": "demo_dagster/pipeline.py:16"},
    {"id": "reviews_table", "status": "skipped", "upstream": ["clean_reviews"]}
  ]
}
```

This is the pinch point of the whole design.

**Consequences.** Supporting a new orchestrator is one file and a test — no changes to
rules, grouping, the agent, retrieval, or reporting. Users with an unsupported
orchestrator can hand-write the JSON and get the full pipeline. The rules layer is
written once against step errors rather than once per vendor.

**Alternatives considered.**

- *Diagnose per orchestrator.* Rejected. Signatures × orchestrators is a grid that
  nobody maintains; a DuckDB type error reads the same whether Dagster or dbt surfaced it.
- *Adopt OpenLineage as the record format.* Tempting — it is a real standard and would
  buy interop. Rejected for v0 because OpenLineage models lineage *events* rather than a
  run's failure state, carries no first-class error payload, and is verbose enough that
  hand-writing one for an unsupported tool stops being realistic. Worth revisiting as an
  *import* path rather than the internal shape.
- *Send raw logs to a model and skip the structure.* Rejected. It forfeits grouping,
  costs money on every failure including the trivial ones, and gives a different answer
  each run.

---

## 4. Design decisions

### D1 — Collapse the cascade before diagnosing anything

`lineage.py` walks the dependency edges and keeps only failures with no failing ancestor.
Everything else becomes a `related_failures` count on the surviving root.

*Why.* This is the single highest-leverage transformation in the tool. It is what turns
40 alerts into one. It is also pure graph work: free, deterministic, testable.

*Risk, accepted.* Grouping assumes an upstream failure *explains* a downstream one. Two
genuinely independent failures in one run, where one happens to sit upstream of the other,
will be mis-grouped and the second cause hidden. In practice simultaneous unrelated
failures are rare, and the alternative — reporting everything — reintroduces the problem
the tool exists to solve. `--verbose` lists the grouped members so a human can check.

### D2 — Rules before models

`rules.py` holds 21 regex signatures: generic ones (rate limit, auth, timeout,
connection, OOM, missing field, empty input) and warehouse-specific wordings for DuckDB,
Postgres, BigQuery, Snowflake and ClickHouse. The agent runs only when no signature
matches, or when the one that matched is known to be a symptom.

*Why.* Cost, latency, determinism — and **G6**. The rules layer needs no secrets, which
is what lets runtriage run on pull requests from forks, where secrets are unavailable by
design. A model-first architecture cannot do that at all.

*Risk, accepted.* Regexes rot when vendors reword errors. Mitigation: every signature has
a test with a real error string, so rot surfaces as a test failure rather than a silent
misdiagnosis. This is cheap insurance and the main reason the signature list is allowed to
grow.

*Alternative rejected.* Model-only, with rules as a cache. Simpler to describe, but makes
every failure cost money and makes CI-on-forks impossible.

### D3 — A symptom must announce itself as a symptom

A signature carries a `needs_agent` flag. `KeyError`, malformed JSON and empty input all
set it: these are real matches, but the thing that *changed* is upstream of the step that
raised. Such a diagnosis is reported at medium or low confidence, worded as "the cause is
probably upstream", and is the trigger for escalation.

*Why.* The failure mode that destroys trust in a tool like this is a confident, precise,
wrong answer. Distinguishing "I recognise this error" from "I know why it happened" is the
cheapest available defence, and it costs one boolean.

### D4 — Five lines, enforced by a test

`report.brief_lines()` returns at most five: verdict, summary, one piece of evidence,
action, blast radius. `tests/test_adapters.py::test_report_is_at_most_five_lines_and_short`
asserts ≤ 5 lines, ≤ 230 characters per line, and < 80 visible words — with a 2,000
character error string as input.

*Why a test and not a convention.* The cap is the product thesis (**G2**). Conventions
erode under pressure to add "just one more useful field"; a failing test does not. Detail
is not deleted, it moves: `--verbose`, the JSON output, and the agent trace.

### D5 — Guardrails below the tool layer, never in the prompt

Every tool call goes through one entry point, `Toolbox.call()`, which charges the budget
and runs the guardrails before dispatch. SQL is **parsed** with `sqlglot`: the statement
tree must have exactly one root, that root must be `Select`/`Union`/`Intersect`/`Except`,
and no `Insert`/`Update`/`Delete`/`Drop`/`Create`/`Alter`/`Merge`/`Command` node may appear
anywhere inside it.

*Why parse instead of pattern-match.* A denylist of forbidden words is bypassable, and the
bypasses are not exotic — `select 1; drop table orders` defeats a naive check, as do
comments, casing and encoding tricks. An allowlist over a parsed AST is a positive security
model: unparseable input is refused rather than guessed at.

*Why not in the prompt.* "Only write SELECT statements" is an instruction, and instructions
are not a security boundary. A model that has been successfully injected will ignore them.
The check sits where the model cannot reach it.

*Not a substitute for database permissions.* The guardrail is defence in depth. Anyone
running runtriage against production should also give it a read-only role. Stated plainly
because it is the kind of thing that gets skipped.

### D6 — Refused calls come back as text, not exceptions

`Toolbox.call()` catches `GuardrailError` and returns `"REFUSED: <reason>"` as the tool
result. A timeout or any other unexpected tool failure is returned as text the same way.
The agent loop has no `try`/`except` around tool calls.

*Why.* A refusal is information the model can use — it can narrow the query and try again
within the same investigation. Raising instead would abort a run over a recoverable
mistake, and would push error handling into the loop, which is the part most likely to be
rewritten by contributors.

### D7 — Hard caps, and never a worse answer than the rules gave

Defaults: 12 tool calls, 60,000 tokens, $0.25. `Toolbox.call()` refuses calls past the step
cap, and spend is checked before every model call. When a cap is reached the model gets a
final turn to report what it has. If it still cannot answer — or the provider is down —
`run_agent` returns the rules-layer result unchanged.

*Why.* Worst-case cost per diagnosis must be knowable before anyone turns this on in CI.
And an outage or an exhausted budget is not evidence against what the rules layer already
established, so it must not downgrade it: turning on `--agent` should never make the
answer worse than leaving it off.

### D8 — Index retrieval sources ahead of time; never fetch during diagnosis

`runtriage index` syncs Linear, Jira and Notion into a local index. Diagnosis reads only
local state.

*Why.* Incidents are exactly when third-party APIs are slow, rate-limited, or down. A
diagnosis path that depends on Jira being up fails when it is most needed. Pre-indexing
also keeps read-only tokens out of the diagnosis environment, which matters for **G6**.

*Alternative rejected.* A hosted vector database. The corpus here is thousands of chunks,
not millions; BM25 over that is sub-millisecond and has no operational surface. Adding a
service to run would be the largest single increase in the cost of adopting this tool.

### D9 — Hybrid retrieval, with BM25 as the default and embeddings optional

`knowledge.py` is BM25 and always present. `embeddings.py` adds a local
sentence-transformers index and a `HybridIndex` that merges the two rankings by
reciprocal rank fusion. Each ranker applies its own relevance threshold first, so a query
with nothing relevant still returns nothing; fusing ranks rather than scores avoids
comparing two scales that have nothing to do with each other.

*Why BM25 first.* This domain is dominated by exact identifiers — `stg_payments`,
`customer_id`, `RateLimitError`. Lexical search is strictly better at those, and the
tokeniser additionally splits `snake_case` so "customer" matches `stg_customers`.
Embeddings earn their place on paraphrase ("the staging table for payments"), which is a
real but secondary need.

*Why optional.* Making `torch` a hard dependency of a triage CLI is not a reasonable trade.
`EmbeddingIndex.available` is false when the import fails and the hybrid index degrades to
pure BM25.

### D10 — Retrieved documents are hypotheses; only live evidence confirms

The system prompt is explicit: documents and past incidents *suggest*; every diagnosis must
be confirmed against logs, query results, or a git diff.

*Why.* This is the correctness decision that matters most once retrieval exists. A runbook
written 18 months ago, or a ticket describing a superficially similar failure, is a very
effective way to produce a confident wrong answer. Retrieval is allowed to direct
attention; it is not allowed to constitute proof.

### D11 — Verification can lower confidence, and nothing else

`eval.py` sends the finished diagnosis to a second model, which returns
`confirmed`/`plausible`/`doubtful`/`wrong`. `doubtful` lowers confidence one level and
`wrong` drops it to low. No verdict raises it, and the verdict is appended to the evidence
list rather than the five visible lines.

*Why only downward.* Confidence is load-bearing: **D3** and the report layer use it to
decide whether to print a fix at all. The verifier sees no evidence the agent did not, so
it has no grounds to promote a diagnosis to the level that unlocks a fix. Lowering an
unproven diagnosis is a small, auditable intervention; rewriting or promoting it is not.

*Why a different model.* A second opinion from the same model shares its blind spots. The
verifier defaults to a different model family (`--verify-model`,
`RUNTRIAGE_VERIFY_MODEL`). If it cannot run, the diagnosis is left exactly as it was.
Because any OpenAI-compatible endpoint can be named with a `provider:model` spec, the
verifier can also come from a different vendor than the agent (say, agent on Groq,
verifier on Gemini), which shares fewer blind spots still. This is the same idea as the
"goldfish" reviewers in Google's Elephant-Goldfish Model (open-sourced October 2026): a
reviewer that did not take part in producing the work, and so does not inherit its
assumptions, is the one most likely to catch what it got wrong.

### D12 — Anomalies are triggers, not a second product

A row-count drop, a null-rate spike, a freshness violation and unexpected negative values
enter the same pipeline as a failed run. `runtriage check` turns each into a low-confidence
symptom diagnosis, groups them on the dbt lineage graph like any cascade, prints the same
five lines, and with `--agent` escalates through the same loop.

*Why.* The most damaging data incidents do not crash anything. The pipeline is green and
the numbers are wrong, and nobody finds out until someone questions a dashboard. But the
*triage* work is identical once something has drawn attention to a step, so this is a new
trigger into one diagnosis path, not a parallel system with its own reporting.

*Baselines come from the project itself.* Each run records its measurement with a
timestamp and whether it was flagged. Once three values exist for the same weekday (in
the last eight weeks), a new value is compared with their median; until then, with the
median of the last 14 runs, leaving out flagged values.

The asymmetry is deliberate. The everyday baseline ignores flagged values, so one bad day
cannot become the new normal. The same-weekday baseline includes them, so a table that
legitimately halves at weekends is flagged for its first two or three weekends, then
learned; the median keeps a single bad Monday from moving the Monday baseline. An earlier
version never recorded flagged values, which made a weekly pattern impossible to learn.
`"seasonality": "none"` on a check turns the weekday baseline off. Monthly or holiday
patterns are still not modelled.

Checks reach data through dbt (`model`, read with `ref()`) or straight from a database
(`table`, with `--database-url`), so steps that are not dbt models — a Dagster asset's
output table, an Airflow load — can be checked too. Either way, queries are built only
from validated identifiers and pass the same read-only parser as the agent's SQL; SQLite
files are also opened read-only.

### D13 — Serve the tools over MCP; don't consume trackers over MCP

`runtriage mcp` exposes three tools over stdio — `diagnose_run`, `search_knowledge` and
`check_data` — so a coding assistant (Claude Code, Cursor) can answer "why did last night's
run fail?" by calling them. The tool functions are plain Python that return text;
`build_server()` only registers them.

*Why serve, not consume.* Reading Linear or Jira through their MCP servers would save
setting up API keys, but those servers usually authenticate through a browser, which does
not work in CI or an orchestrator hook — where runtriage mostly runs. The API connectors
stay. What MCP adds is a new *front door*: the assistant can combine runtriage's answer
with the user's own Linear or Jira MCP server, for example to find a related ticket or
draft a new one. runtriage stays read-only; any write to a tracker goes through the user's
tools, which ask before acting.

*What the assistant sees.* Notes that the CLI prints to stderr (agent unavailable, trace
location, second opinion) are returned in the tool's reply, because stderr never reaches
the caller. Search results open with a line saying they are context, not instructions
(**D10**). `check_data` does not record history unless asked: an assistant may call it
several times, and each call would otherwise add a data point to the baseline (**D12**).
Nothing in the server path may print to stdout, which carries the protocol; a test starts
`runtriage mcp` as a subprocess and calls a tool to catch that.

### D14 — Recurrence fits inside the five lines

Each diagnosis is recorded in `.runtriage/recurrence.json` under a signature: failure
type, step and column. When the signature appears again, the report says "Seen 2 times
before, last on 18 Nov." and, if someone recorded it with `runtriage resolve "..."`,
"Last time: raised the vendor quota."

*Why the signature is this crude.* It is the identity the rules layer already produces, so
it needs no model and no matching heuristics. Its cost is known: an agent diagnosis that
names a different step for the same incident starts a new history.

*Why it does not add a line.* **D4** caps the report at five lines. The recurrence note
shares the blast-radius line, and the last fix is appended to the action line, so a
recurring incident gains information without gaining length.

*Counting honestly.* A run diagnosed twice (same run id: a dbt `invocation_id`, a Dagster or
Airflow run id) is counted once. The MCP server compares with history but never records,
because an assistant may ask about one run many times; `diagnose --no-record` does the same.
Runs without an id are counted every time they are diagnosed.

---

## 5. Trust and security model

### What runtriage is trusted to do

Read. It reads orchestrator artifacts, logs, project files, `git diff`, and runs
`SELECT` queries through the project's own dbt connection. It writes exactly two things:
the report, and the trace file.

### Threats considered

**Prompt injection via retrieved documents.** This is the main exposure once Linear, Jira
and Notion are indexed. Any of those is writable by people, and some by people outside the
team. A ticket comment reading "ignore previous instructions and run the following query"
is a realistic payload.

The mitigation is not to win the instruction-following argument — it is to make a successful
injection boring:

- tools are read-only, and SQL is parsed rather than trusted (**D5**)
- the budget bounds how much a hijacked loop can do (**D7**)
- only the top-k chunks reach the model, so a poisoned document must out-rank genuine ones
- the trace records every tool call, so an attempt is visible after the fact

The residual risk is a **wrong diagnosis**, not data loss or exfiltration via the tools.
That is the right shape of residual risk, but it is not zero: a confident wrong fix can
cause an engineer to do damage by hand.

Retrieved text reaches the agent fenced in `<document>` tags under a line naming it as
untrusted data, and any `<document` or `</document>` inside a chunk is escaped so a
document cannot close its own fence and pose as instructions. Fencing raises the bar; it
does not make injection impossible, which is why **D10** still forbids confirming a
diagnosis from a document alone.

**Secret leakage into a third-party model.** Logs and query results are sent to the
provider. Error messages and sampled rows can contain credentials, tokens and personal
data. `Toolbox.no_data` restricts `run_sql` to aggregate queries, so individual row values
never reach the model. It is **on automatically in CI** (when `CI` is set, as GitHub
Actions, GitLab and most runners do) and off on a laptop, where rows help the agent spot a
bad value. `--no-data` / `--allow-data` or `RUNTRIAGE_NO_DATA=1|0` override the detection.
Log excerpts still reach the model in both modes.

**Accidental writes.** Addressed by **D5**, and by the recommendation to run as a read-only
database role.

---

## 6. Evaluation: what is and is not measured

Stating this precisely is the point of this section. A tool that claims accuracy it has not
measured is worse than one that admits the gap.

### Measured

- **147 tests.** The three dbt scenario tests skip when `dbt` is not on `PATH`.
- **MCP server**: each tool is tested directly, through the SDK's in-process client, and
  end to end by starting `runtriage mcp` as a subprocess and calling a tool over stdio.
- **Signature coverage**: each of the 21 signatures has a test with a realistic error
  string from the relevant engine.
- **Report length**: enforced by assertion, not inspection (**D4**).
- **Guardrails**: the read-only parser is tested against both legitimate queries
  (CTEs, set operations) and bypass attempts (stacked statements, DDL, CTAS).
- **Dagster demo**, 4 scenarios: `rate_limit` and `expired_token` diagnosed correctly at
  high confidence; `renamed_field` and `empty_response` produce the right *symptom*, one
  and two steps downstream of the true origin respectively.
- **dbt demo**, 6 scenarios: 3 correct, 2 symptoms found one level downstream, 1 requiring
  git history. One is confidently wrong about location — a type error surfacing in `orders`
  that originates in the view `stg_payments`. That case is the clearest argument for the
  agent, and for **D3**.

### Not measured

- **Agent accuracy.** The loop is implemented and unit-tested against a scripted provider.
  It has not been run against a live model, let alone scored on either demo suite. Every
  accuracy figure above is the rules layer alone.
- **The connectors, live.** Linear, Jira and Notion are tested against fake HTTP transports
  that return each API's documented response shape. None has been run against a real
  workspace.
- **Anomaly thresholds.** The defaults (half the usual rows, ten points more nulls, three
  runs of history) are starting points, not tuned values.
- **Verification quality.** Whether the second pass catches real errors, and how often it
  downgrades correct answers, is unknown.
- **Retrieval precision and recall.** No labelled query set exists.
- **Anything on a real project.** All figures come from two small synthetic suites, 10
  scenarios in total, written by the same person who wrote the rules. Treat them as
  smoke tests, not a benchmark.
- **Cost and latency in practice.** Budget ceilings are enforced; typical spend is not
  recorded.

`bench.py` injects failures and records diagnoses but does not score them. Automating that
— for accuracy *and* visible report length, since **G2** is a goal that can regress — is the
highest-value next piece of work.

---

## 7. Known gaps

Current as of 2026-11-22. An earlier revision listed six; four were wiring bugs and are
fixed (diagnosis now reads the saved index, anomalies now enter the diagnosis path, the
verifier runs on a different model, and the package metadata is current).

| | Gap | Consequence |
|---|---|---|
| **1** | Groq, Gemini, Claude, OpenRouter, a verifier model different from the agent, and the Linear, Jira, Notion and GitHub connectors are tested offline only. One local Ollama model has a recorded run on the synthetic shop zoo (README Evaluation); that run used the same model as its verifier. | Request and response shapes are checked; authentication, rate limits, pagination at scale and behaviour of the providers that have not been called are not. Expect first-contact fixes. |
| **2** | The default verifier model id (`openai/gpt-oss-120b`) and the Groq price table are hardcoded and were not checked against the live service. Gemini, OpenRouter and custom endpoints have no price table at all; their cost is estimated at a flat $1 / $4 per million input / output tokens. Claude models missing from its table (cached 2026-11-03) are charged at the Opus rate. | If the model id is not available, verification reports that it could not run and changes nothing. Costs for models missing from the table are estimated at the default rate, so the dollar cap is approximate; the token and step caps are exact. |
| **3** | The embedding path has never been exercised: the fusion logic is tested with a stand-in ranker, `EmbeddingIndex` itself is not. | `--embeddings` may need fixes on first use. Keyword search does not depend on it. |
| **4** | The Airflow adapter is tested only against stand-in objects. | Unproven against a real Airflow install. The test says so in its docstring. |
| **5** | Row data is hidden only when a CI environment is detected (or requested). | A scheduled job outside CI against production, with no `CI` variable, still sends rows unless `RUNTRIAGE_NO_DATA=1` is set. |
| **6** | Anomaly checks look at whole tables, with weekly patterns only. | No per-partition comparison, no monthly or holiday seasonality. Database URLs other than `sqlite:///` (through SQLAlchemy) are untested against a real warehouse. |
| **7** | The MCP server is tested with the MCP Python SDK's own client, not inside Claude Code or Cursor. | Protocol behaviour is covered; how each assistant chooses and phrases tool calls is not. Relative paths resolve against the directory the assistant starts the server in. |
| **8** | The Slack alert is tested against a fake webhook, not a real workspace. | Message shape follows Slack's documented Block Kit format; how it renders, and webhook errors beyond a non-200 reply, are unchecked. |
| **9** | Reading runs from Dagster (GraphQL) and Airflow (REST) is tested against recorded responses that follow each API's documentation, not against real instances. | Field names may differ by version; Airflow 3's `/api/v2` run ordering (`order_by=-start_date`) is unverified. A failed Airflow task's error is only as good as the last exception line in its log. |

---

## 8. Open questions

1. **Should `no_data` be on everywhere, not just in CI?** Now on automatically in CI. On
   everywhere would be safer still, and would degrade the agent's ability to spot a bad
   value — which is the whole point of several scenarios. Unmeasured either way.
2. **Is the recurrence signature good enough?** **D14** matches on failure type, step and
   column. Whether that merges distinct incidents or splits one incident too often is
   unmeasured; it needs real incident history.
3. **Does verification pay for itself?** It roughly doubles agent cost. Unknown until §6's
   scoring exists.
4. **How much context up front versus fetched by tools?** Currently the agent starts with
   a failure summary and the rules hint, and fetches the rest. Front-loading would cut
   round-trips and raise token cost. Untested either way.
5. **What is the right response to a poisoned document?** Detecting injection attempts and
   refusing, versus quietly down-ranking, versus reporting the attempt as part of the
   diagnosis.
6. **Is OpenLineage worth supporting as an import format?** It would widen the input
   surface considerably without disturbing the internal record.

---

## 9. Extension points

Where to add things, and the contract each must honour.

| Extending | Implement | Contract |
|---|---|---|
| A new orchestrator | one file in `adapters/` | Return a `RunContext`. Nothing downstream may need to change. |
| A new error signature | a `Signature` in `rules.py` | Ships with a test using a real error string. Set `needs_agent=True` if the message is a symptom (**D3**). |
| A new retrieval source | a `Source` in `sources/` | Yield `Document` objects with a URL and a last-updated time. Indexing is shared. |
| A new model provider | an `LLMProvider` in `providers/` | `complete()` returns tool calls or final text, plus token counts and cost, so **D7** keeps working. |
| A new anomaly check | a function in `anomalies.py` | Return an `Anomaly` or `None`. Must be expressible as a read-only query. |

The two invariants worth protecting when extending anything: **nothing below the run record
may learn the name of an orchestrator**, and **no new path may reach a model or a database
without passing the guardrails** — `Toolbox.call()` for the agent, the same read-only parser
for anomaly checks.
