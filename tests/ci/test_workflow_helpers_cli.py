from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

import scripts.ci.workflow_helpers as workflow_helpers


def test_parse_bool_accepts_common_values() -> None:
    """Test parse bool accepts common values."""
    assert workflow_helpers._parse_bool("true") is True
    assert workflow_helpers._parse_bool("1") is True
    assert workflow_helpers._parse_bool("false") is False
    assert workflow_helpers._parse_bool("0") is False


def test_parse_bool_rejects_invalid_values() -> None:
    """Test parse bool rejects invalid values."""
    with pytest.raises(ValueError, match="Invalid boolean value"):
        workflow_helpers._parse_bool("maybe")


def test_app_token_allowed_for_non_pull_request_events() -> None:
    """Test app token allowed for non pull request events."""
    assert workflow_helpers.app_token_allowed(
        event_name="push", head_repo_fork=False, pr_author="dependabot[bot]"
    )


def test_app_token_allowed_rejects_forks_and_dependabot_prs() -> None:
    """Test app token allowed rejects forks and dependabot prs."""
    assert (
        workflow_helpers.app_token_allowed(
            event_name="pull_request", head_repo_fork=True, pr_author="alice"
        )
        is False
    )
    assert (
        workflow_helpers.app_token_allowed(
            event_name="pull_request",
            head_repo_fork=False,
            pr_author="dependabot[bot]",
        )
        is False
    )
    assert (
        workflow_helpers.app_token_allowed(
            event_name="pull_request", head_repo_fork=False, pr_author="alice"
        )
        is True
    )


def test_main_app_token_policy_prints_allowed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Test main app token policy prints allowed."""
    exit_code = workflow_helpers.main(
        [
            "app-token-policy",
            "--event-name",
            "pull_request",
            "--head-repo-fork",
            "false",
            "--pr-author",
            "alice",
        ]
    )

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "allowed=true"


def test_main_rejects_unknown_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test main rejects unknown command."""
    import argparse

    fake_ns = argparse.Namespace(command="nonexistent")
    monkeypatch.setattr(
        workflow_helpers,
        "_build_parser",
        lambda: type("P", (), {"parse_args": lambda _self, _argv=None: fake_ns})(),
    )
    with pytest.raises(ValueError, match="Unsupported command"):
        workflow_helpers.main([])


def test_main_plan_outputs_flattens_plan_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test the plan-outputs command flattens the plan JSON."""
    plan = {
        "browser_scope": "changed",
        "changed_slugs": ["demo", "other"],
        "thumbnail_scope": "changed",
        "thumbnail_slugs": ["demo"],
        "persist_mode": "pr-branch",
        "reason": "runtime files changed",
        "skip_verification": False,
        "shards": [
            {
                "index": 0,
                "browser_slugs": ["demo"],
                "thumbnail_slugs": ["demo"],
            }
        ],
    }
    monkeypatch.setenv("PLAN_JSON", json.dumps(plan))

    assert workflow_helpers.main(["plan-outputs"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "browser-scope=changed",
        "thumbnail-scope=changed",
        'shard-matrix={"include":[{"shard":0}]}',
        "shard-count=1",
        "persist-mode=pr-branch",
        "reason=runtime files changed",
        "skip-verification=false",
    ]


def test_main_plan_outputs_reports_true_skip_verification(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test main plan outputs reports true skip verification."""
    plan = {
        "browser_scope": "none",
        "changed_slugs": [],
        "thumbnail_scope": "none",
        "thumbnail_slugs": [],
        "persist_mode": "none",
        "reason": "no runtime changes",
        "skip_verification": True,
        "shards": [],
    }
    monkeypatch.setenv("PLAN_JSON", json.dumps(plan))

    assert workflow_helpers.main(["plan-outputs"]) == 0
    assert "skip-verification=true" in capsys.readouterr().out.splitlines()


def test_main_plan_outputs_requires_plan_json(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test main plan outputs requires plan json."""
    monkeypatch.delenv("PLAN_JSON", raising=False)
    with pytest.raises(ValueError, match="PLAN_JSON environment variable is required"):
        workflow_helpers.main(["plan-outputs"])


def test_main_plan_outputs_rejects_non_object_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test main plan outputs rejects non object payload."""
    monkeypatch.setenv("PLAN_JSON", "[]")
    with pytest.raises(ValueError, match="PLAN_JSON must be a JSON object"):
        workflow_helpers.main(["plan-outputs"])


def test_plan_output_lines_rejects_malformed_fields() -> None:
    """Test plan output lines rejects malformed fields."""
    valid = {
        "browser_scope": "none",
        "changed_slugs": [],
        "thumbnail_scope": "none",
        "thumbnail_slugs": [],
        "persist_mode": "none",
        "reason": "no runtime changes",
        "skip_verification": False,
        "shards": [],
    }
    with pytest.raises(ValueError, match="Plan field browser_scope must be a string"):
        workflow_helpers.plan_output_lines({**valid, "browser_scope": 1})
    with pytest.raises(ValueError, match="Plan field shards must be a list"):
        workflow_helpers.plan_output_lines({**valid, "shards": "demo"})
    with pytest.raises(ValueError, match="Plan field skip_verification must be a boolean"):
        workflow_helpers.plan_output_lines({**valid, "skip_verification": "false"})


def test_main_coverage_summary_prints_marked_section(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Test main coverage summary prints marked section."""
    report = tmp_path / "js-coverage.txt"
    report.write_text(
        "noise before\n"
        "start of coverage report\n"
        "all files | 100 |\n"
        "end of coverage report\n"
        "noise after\n",
        encoding="utf-8",
    )

    assert workflow_helpers.main(["coverage-summary", "--report", str(report)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("## JavaScript Coverage\n\n```text\n")
    assert "all files | 100 |" in out
    assert "noise before" not in out
    assert "noise after" not in out
    assert out.rstrip().endswith("```")


def test_main_coverage_summary_rejects_missing_markers(tmp_path: Path) -> None:
    """Test main coverage summary rejects missing markers."""
    no_markers = tmp_path / "empty.txt"
    no_markers.write_text("no markers here\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Coverage report markers not found"):
        workflow_helpers.main(["coverage-summary", "--report", str(no_markers)])

    start_only = tmp_path / "start-only.txt"
    start_only.write_text("start of coverage report\nrows\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Coverage report markers not found"):
        workflow_helpers.main(["coverage-summary", "--report", str(start_only)])

    inverted = tmp_path / "inverted.txt"
    inverted.write_text(
        "end of coverage report\nrows\nstart of coverage report\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Coverage report markers not found"):
        workflow_helpers.main(["coverage-summary", "--report", str(inverted)])


def test_main_finalize_pages_dir_adds_nojekyll(tmp_path: Path) -> None:
    """Test main finalize pages dir adds nojekyll."""
    (tmp_path / "index.html").write_text("<p>hi</p>", encoding="utf-8")

    assert workflow_helpers.main(["finalize-pages-dir", "--root", str(tmp_path)]) == 0
    assert (tmp_path / ".nojekyll").is_file()


def test_main_finalize_pages_dir_rejects_symlinked_payloads(tmp_path: Path) -> None:
    """Test main finalize pages dir rejects symlinked payloads."""
    (tmp_path / "escape").symlink_to("/etc")

    with pytest.raises(ValueError):
        workflow_helpers.main(["finalize-pages-dir", "--root", str(tmp_path)])
    assert not (tmp_path / ".nojekyll").exists()


def test_main_sync_alert_issue_builds_open_body_and_prints_issue_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test main sync alert issue builds open body and prints issue url."""
    captured: dict[str, object] = {}

    def fake_sync_alert_issue(**kwargs: object) -> str:
        captured.update(kwargs)
        return "https://github.com/owner/repo/issues/3"

    monkeypatch.setattr(workflow_helpers, "sync_alert_issue", fake_sync_alert_issue)

    exit_code = workflow_helpers.main(
        [
            "sync-alert-issue",
            "--repo",
            "owner/repo",
            "--title",
            "Artifact alert",
            "--run-url",
            "https://github.com/owner/repo/actions/runs/9",
            "--state",
            "open",
            "--label",
            "custom",
        ]
    )

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "https://github.com/owner/repo/issues/3"
    assert captured["repo"] == "owner/repo"
    assert captured["title"] == "Artifact alert"
    assert captured["labels"] == ["custom"]
    assert captured["should_exist"] is True
    body = captured["body"]
    assert isinstance(body, str)
    assert "Workflow run: https://github.com/owner/repo/actions/runs/9" in body


def test_main_sync_alert_issue_close_uses_default_labels(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Test main sync alert issue close uses default labels."""
    captured: dict[str, object] = {}

    def fake_sync_alert_issue(**kwargs: object) -> str:
        captured.update(kwargs)
        return ""

    monkeypatch.setattr(workflow_helpers, "sync_alert_issue", fake_sync_alert_issue)
    monkeypatch.setattr(workflow_helpers.sys, "stdin", io.StringIO(""))

    exit_code = workflow_helpers.main(
        [
            "sync-alert-issue",
            "--repo",
            "owner/repo",
            "--title",
            "Artifact alert",
            "--run-url",
            "https://github.com/owner/repo/actions/runs/9",
            "--state",
            "close",
            "--detail-file",
            "-",
        ]
    )

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == ""
    assert captured["labels"] == ["ops", "ci"]
    assert captured["should_exist"] is False


def test_main_sync_alert_issue_reads_detail_from_stdin(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Alert detail can arrive through stdin without a command-line argument."""
    captured: dict[str, object] = {}

    def fake_sync_alert_issue(**kwargs: object) -> str:
        captured.update(kwargs)
        return "https://github.com/owner/repo/issues/4"

    monkeypatch.setattr(workflow_helpers, "sync_alert_issue", fake_sync_alert_issue)
    monkeypatch.setattr(
        workflow_helpers.sys,
        "stdin",
        io.StringIO("Published URL: https://example.test/\n"),
    )

    exit_code = workflow_helpers.main(
        [
            "sync-alert-issue",
            "--repo",
            "owner/repo",
            "--title",
            "Artifact alert",
            "--run-url",
            "https://github.com/owner/repo/actions/runs/9",
            "--state",
            "setup-failure",
            "--detail-file",
            "-",
        ]
    )

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "https://github.com/owner/repo/issues/4"
    body = captured["body"]
    assert isinstance(body, str)
    assert "Published URL: https://example.test/" in body


def test_main_sync_alert_issue_reads_detail_file(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Alert detail can be read from a file path given with --detail-file."""
    captured: dict[str, object] = {}

    def fake_sync_alert_issue(**kwargs: object) -> str:
        captured.update(kwargs)
        return "https://github.com/owner/repo/issues/4"

    monkeypatch.setattr(workflow_helpers, "sync_alert_issue", fake_sync_alert_issue)
    detail_file = tmp_path / "audit.json"
    detail_file.write_text('{"drift": true}\n', encoding="utf-8")

    exit_code = workflow_helpers.main(
        [
            "sync-alert-issue",
            "--repo",
            "owner/repo",
            "--title",
            "Artifact alert",
            "--run-url",
            "https://github.com/owner/repo/actions/runs/9",
            "--state",
            "setup-failure",
            "--detail-file",
            str(detail_file),
        ]
    )

    assert exit_code == 0
    assert capsys.readouterr().out.strip() == "https://github.com/owner/repo/issues/4"
    assert captured["should_exist"] is True
    body = captured["body"]
    assert isinstance(body, str)
    assert 'Current failure output:\n\n```text\n{"drift": true}\n```' in body
