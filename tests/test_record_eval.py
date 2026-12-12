"""The live-eval record refuses a file that would invent a digest or a case."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("record_eval", ROOT / "scripts" / "record_eval.py")
record_eval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(record_eval)


def test_ollama_record_keeps_the_digest_the_library_returned():
    library = {
        "name": "qwen2.5:7b-instruct",
        "digest": "abc123",
        "size": 10,
        "details": {"parameter_size": "7.6B", "quantization_level": "Q4_K_M"},
    }
    got = record_eval.model_record("ollama:qwen2.5:7b-instruct", library)
    assert got["digest"] == "abc123"
    assert got["parameter_size"] == "7.6B"
    assert got["quantization"] == "Q4_K_M"


def test_ollama_record_refuses_a_missing_digest():
    with pytest.raises(SystemExit):
        record_eval.model_record("ollama:qwen2.5:7b-instruct", {"name": "qwen2.5:7b-instruct"})


def test_record_refuses_a_partial_case_set():
    baseline = json.loads((ROOT / "demo_shop" / "baseline_rules.json").read_text())
    one = next(iter(baseline["cases"]))
    bench = {"path": "agent", "agent_model": "ollama:qwen2.5:7b-instruct", "results": [{"id": one}]}
    with pytest.raises(SystemExit, match="case set"):
        record_eval.build_document(
            bench, library_model={"digest": "abc"}, command="make eval-agent",
            completed_at="2026-11-28T00:00:00Z",
        )


def test_hardware_reads_the_machine_and_does_not_invent_a_gpu():
    info = record_eval.hardware()
    assert info["cpu_model"]
    assert info["cpu_count"] >= 1
    assert info["mem_total_mib"] > 0
    assert info["gpu"] is None or isinstance(info["gpu"], str)


def test_hardware_falls_back_to_sysctl_when_proc_is_missing(monkeypatch):
    real_exists = record_eval.Path.exists
    monkeypatch.setattr(record_eval.Path, "exists", lambda self: False if str(self).startswith("/proc/") else real_exists(self))
    values = {"machdep.cpu.brand_string": "Test CPU", "hw.memsize": str(4 * 1024 * 1024 * 1024)}
    monkeypatch.setattr(record_eval, "_sysctl", lambda name: values.get(name))
    assert record_eval._cpu_model() == "Test CPU"
    assert record_eval._mem_total_mib() == 4096


def test_hardware_refuses_to_guess_when_no_source_works(monkeypatch):
    real_exists = record_eval.Path.exists
    monkeypatch.setattr(record_eval.Path, "exists", lambda self: False if str(self).startswith("/proc/") else real_exists(self))
    monkeypatch.setattr(record_eval, "_sysctl", lambda name: None)
    with pytest.raises(SystemExit):
        record_eval._cpu_model()
    with pytest.raises(SystemExit):
        record_eval._mem_total_mib()
