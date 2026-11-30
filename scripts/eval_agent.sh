#!/usr/bin/env bash
# Score the shop zoo with the rules layer, then the LLM agent where the rules abstain.
#
# Local Ollama (nothing leaves the machine). The published run is `make eval-agent`.
#   ollama pull qwen2.5:7b-instruct
#   make eval-agent
#
# A hosted key. Any provider:model from the README works. This does not record a
# digest unless the provider is Ollama.
#   export GROQ_API_KEY=...
#   scripts/eval_agent.sh groq:llama-3.3-70b-versatile
#
# Writes bench_agent.json and bench_agent.md in the repo root. Both are gitignored.
# Set RUNTRIAGE_EVAL_RECORD to also write a results file with the model digest,
# hardware, date, and commit SHA. CI does not set it and does not need Ollama.
# Set RUNTRIAGE_VERIFY_MODEL to also run the second-opinion verifier.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" != "" ]]; then
  export RUNTRIAGE_MODEL="$1"
fi
if [[ -z "${RUNTRIAGE_MODEL:-}" ]]; then
  echo "Pass provider:model or set RUNTRIAGE_MODEL. Example: scripts/eval_agent.sh ollama:qwen2.5:7b-instruct" >&2
  exit 2
fi

verify_args=()
if [[ -n "${RUNTRIAGE_VERIFY_MODEL:-}" ]]; then
  verify_args=(--verify --verify-model "$RUNTRIAGE_VERIFY_MODEL")
fi

# One completion on a CPU can exceed the hosted default of 120s. The request itself is unchanged.
if [[ "$RUNTRIAGE_MODEL" == ollama:* && -z "${RUNTRIAGE_HTTP_TIMEOUT:-}" ]]; then
  export RUNTRIAGE_HTTP_TIMEOUT=600
fi

python3 -m runtriage.cli bench --agent \
  --scenarios demo_shop/scenarios \
  --project demo_shop \
  --results bench_agent.json \
  --table bench_agent.md \
  "${verify_args[@]}"

if [[ -n "${RUNTRIAGE_EVAL_RECORD:-}" ]]; then
  python3 scripts/record_eval.py bench_agent.json "$RUNTRIAGE_EVAL_RECORD"
fi
