"""Recurrence: has this failure happened before, and what fixed it last time?

Every diagnosis is recorded under a signature (failure type, step, column) in a local
file. The next time the same signature appears, the report says how often and when it was
last seen, and - if someone ran `runtriage resolve "..."` - what fixed it. A run diagnosed
twice (same run id) is counted once.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Diagnosis

DEFAULT_PATH = ".runtriage/recurrence.json"
KEEP_SIGHTINGS = 100


def signature(d: Diagnosis) -> str:
    return f"{d.failure_type.value}|{d.model or ''}|{d.column or ''}"


def label(d: Diagnosis) -> str:
    where = (d.model or "unknown location") + (f".{d.column}" if d.column else "")
    return f"{d.failure_type.value} in {where}"


def _load(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    data = json.loads(path.read_text()) if path.exists() else {}
    data.setdefault("incidents", {})
    data.setdefault("last_run", [])
    return data


def _save(data: dict[str, Any], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def _day(iso: str) -> str:
    dt = datetime.fromisoformat(iso)
    return f"{dt.day} {dt:%b}"


def annotate(diagnoses: list[Diagnosis], path: str | Path = DEFAULT_PATH, run_id: str | None = None,
             now: datetime | None = None, record: bool = True) -> list[Diagnosis]:
    """Set `recurrence` and `last_fix` on each diagnosis from history; then record this run."""
    if not diagnoses:
        return diagnoses
    now = now or datetime.now(timezone.utc)
    data = _load(path)
    for d in diagnoses:
        inc = data["incidents"].get(signature(d))
        if inc:
            prior = [s for s in inc["sightings"] if run_id is None or s["run_id"] != run_id]
            prior_count = inc["count"] - (len(inc["sightings"]) - len(prior))
            if prior_count > 0 and prior:
                times = "time" if prior_count == 1 else "times"
                d.recurrence = f"Seen {prior_count} {times} before, last on {_day(prior[-1]['at'])}."
                d.last_fix = inc.get("last_fix")
        if record:
            inc = data["incidents"].setdefault(signature(d), {"label": label(d), "count": 0, "sightings": []})
            if run_id is None or all(s["run_id"] != run_id for s in inc["sightings"]):
                inc["count"] += 1
                inc["sightings"] = (inc["sightings"] + [{"run_id": run_id, "at": now.isoformat()}])[-KEEP_SIGHTINGS:]
    if record:
        data["last_run"] = [signature(d) for d in diagnoses]
        _save(data, path)
    return diagnoses


def resolve(path: str | Path, fix: str, which: int | None = None, now: datetime | None = None) -> list[str]:
    """Attach what fixed it to the incidents from the most recent diagnosis (or only the Nth)."""
    if not Path(path).exists():
        return []
    data = _load(path)
    targets = data["last_run"]
    if which is not None:
        targets = targets[which - 1:which] if 1 <= which <= len(targets) else []
    now = now or datetime.now(timezone.utc)
    labels = []
    for sig in targets:
        inc = data["incidents"].get(sig)
        if inc:
            inc["last_fix"], inc["fixed_at"] = fix.strip().rstrip("."), now.isoformat()
            labels.append(inc["label"])
    if labels:
        _save(data, path)
    return labels
