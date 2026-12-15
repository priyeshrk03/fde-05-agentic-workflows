from triage.cli import main


def test_cli_demo_and_approve(db_path, capsys):
    assert main(["--db", db_path, "demo"]) == 0
    out = capsys.readouterr().out
    assert out.count("pending_approval") == 4 and "executed" in out
    assert main(["--db", db_path, "pending"]) == 0
    run_id = capsys.readouterr().out.split()[0]
    assert main(["--db", db_path, "approve", run_id, "--reviewer", "alice"]) == 0
    assert "executed" in capsys.readouterr().out
    assert main(["--db", db_path, "approve", run_id, "--reviewer", "alice"]) == 1
