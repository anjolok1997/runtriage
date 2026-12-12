# Troubleshooting

Start with `runtriage --version` and, for a traceback instead of a one-line message,
`RUNTRIAGE_DEBUG=1 runtriage ...`.

**Exit codes (all commands):** `0` nothing found, `1` failures or anomalies found and reported,
`2` runtriage could not do its job (bad input, unreachable service, unexpected error), `3`
`diagnose` found no dbt run to read. In CI, treat `1` as "the run failed", `2` as "runtriage
itself needs attention" and `3` as "nothing to diagnose yet".

## Install and first run

| You see | Why | Fix |
|---------|-----|-----|
| `command not found: runtriage` | The virtual environment is not active, or the install went to another Python. | Activate it, or run `python -m pip install ...` with the Python you use. |
| `No dbt run found: target/run_results.json does not exist` | `diagnose` with no `--run` reads the last dbt run from the project. | Run `dbt build` first; or `--project-dir path/to/dbt/project`; or give a run with `--run`, `--dagster` or `--airflow`. |
| `Could not read the run record x.json` | The file is missing, not valid JSON, or a step has no `id`. | Check the path. The format is in [adapters/record.py](../src/runtriage/adapters/record.py). |
| `ModuleNotFoundError: dagster` running `demo_dagster/run_scenario.py` | The demo needs Dagster, and the demo folders are only in a clone of the repository, not in the pip package. | `git clone` the repo, then `pip install dagster`. Or use the no-setup run in the README quickstart. |
| `The MCP server needs the mcp package` | The MCP extra is not installed. | `pip install "runtriage[mcp]"` |
| `Unsupported run record format` | `format` is not `runtriage/1`. | Set `"format": "runtriage/1"`. |

## Diagnosis

| You see | Why | Fix |
|---------|-----|-----|
| `note: agent requested but unavailable (GROQ_API_KEY ...)` | `--agent` was given but no key for the chosen model. The rules result is shown instead. | Set the key named in the message, or pick another model with `RUNTRIAGE_MODEL=provider:model` (see the README table). |
| `warning: run_results.json is older than the latest log` | dbt wrote a newer log but no new results, for example a parse error. | Run `dbt build` again, or read the log message in the report. |
| The report says "Symptom only, cause not confirmed" | The rules matched the failing step, not the cause upstream. | Run with `--agent`, or follow the "Start with" hint. |
| The agent answer is cheaper or shorter than expected | The cap was reached: 12 tool calls, 60k tokens, $0.25 per diagnosis, `RUNTRIAGE_MAX_TOTAL_COST` (default $1) per command. | Raise `RUNTRIAGE_MAX_TOTAL_COST`, or accept the rules-layer result that is returned when a cap stops the agent. |
| The model times out on a local model | Default wait is 120 s per reply. | `RUNTRIAGE_HTTP_TIMEOUT=600` |
| The model never sees row values in CI | By design: row data is hidden when `CI` is set. | `--allow-data` or `RUNTRIAGE_NO_DATA=0` if you accept sending rows to the model. |
| "Seen N times before" when you did not expect it | The failure matches an earlier one by type, step and column. | `--no-record` to compare without saving; delete `.runtriage/recurrence.json` to start over. |

## Files runtriage writes

| File | Purpose | Safe to delete? |
|------|---------|-----------------|
| `.runtriage/recurrence.json` | Past incidents and fixes | Yes (forgets history) |
| `.runtriage/history.json` | Baselines for `check` | Yes (baselines restart; three runs before comparing) |
| `.runtriage/index.json` | Search index from `runtriage index` | Yes (rebuild with `index`) |
| `traces/last.jsonl` | The last agent trace | Yes |
| `*.corrupt` | A damaged state file, moved aside with a warning | Yes |

They are written relative to the folder you run in. Keep it the same between runs (and in CI,
cache `.runtriage/`), or runtriage starts from empty each time.

## `runtriage check`

| You see | Fix |
|---------|-----|
| `Checks config not found: .runtriage/checks.json` | Create it ([reference](CONFIG.md)) or pass `--checks`. |
| `Checks could not run: ... is not usable` | Invalid JSON or an unknown field. Compare with [CONFIG.md](CONFIG.md). |
| `Recording a baseline, not comparing yet` | Normal for the first three runs of a check. |
| `warning: check could not run: ...` (exit 1) | One check failed (unknown column, no access). The others still ran. |
| `... is not a plain identifier` | Model and column names are limited to letters, digits and underscores. |

## Slack, Dagster, Airflow, trackers

- **Slack:** a failed post never changes the report or exit code; the reason goes to stderr.
  Check that `SLACK_WEBHOOK_URL` is an incoming-webhook URL.
- **`Could not read the run: ...` (exit 2):** the URL is unreachable or the token is wrong.
  Dagster+ needs `DAGSTER_API_TOKEN`; Airflow needs `AIRFLOW_API_TOKEN` or
  `AIRFLOW_USERNAME` and `AIRFLOW_PASSWORD`, and `--dag-id`.
- Calls to model providers, Dagster, Airflow and trackers are retried up to three times on
  timeouts, 429 and 5xx before they fail.
- `runtriage index` says `Nothing to index`: set at least one of `LINEAR_API_KEY`,
  `JIRA_API_TOKEN`, `NOTION_API_KEY`, `GITHUB_REPO`, or pass `--incidents DIR`.

## GitHub Action

- The step fails with `runtriage diagnose failed with exit code 2`: runtriage could not run
  (unreadable run record, unreachable service). Read the error line above it.
- A warning `no dbt run found in ...`: the step ran before any `dbt build`, or `project-dir`
  is wrong. The build stays green; set `fail-on-no-run: "true"` to fail it instead.
- No pull request comment: the job needs `permissions: pull-requests: write`, and a pull
  request from a fork gets a read-only token, so only the job summary is written.
- Pin the action to a tag: `anjolok1997/runtriage@v0.3.0`.
