# Contributing to RunTriage

RunTriage is open source under the [Apache License 2.0](LICENSE). Issues and pull requests are welcome.

Good first contributions: a failure scenario, an error signature with a test, or an adapter for another orchestrator.

## Set up

```bash
git clone https://github.com/anjolok1997/runtriage
cd runtriage
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python -m pytest
```

Python 3.10 or newer. Tests that need an optional tool are skipped when it is missing:
`pip install dagster` for the Dagster demos, `pip install dbt-core dbt-duckdb` for the dbt demos,
`pip install "mcp>=2.3,<3"` for the MCP server tests.

CI also runs a lint job. To run it locally:

```bash
pip install ruff
ruff check src tests
```

## Before you open a pull request

- Run `python -m pytest` and `ruff check src tests`. Both must pass.
- Keep the change small and add a test with it. For a bug, write the test that fails first.
- Fix the cause, not the symptom. Do not skip or loosen a test, and do not silence a linter
  (`# noqa`, `# type: ignore`) to get a green run.
- Do not add comments that explain your reasoning. Rename or restructure the code instead.
- Update `CHANGELOG.md` under the unreleased heading when users would notice the change.

## Changing how failures are diagnosed

The rules in `src/runtriage/rules.py` are scored on labelled failures. If you change them, run:

```bash
python -m runtriage.evalset
```

and compare with the committed baseline in [docs/EVAL.md](docs/EVAL.md). Add a labelled case for
every new signature. The agent and verifier are not scored by this command.

## Security-sensitive code

The SQL guard (`src/runtriage/guardrails.py`) and the report formatting are security boundaries.
Read [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md) before changing them, and never loosen the guard
to make a query pass. To report a vulnerability, follow [SECURITY.md](SECURITY.md), not a public issue.

## Licence of contributions

Unless you say otherwise, a contribution you submit is licensed under the Apache License 2.0,
as section 5 of [LICENSE](LICENSE) provides.
