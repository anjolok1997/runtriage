"""Root-cause grouping on a dependency graph. Works for any orchestrator."""
from __future__ import annotations

from .models import FailedNode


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


def find_root_failures(failed: list[FailedNode], parents: dict[str, list[str]]) -> list[FailedNode]:
    """Drop failures that are explained by a failing ancestor (cascade grouping)."""
    subjects = {subject(f) for f in failed}
    roots = [f for f in failed if not (ancestors(subject(f), parents) & subjects)]
    return roots or failed
