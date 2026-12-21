# Security policy

## Reporting a vulnerability

Do not open a public issue for a security problem.

Use GitHub's private reporting: open the repository's **Security** tab and choose
**Report a vulnerability**. Include the version (`runtriage --version`), what you did, and what
happened.

## Supported versions

Only the latest release gets fixes. RunTriage is in beta.

## What counts

- A way past the read-only SQL guard (`src/runtriage/guardrails.py`) that writes data, reads
  files, or reads credentials.
- Run or log text that injects links, mentions or headings into a report or a PR comment.
- Secrets that reach a report, a trace, or a model prompt.
- An unsafe default in the GitHub Action or the Dockerfile.

## Known limits

These are documented, not secret:

- The SQL guard is a deny-list, so it is a second line of defence. The real safeguard is a
  read-only database account.
- `dbt show`, used by `run_sql`, runs with whatever dbt profile it finds. Point `DBT_PROFILES_DIR`
  at a read-only profile.
- MCP callers choose file paths and database URLs.

The full list and the review history are in [docs/SECURITY_REVIEW.md](docs/SECURITY_REVIEW.md).
