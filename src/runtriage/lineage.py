"""Root-cause grouping on a dependency graph. Works for any orchestrator."""
from __future__ import annotations

from .models import FailedNode, FailureType
from .rules import match_message


def ancestors(step_id: str, parents: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(parents.get(step_id, []))
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack.extend(parents.get(node, []))
    return seen


def descendants(step_id: str, parents: dict[str, list[str]]) -> set[str]:
    children: dict[str, list[str]] = {}
    for child, ups in parents.items():
        for up in ups:
            children.setdefault(up, []).append(child)
    seen: set[str] = set()
    stack = list(children.get(step_id, []))
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack.extend(children.get(node, []))
    return seen


def subject(node: FailedNode) -> str:
    """What a failure is about: the checked step for tests and checks, the step itself otherwise."""
    return node.attached_model or node.unique_id


INDEPENDENT_TYPES = {
    FailureType.PERMISSION_DENIED, FailureType.AUTH_FAILED, FailureType.RATE_LIMITED, FailureType.TIMEOUT,
    FailureType.CONNECTION_ERROR, FailureType.OUT_OF_MEMORY, FailureType.DISK_FULL,
}


def has_own_cause(node: FailedNode) -> bool:
    hit = match_message(node.message or "")
    return bool(hit and hit[0].failure_type in INDEPENDENT_TYPES)


def find_root_failures(failed: list[FailedNode], parents: dict[str, list[str]]) -> list[FailedNode]:
    """Drop failures that are explained by a failing ancestor (cascade grouping).

    A downstream failure is kept as its own root when its error names a cause of its own
    (see INDEPENDENT_TYPES): it is then not folded under the upstream step."""
    subjects = {subject(f) for f in failed}
    roots = [f for f in failed
             if not (ancestors(subject(f), parents) & subjects) or (f.resource_type != "test" and has_own_cause(f))]
    return roots or failed
