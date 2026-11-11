"""Core data structures shared by the collector, rules layer, agent and reporter."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class FailureType(str, Enum):
    MISSING_COLUMN = "missing_column"
    MISSING_RELATION = "missing_relation"
    TYPE_MISMATCH = "type_mismatch"
    PERMISSION_DENIED = "permission_denied"
    COMPILATION_ERROR = "compilation_error"
    SOURCE_DATA_NULLS = "source_data_nulls"
    SOURCE_DATA_DUPLICATES = "source_data_duplicates"
    LOGIC_CHANGE = "logic_change"
    TEST_FAILURE = "test_failure"  # symptom only: the root cause is not known yet
    UNKNOWN = "unknown"


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class FailedNode:
    """A dbt node (model, test, seed, snapshot) that errored or failed in the run."""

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
    """Everything the collector found about one dbt invocation."""

    project_dir: str
    failed: list[FailedNode] = field(default_factory=list)
    root_failures: list[FailedNode] = field(default_factory=list)  # failures with no failing ancestor
    skipped: list[str] = field(default_factory=list)  # nodes dbt skipped because something upstream failed
    parse_error: str | None = None  # set when dbt failed before running any node
    log_excerpt: str = ""
    run_results_stale: bool = False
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

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["failure_type"] = self.failure_type.value
        d["confidence"] = self.confidence.value
        return d
