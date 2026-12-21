# Progress: what was built, what is verified, what is next

*Written 2026-11-26, at version 0.3.0. For the reasoning behind each piece, see
[DESIGN.md](DESIGN.md); for the full list of changes, [CHANGELOG.md](../CHANGELOG.md).*

## Built in 0.3.0

| Feature | Commit | How far it is verified |
|---|---|---|
| MCP server (`runtriage mcp`) | `b682c75` | Tested in-process and end to end over stdio with the MCP SDK's own client. Not yet tried inside Claude Code or Cursor. |
| Any OpenAI-compatible provider (`groq:`, `gemini:`, `ollama:`, `openrouter:`, `custom:`) | `29ea871` | Request and response shapes tested against fake HTTP. One local Ollama model (`qwen2.5:7b-instruct`) was run on the synthetic shop zoo; see the README. Groq, Gemini, and OpenRouter have not been called. |
| Claude provider (`anthropic:<model>`) | `9485221` | Tested with the SDK's real response types and a fake client; the real SDK client is constructed. No live request sent. |
| Row data hidden in CI; retrieved documents fenced | `8d49fb5` | Fully local; tested, including the whole suite run with `CI=true`. |
| Recurrence and `runtriage resolve` | `dc181b4` | Fully local; tested through the CLI. |
| Slack alerts (`--slack`) | `3021958` | Message built to Slack's documented format; posted only to a fake webhook. |
| Live Dagster and Airflow reads (`--dagster`, `--airflow`) | `998de37` | Dagster: also run against a real local Dagster 1.13.29 webserver (`scripts/validate_dagster_live.sh`). Airflow: recorded responses only; not run against a real instance. |
| Weekday-aware baselines; checks against a database | `cf904ad` | SQLite checked end to end with the real CLI (four normal runs, then a drop: reported, exit 1). Other databases via SQLAlchemy untested. |
| GitHub connector | `7b2e3d9` | Tested against recorded responses; no real repository. |

Tests at 0.3.0: 126 (123 passing, 3 skipped without dbt installed). CI runs them on every push.

## Hardening pass, December 2026 (on `team/production-hardening`, not released)

| Area | What changed | How far it is verified |
|---|---|---|
| Exit codes | 2 = runtriage could not do its job, 3 = no dbt run found (the Action warns, or fails with `fail-on-no-run`); truncated `run_results.json` and an empty `index` exit 2 | Tests, including the Action's shell step with a stand-in `runtriage`. Not run on a real GitHub runner. |
| Failure modes | Tests for Slack, Dagster, Airflow and `index` failures; damaged state files are moved aside | Tests with fake servers. No live service. |
| SQL safety | Wider deny-list, recursive CTEs refused, PostgreSQL checks in a read-only transaction with a 30 s timeout | Tests with a recording fake connection. Not run on a live Postgres. A read-only account is still the real safeguard. |
| Rules quality | Anchored signatures, new signatures, separate roots, injection text ignored | Offline eval, 71 cases: 85% right, 96% right or one step off, 0 of 45 high-confidence answers wrong. The cases and fixes share an author; no held-out set. `demo_shop` 19 of 24 baseline not re-run here (needs dbt). |
| Packaging | Metadata, `Dockerfile`, CI `package` job, `docs/RELEASING.md`, 0.4.0 prepared | Wheel and sdist build and pass `twine check --strict`; the wheel installs and runs in an empty venv with its dependencies supplied offline. The `Dockerfile` has never been built; the CI job has not run on GitHub. |

Tests on this branch: 510 passed, 4 skipped (dbt-only), 3 xfailed (known limits). Still unverified:
everything in the list below, plus the Docker build and the Action on a runner.

## Decisions made along the way
- **The user picks the model.** Only Groq has a default, kept so existing setups keep working.
  `gemini:` and `anthropic:` need a model named.
- **MCP is a front door, not a data source.** runtriage serves its tools over MCP. It still
  reads trackers through their APIs, because tracker MCP servers usually need a browser
  login and runtriage mostly runs headless.
- **Recurrence stays inside five lines.** It shares the blast-radius line, and the last fix
  joins the action line.
- **Flagged anomaly values are recorded, marked.** If they weren't recorded, a weekly
  pattern (a table that is small every weekend) could never be learned.
- **No URL environment fallbacks for `--dagster` / `--airflow`.** Otherwise a stray
  variable would silently switch `diagnose` from the dbt project to a remote instance.

## Still unverified (needs keys, accounts or instances)
1. The agent and verifier against a live model, scored on the demo scenarios.
2. The Linear, Jira, Notion and GitHub connectors against real workspaces.
3. Slack against a real workspace.
4. Airflow's API against a real instance, including Airflow 3's `/api/v2`; Dagster+ (token auth).
5. Warehouse checks through SQLAlchemy (Postgres, Snowflake, ...).
6. The MCP server inside Claude Code or Cursor.

## What is next
1. **Live run and scoring.** Set any model key and run the agent on the demo scenarios,
   then turn `bench` into a scorer: right step, right cause, justified confidence, cost.
   This is the most important missing piece.
2. **Real failures.** 20–30 from real pipelines, so the score isn't based only on
   scenarios written alongside the rules.
3. **PagerDuty notifier**, next to Slack.
4. **Monthly and holiday seasonality**, and per-partition checks.
5. **The hosted incident page** from the product concept, once 1–2 show people use it.
