"""What a new user sees on a first run in the wrong place: a clear message, not a traceback."""
import sys

from runtriage.cli import main


def test_diagnose_in_a_folder_without_a_dbt_run_says_so(tmp_path, capsys):
    assert main(["diagnose", "--project-dir", str(tmp_path), "--no-record"]) == 3  # 3, not 2: the Action treats it as a warning
    err = capsys.readouterr().err
    assert "No dbt run found" in err
    assert "run_results.json" in err
    assert "--run" in err


def test_diagnose_with_a_dbt_parse_error_log_is_still_a_diagnosis(tmp_path, capsys):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "dbt.log").write_text(
        "Running with dbt=1.10\nCompilation Error in model orders\n  Model 'orders' depends on 'x' which was not found\n")
    assert main(["diagnose", "--project-dir", str(tmp_path), "--no-record"]) == 1
    assert "No dbt run found" not in capsys.readouterr().err


def test_mcp_without_the_extra_names_the_install_command(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "mcp", None)  # makes `import mcp` raise ImportError
    assert main(["mcp"]) == 2
    assert 'pip install "runtriage[mcp]"' in capsys.readouterr().err
