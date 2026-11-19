"""Guardrails every tool call passes through. The model cannot skip this layer."""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp


class GuardrailError(Exception):
    """Raised when a tool call is refused. The message is returned to the model."""


READ_ONLY_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
FORBIDDEN = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Merge, exp.Command)


def check_read_only_sql(sql: str, dialect: str | None = None) -> str:
    """Allow a single SELECT (or set operation of SELECTs). Refuse everything else."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.ParseError as e:
        raise GuardrailError(f"Could not parse SQL: {e}") from e
    if len(statements) != 1:
        raise GuardrailError("Exactly one SQL statement is allowed.")
    stmt = statements[0]
    if not isinstance(stmt, READ_ONLY_ROOTS):
        raise GuardrailError(f"Only SELECT queries are allowed, got {type(stmt).__name__}.")
    if any(stmt.find_all(*FORBIDDEN)):
        raise GuardrailError("The query contains a write or DDL operation.")
    return sql


@dataclass
class Budget:
    """Limits for one investigation. Checked before every model call and tool call."""

    max_steps: int = 12
    max_tokens: int = 60_000
    max_cost_usd: float = 0.25
    max_rows: int = 50
    steps: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    events: list[str] = field(default_factory=list)

    def charge(self, tokens: int = 0, cost_usd: float = 0.0) -> None:
        self.tokens += tokens
        self.cost_usd += cost_usd

    def step(self) -> None:
        """Charge one tool call."""
        if self.steps >= self.max_steps:  # a refused call is not a step taken
            raise GuardrailError(f"Step limit reached ({self.max_steps}). Report what you have.")
        self.steps += 1
        self.check_spend()

    def check_spend(self) -> None:
        if self.tokens > self.max_tokens:
            raise GuardrailError(f"Token budget reached ({self.max_tokens}). Report what you have.")
        if self.cost_usd > self.max_cost_usd:
            raise GuardrailError(f"Cost budget reached (${self.max_cost_usd}). Report what you have.")
