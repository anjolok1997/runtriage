"""Core data structures shared by the adapters, rules layer, agent and reporter."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class FailureType(str, Enum):
    MISSING_COLUMN = "missing_column"
    MISSING_RELATION = "missing_relation"
    TYPE_MISMATCH = "type_mismatch"
    PERMISSION_DENIED = "permission_denied"
    RATE_LIMITED = "rate_limited"
    AUTH_FAILED = "auth_failed"
    TIMEOUT = "timeout"
    CONNECTION_ERROR = "connection_error"
    OUT_OF_MEMORY = "out_of_memory"
    DISK_FULL = "disk_full"  # the worker or its storage ran out of space
    CODE_ERROR = "code_error"  # a bug or an API change in code: TypeError, AttributeError, ImportError...
    BAD_PAYLOAD = "bad_payload"  # a field or key the code expected is missing or malformed
    EMPTY_INPUT = "empty_input"  # an upstream step succeeded but produced nothing
    CHECK_FAILED = "check_failed"  # a data check failed: a symptom, the cause is not known yet
    COMPILATION_ERROR = "compilation_error"
    SOURCE_DATA_NULLS = "source_data_nulls"
    SOURCE_DATA_DUPLICATES = "source_data_duplicates"
    LOGIC_CHANGE = "logic_change"
    TEST_FAILURE = "test_failure"  # symptom only: the root cause is not known yet
    JOIN_FANOUT = "join_fanout"  # a join multiplied rows; not duplicate source keys
    CDC_DUPLICATE = "cdc_duplicate"
    CDC_GAP = "cdc_gap"
    LOW_VOLUME = "low_volume"  # far fewer rows than this table's own history
    UNKNOWN = "unknown"


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class FailedNode:
    """A step that errored or failed: a dbt node, a Dagster asset, an Airflow task..."""

    unique_id: str
    name: str
    resource_type: str
    status: str  # "error" or "fail"
    message: str
    file_path: str | None = None
    attached_model: str | None = None  # tests only: the model the test checks
    test_name: str | None = None  # tests only: unique, not_null, ...
    column: str | None = None  # tests only: the column the test checks
    failures: int | None = None  # tests only: number of failing rows


@dataclass
class RunContext:
    """One failed pipeline run, in the neutral form every adapter produces."""

    project_dir: str
    source: str = "dbt"  # which adapter produced this: dbt, dagster, airflow, ...
    run_id: str | None = None
    parents: dict[str, list[str]] = field(default_factory=dict)  # step id -> upstream step ids
    failed: list[FailedNode] = field(default_factory=list)
    root_failures: list[FailedNode] = field(default_factory=list)  # failures with no failing ancestor
    skipped: list[str] = field(default_factory=list)  # nodes dbt skipped because something upstream failed
    parse_error: str | None = None  # set when dbt failed before running any node
    log_excerpt: str = ""
    run_results_stale: bool = False
    run_results_error: str | None = None  # run_results.json exists but cannot be read (truncated, not JSON)
    manifest: dict[str, Any] | None = None

    @property
    def has_failures(self) -> bool:
        return bool(self.failed or self.parse_error)


@dataclass
class Diagnosis:
    """The structured answer every path (rules or agent) must produce."""

    failure_type: FailureType
    model: str | None
    column: str | None
    summary: str
    evidence: list[str]
    suggested_fix: str | None
    confidence: Confidence
    source: str  # "rules" or "agent"
    needs_agent: bool = False  # True when the rules layer only saw a symptom
    related_failures: list[str] = field(default_factory=list)  # cascade members
    cost_usd: float = 0.0
    steps: int = 0
    recurrence: str | None = None  # "Seen 2 times before, last on 18 Nov."
    last_fix: str | None = None  # what fixed it last time, from `runtriage resolve`

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["failure_type"] = self.failure_type.value
        d["confidence"] = self.confidence.value
        return d
