---
synthetic: true
title: stg_orders failed after an upstream column rename
models: [stg_orders]
root_cause: missing_column
---

> Synthetic incident note written for the demo project. Not a real incident.

## What happened
`stg_orders` failed with `Referenced column "customer_id" not found`.

## Root cause
The order system renamed `customer_id` to `cust_id` in its export without notice.

## Fix
Map the new name in `stg_orders` (`cust_id as customer_id`) and add a contract
on `raw_orders` so the next rename fails loudly at ingestion.
