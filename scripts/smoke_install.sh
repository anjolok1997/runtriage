#!/usr/bin/env bash
# Install a built runtriage package (wheel or sdist) into a fresh virtual environment, away from
# the source tree, and run the first-run path a new user would. Used by CI and by docs/RELEASING.md.
#
#   scripts/smoke_install.sh dist/runtriage-<version>-py3-none-any.whl
#
# Environment:
#   PYTHON            interpreter used to create the venv (default: python3)
#   SMOKE_PIP_ARGS    extra pip arguments, e.g. "--no-index --no-deps" for an offline run
set -euo pipefail

pkg="${1:?usage: smoke_install.sh PATH_TO_WHEEL_OR_SDIST}"
pkg="$(cd "$(dirname "$pkg")" && pwd)/$(basename "$pkg")"
[ -f "$pkg" ] || { echo "no such file: $pkg" >&2; exit 2; }

work="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$work"' EXIT
"${PYTHON:-python3}" -m venv "$work/venv"
# shellcheck disable=SC2086
"$work/venv/bin/python" -m pip install --quiet ${SMOKE_PIP_ARGS:-} "$pkg"

# Run from an empty folder so the source tree cannot be imported by accident.
mkdir "$work/run" && cd "$work/run"
bin="$work/venv/bin/runtriage"
fail() { echo "smoke test failed: $*" >&2; exit 1; }

# 1. The package that runs is the installed one, and it reports a version.
where="$("$work/venv/bin/python" -c 'import runtriage; print(runtriage.__file__)')"
case "$where" in "$work/venv/"*) ;; *) fail "runtriage imported from $where, not from the venv" ;; esac
version="$("$bin" --version)"
echo "$version"
dist_version="$("$work/venv/bin/python" -c 'import importlib.metadata as m; print(m.version("runtriage"))')"
[ "$version" = "runtriage $dist_version" ] || fail "--version '$version' does not match package metadata '$dist_version'"

# 2. The README quickstart: a failed run gives a diagnosis and exit 1.
cat > run.json << 'EOF'
{"format": "runtriage/1", "source": "smoke", "run_id": "smoke-1", "steps": [
  {"id": "raw_reviews", "kind": "asset", "status": "failed", "upstream": [],
   "error_type": "RateLimitError", "error": "HTTP 429 Too Many Requests: retry after 60 seconds"},
  {"id": "clean_reviews", "kind": "asset", "status": "skipped", "upstream": ["raw_reviews"]}
]}
EOF
code=0
"$bin" diagnose --run run.json --no-record > out.txt || code=$?
[ "$code" -eq 1 ] || fail "diagnose on a failed run exited $code, expected 1"
grep -q "rate_limited in raw_reviews" out.txt || fail "the report does not name the rate-limited step"

# 3. A healthy run exits 0.
sed 's/"status": "failed"/"status": "succeeded"/; s/"status": "skipped"/"status": "succeeded"/' run.json > ok.json
"$bin" diagnose --run ok.json --no-record > /dev/null || fail "diagnose on a healthy run exited non-zero"

# 4. No dbt run in the folder: exit 3, not a crash and not a finding.
mkdir empty && (cd empty && code=0 && "$bin" diagnose > /dev/null 2>&1 || code=$?; [ "$code" -eq 3 ]) \
  || fail "diagnose with no dbt run did not exit 3"

echo "smoke test passed: $(basename "$pkg")"
