---
synthetic: true
title: unique test failed on customers.customer_id
models: [stg_customers, customers]
root_cause: source_data_duplicates
---

> Synthetic incident note written for the demo project. Not a real incident.

## What happened
`unique_customers_customer_id` and `unique_stg_customers_customer_id` failed together.

## Root cause
The CRM export was loaded twice for one day, so some rows in `raw_customers` were
duplicated. The marts were fine; the duplicates came straight from the source.

## Fix
Deduplicate in `stg_customers` with `qualify row_number() over (partition by id) = 1`
and ask the ingestion owner to make the load idempotent.
