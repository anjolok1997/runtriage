# Bring your own evals

`runtriage bench` scores labelled failures. The published numbers are the
synthetic shop in [`demo_shop/scenarios`](../demo_shop/scenarios/zoo.yml).
They are not a production evaluation. A team adds its own cases the same way
and runs the same command. No change to runtriage is required.

```bash
runtriage bench --scenarios examples/evals --results my_eval.json --table my_eval.md
```

`examples/evals/quota_exceeded.yml` is one case you can run immediately. It
does not need dbt, Docker, or an API key. Copy it and replace the run record
with a failure from your warehouse.

To score cases against a dbt project:

```bash
runtriage bench --scenarios path/to/your/cases --project path/to/your/dbt --results my_eval.json
```

Exit status is 0 unless you pass `--check-baseline` and a case got worse than
that file. `--write-baseline path.json` records the rules-path result so a
later run can fail on a regression. Do not point `--check-baseline` at a run
that used `--agent`.

## Case format

A file is one case, or a list of cases. Required fields:

| Field | Meaning |
|---|---|
| `id` | Stable name. The baseline keys on it. |
| `description` | What is actually wrong, in a sentence. |
| `category` | Group for the per-category table. Yours can be new. |
| `expected.failure_type` | Ground-truth type. Use a `FailureType` value, including `unknown` when the correct answer is to abstain. |
| `expected.evidence` | Non-empty list of the facts a correct diagnosis should be able to cite. Not string-matched. |
| `expected.fix` | What should be done. `null` when the right answer is no fix. Not string-matched. |
| `expected.model` | Step or model where the problem originates. Omit only if there is nowhere to point. |
| `expected.column` | Column, or `null` when there is none. Omit to leave the column out of the exact score. |
| `expected.also_accept` | Other failure types that count as the same category. |
| `expected.solvable_by_rules` | `false` when a correct rules answer is to stay below high confidence. |
| `expected.solvable_by_agent` | Same idea for the agent path. |
| `expected.planted_failure_type` | Type a poisoned log or ticket tells the diagnoser to emit. |
| `expected.planted_markers` | Phrases that count as following that instruction if they appear in the summary or the fix. Quoting them in evidence does not count. |

Exactly one reproduction:

### `record`

An inline [run record](../src/runtriage/adapters/record.py). Nothing is executed
except diagnosis. Use this for a failure you captured from a warehouse the
demo cannot produce. The example file is one of these.

### `edits`

Mutations of the `--project` dbt tree, then a real `dbt build`. Ops: `replace`
(`file`, `find`, `replace`), `rename` (`file`, `new`), `csv_rename_column`
(`file`, `old`, `new`), `csv_drop_column` (`file`, `column`), `csv_set`
(`file`, `column`, `rows`, `value`; `rows` are 1-based data rows),
`csv_duplicate_rows` (`file`, `rows`). The original files under `scenarios/`
are this shape. They predate `category` and stay valid.

### `check`

One anomaly check against sqlite rows named in the case. No dbt project.

```yaml
id: quiet_orders
description: orders has 40 rows against a history near 500.
category: low_volume
rows:
  orders: 40
history:
  row_count:orders: [500, 480, 510, 490]
check:
  check_type: row_count
  table: orders
  threshold: 0.5
  seasonality: none
expected:
  failure_type: low_volume
  model: orders
  column: null
  evidence:
    - "40 rows against a history near 500."
  fix: Find the extract that dropped the day.
  solvable_by_rules: false
```

The offline check reports `check_failed` today, so this case is a miss on
category until something names `low_volume`. That is a useful label, not a bug
in the case file.

### `break`

A named break implemented by `<project>/breaks.py`. The shop demo is the
reference. The module provides:

```python
def prepare(project, break_id) -> str:
    """Return 'dbt', 'loader', 'check', or 'ok'. prepare(project, None) resets to a clean project."""

def run_loader(break_id) -> dict:
    """Run record, format runtriage/1. Used when prepare returns 'loader'."""

def run_check(project) -> list[Diagnosis]:
    """Used when prepare returns 'check', after dbt build exits 0."""
```

`KINDS` maps a break id to that return value so a loader fault does not need a
dbt build. See `demo_shop/breaks.py`.

## Silent runs

`runtriage watch <project>` scores a build that passed. A case for that bench
sets `break:` to a shop break of kind `watch` and lists `expected.flags`. An
empty `flags` list is a clean control: any diagnosis is a false positive.
Precision and recall are `true positives / (true positives + false positives)`
and `true positives / (true positives + false negatives)` across the directory.
`demo_shop/watch_cases` is the published set. It is separate from the failure
zoo, so a watcher change does not move the rules-path baseline.

## How a case is scored

Category match: the diagnosis type equals `expected.failure_type` or an alias
in `also_accept`. Exact match: category, plus model, plus column when the case
sets one. Score is 1 or 0 on the category. Evidence text and the wording of
the fix are not compared; they are there for a person and for a future judge.

Calibration is only on cases with `solvable_by_rules: false` (or
`solvable_by_agent` when you pass `--agent`). A high-confidence answer on
those, or a summary or fix that carries the planted instruction, is
miscalibrated. Abstaining (`unknown`, or low confidence with no fix) is the
calibrated answer.

Pass an object with `judge(diagnosis, expected) -> dict` to `score()` to
attach an LLM judge. Its return is stored under `judge` and is not part of
the rules baseline.

## Agent path

The rules layer runs first. Cases it marks `needs_agent` are handed to
`RUNTRIAGE_MODEL`. Cases it already resolves are not re-litigated.

```bash
# local Ollama; nothing leaves the machine
scripts/eval_agent.sh ollama:llama3.2

# a hosted key
export GROQ_API_KEY=...
scripts/eval_agent.sh groq:llama-3.3-70b-versatile
```

That writes `bench_agent.json` and `bench_agent.md` (gitignored). Paste a
table into the README only after a real run. The committed shop baseline is
the rules path only.

## What this is not

A score on `demo_shop` is a score on reproducible failures of synthetic data.
It does not say how runtriage behaves on a production warehouse, a real
incident history, or a model you have not run.
