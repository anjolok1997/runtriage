# Changelog

## 0.4.0 — unreleased

*Prepared, not tagged: the exit codes of `diagnose` and `index` changed, and the Action has a new input, so this is a minor version.*

### Fixed
- **A crash no longer looks like a finding.** Unexpected errors exit 2 with a one-line
  message (`RUNTRIAGE_DEBUG=1` for the traceback); exit 1 stays "failures found". The GitHub
  Action fails its step with a clear error on any exit other than 0, 1 or 3 (it used to fail
  later on a missing report file), and a fork pull request whose token cannot comment gets a
  warning instead of a failed build.
- **Agent tools cannot crash a diagnosis.** `run_sql` without dbt installed (every Dagster
  or Airflow run), a tool timeout, or any unexpected tool error now comes back to the model
  as text. Malformed tool-call arguments are reported to the model instead of aborting the
  agent.
- **Damaged state files** (recurrence, anomaly history, index) are moved aside and treated
  as empty, and are written atomically so an interrupted run cannot corrupt them.
- **First-run messages.** `runtriage diagnose` in a folder with no dbt run now says
  "No dbt run found" and exits 3 (not a crash, not a finding), instead of "No failures found"
  and exit 0. The GitHub Action turns exit 3 into a warning and stays green; set the new
  input `fail-on-no-run: "true"` to fail the step instead. `runtriage mcp`
  without the extra names the fix (`pip install "runtriage[mcp]"`) instead of a traceback.
- **A truncated or empty `run_results.json`** (dbt killed mid-write) used to read as a green
  run ("No failures found", exit 0). It now exits 2 with a message, in the CLI and the MCP
  tool; a result entry without `unique_id` is skipped instead of crashing the diagnosis.
- `runtriage index` that builds nothing (every source failed or none is set) exits 2, not 1.
- **Malformed run records** (bad JSON, a step without an `id`, `null` fields) give a clear
  message and exit 2 instead of a traceback.
- **Airflow live read:** task instances are paged (the API returns 100 by default), a
  missing task log no longer aborts the read, and logs are requested as text.

### Security
- **SQL guard** (`run_sql`, checks) now also refuses: `duckdb_secrets`, `duckdb_settings`,
  `current_setting`, `query_to_xml`, `query_to_json`, `table_to_xml`, `pg_advisory*`, the
  `pg_shadow`, `pg_authid`, `pg_stat_activity` and `pg_settings` tables (also schema-qualified),
  and recursive CTEs. Still allowed: `generate_series` and cross joins. The guard is a
  second line of defence; use a read-only database account.
- **PostgreSQL checks** run each query in a read-only transaction with a 30 second statement
  timeout (tested with a recording fake; not run against a live Postgres). SQLite was already
  opened read-only.
- **`run_sql` and dbt:** documented that it goes through `dbt show` with the dbt profile it
  finds, usually an account that can write. Point `DBT_PROFILES_DIR` at a read-only profile.
  This is guidance only; nothing enforces it.
- **PR comments:** a model, column or downstream name containing a newline can no longer start a
  heading or bullet in the report.
- **Docker:** the README mounts the project `:ro`, and `.dockerignore` keeps `.env*`, key files
  and `.runtriage` out of the build context. The base image is not pinned by digest.
- **README:** run the Action with only `contents: read` and `pull-requests: write`, on
  `pull_request`, never on `pull_request_target` with a checkout of the pull request's code.

### Added
- **Fewer wrong answers from the rules** (offline eval, 48 original cases: right 64% to 79%,
  high-confidence answers that were wrong 3 of 30 to 0 of 30). HTTP 401, 403 and 429 count
  only in an HTTP context ("row 429" and "Key (id)=(401)" no longer read as errors); rate-limit,
  auth, timeout and connection words are ignored inside a `KeyError`, `TypeError` or
  `AttributeError`. New signatures: SIGKILL (medium), HTTP 403, disk full, SQL syntax error,
  duplicate key, and code errors. New failure types `disk_full` and `code_error`.
- **Grouping:** a downstream step with its own permission, auth, rate-limit, timeout,
  connection, memory or disk error (for example a `trigger_rule=all_done` cleanup task) is
  reported separately instead of being folded under the upstream failure.
- Instruction-like text in an error (`system:` lines, html comments, "note to the assistant",
  "you should conclude ...") is no longer read as error text.
- Eval set grown from 48 to 71 cases (prompt injection, truncated and missing run files);
  see [docs/EVAL.md](docs/EVAL.md). Agent and verifier are still unscored.
- Retries with backoff (honouring `Retry-After`, capped at 30 s) on timeouts, 429 and 5xx
  for model providers, Dagster, Airflow, Linear, Jira, Notion and GitHub.
- `RUNTRIAGE_MAX_TOTAL_COST` (default $1.00): a spend limit across all root causes of one
  command, on top of the per-diagnosis cap. One failing investigation no longer stops the
  others.
- CI: Python 3.10 to 3.12, a minimal-install leg, coverage, job timeouts, a `ruff` lint job
  (syntax errors and pyflakes), and a `package` job that builds the wheel and sdist, runs
  `twine check --strict` and installs each into an empty virtual environment
  (`scripts/smoke_install.sh`). None of CI's new jobs has run on GitHub yet.
- [`docs/RELEASING.md`](docs/RELEASING.md): the release checklist, with each outward step marked
  as needing the maintainer's approval.
- A `Dockerfile` (core install, non-root, `docker build -t runtriage .`; extras with
  `--build-arg EXTRAS=mcp,sql`). No image is published.
- Package metadata for PyPI: project URLs, keywords, classifiers; the sdist leaves out the
  large recorded eval files.
- Docs: a [config reference](docs/CONFIG.md) for the checks file and a
  [troubleshooting guide](docs/TROUBLESHOOTING.md); a no-setup first run in the README
  quickstart.
- `scripts/validate_dagster_live.sh`: runs `--dagster` against a real local Dagster.

### Not yet verified
- The `Dockerfile` has never been built (no working Docker daemon where it was written).
- The GitHub Action has not run on a real runner; its shell step is tested against a stand-in.
- `runtriage bench --check-baseline` on `demo_shop` (19 of 24) has not been re-run since the
  rules changes (it needs dbt); CI runs it.
- The agent and verifier have never been scored against a live model; Slack, the trackers,
  live Airflow and PostgreSQL are untested against real services.
- Eval numbers come from a small synthetic set written alongside the rules fixes, so they
  are a regression check, not a measure of accuracy on your pipelines.

## 0.3.0 — 2026-11-26

### Added
- **MCP server** (`runtriage mcp`): `diagnose_run`, `search_knowledge` and `check_data` as
  tools for coding assistants such as Claude Code and Cursor. Notes reach the assistant in
  the tool reply; `check_data` and recurrence are compared but never recorded from MCP.
- **Any OpenAI-compatible model provider**, picked with a `provider:model` spec:
  `groq:`, `gemini:`, `ollama:`, `openrouter:`, `custom:` (any endpoint via
  `RUNTRIAGE_BASE_URL`). `RUNTRIAGE_MODEL` sets the agent's model.
- **Claude provider** (`anthropic:<model>`, `pip install "runtriage[anthropic]"`) through
  Anthropic's Messages API and SDK. Claude's content blocks are passed back unchanged
  between turns; a refusal becomes a model error, so the rules result is kept.
- **Recurrence**: "Seen 2 times before, last on 18 Nov." and "Last time: …" inside the
  five-line report. New `runtriage resolve "what fixed it"` records the fix.
- **Slack alerts** (`--slack`, `SLACK_WEBHOOK_URL`): one message per run, a section per
  root cause.
- **Live orchestrator reads**: `diagnose --dagster URL` (GraphQL, Dagster+ with
  `DAGSTER_API_TOKEN`) and `diagnose --airflow URL --dag-id ID` (REST), latest failed run
  by default, `--run-id` for a specific one, `--save-record` to keep it.
- **Checks without dbt**: a check with `table` runs against `--database-url`
  (`sqlite:///` read-only built in; other databases through SQLAlchemy,
  `pip install "runtriage[sql]"`).
- **GitHub connector**: `runtriage index` with `GITHUB_REPO` indexes merged PRs
  (description, labels, changed files); search kind `github`.
- `--no-data` / `--allow-data` and `RUNTRIAGE_NO_DATA`.

### Changed
- **Row data is hidden from the model in CI** (when `CI` is set) unless `--allow-data`
  or `RUNTRIAGE_NO_DATA=0`.
- **Retrieved documents are fenced** in `<document>` tags under an untrusted-data notice,
  with tags inside a document escaped.
- **Anomaly baselines know about weekdays**: the median of the same weekday once three
  exist, else of recent unflagged runs. History entries now carry a timestamp and a
  `flagged` marker, and flagged values are recorded (marked) instead of dropped. Old
  history files still load.
- `DEFAULT_MODEL` and `DEFAULT_VERIFY_MODEL` are now `provider:model` specs
  (`groq:llama-3.3-70b-versatile`, `groq:openai/gpt-oss-120b`). Bare model ids still mean
  Groq, so existing `RUNTRIAGE_VERIFY_MODEL` values keep working.
- dbt runs now carry their `invocation_id` as the run id.

## 0.2.0
Agent loop with guardrails, the second-opinion verifier, local retrieval index
(BM25 plus optional embeddings), Linear, Jira and Notion connectors, and anomaly checks.
