"""CI run inspection: find the current branch's latest run and its failures.

One command prints what is needed to triage a red run, in place of chaining
``gh run list`` and ``gh run view --log-failed`` by hand.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import gh_runner
from .gh_runner import GhError, RunFunction

_RUN_FIELDS = "databaseId,status,conclusion,workflowName,headBranch,url"


@dataclass(frozen=True)
class RunInfo:
    """Summary of a single workflow run."""

    run_id: int
    status: str
    conclusion: str
    workflow: str
    branch: str
    url: str


def latest_run(branch: str | None = None, *, run_fn: RunFunction | None = None) -> RunInfo:
    """Return the most recent workflow run for ``branch`` (current when omitted)."""
    branch = branch or gh_runner.current_branch(run_fn=run_fn)
    runs = gh_runner.gh_json(
        ["run", "list", "--branch", branch, "--limit", "1", "--json", _RUN_FIELDS],
        run_fn=run_fn,
    )
    if not isinstance(runs, list):
        raise GhError(f"Unexpected workflow run payload for branch {branch!r}: expected a list.")
    if not runs:
        raise GhError(f"No workflow runs found for branch {branch!r}.")
    run = runs[0]
    if not isinstance(run, dict):
        raise GhError(f"Unexpected workflow run payload for branch {branch!r}.")
    raw_id = run.get("databaseId")
    if raw_id is None:
        raise GhError(f"Workflow run for branch {branch!r} is missing databaseId.")
    if isinstance(raw_id, bool) or not isinstance(raw_id, int):
        raise GhError(f"Workflow run databaseId is not an integer: {raw_id!r}.")
    return RunInfo(
        run_id=raw_id,
        status=str(run.get("status") or ""),
        conclusion=str(run.get("conclusion") or ""),
        workflow=str(run.get("workflowName") or ""),
        branch=str(run.get("headBranch") or branch),
        url=str(run.get("url") or ""),
    )


def failed_step_logs(run_id: int, *, run_fn: RunFunction | None = None) -> str:
    """Return the logs of only the failed steps for ``run_id``."""
    return gh_runner.run_gh(
        ["run", "view", str(run_id), "--log-failed"],
        run_fn=run_fn,
        timeout=gh_runner.LOG_TIMEOUT,
    ).rstrip()


def failure_digest(
    run_id: int | None = None,
    *,
    branch: str | None = None,
    run_fn: RunFunction | None = None,
) -> str:
    """Return a compact digest of the failed steps for a run.

    When ``run_id`` is omitted, the current branch's latest run is used.
    Succeeded or still-running runs return a short status line instead of logs.
    """
    if run_id is None:
        info = latest_run(branch, run_fn=run_fn)
        header = (
            f"Run {info.run_id} [{info.status}/{info.conclusion or 'pending'}] "
            f"{info.workflow} ({info.branch})\n{info.url}"
        )
        if info.conclusion == "success":
            return f"{header}\n\nRun succeeded; no failures."
        if info.status != "completed":
            return f"{header}\n\nRun is {info.status}; no failed-step logs yet."
        run_id = info.run_id
    else:
        header = f"Run {run_id}"

    logs = failed_step_logs(run_id, run_fn=run_fn)
    return f"{header}\n\n{logs or '(no failed-step logs returned)'}"
