---
synthetic: true
title: stg_payments failed with a conversion error
models: [stg_payments]
root_cause: type_mismatch
---

> Synthetic incident note written for the demo project. Not a real incident.

## What happened
`stg_payments` failed with `Conversion Error: Could not convert string ... to INT32`.

## Root cause
The payment provider export started sending `N/A` in `raw_payments.amount` for
cancelled payments, so the column was loaded as text.

## Fix
Filter or null out non-numeric amounts with `try_cast(amount as integer)` and
raise the problem with the provider. Added a test on `raw_payments.amount`.
