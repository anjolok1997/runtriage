#!/usr/bin/env python3
"""Copy a bench --agent JSON into a results file with the facts of the run.

The digest, hardware, date, and commit come from this machine at record time.
A missing digest, a dirty tree, or a case set that is not the shop baseline
is an error. Nothing in those fields is filled in by hand.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _git(*args: str) -> str:
    return subprocess.check_output(["git", "-C", str(ROOT), *args], text=True).strip()


def _sysctl(name: str) -> str | None:
    """Read one value from sysctl (macOS and BSD); None when it is not available."""
    try:
        out = subprocess.check_output(["sysctl", "-n", name], text=True, stderr=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.CalledProcessError):
        return None
    return out.strip() or None


def _cpu_model() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    else:
        brand = _sysctl("machdep.cpu.brand_string")
        if brand:
            return brand
    raise SystemExit("error: could not read the CPU model from /proc/cpuinfo or sysctl; not recording hardware.")


def _mem_total_mib() -> int:
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    else:
        memsize = _sysctl("hw.memsize")
        if memsize and memsize.isdigit():
            return int(memsize) // (1024 * 1024)
    raise SystemExit("error: could not read total memory from /proc/meminfo or sysctl; not recording hardware.")


def hardware() -> dict:
    gpu = None
    gpu_check = "nvidia-smi not installed"
    try:
        listed = subprocess.check_output(["nvidia-smi", "-L"], text=True, stderr=subprocess.DEVNULL).strip()
    except FileNotFoundError:
        listed = ""
    except subprocess.CalledProcessError as exc:
        gpu_check = f"nvidia-smi failed: {exc}"
        listed = ""
    else:
        gpu_check = "nvidia-smi -L"
        gpu = listed or None
    return {
        "uname": subprocess.check_output(["uname", "-srm"], text=True).strip(),
        "cpu_model": _cpu_model(),
        "cpu_count": os.cpu_count(),
        "mem_total_mib": _mem_total_mib(),
        "gpu": gpu,
        "gpu_check": gpu_check,
    }


def ollama_library(tag: str, tags_url: str = "http://127.0.0.1:11434/api/tags") -> dict:
    with urllib.request.urlopen(tags_url, timeout=10) as resp:
        payload = json.load(resp)
    for model in payload.get("models") or []:
        if model.get("name") == tag or model.get("model") == tag:
            return model
    raise SystemExit(f"error: {tag} is not in the local Ollama library; not recording a digest.")


def model_record(spec: str, library_model: dict | None) -> dict:
    provider, _, tag = spec.partition(":")
    record = {"spec": spec, "provider": provider}
    if provider != "ollama":
        record["tag"] = tag or spec
        record["digest"] = None
        return record
    if not tag:
        raise SystemExit("error: ollama spec has no model tag.")
    if not library_model or not library_model.get("digest"):
        raise SystemExit(f"error: Ollama listed {tag} without a digest.")
    details = library_model.get("details") or {}
    record.update({
        "tag": tag,
        "digest": library_model["digest"],
        "size_bytes": library_model.get("size"),
    })
    for key, source in (("parameter_size", "parameter_size"), ("quantization", "quantization_level")):
        if details.get(source):
            record[key] = details[source]
    return record


def build_document(bench: dict, *, library_model: dict | None, command: str, completed_at: str) -> dict:
    if bench.get("path") != "agent":
        raise SystemExit("error: refusing to record a file that is not an agent run.")
    baseline = json.loads((ROOT / "demo_shop" / "baseline_rules.json").read_text())
    got = [row["id"] for row in bench.get("results") or []]
    if set(got) != set(baseline["cases"]) or len(got) != len(baseline["cases"]):
        raise SystemExit("error: agent results do not cover the shop baseline case set.")
    spec = bench.get("agent_model")
    if not spec:
        raise SystemExit("error: agent results have no agent_model.")
    dirty = _git("status", "--porcelain")
    if dirty:
        raise SystemExit("error: git tree is dirty, so the commit SHA would not match the code that ran.\n" + dirty)
    document = {
        "benchmark": "synthetic e-commerce shop pipeline (demo_shop), scripted failures",
        "command": command,
        "completed_at": completed_at,
        "date": completed_at[:10],
        "code_commit": _git("rev-parse", "HEAD"),
        "model": model_record(spec, library_model),
        "verify_model": bench.get("verify_model"),
        "hardware": hardware(),
        "path": bench["path"],
        "summary": bench["summary"],
        "agent": bench.get("agent"),
        "latency": bench.get("latency"),
        "verifier": bench.get("verifier"),
        "before_verification": bench.get("before_verification"),
        "results": bench["results"],
    }
    return document


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: scripts/record_eval.py BENCH.json DEST.json", file=sys.stderr)
        return 2
    source, dest = Path(argv[1]), Path(argv[2])
    bench = json.loads(source.read_text())
    spec = bench.get("agent_model") or ""
    provider, _, tag = spec.partition(":")
    library_model = ollama_library(tag) if provider == "ollama" else None
    command = os.environ.get("RUNTRIAGE_EVAL_COMMAND") or f"scripts/eval_agent.sh {spec}"
    completed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    document = build_document(bench, library_model=library_model, command=command, completed_at=completed_at)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(document, indent=2) + "\n")
    print(f"Wrote {dest}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
