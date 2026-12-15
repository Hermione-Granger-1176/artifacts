from __future__ import annotations

import json

import pytest

from scripts.gh import ci_status
from scripts.gh.gh_runner import GhError
from tests.gh.gh_test_support import FakeGh, completed_process, has


def _run(database_id: int, *, status: str, conclusion: str) -> str:
    """Render a one-run ``gh run list`` JSON payload."""
    return json.dumps(
        [
            {
                "databaseId": database_id,
                "status": status,
                "conclusion": conclusion,
                "workflowName": "CI",
                "headBranch": "feature",
                "url": "https://example/run",
            }
        ]
    )


def _run_list(database_id: int, *, status: str, conclusion: str) -> FakeGh:
    """Build a runner that answers ``gh run list`` with one run."""
    payload = _run(database_id, status=status, conclusion=conclusion)
    return FakeGh(
        [
            (has("rev-parse"), completed_process(0, "feature\n")),
            (has("run", "list"), completed_process(0, payload)),
        ]
    )


def test_latest_run_non_list_payload_raises() -> None:
    """A non-list ``gh run list`` payload is surfaced as a GhError."""
    runner = FakeGh(
        [
            (has("rev-parse"), completed_process(0, "feature\n")),
            (has("run", "list"), completed_process(0, json.dumps({}))),
        ]
    )
    with pytest.raises(GhError, match="expected a list"):
        ci_status.latest_run("feature", run_fn=runner)


def test_latest_run_element_not_dict_raises() -> None:
    """A list whose entries are not dicts is surfaced as a GhError."""
    runner = FakeGh(
        [
            (has("rev-parse"), completed_process(0, "feature\n")),
            (has("run", "list"), completed_process(0, json.dumps([123]))),
        ]
    )
    with pytest.raises(GhError):
        ci_status.latest_run("feature", run_fn=runner)


def test_latest_run_missing_database_id_raises() -> None:
    """A run payload without databaseId is surfaced as a GhError."""
    runner = FakeGh(
        [
            (has("rev-parse"), completed_process(0, "feature\n")),
            (
                has("run", "list"),
                completed_process(
                    0,
                    json.dumps(
                        [
                            {
                                "status": "completed",
                                "conclusion": "failure",
                                "workflowName": "CI",
                                "headBranch": "feature",
                                "url": "https://example/run",
                            }
                        ]
                    ),
                ),
            ),
        ]
    )
    with pytest.raises(GhError):
        ci_status.latest_run("feature", run_fn=runner)


@pytest.mark.parametrize("database_id", ["abc", "12", 1.9, True])
def test_latest_run_non_int_database_id_raises(database_id: object) -> None:
    """A databaseId that is not a JSON integer is reported rather than coerced."""
    runner = FakeGh(
        [
            (has("rev-parse"), completed_process(0, "feature\n")),
            (
                has("run", "list"),
                completed_process(
                    0,
                    json.dumps(
                        [
                            {
                                "databaseId": database_id,
                                "status": "completed",
                                "conclusion": "failure",
                                "workflowName": "CI",
                                "headBranch": "feature",
                                "url": "https://example/run",
                            }
                        ]
                    ),
                ),
            ),
        ]
    )
    with pytest.raises(GhError):
        ci_status.latest_run("feature", run_fn=runner)


def test_latest_run_reads_first_entry() -> None:
    """Return the newest run for the current branch."""
    runner = _run_list(123, status="completed", conclusion="failure")

    info = ci_status.latest_run(run_fn=runner)

    assert info.run_id == 123
    assert info.conclusion == "failure"


def test_latest_run_raises_without_runs() -> None:
    """Raise when the branch has no runs."""
    runner = FakeGh([(has("run", "list"), completed_process(0, "[]"))])

    with pytest.raises(GhError):
        ci_status.latest_run("feature", run_fn=runner)


def test_failure_digest_short_circuits_on_success() -> None:
    """Succeeded runs report success without fetching logs."""
    runner = _run_list(1, status="completed", conclusion="success")

    digest = ci_status.failure_digest(branch="feature", run_fn=runner)

    assert "Run succeeded" in digest
    assert all("--log-failed" not in arg for cmd in runner.calls for arg in cmd)


def test_failure_digest_reports_in_progress() -> None:
    """In-progress runs report status without logs."""
    runner = _run_list(1, status="in_progress", conclusion="")

    digest = ci_status.failure_digest(branch="feature", run_fn=runner)

    assert "in_progress" in digest


def test_failure_digest_includes_failed_logs() -> None:
    """Failed runs include the failed-step logs."""
    runner = _run_list(7, status="completed", conclusion="failure")
    runner.routes.append((has("--log-failed"), completed_process(0, "pytest exploded\n")))

    digest = ci_status.failure_digest(branch="feature", run_fn=runner)

    assert "Run 7" in digest
    assert "pytest exploded" in digest


def test_failure_digest_with_explicit_run() -> None:
    """An explicit run id fetches logs directly."""
    runner = FakeGh([(has("--log-failed"), completed_process(0, "boom"))])

    digest = ci_status.failure_digest(99, run_fn=runner)

    assert "Run 99" in digest
    assert "boom" in digest


def test_failure_digest_empty_logs() -> None:
    """Report a placeholder when no failed-step logs are returned."""
    runner = FakeGh([(has("--log-failed"), completed_process(0, ""))])

    digest = ci_status.failure_digest(99, run_fn=runner)

    assert "(no failed-step logs returned)" in digest
