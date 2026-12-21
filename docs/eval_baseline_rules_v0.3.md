# runtriage evaluation (rules layer only, offline)

48 cases, 47 labeled root causes, 47 diagnoses produced.

| Metric | Value |
|---|---|
| Root cause right (type and origin) | 64% (68% on types the tool knows) |
| Right or right symptom (type right, one hop off) | 77% (82%) |
| Abstained / missed / wrong | 15% / 2% / 6% |
| Grouping exact (right number of reports, no duplicates) | 96%; multi-failure cases 50% |
| Roots hidden by grouping / over-split reports | 1 / 1 |
| Blast radius precision / recall | 98% / 100% (3 of 46 reports name steps that are not downstream; 11 also count test nodes) |
| Confidence matches label / too high / too low | 83% / 9% / 9% |
| Calibration error (nominal 0.9/0.6/0.3) | 0.1158 |
| False-confident rate (high confidence and wrong) | 10% (3 of 30) |
| False positives on healthy runs | 0 of 4 |
| Shown fix is useful | 73% of 30; 3 shown on a wrong diagnosis |
| Report size | max 5 lines, 170 chars; 54.0 words per report on average |
| Cost | $0.0 total; 36% of diagnoses need the agent (worst case $4.25 at the $0.25 cap) |

## Accuracy by confidence the tool stated (claims only)

| Confidence | Diagnoses | Right or right symptom | Wrong |
|---|---|---|---|
| high | 30 | 90% | 10% |
| medium | 4 | 100% | 0% |
| low | 4 | 100% | 0% |

## By source

| source | Cases | Roots | Right | Right or symptom | Wrong |
|---|---|---|---|---|---|
| airflow | 13 | 13 | 69% | 69% | 8% |
| dagster | 19 | 19 | 63% | 79% | 11% |
| dbt | 16 | 15 | 60% | 80% | 0% |

## By difficulty

| difficulty | Cases | Roots | Right | Right or symptom | Wrong |
|---|---|---|---|---|---|
| easy | 17 | 15 | 87% | 87% | 0% |
| hard | 15 | 18 | 50% | 67% | 17% |
| medium | 16 | 14 | 57% | 79% | 0% |

## By tag

| tag | Cases | Roots | Right | Right or symptom | Wrong |
|---|---|---|---|---|---|
| ambiguous | 8 | 8 | 62% | 62% | 0% |
| api | 8 | 8 | 88% | 88% | 0% |
| cascade | 15 | 17 | 71% | 94% | 0% |
| data | 4 | 4 | 25% | 75% | 0% |
| fix_quality | 4 | 4 | 100% | 100% | 0% |
| grouping_risk | 1 | 2 | 50% | 50% | 0% |
| honest_unknown | 3 | 3 | 67% | 67% | 0% |
| misleading_token | 5 | 5 | 40% | 40% | 60% |
| multi_failure | 4 | 7 | 57% | 86% | 0% |
| needs_git | 1 | 1 | 0% | 0% | 0% |
| no_failure | 4 | 0 | n/a | n/a | n/a |
| one_cause | 1 | 1 | 0% | 100% | 0% |
| parse_error | 3 | 3 | 100% | 100% | 0% |
| resources | 4 | 4 | 50% | 50% | 0% |
| rules_gap | 4 | 4 | 0% | 0% | 0% |
| stale | 1 | 1 | 100% | 100% | 0% |
| symptom_downstream | 6 | 6 | 0% | 67% | 17% |
| taxonomy_gap | 3 | 3 | 0% | 0% | 33% |
| warehouse | 13 | 13 | 85% | 85% | 8% |

## Cases that went wrong

| Case | What the tool said | Label | Verdict |
|---|---|---|---|
| af_sigkill_oom | unknown@transform_orders (low) | out_of_memory@transform_orders | abstain |
| af_trigger_rule_all_done | timeout@extract_orders (high) | timeout@extract_orders, permission_denied@cleanup_tmp | missed, grouping |
| af_http_403 | unknown@extract_orders (low) | permission_denied@extract_orders | abstain |
| af_unique_violation_key_401 | auth_failed@load_warehouse (high) | source_data_duplicates@load_warehouse | wrong |
| dg_snowflake_not_authorized | unknown@orders_enriched (low) | missing_relation@orders_enriched | abstain |
| dg_keyerror_named_rate_limit | rate_limited@orders_enriched (high) | bad_payload@extract_fx_rates | wrong |
| dg_typeerror_timeout_kwarg | timeout@extract_orders (high) | code_error@extract_orders | wrong |
| dg_sibling_failures_one_cause | bad_payload@parse_clicks (medium); bad_payload@parse_views (medium) | bad_payload@raw_events | grouping |
| dg_disk_full | unknown@orders_enriched (low) | disk_full@orders_enriched | abstain |
| db_filter_change | test_failure@assert_no_orders_dropped (low) | logic_change@stg_orders | abstain |
| db_new_status_value | test_failure@stg_orders (low) | source_data_new_values@raw_orders | abstain |
| db_sql_syntax_error | unknown@stg_payments (low) | compilation_error@stg_payments | abstain |
