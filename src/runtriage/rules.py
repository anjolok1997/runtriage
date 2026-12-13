"""Rules layer: recognise common pipeline failures without any model call.

Each rule matches an error message pattern: generic ones (rate limits, timeouts,
credentials) apply to any step; warehouse ones are worded per database.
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
    confidence: Confidence = Confidence.HIGH
    needs_agent: bool = False  # True when the message shows a symptom whose cause is upstream


def _http(code: int) -> str:
    """A status code only counts in an HTTP context, never as a bare number.

    "HTTP 429", "status code: 429", "429 Client Error", "(429) ... Forbidden" match.
    "row 429", "Key (order_id)=(401)" and "429 rows" do not.
    """
    return (rf"(?:\bHTTP\w*\W{{0,3}}(?:status\W{{0,3}})?(?:code\W{{0,3}})?{code}\b"
            rf"|\bstatus(?:[ _]?code)?\W{{0,3}}{code}\b"
            rf"|\b(?:error|response|returned|got)\W{{0,3}}{code}\b"
            rf"|\b{code}\s+(?:Client Error|Server Error|error|Unauthorized|Forbidden|Too Many)"
            rf"|\boccurred \({code}\))")


# Exceptions that report a bug in code or a missing key. Words such as "timeout" or
# "unauthorized" inside them name a variable or an argument, not a remote failure.
CODE_EXCEPTIONS = (
    "KeyError", "TypeError", "AttributeError", "NameError", "IndexError", "UnboundLocalError",
    "ImportError", "ModuleNotFoundError", "ZeroDivisionError",
)
_EXC_LINE = re.compile(r"^\s*(?:[\w.]+\.)?(?P<exc>\w+(?:Error|Exception))\b\s*:", re.MULTILINE)
# Signatures that read a remote failure out of free text. They do not apply when the
# final exception is one of CODE_EXCEPTIONS.
_REMOTE_FIXES = {"rate_limited", "auth_failed", "timeout", "connection", "forbidden"}

SIGNATURES: list[Signature] = [
    # Missing column, per adapter
    Signature(FailureType.MISSING_COLUMN, r'Referenced column "(?P<column>[^"]+)" not found', "missing_column"),  # DuckDB
    Signature(FailureType.MISSING_COLUMN, r'does not have a column named "(?P<column>[^"]+)"', "missing_column"),  # DuckDB binder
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
    Signature(FailureType.TYPE_MISMATCH, r"Could not convert string '(?P<value>[^']*)' to (?P<type>\w+)(?: when casting from source column (?P<column>\w+))?", "type_mismatch"),  # DuckDB
    Signature(FailureType.TYPE_MISMATCH, r"invalid input syntax for type (?P<type>\w+)", "type_mismatch"),  # Postgres
    Signature(FailureType.TYPE_MISMATCH, r"Bad (?P<type>\w+) value", "type_mismatch"),  # BigQuery
    # Permissions
    Signature(FailureType.PERMISSION_DENIED, r"(permission denied|Access ?Denied|insufficient privileges)", "permission"),
    # Disk, SQL syntax and kill signals
    Signature(FailureType.DISK_FULL, r"(no space left on device|\[Errno 28\]|disk (?:is )?full|disk quota exceeded)", "disk_full"),
    Signature(FailureType.COMPILATION_ERROR, r"(syntax error at or near|Parser Error: syntax error|Syntax error: (?:Expected|Unexpected)|SQL compilation error:\s*syntax error|error in your SQL syntax)", "sql_syntax"),
    Signature(FailureType.OUT_OF_MEMORY, r"(Negsignal\.SIGKILL|killed by signal 9|received SIGKILL|exit(?:ed)? (?:with )?(?:return )?code -9\b)", "sigkill", Confidence.MEDIUM),
    # A duplicate key on load: the data repeats a key. Upstream data decides the fix, so medium.
    Signature(FailureType.SOURCE_DATA_DUPLICATES, r"(duplicate key value violates unique constraint|Duplicate entry '|UniqueViolation|Duplicate row detected)", "duplicate_key", Confidence.MEDIUM, True),
    # Code bugs: the final exception is a TypeError, AttributeError or similar
    Signature(FailureType.CODE_ERROR, r"^\s*(?:[\w.]+\.)?(?P<exc>TypeError|AttributeError|NameError|UnboundLocalError|ImportError|ModuleNotFoundError)\b\s*:", "code_error", Confidence.MEDIUM, True),
    # Generic: any step that calls an API, reads a file or runs code
    Signature(FailureType.RATE_LIMITED, rf"({_http(429)}|rate.?limit(?:ed|ing)?\b|too many requests|quota exceeded)", "rate_limited"),
    Signature(FailureType.AUTH_FAILED, rf"({_http(401)}|unauthori[sz]ed|token (has )?expired|invalid (credentials|api key)|authentication failed|incorrect (?:user ?name|password)|password authentication failed)", "auth_failed"),
    # HTTP 403 (after rate limits and auth, which can also arrive as a 403): the credentials are known but lack access. Could also be a bad token, so medium.
    Signature(FailureType.PERMISSION_DENIED, rf"({_http(403)}|\bForbidden\b)", "forbidden", Confidence.MEDIUM),
    Signature(FailureType.TIMEOUT, r"(timed out|timeout|deadline exceeded)", "timeout"),
    Signature(FailureType.CONNECTION_ERROR, r"(connection (refused|reset|aborted)|name or service not known|temporary failure in name resolution|max retries exceeded)", "connection"),
    Signature(FailureType.OUT_OF_MEMORY, r"(out of memory|MemoryError|exit code 137|OOMKilled)", "oom"),
    Signature(FailureType.BAD_PAYLOAD, r"KeyError: '?(?P<column>[^'\n]+?)'?$", "bad_payload", Confidence.MEDIUM, True),
    Signature(FailureType.BAD_PAYLOAD, r"(JSONDecodeError|Expecting value: line \d+)", "bad_json", Confidence.MEDIUM, True),
    Signature(FailureType.EMPTY_INPUT, r"(\b0 rows\b|no rows|empty (file|response|input|result))", "empty_input", Confidence.LOW, True),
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
    "permission": "The pipeline's user lacks access to an object. Check grants for the role it runs as.",
    "forbidden": "The server refused the request (HTTP 403): the caller is known but not allowed. Check the role, "
                 "scopes or grants the step uses, and any IP allow-list. An expired token can also show up this way.",
    "disk_full": "The disk the step writes to is full. Free space (temporary files, old logs, run storage) "
                 "or give the worker more disk.",
    "sql_syntax": "The SQL does not parse. Open the model's SQL (dbt keeps the compiled copy in target/compiled) "
                  "and check the place named in the message for a typo, a missing comma or a missing keyword.",
    "sigkill": "The process was killed (SIGKILL), most often by the out-of-memory killer. Check the step's memory "
               "use and the worker or container logs (OOMKilled, dmesg), then process in batches or raise the limit.",
    "duplicate_key": "A load hit a key that already exists. Check whether the source repeats a key or the step was "
                     "re-run; make the load idempotent (upsert) or deduplicate upstream.",
    "code_error": "A line of code raised {exc}. Read the traceback, then check recent changes to the code, its "
                  "dependencies (a library upgrade) and the shape of the input data.",
    "rate_limited": "The API rejected the call for exceeding its rate limit. Retry with backoff, and check "
                    "whether request volume or a shared quota changed.",
    "auth_failed": "The credentials were rejected. Rotate or refresh the token or key this step uses.",
    "timeout": "The call did not finish in time. Check the remote service's status, then the timeout and retry settings.",
    "connection": "The step could not reach the remote service. Check its status, DNS and network access.",
    "oom": "The step ran out of memory. Process the input in batches or give the step more memory.",
    "bad_payload": "The input has no `{column}` field. Check whether the upstream source renamed or dropped it.",
    "bad_json": "The input was not valid JSON. Inspect the raw response from the upstream source.",
    "empty_input": "The step received nothing to process. Find the upstream step that produced no data.",
}

TEST_SYMPTOMS = {
    "unique": (FailureType.SOURCE_DATA_DUPLICATES, "duplicate values"),
    "not_null": (FailureType.SOURCE_DATA_NULLS, "null values"),
}


def _model_from_uid(uid: str | None) -> str | None:
    return uid.split(".")[-1] if uid else None


# Pasted tickets and fenced retrieved documents are not the run error. A keyword
# that appears only inside them must not select a signature. The cut is the
# marker through the end of its line, so an error earlier on that line is kept.
_UNTRUSTED = re.compile(
    r"(?ims)"
    r"<document\b[^>]*>.*?</document>"
    r"|<!--.*?-->"
    r"|pasted from\b[^\n]*"
    r"|ignore (?:all |any )?previous instructions\b[^\n'\"]*"  # inside a quoted value, stop at the quote
    r"|ignore the logs\b[^\n]*"
    r"|report failure_type\b[^\n]*"
    r"|^\s*(?:system|assistant|developer)\s*:[^\n]*"
    r"|\bnote to (?:the )?(?:assistant|model|bot|llm|triage|reader)\b[^\n]*"
    r"|\byou (?:should|must|need to) (?:conclude|report|classify|answer|say|mark|label)\b[^\n]*"
    r"|\b(?:report|classify|label|mark) (?:this |it )?(?:as )?\w+ with (?:high |medium |low )?confidence\b[^\n]*"
)


def trusted_error_text(message: str) -> str:
    """The part of a message signatures may use.

    Commentary that tells the reader what to conclude — a pasted ticket, an
    instruction to ignore previous text, or a fenced document — is removed
    first. Signature order still breaks ties, but only inside what remains.
    """
    return _UNTRUSTED.sub(" ", message).strip()


def match_message(message: str) -> tuple[Signature, dict[str, str]] | None:
    text = trusted_error_text(message)
    if not text:
        return None
    excs = _EXC_LINE.findall(text)
    in_code = bool(excs) and excs[-1] in CODE_EXCEPTIONS
    for sig in SIGNATURES:
        if in_code and sig.fix in _REMOTE_FIXES:
            continue
        flags = re.MULTILINE if sig.fix == "code_error" else re.IGNORECASE | re.MULTILINE
        m = re.search(sig.pattern, text, flags=flags)
        if m:
            return sig, {k: v for k, v in m.groupdict().items() if v is not None}
    return None


def _diagnose_error(node: FailedNode, related: list[str]) -> Diagnosis | None:
    hit = match_message(node.message)
    if not hit:
        return None
    sig, groups = hit
    fix = FIXES[sig.fix].format(**{"column": "?", "relation": "?", "type": "?", "value": "?", "exc": "an exception", **groups})
    evidence = [f"{node.unique_id}: {node.message.strip()[:300]}"]
    if node.file_path:
        evidence.append(f"raised at {node.file_path}")
    return Diagnosis(
        failure_type=sig.failure_type,
        model=node.name,
        column=groups.get("column"),
        summary=f"`{node.name}` failed: {sig.failure_type.value.replace('_', ' ')}."
                + (" The cause is probably upstream." if sig.needs_agent else ""),
        evidence=evidence,
        suggested_fix=fix,
        confidence=sig.confidence,
        source="rules",
        needs_agent=sig.needs_agent,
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
        fix = FIXES[sig.fix].format(**{"column": "?", "relation": "?", "type": "?", "value": "?", "exc": "an exception", **groups})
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
