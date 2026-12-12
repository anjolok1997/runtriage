# Configuration reference

runtriage has three places where you configure it: **command-line options** (all listed by
`runtriage <command> --help`, and in the [README](../README.md#cli-reference)), **environment
variables** (listed in the [README](../README.md#environment-variables)), and the **checks file**
described here.

## The checks file

`runtriage check` reads `.runtriage/checks.json` (change the path with `--checks`). It is one
JSON object with a `checks` list:

```json
{
  "checks": [
    {"check_type": "row_count", "model": "orders", "threshold": 0.5},
    {"check_type": "null_rate", "model": "orders", "column": "customer_id", "threshold": 0.1},
    {"check_type": "freshness", "model": "orders", "column": "created_at", "max_age_hours": 24},
    {"check_type": "negative", "table": "analytics.payments", "column": "amount"}
  ]
}
```

### Fields

| Field | Used by | Meaning |
|-------|---------|---------|
| `check_type` | all (required) | `row_count`, `null_rate`, `freshness` or `negative` |
| `model` | all | A dbt model, read through `ref()`. Needs dbt (`runtriage[dbt]`). |
| `table` | all | A table or `schema.table`, read with `--database-url`. Use this **or** `model`. |
| `column` | `null_rate`, `freshness`, `negative` (required) | The column to measure. Plain identifiers only. |
| `threshold` | `row_count`, `null_rate` | `row_count`: ratio to the usual count, default `0.5`. `null_rate`: how far the null share may rise (absolute), default `0.1`. |
| `max_age_hours` | `freshness` (required) | How old the newest value of `column` may be. |
| `seasonality` | `row_count`, `null_rate` | `"weekday"` (default) or `"none"`. See below. |

An unknown field makes the file unusable (`Checks could not run`, exit 2): check spelling.

### What each check flags

| `check_type` | Flagged when | Needs history? |
|--------------|--------------|----------------|
| `row_count` | rows are below `threshold` × usual, or above usual ÷ `threshold` | Yes |
| `null_rate` | the null share is more than `threshold` above usual | Yes |
| `freshness` | the newest `column` value is older than `max_age_hours` (a timestamp without a zone is taken as UTC) | No |
| `negative` | any value of `column` is below zero | No |

### History and baselines

`row_count` and `null_rate` compare today's value with the project's own past values in
`.runtriage/history.json` (change with `--history`). Until three runs are recorded the command
says "Recording a baseline, not comparing yet" and flags nothing. After that:

- With `"seasonality": "weekday"`, the usual value is the median of the same weekday once three
  such days exist; before that, the median of the recent runs.
- With `"seasonality": "none"`, it is always the median of the recent runs.
- Flagged values are recorded but marked, and left out of the usual value, so one bad day does
  not become normal.

Keep `history.json` between runs. In CI, cache it, or every run is a first run.

### Database access

- With `model`, checks run through dbt (`--project-dir`, `--profiles-dir`). The agent's `run_sql`
  tool also runs through `dbt show`, using the dbt profile it finds. That is usually the account
  that builds your tables and can write. Set `DBT_PROFILES_DIR` to a folder with a profile for a
  read-only account before running runtriage.
- With `table`, pass `--database-url` or set `RUNTRIAGE_DATABASE_URL`. `sqlite:///path.db`
  works out of the box; other databases need `pip install "runtriage[sql]"` plus the driver.
- Use a **read-only database account**. runtriage parses queries and refuses anything that is
  not a `SELECT`, but the account's permissions are the real safeguard. On PostgreSQL URLs each
  check also runs in a read-only transaction with a 30 second statement timeout. Other databases
  get the parser and the account's own permissions only.

### Exit codes of `runtriage check`

| Code | Meaning |
|------|---------|
| `0` | No anomalies, and every check ran |
| `1` | An anomaly was found, or a check could not run (reported as a warning) |
| `2` | The checks file is missing or unusable, or the database could not be opened |
