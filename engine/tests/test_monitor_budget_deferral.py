import json
import sqlite3
import sys

import pytest

from reinman import cli
from reinman.db import D1BudgetExceeded, D1DailyBudgetReached, SCHEMA_DIR


def stop(err):
    def fail(*args, **kwargs):
        raise err
    return fail


def test_optional_preflight_defers_at_daily_cap(monkeypatch, tmp_path, capsys):
    output, summary = tmp_path / "output", tmp_path / "summary"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(cli, "connect", lambda _: object())
    monkeypatch.setattr(cli, "ensure_baseline", stop(AssertionError("preflight must be read-only")))
    monkeypatch.setattr(cli.documents, "ready_count", stop(D1DailyBudgetReached("daily cap")))
    monkeypatch.setattr(sys, "argv", ["reinman", "documents-ready"])
    assert cli.entrypoint() == 0
    assert output.read_text() == "ready=0\n"
    assert "**Deferred:** documents-ready" in summary.read_text()
    assert '"deferred": "documents-ready"' in capsys.readouterr().out


def test_preflight_below_cap_keeps_documents_ready(monkeypatch, tmp_path, capsys):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(cli, "connect", lambda _: object())
    monkeypatch.setattr(cli.documents, "ready_count", lambda _: 4)
    assert cli.main(["documents-ready"]) == 0
    assert output.read_text() == "ready=4\n"
    assert json.loads(capsys.readouterr().out) == {"ready": 4}


@pytest.mark.parametrize("step", ["ensure_baseline", "monitor"])
def test_monitor_reports_daily_deferral_before_or_during_a_run(monkeypatch, capsys, step):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(cli, "connect", lambda _: object())
    monkeypatch.setattr(cli, "ensure_baseline", lambda _: None)
    monkeypatch.setattr(cli, step, stop(D1DailyBudgetReached("daily cap")))
    monkeypatch.setattr(sys, "argv", ["reinman", "monitor"])
    assert cli.entrypoint() == 0
    assert '"deferred": "monitor"' in capsys.readouterr().out


@pytest.mark.parametrize("command", ["monitor", "documents-ready", "daily"])
def test_analytics_failure_still_fails_closed(monkeypatch, command):
    failure = stop(D1BudgetExceeded("analytics unavailable"))
    monkeypatch.setattr(cli, "connect", lambda _: object())
    monkeypatch.setattr(cli, "ensure_baseline", failure)
    monkeypatch.setattr(cli.documents, "ready_count", failure)
    monkeypatch.setattr(sys, "argv", ["reinman", command])
    assert cli.entrypoint() == 1


def test_monitor_below_cap_keeps_existing_pipeline(monkeypatch, capsys):
    db = object()
    baseline = []
    monkeypatch.setattr(cli, "connect", lambda _: db)
    monkeypatch.setattr(cli, "ensure_baseline", baseline.append)
    monkeypatch.setattr(cli, "monitor", lambda _: {"predict": {"races": 3}, "grade": {"predictions_graded": 2}})
    assert cli.main(["monitor"]) == 0
    assert baseline == [db]
    assert json.loads(capsys.readouterr().out) == {"predict": {"races": 3}, "grade": {"predictions_graded": 2}}


def test_scratch_index_preserves_results_and_avoids_full_scan():
    conn = sqlite3.connect(":memory:")
    conn.executescript((SCHEMA_DIR / "0001_init.sql").read_text())
    conn.executemany("INSERT INTO result_scratches VALUES (?, ?)", [(f"race-{i}", f"Horse {i}") for i in range(5000)])
    conn.execute("INSERT INTO result_scratches VALUES ('race-123', 'Second horse')")
    query = "SELECT horse_name FROM result_scratches WHERE race_id=?"
    args = ("race-123",)
    before = sorted(conn.execute(query, args))
    assert "SCAN" in conn.execute("EXPLAIN QUERY PLAN " + query, args).fetchone()[3]
    conn.executescript((SCHEMA_DIR / "0111_index_result_scratches.sql").read_text())
    assert "SEARCH result_scratches USING COVERING INDEX idx_result_scratches_race_name" in conn.execute(
        "EXPLAIN QUERY PLAN " + query, args
    ).fetchone()[3]
    assert sorted(conn.execute(query, args)) == before
