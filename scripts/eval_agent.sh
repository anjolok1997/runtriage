#!/usr/bin/env bash
# Score the shop zoo with the rules layer, then the LLM agent where the rules abstain.
#
# Local Ollama (nothing leaves the machine):
#   ollama pull llama3.2
#   scripts/eval_agent.sh ollama:llama3.2
#
# A hosted key. Groq is one provider; any provider:model from the README works.
#   export GROQ_API_KEY=...
#   scripts/eval_agent.sh groq:llama-3.3-70b-versatile
#
# Writes bench_agent.json and bench_agent.md in the repo root. Both are gitignored.
# Paste the table into the README only after this command has actually run.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" != "" ]]; then
  export RUNTRIAGE_MODEL="$1"
fi
if [[ -z "${RUNTRIAGE_MODEL:-}" ]]; then
  echo "Pass provider:model or set RUNTRIAGE_MODEL. Example: scripts/eval_agent.sh ollama:llama3.2" >&2
  exit 2
fi
exec python3 -m runtriage.cli bench --agent \
  --scenarios demo_shop/scenarios \
  --project demo_shop \
  --results bench_agent.json \
  --table bench_agent.md
