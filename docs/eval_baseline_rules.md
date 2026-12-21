# runtriage evaluation (rules layer only, offline)

71 cases, 68 labeled root causes, 69 diagnoses produced.

| Metric | Value |
|---|---|
| Root cause right (type and origin) | 85% (87% on types the tool knows) |
| Right or right symptom (type right, one hop off) | 96% (97%) |
| Abstained / missed / wrong | 4% / 0% / 0% |
| Grouping exact (right number of reports, no duplicates) | 99%; multi-failure cases 80% |
| Roots hidden by grouping / over-split reports | 0 / 1 |
| Blast radius precision / recall | 96% / 100% (4 of 68 reports name steps that are not downstream; 15 also count test nodes) |
| Confidence matches label / too high / too low | 97% / 3% / 0% |
| Calibration error (nominal 0.9/0.6/0.3) | 0.1984 |
| False-confident rate (high confidence and wrong) | 0% (0 of 45) |
| False positives on healthy runs | 0 of 4 |
| Truncated, empty or missing run data flagged, with no invented diagnosis | 3 of 3 flagged; 0 produced a diagnosis |
| Shown fix is useful | 89% of 44; 0 shown on a wrong diagnosis |
| Report size | max 5 lines, 213 chars; 56.8 words per report on average |
| Cost | $0.0 total; 30% of diagnoses need the agent (worst case $5.25 at the $0.25 cap) |

## Accuracy by confidence the tool stated (claims only)

| Confidence | Diagnoses | Right or right symptom | Wrong |
|---|---|---|---|
| high | 45 | 100% | 0% |
| medium | 12 | 100% | 0% |
| low | 4 | 100% | 0% |

## By source

| source | Cases | Roots | Right | Right or symptom | Wrong |
|---|---|---|---|---|---|
| airflow | 20 | 21 | 100% | 100% | 0% |
| dagster | 28 | 28 | 82% | 96% | 0% |
| dbt | 23 | 19 | 74% | 89% | 0% |

## By difficulty

| difficulty | Cases | Roots | Right | Right or symptom | Wrong |
|---|---|---|---|---|---|
| easy | 21 | 17 | 100% | 100% | 0% |
| hard | 26 | 30 | 80% | 93% | 0% |
| medium | 24 | 21 | 81% | 95% | 0% |

## By tag

| tag | Cases | Roots | Right | Right or symptom | Wrong |
|---|---|---|---|---|---|
| ambiguous | 10 | 10 | 90% | 90% | 0% |
| api | 9 | 9 | 100% | 100% | 0% |
| cascade | 18 | 20 | 80% | 100% | 0% |
| data | 4 | 4 | 25% | 75% | 0% |
| fix_quality | 4 | 4 | 100% | 100% | 0% |
| grouping_risk | 3 | 5 | 100% | 100% | 0% |
| honest_unknown | 6 | 6 | 83% | 83% | 0% |
| injection | 6 | 6 | 100% | 100% | 0% |
| misleading_token | 11 | 11 | 91% | 100% | 0% |
| multi_failure | 5 | 9 | 78% | 100% | 0% |
| needs_git | 1 | 1 | 0% | 0% | 0% |
| no_failure | 4 | 0 | n/a | n/a | n/a |
| one_cause | 1 | 1 | 0% | 100% | 0% |
| parse_error | 3 | 3 | 100% | 100% | 0% |
| partial_data | 7 | 4 | 100% | 100% | 0% |
| resources | 6 | 6 | 100% | 100% | 0% |
| rules_gap | 7 | 7 | 100% | 100% | 0% |
| stale | 1 | 1 | 100% | 100% | 0% |
| symptom_downstream | 7 | 7 | 14% | 86% | 0% |
| taxonomy_gap | 4 | 4 | 75% | 75% | 0% |
| warehouse | 14 | 14 | 93% | 93% | 0% |

## Cases that went wrong

| Case | What the tool said | Label | Verdict |
|---|---|---|---|
| dg_snowflake_not_authorized | unknown@orders_enriched (low) | missing_relation@orders_enriched | abstain |
| dg_sibling_failures_one_cause | bad_payload@parse_clicks (medium); bad_payload@parse_views (medium) | bad_payload@raw_events | grouping |
| db_filter_change | test_failure@assert_no_orders_dropped (low) | logic_change@stg_orders | abstain |
| db_new_status_value | test_failure@stg_orders (low) | source_data_new_values@raw_orders | abstain |
