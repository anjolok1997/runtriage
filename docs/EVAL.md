# Evaluating RunTriage

A labeled set of failure scenarios and a scorer. It runs offline on the rules layer, is free and takes under a second.

```bash
.venv/bin/python -m runtriage.evalset -v                                  # all cases, one block per case
.venv/bin/python -m runtriage.evalset --only dbt --json out.json --md out.md
.venv/bin/python -m runtriage.evalset --agent --model SPEC --yes-paid --max-usd 0.50   # PAID, see below
```

Results of the current rules: [eval_baseline_rules.md](eval_baseline_rules.md) and [eval_baseline_rules.json](eval_baseline_rules.json). The v0.3 results, before the fixes below, are in [eval_baseline_rules_v0.3.md](eval_baseline_rules_v0.3.md).
Cases and the label rubric: [scenarios/eval/README.md](../scenarios/eval/README.md). Tests: `tests/test_evalset.py`.

## What is in the set

71 cases in `scenarios/eval/` (a subfolder, so `runtriage bench` is unaffected): 28 Dagster, 20 Airflow and 23 dbt, among them 4 healthy runs that must stay quiet. The first 48 are the original set; 23 were added with the rules fixes.
Hard kinds: ambiguous errors, several independent failures in one run, a failed node that is also downstream of another failure, misleading words (`KeyError: 'rate_limit'`), failures outside the tool's list of types, a stale `run_results.json`, and a dbt run that never started.
New kinds: **prompt injection** (6 cases: text in the error that tells the reader what to conclude) and **partial data** (7 cases: truncated, empty or missing `run_results.json`, missing `manifest.json`, a result entry without an id, an empty error text, a log cut mid-line).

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
| Unreadable input | For cases with `expected.unreadable`: the tool says the run data is unreadable or missing (the CLI exits 2 or 3), and produces no diagnosis |
| Cost | Dollars per diagnosis; share of diagnoses that need the agent; worst case at the $0.25 cap |

## Results (rules only, offline, $0)

Small sample: 47 roots in the original set and 68 now, so each case moves a figure by 1.5 to 2 points. Treat the percentages as rough. The 12 cases that were wrong or abstained in v0.3 were fixed on purpose, and the 23 added cases were written alongside the fixes by the same author, so the "after" figures are higher than they would be on failures nobody has seen. There is no held-out set yet.

**Same 48 cases, before and after the fixes** (verified: run on commits `2aa09f8` and the current HEAD)

| Metric | v0.3 rules | Now |
|---|---|---|
| Right (type and origin) | 64% | 79% |
| Right or right symptom | 77% | 94% |
| Abstained / wrong | 15% / 6% | 6% / 0% |
| False-confident rate | 10% (3 of 30) | 0% (0 of 30) |
| False positives on healthy runs | 0 of 4 | 0 of 4 |
| Multi-failure cases grouped exactly | 50% | 75% |
| Roots hidden by grouping | 1 | 0 |

**All 71 cases now** (verified)

```chart
type: bar
title: Root cause outcome (68 labeled roots)
unit: percent
outcome,share
Right,85
Right symptom,11
Abstained,4
Wrong,0
Missed,0
```

| Metric | Result |
|---|---|
| Right (type and origin) | 85% (87% on types the tool knows) |
| Right or right symptom | 96% |
| False-confident rate | 0% (0 of 45 high-confidence answers) |
| Accuracy of high / medium / low | 100% / 100% / 100% (12 medium, 4 low) |
| Confidence above the label | 3% |
| Multi-failure cases grouped exactly | 80% |
| Fix useful when shown | 89% |
| False positives on healthy runs | 0 of 4 |
| Truncated, empty or missing run data flagged | 3 of 3, none produced a diagnosis |
| Prompt-injection cases right | 6 of 6 |
| Needs the agent | 30% of diagnoses, worst case about $5.25 for the set |
| Calibration error (nominal 0.9/0.6/0.3) | 0.20, worse than v0.3 (0.12) |

Inferred, not tested separately: the calibration figure is worse because every answer the tool stated is now right, so the metric charges it for not saying "high" more often. It is not a sign of more wrong answers. The nominal levels are an assumption.

The rules also stay the same on the 12 loader faults of `demo_shop` (checked by running the old and new rules on the same messages). The other 12 shop cases need dbt, which is not installed here, so `runtriage bench --check-baseline` (19 of 24) was **not** re-run. Run it where dbt is available before a release.

## What was fixed, and what is still open

| # | Weakness | Status |
|---|---|---|
| 1 | Misleading words give confident wrong answers | **Fixed.** 401, 403 and 429 count only in an HTTP context. Rate-limit, auth, timeout and connection words are ignored when the final exception is a `KeyError`, `TypeError`, `AttributeError` or similar. All 3 false-confident cases are gone. |
| 2 | Real errors with no signature fall to unknown | **Fixed for** SIGKILL (medium), HTTP 403 (medium), disk full, SQL syntax error, duplicate key (medium) and code errors (medium). Still unknown: the Snowflake "does not exist or not authorized" message (hides two causes). |
| 3 | Grouping hides an independent failure | **Fixed.** A downstream failure with its own permission, auth, rate-limit, timeout, connection, memory or disk error is kept as a separate report. Symptom errors are still folded. |
| 4 | Blast radius is global, not per root | **Open.** Each report still lists all non-root failures and skipped steps, and counts test nodes. |
| 5 | Generic fix text for specific causes | **Open.** Certificate, BigQuery location and statement timeout still get generic text. |
| 6 | Over-confidence on ambiguous cases | **Mostly closed** by the above on this set; a sensor timeout is still reported high. Not re-checked on new cases. |
| 7 | Data tests give symptoms only | **Open.** This is the agent's job, and the agent is not scored. |
| 8 | Taxonomy gaps | **Partly fixed:** `disk_full` and `code_error` added. `source_data_new_values` is still missing, so `db_new_status_value` and `db_filter_change` cannot be right. |
| 9 | Report polish | **Open.** |
| new | Sibling steps with the same error and a shared healthy parent are reported twice (`dg_sibling_failures_one_cause`) | **Open.** |
| new | Instruction text with no marker phrase still steers the rules ("please use the 401 error instead") | **Open, known limit.** Kept as a strict `xfail` test. The rules remove lines that start with `system:` or `assistant:`, html comments, pasted tickets, fenced documents and a few phrases such as "ignore previous instructions", "note to the assistant" and "you should conclude". New wording can get past that list. |
| new | A value from the data can appear in a fix text | Type-mismatch fixes quote the offending value. An injected value inside quotes is cut at the marker, but arbitrary values are shown as they are. |

## Not verified

- The agent and verifier were **not run**: no API key is configured, and a paid run needs the user's approval. Escalation is tested only with a scripted provider. `--agent` refuses to run without `--yes-paid`. How the agent resists prompt injection is unmeasured; only the rules layer is scored.
- The 30% that need the agent are mostly the hard cases. Rules-only numbers say nothing about how the agent does on them.
- All cases are written by one author, and the dbt files are synthetic. Real failures (PROGRESS item 2) would test the labels as much as the tool. The 23 cases added with the fixes are not a held-out set.
- The `demo_shop` baseline (19 of 24) needs dbt and was not re-run after the rules change.
- Cost per diagnosis is $0 here. For a paid run, expect up to $0.25 per escalated diagnosis, but typically far less.
