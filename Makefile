# Live shop eval. Opt-in: needs Ollama and a pulled model.
# CI does not run this target, and `make` with no goal does not either.

MODEL ?= ollama:qwen2.5:7b-instruct
EVAL_RECORD ?= demo_shop/live_agent.json

.DEFAULT_GOAL := help
.PHONY: help eval-agent

help:
	@echo "eval-agent  Score demo_shop with $(MODEL). Needs Ollama. CI does not run this."

eval-agent:
	RUNTRIAGE_EVAL_RECORD=$(EVAL_RECORD) \
	RUNTRIAGE_VERIFY_MODEL=$(MODEL) \
	RUNTRIAGE_EVAL_COMMAND='make eval-agent' \
	scripts/eval_agent.sh $(MODEL)
