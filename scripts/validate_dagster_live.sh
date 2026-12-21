#!/usr/bin/env bash
# Check `runtriage diagnose --dagster` against a REAL local Dagster webserver (no network, no cost).
#
#   scripts/validate_dagster_live.sh            # needs python3.10+ and pip access to PyPI
#
# Builds a throwaway virtualenv in a temp dir, runs the demo pipeline with a rate-limit failure
# into a throwaway DAGSTER_HOME, starts `dagster-webserver` on 127.0.0.1:3111, diagnoses the
# failed run through GraphQL, and cleans up. Exits non-zero when the diagnosis is not the
# expected rate_limited-in-raw_reviews.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
port=3111
trap '[ -n "${web_pid:-}" ] && kill "$web_pid" 2>/dev/null || true; rm -rf "$work"' EXIT

python3 -m venv "$work/venv"
"$work/venv/bin/pip" install -q dagster dagster-webserver "$repo"
export DAGSTER_HOME="$work/home" PYTHONPATH="$repo/demo_dagster"
mkdir -p "$DAGSTER_HOME"
SCENARIO=rate_limit "$work/venv/bin/dagster" asset materialize -f "$repo/demo_dagster/pipeline.py" --select '*' >/dev/null 2>&1 || true
"$work/venv/bin/dagster-webserver" -f "$repo/demo_dagster/pipeline.py" -h 127.0.0.1 -p "$port" >"$work/web.log" 2>&1 &
web_pid=$!
for _ in $(seq 1 30); do
  curl -sf -m 2 -X POST -H 'content-type: application/json' -d '{"query":"{ version }"}' "http://127.0.0.1:$port/graphql" >/dev/null && break
  sleep 1
done
out="$("$work/venv/bin/runtriage" diagnose --dagster "http://127.0.0.1:$port" --no-record 2>&1 || true)"
echo "$out"
grep -q "rate_limited in raw_reviews" <<<"$out" || { echo "FAIL: unexpected diagnosis" >&2; exit 1; }
echo "OK: Dagster GraphQL adapter works against a real webserver"
