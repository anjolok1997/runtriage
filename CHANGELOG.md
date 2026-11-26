# Changelog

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
