# Evaluation cases

Labeled failure scenarios for `python -m runtriage.evalset` (see `docs/EVAL.md`).
These are **not** read by `runtriage bench`, which only globs `scenarios/*.yml`.

Each file has `dags:` (step graphs, Dagster and Airflow files only) and `cases:`.
A case describes one failed run and what a careful engineer would conclude from it.
Labels are written from the error text and the graph, never copied from tool output.

Case fields:

| Field | Meaning |
|---|---|
| `id`, `source`, `difficulty`, `tags` | identity; `source` is dagster, airflow or dbt |
| `realism` | `observed` = taken from a real run or the demo pipelines; `modelled` = a well-known error format reproduced by hand |
| `dag` + `failed` (+ `status`) | steps that failed; descendants become `skipped`; `status` overrides any step |
| `dbt:` | `failed` nodes, `mode` (build skips downstream, test does not), `parse_error`, `stale` |
| `expected.roots` | one entry per independent root cause (empty list: nothing should be reported) |
| root `origin` | the step where the problem starts (null: the run never started) |
| root `observed_at` | the step(s) that raised, when different from `origin` |
| root `failure_type` | a `FailureType` value, or a name outside the enum (a taxonomy gap) |
| root `accept_types` | other types that count as right (an honestly ambiguous error) |
| root `confidence` | the highest confidence the record alone supports, one level or a list of acceptable levels |
| root `downstream` | steps this root explains (`auto` for dbt: computed from the demo project graph) |
| root `fix_any` | words, any one of which a useful fix mentions |
| root `must_not_be` | types that would be a harmful misdiagnosis here |

Confidence rubric:

- **high**: the message names the cause class and the failing step is where it starts; stating a fix is safe.
- **medium**: the class is certain, but the trigger or origin is upstream or unverified, and the graph narrows it to one candidate.
- **low**: symptom only, several candidate origins, or the cause (a code change, the data) is invisible in the record.
