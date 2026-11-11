"""Rules layer: recognise common dbt failures without any model call.

Each rule matches an error message pattern seen across warehouse adapters.
When a rule only sees a symptom (for example a failing unique test), the
diagnosis is marked needs_agent=True so the agent can look for the root cause.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .models import Confidence, Diagnosis, FailedNode, FailureType, RunContext


@dataclass
class Signature:
    failure_type: FailureType
    pattern: str  # regex; group "column" or "relation" is extracted when present
    fix: str


SIGNATURES: list[Signature] = [
    # Missing column, per adapter
    Signature(FailureType.MISSING_COLUMN, r'Referenced column "(?P<column>[^"]+)" not found', "missing_column"),  # DuckDB
    Signature(FailureType.MISSING_COLUMN, r'column "?(?:\w+\.)?(?P<column>\w+)"? does not exist', "missing_column"),  # Postgres
    Signature(FailureType.MISSING_COLUMN, r"Unrecognized name: (?P<column>\w+)", "missing_column"),  # BigQuery
    Signature(FailureType.MISSING_COLUMN, r"invalid identifier '(?:\w+\.)?(?P<column>\w+)'", "missing_column"),  # Snowflake
    Signature(FailureType.MISSING_COLUMN, r"Missing columns: '(?P<column>\w+)'", "missing_column"),  # ClickHouse
    # Missing model or table
    Signature(FailureType.MISSING_RELATION, r"depends on a node named '(?P<relation>[^']+)' which was not found", "missing_ref"),
    Signature(FailureType.MISSING_RELATION, r"Table with name (?P<relation>\S+) does not exist", "missing_table"),  # DuckDB
    Signature(FailureType.MISSING_RELATION, r'relation "(?P<relation>[^"]+)" does not exist', "missing_table"),  # Postgres
    Signature(FailureType.MISSING_RELATION, r"Not found: Table (?P<relation>\S+)", "missing_table"),  # BigQuery
    # Type problems
    Signature(FailureType.TYPE_MISMATCH, r"Could not convert string '(?P<value>[^']*)' to (?P<type>\w+)", "type_mismatch"),  # DuckDB
    Signature(FailureType.TYPE_MISMATCH, r"invalid input syntax for type (?P<type>\w+)", "type_mismatch"),  # Postgres
    Signature(FailureType.TYPE_MISMATCH, r"Bad (?P<type>\w+) value", "type_mismatch"),  # BigQuery
    # Permissions
    Signature(FailureType.PERMISSION_DENIED, r"(permission denied|Access Denied|insufficient privileges)", "permission"),
]

FIXES = {
    "missing_column": "Check whether the upstream source renamed or dropped `{column}`. "
                      "If it was renamed, map the new name in the staging model.",
    "missing_ref": "No model called `{relation}` exists any more. Check for a renamed or deleted file "
                   "and update the ref() calls that still use the old name.",
    "missing_table": "The table `{relation}` does not exist in the warehouse. Check that it was built, "
                     "that the schema is right, and that the ingestion job ran.",
    "type_mismatch": "A value could not be converted to {type}. Look for unexpected values such as "
                     "'{value}' in the source column and use try_cast or clean them upstream.",
    "permission": "The dbt user lacks access to an object. Check grants for the role used by this target.",
}

TEST_SYMPTOMS = {
    "unique": (FailureType.SOURCE_DATA_DUPLICATES, "duplicate values"),
    "not_null": (FailureType.SOURCE_DATA_NULLS, "null values"),
}


def _model_from_uid(uid: str | None) -> str | None:
    return uid.split(".")[-1] if uid else None


def match_message(message: str) -> tuple[Signature, dict[str, str]] | None:
    for sig in SIGNATURES:
        m = re.search(sig.pattern, message, flags=re.IGNORECASE)
        if m:
            return sig, {k: v for k, v in m.groupdict().items() if v is not None}
    return None


def _diagnose_error(node: FailedNode, related: list[str]) -> Diagnosis | None:
    hit = match_message(node.message)
    if not hit:
        return None
    sig, groups = hit
    fix = FIXES[sig.fix].format(**{"column": "?", "relation": "?", "type": "?", "value": "?", **groups})
    return Diagnosis(
        failure_type=sig.failure_type,
        model=node.name,
        column=groups.get("column"),
        summary=f"`{node.name}` failed: {sig.failure_type.value.replace('_', ' ')}.",
        evidence=[f"{node.unique_id}: {node.message.strip()[:300]}"],
        suggested_fix=fix,
        confidence=Confidence.HIGH,
        source="rules",
        related_failures=related,
    )


def _diagnose_test(node: FailedNode, related: list[str]) -> Diagnosis:
    model = _model_from_uid(node.attached_model)
    symptom = TEST_SYMPTOMS.get(node.test_name or "")
    if symptom:
        ftype, what = symptom
        summary = (f"Test `{node.name}` found {node.failures} rows with {what} in "
                   f"`{model}.{node.column}`. The cause is probably upstream; needs investigation.")
    else:
        ftype = FailureType.TEST_FAILURE
        summary = f"Test `{node.name}` failed ({node.failures} rows). The cause is not known yet."
    return Diagnosis(
        failure_type=ftype,
        model=model or node.name,
        column=node.column,
        summary=summary,
        evidence=[f"{node.unique_id}: {node.message.strip()[:300]}"],
        suggested_fix=None,
        confidence=Confidence.LOW,
        source="rules",
        needs_agent=True,
        related_failures=related,
    )


def _diagnose_parse_error(text: str) -> Diagnosis:
    hit = match_message(text)
    model = None
    m = re.search(r"Model '(?:model\.)?[\w]+\.(?P<model>\w+)'", text)
    if m:
        model = m.group("model")
    if hit:
        sig, groups = hit
        fix = FIXES[sig.fix].format(**{"column": "?", "relation": "?", "type": "?", "value": "?", **groups})
        return Diagnosis(
            failure_type=sig.failure_type, model=model, column=groups.get("column"),
            summary=f"dbt failed before running any model: {sig.failure_type.value.replace('_', ' ')}.",
            evidence=[text[:400]], suggested_fix=fix, confidence=Confidence.HIGH, source="rules",
        )
    return Diagnosis(
        failure_type=FailureType.COMPILATION_ERROR, model=model, column=None,
        summary="dbt failed before running any model (compilation or parsing error).",
        evidence=[text[:400]], suggested_fix=None, confidence=Confidence.MEDIUM, source="rules",
        needs_agent=True,
    )


def diagnose(ctx: RunContext) -> list[Diagnosis]:
    """Return one diagnosis per root failure. Empty list means nothing failed."""
    if ctx.parse_error:
        return [_diagnose_parse_error(ctx.parse_error)]

    results = []
    root_ids = {r.unique_id for r in ctx.root_failures}
    related = [f.unique_id for f in ctx.failed if f.unique_id not in root_ids] + ctx.skipped
    for node in ctx.root_failures:
        if node.resource_type == "test":
            results.append(_diagnose_test(node, related))
        else:
            d = _diagnose_error(node, related)
            results.append(d or Diagnosis(
                failure_type=FailureType.UNKNOWN, model=node.name, column=None,
                summary=f"`{node.name}` failed with an error the rules layer does not recognise.",
                evidence=[f"{node.unique_id}: {node.message.strip()[:300]}"],
                suggested_fix=None, confidence=Confidence.LOW, source="rules", needs_agent=True,
                related_failures=related,
            ))
    return results
