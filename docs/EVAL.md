# Evaluating RunTriage

A labeled set of failure scenarios and a scorer. It runs offline on the rules layer, is free and takes under a second.

```bash
.venv/bin/python -m runtriage.evalset -v                                  # all cases, one block per case
.venv/bin/python -m runtriage.evalset --only dbt --json out.json --md out.md
.venv/bin/python -m runtriage.evalset --agent --model SPEC --yes-paid --max-usd 0.50   # PAID, see below
```

Baseline from the current rules: [eval_baseline_rules.md](eval_baseline_rules.md) and [eval_baseline_rules.json](eval_baseline_rules.json).
Cases and the label rubric: [scenarios/eval/README.md](../scenarios/eval/README.md). Tests: `tests/test_evalset.py`.

## What is in the set

48 cases in `scenarios/eval/` (a subfolder, so `runtriage bench` is unaffected): 18 Dagster, 12 Airflow, 14 dbt, 4 healthy runs that must stay quiet.
Hard kinds: ambiguous errors, several independent failures in one run, a failed node that is also downstream of another failure, misleading words (`KeyError: 'rate_limit'`), failures outside the tool's list of types, a stale `run_results.json`, and a dbt run that never started.

Dagster and Airflow cases become a run record. dbt is not installed here, so dbt cases write synthetic `run_results.json`, `manifest.json` and `dbt.log` files and go through the real dbt adapter. Expected downstream steps come from a plain graph search in the harness, not from runtriage's own code.

## Labels

Each case lists its root causes: where it started, where it showed up, the failure type, the column, the expected confidence (a level or a list of acceptable levels), a keyword list for a useful fix, and types the tool must not say.

| Confidence | Meaning |
|---|---|
| high | The message names the cause and the failing step is the origin |
| medium | The class is certain, but the trigger or origin is upstream with one candidate |
| low | Symptom only, several candidates, or the cause is invisible in the record |

These labels are author judgment, not ground truth. 10 cases are marked `realism: observed` (error text copied from common real-world output); the other 38 are modelled.

## Metrics

| Metric | How it is computed |
|---|---|
| Root cause right | Per labeled root, best diagnosis: **correct** = right type at the right origin; **right symptom** = right type, but reported where it surfaced; **abstain** = said unknown or test_failure; **wrong** |
| Grouping | Exactly one report per root, none spurious; roots hidden under another report; duplicate reports; blast radius precision and recall |
| Calibration | Accuracy per stated level; share of reports above or below the labeled level; a calibration error against nominal 0.9/0.6/0.3 (an assumption) |
| False-confident rate | High-confidence diagnoses that are wrong |
| False positives | Healthy runs that produce any diagnosis |
| Fix usefulness | Of fixes actually shown (high confidence only), how many contain a labeled keyword |
| Clarity | Lines, characters, words per report; reports with an unknown location |
| Cost | Dollars per diagnosis; share of diagnoses that need the agent; worst case at the $0.25 cap |

## Baseline (rules only, offline, $0)

```chart
type: bar
title: Root cause outcome (47 labeled roots)
unit: percent
outcome,share
Right,64
Right symptom,13
Abstained,15
Wrong,6
Missed,2
```

| Metric | Result |
|---|---|
| Right (type and origin) | 64% (68% on types the tool knows) |
| Right or right symptom | 77% |
| False-confident rate | 10% (3 of 30 high-confidence answers) |
| Accuracy of high / medium / low | 90% / 100% / 100% (medium and low are only 4 each) |
| Confidence above the label | 9% |
| Multi-failure cases grouped exactly | 50% |
| Fix useful when shown | 73% |
| False positives on healthy runs | 0 of 4 |
| Needs the agent | 36% of diagnoses, worst case about $4.25 for the set |

Do not read the percentages as precise: 47 roots is small, and every wrong answer moves a figure by about 2 points.

## Top weaknesses and what to do

1. **Misleading words give confident wrong answers.** All 3 false-confident cases. `KeyError: 'rate_limit'` is called rate limited, `TypeError ... timeout` is called timeout, and `Key (order_id)=(401)` is called auth failed. The signatures match words anywhere in the text. *Fix:* anchor to the exception type or an HTTP context (`HTTP 401`, `status 429`), and skip when the exception is `KeyError`, `TypeError` or `AttributeError`. Cases: `dg_keyerror_named_rate_limit`, `dg_typeerror_timeout_kwarg`, `af_unique_violation_key_401`.
2. **Real errors with no signature fall to "unknown".** `Negsignal.SIGKILL` (usually out of memory), HTTP 403, "No space left on device", Snowflake "does not exist or not authorized", and a SQL syntax error. Abstaining is honest but unhelpful. *Fix:* add these signatures; SIGKILL as medium, 403 as permission_denied, a parser error as compilation_error, the Snowflake message as low or medium (it hides two causes).
3. **Grouping hides an independent failure.** With Airflow `trigger_rule=all_done`, `cleanup_tmp` failed on its own permission error but was folded under `extract_orders`. *Fix:* fold a downstream failure into its ancestor only when its own error is generic or says "upstream failed".
4. **Blast radius is global, not per root.** With two roots, each report says "also explains 8 downstream steps" (the total for the whole run). `related_failures` holds every non-root failure and every skipped step. *Fix:* compute descendants per root. Also stop counting test nodes: a failed `stg_orders` reports 11 steps, 8 of them tests.
5. **Generic fix text is wrong for specific causes.** Expired certificate gets "check DNS and network", a BigQuery table in the wrong location gets "check the table was built", a BigQuery quota and a warehouse statement timeout get the generic API advice. Shown fixes are useful 73% of the time. *Fix:* add specific signatures (cert, location, quota) with their own text.
6. **Over-confidence on ambiguous cases.** A sensor timeout is reported high, but means "the file never arrived", which is medium. A BigQuery "not found in location EU" is reported high. *Fix:* cap sensor timeouts at medium, and treat "in location" as its own class.
7. **Data tests give symptoms only, often one hop off.** `not_null` and `unique` on a staging model are reported at the staging model with low confidence (right symptom, not the origin). Honest, but the 25% strict accuracy on data cases shows little help. A `logic_change` or a new accepted value gets `test_failure`. *Fix:* the agent step is where this belongs; make sure it gets the upstream diff.
8. **Taxonomy gaps.** No type for code errors, a full disk, or new values in a category column. Three cases cannot be right today. *Fix:* add `code_error`, `disk_full`, `source_data_new_values`.
9. **Report polish.** A run that fails before a model starts shows "unknown location". `runtriage bench` still has an unimplemented `score()`; this harness can replace it.

## Not verified

- The agent and verifier were **not run**: no API key is configured, and a paid run needs the lead's approval. Escalation is tested only with a scripted provider. `--agent` refuses to run without `--yes-paid`.
- The 36% that need the agent are mostly the hard cases. Rules-only numbers say nothing about how the agent does on them.
- All cases are written by one author, and the dbt files are synthetic. Real failures (PROGRESS item 2) would test the labels as much as the tool.
- Cost per diagnosis is $0 here. For a paid run, expect up to $0.25 per escalated diagnosis, but typically far less.
