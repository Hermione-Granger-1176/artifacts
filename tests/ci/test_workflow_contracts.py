from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

from scripts.ci import run_browser_tests
from scripts.lint.make_targets import read_makefile_text

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
ACTIONS_DIR = REPO_ROOT / ".github" / "actions"

CREATE_APP_TOKEN_SHA_PIN = re.compile(r"^actions/create-github-app-token@[0-9a-f]{40}$")
CODEQL_ACTION_SHA_PIN = re.compile(r"^github/codeql-action/(init|autobuild|analyze)@[0-9a-f]{40}$")
PLAYWRIGHT_CI_IMAGE_REFERENCE = re.compile(r"mcr\.microsoft\.com/playwright/python:\S+")
PLAYWRIGHT_CI_IMAGE_PIN = re.compile(
    r"^mcr\.microsoft\.com/playwright/python:v(?P<version>[0-9]+\.[0-9]+\.[0-9]+)"
    r"-noble@sha256:[0-9a-f]{64}$"
)
PLAYWRIGHT_WORKFLOW_NAMES = ("update.yml", "live-site-smoke.yml")

USES_LINE_PATTERN = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)\s*(#.*)?$")
SHA_PINNED_PATTERN = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _load_workflow(name: str) -> dict[str, object]:
    data = yaml.safe_load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _playwright_ci_images() -> list[str]:
    """Return every official Playwright image reference owned by browser workflows."""
    references: list[str] = []
    for name in PLAYWRIGHT_WORKFLOW_NAMES:
        text = (WORKFLOWS_DIR / name).read_text(encoding="utf-8")
        references.extend(match.group(0) for match in PLAYWRIGHT_CI_IMAGE_REFERENCE.finditer(text))
    return references


def _locked_playwright_version() -> str:
    """Read the one exact Playwright version resolved by uv."""
    with (REPO_ROOT / "uv.lock").open("rb") as handle:
        lock = tomllib.load(handle)
    packages = lock.get("package")
    assert isinstance(packages, list)
    versions = [
        package.get("version")
        for package in packages
        if isinstance(package, dict) and package.get("name") == "playwright"
    ]
    assert len(versions) == 1 and isinstance(versions[0], str)
    return versions[0]


def _workflow_on(workflow: dict[str, object]) -> dict[str, object]:
    on_block = workflow.get("on", workflow.get(True))
    assert isinstance(on_block, dict)
    return on_block


def _jobs(workflow: dict[str, object]) -> dict[str, dict[str, object]]:
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict)
    return jobs


def _job(workflow: dict[str, object], name: str) -> dict[str, object]:
    job = _jobs(workflow)[name]
    assert isinstance(job, dict)
    return job


def _steps(job: dict[str, object]) -> list[dict[str, object]]:
    steps = job.get("steps")
    assert isinstance(steps, list)
    return [step for step in steps if isinstance(step, dict)]


def _step(job: dict[str, object], name: str) -> dict[str, object]:
    for step in _steps(job):
        if step.get("name") == name:
            return step
    raise AssertionError(f"Step not found: {name}")


def _step_run(job: dict[str, object], name: str) -> str:
    run = _step(job, name).get("run")
    assert isinstance(run, str)
    return run


APT_INSTALL_ACTION = "./.github/actions/apt-install"


def _assert_apt_install(job: dict[str, object], name: str, packages: str) -> None:
    """Assert a container job's tool bootstrap uses the shared apt-install action."""
    assert _step_uses(job, name) == APT_INSTALL_ACTION
    assert _step_with(job, name) == {"packages": packages}


def test_apt_install_action_retries_a_brief_apt_outage() -> None:
    """Checks the apt-install action's retry budget and backoff.

    The action makes three attempts spaced 30s and 60s apart, counts a failed
    index fetch as a failure, and skips tools already on PATH.
    """
    action = yaml.safe_load(
        (REPO_ROOT / ".github" / "actions" / "apt-install" / "action.yml").read_text(
            encoding="utf-8"
        )
    )
    (step,) = action["runs"]["steps"]
    run = step["run"]
    assert step["env"] == {"PACKAGES": "${{ inputs.packages }}"}
    assert 'command -v "$package"' in run
    assert "apt-get update --error-on=any" in run
    assert "apt-get install --no-install-recommends --yes $missing" in run
    assert "for attempt in 1 2 3; do" in run
    assert "sleep $((attempt * 30))" in run
    assert 'if [ "$attempt" -eq 3 ]; then' in run


def _step_uses(job: dict[str, object], name: str) -> str:
    uses = _step(job, name).get("uses")
    assert isinstance(uses, str)
    return uses


def _step_with(job: dict[str, object], name: str) -> dict[str, object]:
    inputs = _step(job, name).get("with")
    assert isinstance(inputs, dict)
    return inputs


def _assert_pages_deploy_retries_once(job: dict[str, object]) -> None:
    """Check that the job deploys this attempt's Pages artifact and retries a failed deploy once."""
    deploy_inputs = {
        "artifact_name": "${{ env.PAGES_ARTIFACT_NAME }}",
        "timeout": "${{ env.PAGES_DEPLOY_TIMEOUT_MS }}",
    }
    first = _step(job, "Deploy GitHub Pages artifact")
    assert first["id"] == "pages-deploy"
    assert first["continue-on-error"] is True
    assert _step_uses(job, "Deploy GitHub Pages artifact").startswith("actions/deploy-pages@")
    assert _step_with(job, "Deploy GitHub Pages artifact") == deploy_inputs

    failed = "steps.pages-deploy.outcome == 'failure'"
    wait = _step(job, "Wait before retrying GitHub Pages deploy")
    assert wait["if"] == failed
    assert _step_run(job, "Wait before retrying GitHub Pages deploy").strip() == (
        'sleep "$PAGES_DEPLOY_RETRY_DELAY_SECONDS"'
    )

    retry = _step(job, "Retry GitHub Pages deploy")
    assert retry["id"] == "pages-deploy-retry"
    assert retry["if"] == failed
    assert "continue-on-error" not in retry
    assert _step_uses(job, "Retry GitHub Pages deploy") == _step_uses(
        job, "Deploy GitHub Pages artifact"
    )
    assert _step_with(job, "Retry GitHub Pages deploy") == deploy_inputs

    names = [step.get("name") for step in _steps(job)]
    upload = names.index("Upload GitHub Pages artifact")
    assert names[upload + 1 : upload + 4] == [
        "Deploy GitHub Pages artifact",
        "Wait before retrying GitHub Pages deploy",
        "Retry GitHub Pages deploy",
    ]


def test_update_pages_artifact_is_named_per_run_attempt() -> None:
    """The Pages artifact name contains the run attempt, and the retry waits 120 seconds."""
    env = _load_workflow("update.yml")["env"]
    assert isinstance(env, dict)
    assert env["PAGES_ARTIFACT_NAME"] == "github-pages-${{ github.run_attempt }}"
    assert env["PAGES_DEPLOY_RETRY_DELAY_SECONDS"] == "120"


def _github_app_token_steps(value: object) -> list[dict[str, object]]:
    """Find every pinned GitHub App token action in a YAML document."""
    found: list[dict[str, object]] = []
    if isinstance(value, dict):
        uses = value.get("uses")
        if isinstance(uses, str) and CREATE_APP_TOKEN_SHA_PIN.fullmatch(uses):
            found.append(value)
        for child in value.values():
            found.extend(_github_app_token_steps(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_github_app_token_steps(child))
    return found


def test_github_app_token_actions_use_client_id_without_renaming_repository_variables() -> None:
    """Pinned token steps use client-id, and the repository variables keep their names."""
    documents = [
        yaml.safe_load(path.read_text(encoding="utf-8")) for path in _workflow_and_action_files()
    ]
    steps = [step for document in documents for step in _github_app_token_steps(document)]
    assert len(steps) == 7
    for step in steps:
        inputs = step.get("with")
        assert isinstance(inputs, dict)
        assert "client-id" in inputs
        assert "app-id" not in inputs

    source = "\n".join(path.read_text(encoding="utf-8") for path in _workflow_and_action_files())
    for variable in ("APP_ID", "ESCALATION_APP_ID", "AUDIT_APP_ID"):
        assert f"vars.{variable}" in source


def test_playwright_ci_images_match_locked_python_package() -> None:
    """Every browser container uses one digest-pinned image whose version matches uv.lock."""
    images = _playwright_ci_images()
    assert images, "expected Playwright images in browser workflows"
    assert all(PLAYWRIGHT_CI_IMAGE_PIN.fullmatch(image) for image in images), images
    assert len(set(images)) == 1, f"browser workflows must share one image: {images}"
    image = PLAYWRIGHT_CI_IMAGE_PIN.fullmatch(images[0])
    assert image is not None
    assert image.group("version") == _locked_playwright_version()


def test_update_workflow_keeps_expected_triggers_and_jobs() -> None:
    """Update workflow keeps expected triggers and jobs."""
    workflow = _load_workflow("update.yml")
    on_block = _workflow_on(workflow)

    assert set(on_block) == {"workflow_dispatch", "schedule", "push", "pull_request"}
    assert on_block["schedule"] == [{"cron": "23 4 * * 0"}]
    assert on_block["workflow_dispatch"]["inputs"]["full-sweep"] == {
        "description": "Force a conservative full verification sweep.",
        "required": False,
        "default": True,
        "type": "boolean",
    }
    assert on_block["workflow_dispatch"]["inputs"]["redeploy-sha"] == {
        "description": "Optional commit SHA to rebuild and redeploy (workflow_dispatch only).",
        "required": False,
        "default": "",
        "type": "string",
    }
    assert on_block["push"]["branches"] == ["main"]
    assert on_block["pull_request"]["branches"] == ["main"]
    assert on_block["pull_request"]["types"] == [
        "opened",
        "reopened",
        "synchronize",
        "closed",
    ]
    assert set(_jobs(workflow)) == {
        "plan",
        "quick-gates",
        "heavy-checks",
        "root-browser",
        "app-shard",
        "assemble-site",
        "verify",
        "save-app-ledger",
        "secret-scan",
        "dependency-review",
        "publish",
        "persist-thumbnails",
        "cleanup-preview",
    }
    assert _job(workflow, "quick-gates")["needs"] == "plan"
    assert set(_job(workflow, "heavy-checks")["needs"]) == {"plan", "quick-gates"}
    assert set(_job(workflow, "root-browser")["needs"]) == {"plan", "quick-gates"}
    assert set(_job(workflow, "app-shard")["needs"]) == {"plan", "quick-gates"}
    assert set(_job(workflow, "assemble-site")["needs"]) == {
        "plan",
        "quick-gates",
        "heavy-checks",
        "root-browser",
        "app-shard",
    }
    assert set(_job(workflow, "verify")["needs"]) == {
        "plan",
        "quick-gates",
        "heavy-checks",
        "root-browser",
        "app-shard",
        "assemble-site",
        "secret-scan",
        "dependency-review",
    }
    assert set(_job(workflow, "publish")["needs"]) == {"plan", "verify"}
    assert set(_job(workflow, "save-app-ledger")["needs"]) == {"plan", "verify"}
    assert set(_job(workflow, "persist-thumbnails")["needs"]) == {
        "plan",
        "assemble-site",
        "publish",
    }

    plan = _job(workflow, "plan")
    assert _step(plan, "Checkout repository")["with"]["fetch-depth"] == 0
    plan_run = _step_run(plan, "Compute app impact plan")
    assert "make ci-thumbnail-plan" in plan_run
    # Push plans diff from the last deployed main commit.
    assert "git show FETCH_HEAD:deploy-metadata.json" in plan_run
    assert 'git merge-base --is-ancestor "$deployed_sha" "$head_sha"' in plan_run
    assert (
        "force_full=\"${{ github.event_name == 'schedule'"
        " || inputs.full-sweep == true || inputs.full-sweep == 'true' }}\"" in plan_run
    )
    assert "make ci-apply-app-ledger" in plan_run
    assert 'PLAN_JSON="$plan" make ci-plan-outputs >> "$GITHUB_OUTPUT"' in plan_run
    restore_ledger = _step(plan, "Restore main verification ledger")
    assert restore_ledger["with"]["key"] == "app-ledger-${{ github.sha }}"
    assert restore_ledger["with"]["restore-keys"] == "app-ledger-\n"
    upload = _step(plan, "Upload app impact plan")
    assert upload["with"]["name"] == "ci-plan-${{ github.run_id }}"
    assert upload["with"]["path"] == ".artifacts/ci-plan/plan.json"


def test_update_workflow_supports_one_click_redeploy_of_a_known_good_sha() -> None:
    """A workflow_dispatch redeploy-sha rebuilds and deploys the chosen commit."""
    workflow = _load_workflow("update.yml")

    assert workflow["env"]["BUILD_REF"] == (
        "${{ (github.event_name == 'workflow_dispatch' && inputs.redeploy-sha) || github.sha }}"
    )

    # Every build, verify, and deploy job checks out the redeploy target.
    for job_name in (
        "plan",
        "quick-gates",
        "heavy-checks",
        "root-browser",
        "app-shard",
        "assemble-site",
        "publish",
    ):
        checkout = _step(_job(workflow, job_name), "Checkout repository")
        assert checkout["with"]["ref"] == "${{ env.BUILD_REF }}", job_name

    plan = _job(workflow, "plan")
    validate = _step(plan, "Validate redeploy SHA")
    assert validate["if"] == "github.event_name == 'workflow_dispatch' && inputs.redeploy-sha != ''"
    validate_run = _step_run(plan, "Validate redeploy SHA")
    # Validation queries the API without a working tree, so an invalid SHA fails
    # with a clear message.
    assert 'gh api "repos/${{ github.repository }}/commits/${REDEPLOY_SHA}"' in validate_run
    assert "git cat-file" not in validate_run
    # A full 40-character SHA is required.
    assert "grep -Eqx '[0-9a-f]{40}'" in validate_run
    assert 'if [ "$resolved" != "$REDEPLOY_SHA" ]; then' in validate_run
    # Validation runs before the checkout.
    plan_step_names = [step.get("name") for step in _steps(plan)]
    assert plan_step_names.index("Validate redeploy SHA") < plan_step_names.index(
        "Checkout repository"
    )

    publish = _job(workflow, "publish")
    assert _step(publish, "Deploy main site")["with"]["commit-sha"] == "${{ env.BUILD_REF }}"
    assert '--expected-commit-sha "${{ env.BUILD_REF }}"' in _step_run(
        publish, "Verify main site deployment"
    )


def test_update_parallel_shards_and_assembly_use_manifest_bound_make_targets() -> None:
    """Update workflow keeps the bounded shard and single assembly contracts."""
    workflow = _load_workflow("update.yml")
    quick = _job(workflow, "quick-gates")
    heavy = _job(workflow, "heavy-checks")
    assert "make ci-quick-gates" in _step_run(quick, "Run quick gates")
    assert "make ci-heavy-checks" in _step_run(heavy, "Run heavy checks")
    assert "make ci-coverage-summary report=js-coverage.txt" in _step_run(
        heavy, "Report JavaScript coverage"
    )
    assert _step_with(quick, "CI setup")["browser-engines"] == ""
    assert _step_with(heavy, "CI setup")["browser-engines"] == ""
    root_browser = _job(workflow, "root-browser")
    assert "make test-browser-root" in _step_run(root_browser, "Run root browser verification")
    assert isinstance(root_browser["container"], dict)
    root_container = root_browser["container"]
    assert isinstance(root_container.get("image"), str)
    assert PLAYWRIGHT_CI_IMAGE_PIN.fullmatch(root_container["image"])
    assert root_container["options"] == "--init --ipc=host"
    _assert_apt_install(root_browser, "Install GNU make", "make")
    assert _step_with(root_browser, "CI setup")["browser-engines"] == ""
    assert all("playwright" not in str(step.get("run", "")) for step in root_browser["steps"]), (
        "browser installation belongs in the pinned Playwright container"
    )
    assert (
        _step_run(root_browser, "Run WebKit smoke pass").strip() == "make test-browser-webkit-smoke"
    )
    assert _step_run(root_browser, "Check page speed").strip() == "make test-page-speed"
    assert _step_run(root_browser, "Compare visual baselines").strip() == "make test-visual"
    assert _step(root_browser, "Compare visual baselines")["env"] == {
        "ARTIFACTS_BROWSER_ARTIFACT_DIR": ".artifacts/browser-ci/root"
    }
    assert _step(root_browser, "Run root browser verification")["env"] == {
        "ARTIFACTS_BROWSER_ARTIFACT_DIR": ".artifacts/browser-ci/root"
    }
    assert _step(root_browser, "Upload root browser failure artifacts")["if"] == "failure()"

    shard = _job(workflow, "app-shard")
    assert shard["strategy"] == {
        "fail-fast": False,
        "max-parallel": 12,
        "matrix": "${{ fromJSON(needs.plan.outputs.shard-matrix) }}",
    }
    assert _step(shard, "Download app impact plan")["with"]["name"] == (
        "ci-plan-${{ github.run_id }}"
    )
    assert "make ci-write-shard-manifest" in _step_run(shard, "Write shard manifest")
    assert shard["container"] == root_browser["container"]
    _assert_apt_install(shard, "Install GNU make", "make")
    assert _step_with(shard, "CI setup")["browser-engines"] == ""
    assert (
        "make test-browser-apps-shard shard_manifest=.artifacts/shard-manifest.json"
        in _step_run(shard, "Run app browser shard")
    )
    assert "make thumbnails-shard shard_manifest=.artifacts/shard-manifest.json" in _step_run(
        shard, "Capture shard thumbnails"
    )
    assert "make ci-package-shard-result" in _step_run(shard, "Package shard thumbnail result")
    assert _step(shard, "Run app browser shard")["env"] == {
        "ARTIFACTS_BROWSER_ARTIFACT_DIR": ".artifacts/browser-ci/app-${{ matrix.shard }}"
    }
    assert _step(shard, "Upload app browser failure artifacts")["if"] == "failure()"
    assert _step(shard, "Upload shard thumbnail result")["with"]["name"] == (
        "app-shard-${{ github.run_id }}-${{ matrix.shard }}"
    )

    assemble = _job(workflow, "assemble-site")
    assert _step_with(assemble, "CI setup")["browser-engines"] == ""
    download_results = _step(assemble, "Download shard thumbnail results")
    assert download_results["with"]["pattern"] == "app-shard-${{ github.run_id }}-*"
    assert "make ci-merge-shard-results root=.artifacts/shard-results" in _step_run(
        assemble, "Merge shard thumbnails"
    )
    build_run = _step_run(assemble, "Build assembled site once")
    assert (
        build_run.index("make check-generated")
        < build_run.index("make index")
        < build_run.index("make site")
    )
    package_run = _step_run(assemble, "Package thumbnail persistence artifact")
    assert 'cp .artifacts/ci-plan/plan.json "$root/plan.json"' in package_run
    assert "thumbnail-persist-${{ github.run_id }}" in package_run

    upload_site = _step(assemble, "Upload assembled site artifact")
    assert upload_site["with"]["name"] == "site-${{ github.run_id }}"
    assert upload_site["with"]["path"] == "_site"

    upload_thumbnail = _step(assemble, "Upload thumbnail persistence artifact")
    assert upload_thumbnail["with"]["path"] == ".artifacts/thumbnail-persist"

    verify = _job(workflow, "verify")
    assert [step["name"] for step in _steps(verify)] == ["Check required job results"]
    verify_run = _step_run(verify, "Check required job results")
    for result in (
        "QUICK_GATES_RESULT",
        "HEAVY_CHECKS_RESULT",
        "ROOT_BROWSER_RESULT",
        "APP_SHARD_RESULT",
        "ASSEMBLE_RESULT",
    ):
        assert result in verify_run

    ledger = _job(workflow, "save-app-ledger")
    ledger_condition = ledger["if"].strip()
    # The job uses !cancelled() rather than the implicit success() check.
    assert ledger_condition.startswith("!cancelled() &&")
    assert "github.event_name == 'push'" in ledger_condition
    assert "github.ref == 'refs/heads/main'" in ledger_condition
    assert "needs.verify.result == 'success'" in ledger_condition
    assert "make ci-update-app-ledger" in _step_run(ledger, "Update main verification ledger")
    assert _step(ledger, "Save verification ledger")["if"] == (
        "steps.app-ledger.outputs.cache-hit != 'true'"
    )


def test_update_publish_job_reuses_verified_site_artifact() -> None:
    """Update publish job reuses verified site artifact."""
    workflow = _load_workflow("update.yml")
    publish = _job(workflow, "publish")

    assert workflow["env"]["PAGES_DEPLOY_TIMEOUT_MS"] == "600000"
    assert workflow["env"]["VERIFY_DEPLOY_ATTEMPTS"] == "12"
    assert workflow["env"]["VERIFY_DEPLOY_DELAY_SECONDS"] == "5"
    assert publish["permissions"] == {
        "actions": "read",
        "contents": "write",
        "deployments": "write",
        "issues": "write",
        "pages": "write",
        "pull-requests": "write",
        "id-token": "write",
    }
    assert publish["concurrency"] == {
        "group": "pages-publish-${{ github.repository }}",
        "cancel-in-progress": False,
    }
    assert _step_uses(publish, "Download verified site artifact").startswith(
        "actions/download-artifact@"
    )
    # Publish provisions through ci-setup, like the other verifying jobs, and
    # does not rebuild the environment.
    assert _step_with(publish, "CI setup")["install-deps"] == "true"
    assert _step_with(publish, "CI setup")["browser-engines"] == "chromium"
    assert "container" not in publish
    assert all("make setup-ci" not in str(step.get("run", "")) for step in publish["steps"]), (
        "publish must not rebuild an environment the caches already provide"
    )
    assert _step_uses(publish, "Deploy main site") == "./.github/actions/deploy-site"
    assert _step(publish, "Deploy main site")["with"]["skip-build"] == "true"
    merged_preview = _step(publish, "Resolve merged PR preview")
    assert merged_preview["id"] == "merged-preview"
    assert merged_preview["if"].strip() == (
        "github.event_name == 'push' && github.ref == 'refs/heads/main' && "
        "steps.setup.outputs.token-available == 'true'"
    )
    assert merged_preview["env"]["GH_TOKEN"] == "${{ github.token }}"
    merged_preview_run = _step_run(publish, "Resolve merged PR preview")
    assert "commits/${{ github.sha }}/pulls" in merged_preview_run
    assert "merged_at != null" in merged_preview_run
    assert 'echo "number=$merged_pr" >> "$GITHUB_OUTPUT"' in merged_preview_run
    remove_merged_preview = _step(publish, "Remove merged PR preview")
    assert remove_merged_preview["id"] == "merged-preview-removal"
    assert remove_merged_preview["if"].strip() == (
        "github.event_name == 'push' && github.ref == 'refs/heads/main' && "
        "steps.setup.outputs.token-available == 'true' && "
        "steps.merged-preview.outputs.number != ''"
    )
    assert remove_merged_preview["env"]["REMOVE_SUBDIR"] == (
        "${{ env.PREVIEW_ROOT }}/pr-${{ steps.merged-preview.outputs.number }}"
    )
    assert _step_run(publish, "Remove merged PR preview").endswith(
        "node ./.github/actions/deploy-site/deploy-verified.mjs"
    )
    remove_merged_comment = _step(publish, "Remove merged PR preview link comment")
    assert remove_merged_comment["with"] == {
        "header": "${{ env.PREVIEW_COMMENT_HEADER }}",
        "number": "${{ steps.merged-preview.outputs.number }}",
        "delete": True,
    }
    assert "commit=$commit" in _step_run(publish, "Resolve gh-pages publish commit")
    materialize_run = _step_run(publish, "Materialize GitHub Pages payload")
    assert "git archive" in materialize_run
    assert 'make ci-finalize-pages-dir root="$PAGES_PUBLISH_DIR"' in materialize_run
    assert _step_uses(publish, "Upload GitHub Pages artifact").startswith(
        "actions/upload-pages-artifact@"
    )
    assert _step_with(publish, "Upload GitHub Pages artifact") == {
        "name": "${{ env.PAGES_ARTIFACT_NAME }}",
        "path": "${{ env.PAGES_PUBLISH_DIR }}",
        "include-hidden-files": True,
    }
    _assert_pages_deploy_retries_once(publish)
    assert publish["timeout-minutes"] == 35
    assert "verify_deploy.py" in _step_run(publish, "Verify main site deployment")
    assert _step_run(publish, "Run PR preview browser verification").strip() == (
        "make test-browser-live"
    )
    assert _step_run(publish, "Run live main site browser verification").strip() == (
        "make test-browser-live"
    )

    publish_runs = "\n".join(
        step.get("run", "") for step in _steps(publish) if isinstance(step.get("run"), str)
    )
    assert "make thumbnails" not in publish_runs
    assert "make index" not in publish_runs
    assert "make site" not in publish_runs


def test_browser_make_targets_retry_only_failed_tests_once() -> None:
    """Browser Make targets retry their failed tests and surface flaky passes.

    The retry-once policy lives in the tested ``scripts.ci.run_browser_tests``
    helper; the Makefile routes its browser targets through it.
    """
    makefile = read_makefile_text(REPO_ROOT / "Makefile")
    helper = (REPO_ROOT / "scripts/ci/run_browser_tests.py").read_text(encoding="utf-8")

    assert "scripts.ci.run_browser_tests" in makefile
    assert '"--last-failed", "--last-failed-no-failures", "none"' in helper
    assert "FLAKY BROWSER TESTS" in helper
    assert "A retry passed after an initial failure." in helper


def test_flaky_retry_policy_is_strict_for_builds_and_lenient_for_live_smoke() -> None:
    """Update fails on flaky browser retries; the live-site smoke check passes them."""
    flag = run_browser_tests.FAIL_ON_FLAKY_BROWSER_TESTS_ENV_VAR
    update = _load_workflow("update.yml")
    live_smoke = _load_workflow("live-site-smoke.yml")

    assert update["env"][flag] == "1"
    assert flag not in live_smoke["env"]
    assert all(flag not in job.get("env", {}) for job in live_smoke["jobs"].values())
    assert all(
        flag not in step.get("env", {})
        for job in live_smoke["jobs"].values()
        for step in job.get("steps", [])
    )


def test_update_publish_job_writes_classic_deployment_records() -> None:
    """Update publish job writes classic deployment records."""
    workflow = _load_workflow("update.yml")
    publish = _job(workflow, "publish")

    main_guard = (
        "github.event_name != 'pull_request' && steps.setup.outputs.token-available == 'true'"
    )
    log_url = "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}"

    create = _step(publish, "Create main deployment record")
    assert create["id"] == "deployment-record"
    assert create["if"] == main_guard
    assert create["env"]["GH_TOKEN"] == "${{ github.token }}"
    create_run = _step_run(publish, "Create main deployment record")
    assert "repos/${{ github.repository }}/deployments" in create_run
    assert "--input -" in create_run
    assert '"required_contexts": []' in create_run
    assert '"ref": "${{ env.BUILD_REF }}"' in create_run
    assert '"environment": "github-pages"' in create_run
    assert '"production_environment": true' in create_run
    assert 'echo "id=$deployment_id" >> "$GITHUB_OUTPUT"' in create_run

    success = _step(publish, "Mark main deployment successful")
    assert success["if"] == main_guard
    assert success["env"]["GH_TOKEN"] == "${{ github.token }}"
    success_run = _step_run(publish, "Mark main deployment successful")
    assert (
        "repos/${{ github.repository }}/deployments/"
        "${{ steps.deployment-record.outputs.id }}/statuses" in success_run
    )
    assert "-f state=success" in success_run
    assert '-f environment_url="${{ steps.live-site-url.outputs.url }}"' in success_run
    assert f'-f log_url="{log_url}"' in success_run

    failure = _step(publish, "Mark main deployment failed")
    assert failure["if"] == "failure() && steps.deployment-record.outputs.id != ''"
    assert failure["env"]["GH_TOKEN"] == "${{ github.token }}"
    failure_run = _step_run(publish, "Mark main deployment failed")
    assert (
        "repos/${{ github.repository }}/deployments/"
        "${{ steps.deployment-record.outputs.id }}/statuses" in failure_run
    )
    assert "-f state=failure" in failure_run
    assert f'-f log_url="{log_url}"' in failure_run


def test_update_thumbnail_persistence_and_cleanup_stay_bounded() -> None:
    """Update thumbnail persistence and cleanup stay bounded."""
    workflow = _load_workflow("update.yml")
    persist = _job(workflow, "persist-thumbnails")
    cleanup = _job(workflow, "cleanup-preview")

    persist_condition = persist["if"].strip()
    assert persist_condition.startswith("!cancelled() &&")
    assert "needs.publish.result == 'success'" in persist_condition
    validate_run = _step_run(persist, "Validate thumbnail artifact")
    assert "validate-thumbnail-artifact --root .artifacts/thumbnail-persist" in validate_run
    assert 'echo "json=$plan" >> "$GITHUB_OUTPUT"' in validate_run
    assert (
        _step_uses(persist, "Persist thumbnails into the same PR branch")
        == "./.github/actions/verified-commit"
    )
    assert (
        _step_uses(persist, "Create or update thumbnail follow-up PR")
        == "./.github/actions/verified-commit"
    )
    assert cleanup["if"] == (
        "github.event_name == 'pull_request' && github.event.action == 'closed' && "
        "github.event.pull_request.merged != true"
    )
    assert cleanup["timeout-minutes"] == 30
    assert cleanup["permissions"] == {
        "actions": "read",
        "contents": "write",
        "issues": "write",
        "pages": "write",
        "pull-requests": "write",
        "id-token": "write",
    }
    assert cleanup["concurrency"] == {
        "group": "pages-publish-${{ github.repository }}",
        "cancel-in-progress": False,
    }
    assert _step(cleanup, "CI setup")["with"]["event-name"] == "pull_request"
    assert "commit=$CLEANUP_COMMIT" in _step_run(cleanup, "Resolve gh-pages cleanup commit")
    cleanup_materialize_run = _step_run(cleanup, "Materialize GitHub Pages payload")
    assert "git archive" in cleanup_materialize_run
    assert 'make ci-finalize-pages-dir root="$PAGES_PUBLISH_DIR"' in cleanup_materialize_run
    assert _step_uses(cleanup, "Upload GitHub Pages artifact").startswith(
        "actions/upload-pages-artifact@"
    )
    assert _step_with(cleanup, "Upload GitHub Pages artifact")["name"] == (
        "${{ env.PAGES_ARTIFACT_NAME }}"
    )
    _assert_pages_deploy_retries_once(cleanup)
    assert _step(cleanup, "Remove PR preview link comment")["with"]["delete"] is True


def test_refresh_python_locks_workflow_uses_dependabot_and_make_lock_contract() -> None:
    """Refresh python locks workflow uses dependabot and make lock contract."""
    workflow = _load_workflow("refresh-python-locks.yml")
    on_block = _workflow_on(workflow)
    refresh = _job(workflow, "refresh-locks")

    assert on_block["pull_request"]["branches"] == ["main"]
    assert on_block["pull_request"]["paths"] == ["pyproject.toml", "uv.lock"]
    assert on_block["pull_request"]["types"] == ["opened", "reopened", "synchronize"]
    assert "dependabot[bot]" in refresh["if"]
    assert "github.actor == 'dependabot[bot]'" in refresh["if"]
    assert "dependabot/uv/" in refresh["if"]
    setup_uv = _step(refresh, "Set up uv")
    assert _step_uses(refresh, "Set up uv").startswith("astral-sh/setup-uv@")
    assert setup_uv["with"]["enable-cache"] is False
    assert _step_run(refresh, "Refresh Python lock files").strip() == "make lock"
    upload_step = _step(refresh, "Upload refreshed Python lock files")
    assert _step_uses(refresh, "Upload refreshed Python lock files").startswith(
        "actions/upload-artifact@"
    )
    assert upload_step["with"]["path"].splitlines()[0] == "uv.lock"


def test_commit_python_locks_workflow_keeps_validation_and_verified_commit_steps() -> None:
    """Commit python locks workflow keeps validation and verified commit steps."""
    workflow = _load_workflow("commit-python-locks.yml")
    on_block = _workflow_on(workflow)
    commit = _job(workflow, "commit-locks")

    assert on_block["workflow_run"]["workflows"] == ["Refresh Python Locks"]
    assert on_block["workflow_run"]["types"] == ["completed"]
    assert "Refresh Python Locks" in commit["if"]
    assert "workflow_run.event == 'pull_request'" in commit["if"]
    assert commit["env"]["LOCK_FILE_PATHSPEC"] == "uv.lock"
    assert "LOCK_REFRESH_PR_NUMBER" not in commit["env"]
    assert "LOCK_FILE_ARGS" not in commit["env"]

    triggering_run = _step_run(commit, "Validate triggering Dependabot workflow run")
    assert "lock-refresh-workflow-run" in triggering_run
    assert '--event-path "$GITHUB_EVENT_PATH"' in triggering_run
    assert '--repository "$GITHUB_REPOSITORY"' in triggering_run

    artifact_detection = _step(commit, "Detect lock refresh artifact")
    assert (
        artifact_detection["env"]["LOCK_REFRESH_ARTIFACT_NAME"]
        == "${{ steps.triggering-run.outputs.artifact-name }}"
    )
    assert (
        artifact_detection["env"]["LOCK_REFRESH_RUN_ID"]
        == "${{ steps.triggering-run.outputs.run-id }}"
    )
    assert "${{ github.event.workflow_run.id }}" not in artifact_detection["run"]

    download_step = _step_with(commit, "Download refreshed Python lock files")
    assert download_step["name"] == "${{ steps.triggering-run.outputs.artifact-name }}"
    assert download_step["run-id"] == "${{ steps.triggering-run.outputs.run-id }}"

    artifact_validation = _step_run(commit, "Validate downloaded artifact contents")
    assert "validate-lock-artifact" in artifact_validation
    assert '--expected-pr-number "$LOCK_REFRESH_PR_NUMBER"' in artifact_validation
    assert '--expected-head-sha "$LOCK_REFRESH_HEAD_SHA"' in artifact_validation
    assert '--expected-head-ref "$LOCK_REFRESH_HEAD_REF"' in artifact_validation
    validation_step = _step(commit, "Validate downloaded artifact contents")
    assert (
        validation_step["env"]["LOCK_REFRESH_PR_NUMBER"]
        == "${{ steps.triggering-run.outputs.pr-number }}"
    )
    assert (
        validation_step["env"]["LOCK_REFRESH_HEAD_REF"]
        == "${{ steps.triggering-run.outputs.head-ref }}"
    )
    assert (
        validation_step["env"]["LOCK_REFRESH_HEAD_SHA"]
        == "${{ steps.triggering-run.outputs.head-sha }}"
    )
    assert "Read refresh metadata" not in [step.get("name") for step in _steps(commit)]
    branch_state = _step_run(commit, "Validate Dependabot branch state")
    assert "${{ steps.metadata.outputs" not in branch_state
    assert 'gh pr view "$LOCK_REFRESH_PR_NUMBER"' in branch_state
    assert '"$LOCK_REFRESH_HEAD_SHA"' in branch_state
    assert '"$LOCK_REFRESH_HEAD_REF"' in branch_state
    assert _step_run(commit, "Copy refreshed Python lock files into workspace").strip() == (
        'cp "$LOCK_REFRESH_ROOT/uv.lock" uv.lock'
    )
    verified_commit = _step(commit, "Commit refreshed Python lock files (verified)")
    assert _step_uses(commit, "Commit refreshed Python lock files (verified)") == (
        "./.github/actions/verified-commit"
    )
    assert verified_commit["with"]["base-branch"] == "${{ steps.triggering-run.outputs.head-ref }}"
    assert (
        verified_commit["with"]["expected-head-sha"]
        == "${{ steps.triggering-run.outputs.head-sha }}"
    )


def test_audit_and_refresh_action_workflows_keep_expected_entrypoints() -> None:
    """Audit and refresh action workflows keep expected entrypoints."""
    audit = _load_workflow("audit-repo-settings.yml")
    live_smoke = _load_workflow("live-site-smoke.yml")
    refresh = _load_workflow("refresh-action-shas.yml")

    assert set(_workflow_on(audit)) == {"workflow_dispatch", "schedule"}
    assert _workflow_on(audit)["schedule"] == [{"cron": "23 8 * * 1"}]
    assert "audit-repo-settings" in _step_run(_job(audit, "audit"), "Audit repository settings")
    audit_job = _job(audit, "audit")
    audit_run = _step_run(audit_job, "Audit repository settings")
    assert audit_job["permissions"] == {"contents": "read", "issues": "write"}
    assert "> audit-repo-settings.json 2>&1" in audit_run
    assert 'echo "status=$status" >> "$GITHUB_OUTPUT"' in audit_run
    assert "settings_checked" in audit_run
    assert "previews_checked" in audit_run
    assert 'echo "checked=$checked" >> "$GITHUB_OUTPUT"' in audit_run
    drift_open_run = _step_run(audit_job, "Open or update repository settings drift issue")
    assert "make ci-alert-issue" in drift_open_run
    assert "state=open" in drift_open_run
    assert "TITLE=" in drift_open_run
    assert "< audit-repo-settings.json" in drift_open_run
    assert "detail_file=" not in drift_open_run
    assert _step(audit_job, "Open or update repository settings drift issue")["if"] == (
        "steps.audit.outputs.checked == 'true' && steps.audit.outputs.status != '0'"
    )
    drift_close_run = _step_run(audit_job, "Close repository settings drift issue when clean")
    assert "make ci-alert-issue" in drift_close_run
    assert "state=close" in drift_close_run
    assert _step(audit_job, "Close repository settings drift issue when clean")["if"] == (
        "steps.audit.outputs.checked == 'true' && steps.audit.outputs.status == '0'"
    )

    # The stale-preview audit runs inside the settings audit step, so both
    # report to one drift-alert issue.
    assert "make ci-audit-repo-settings" in audit_run
    assert "make ci-audit-previews" in audit_run
    audit_fallback = _step(audit_job, "Alert when repository settings audit setup fails")
    assert audit_fallback["if"] == "steps.audit.outputs.checked != 'true'"
    assert audit_fallback["env"]["GH_TOKEN"] == "${{ github.token }}"
    audit_fallback_run = _step_run(audit_job, "Alert when repository settings audit setup fails")
    assert "make ci-alert-issue" in audit_fallback_run
    assert "state=setup-failure" in audit_fallback_run

    assert set(_workflow_on(live_smoke)) == {"workflow_dispatch", "schedule"}
    assert _workflow_on(live_smoke)["schedule"] == [{"cron": "17 6 * * *"}]
    smoke_job = _job(live_smoke, "smoke")
    assert smoke_job["permissions"] == {"contents": "read", "issues": "write"}
    assert live_smoke["env"]["REPO"] == "${{ github.repository }}"
    assert isinstance(smoke_job["container"], dict)
    smoke_container = smoke_job["container"]
    assert isinstance(smoke_container.get("image"), str)
    assert PLAYWRIGHT_CI_IMAGE_PIN.fullmatch(smoke_container["image"])
    assert smoke_container["options"] == "--init --ipc=host"
    _assert_apt_install(smoke_job, "Install workflow tools", "gh make")
    assert smoke_job["outputs"] == {"status": "${{ steps.smoke.outputs.status }}"}
    assert _step_uses(smoke_job, "CI setup") == "./.github/actions/ci-setup"
    assert _step_with(smoke_job, "CI setup")["browser-engines"] == ""
    assert (
        _step_run(smoke_job, "Run published-site browser verification").strip().startswith("set +e")
    )
    assert "make test-browser-live" in _step_run(
        smoke_job, "Run published-site browser verification"
    )
    smoke_open_run = _step_run(smoke_job, "Open or update live-site smoke issue")
    assert "make ci-alert-issue" in smoke_open_run
    assert "state=open" in smoke_open_run
    assert "TITLE=" in smoke_open_run
    assert "|" in smoke_open_run
    smoke_close_run = _step_run(smoke_job, "Close live-site smoke issue when clean")
    assert "make ci-alert-issue" in smoke_close_run
    assert "state=close" in smoke_close_run
    open_token = _step(smoke_job, "Open or update live-site smoke issue")["env"]["GH_TOKEN"]
    assert open_token == "${{ github.token }}"
    close_token = _step(smoke_job, "Close live-site smoke issue when clean")["env"]["GH_TOKEN"]
    assert close_token == "${{ github.token }}"
    # The setup-failure alert runs on the host runner, not in the smoke container.
    assert all(
        step.get("name") != "Alert when live-site smoke setup fails" for step in smoke_job["steps"]
    )
    alert_job = _job(live_smoke, "setup-failure-alert")
    assert alert_job["needs"] == "smoke"
    assert alert_job["runs-on"] == "ubuntu-latest"
    assert "container" not in alert_job
    assert alert_job["permissions"] == {"contents": "read", "issues": "write"}
    assert alert_job["if"] == (
        "${{ always() && needs.smoke.result == 'failure' && needs.smoke.outputs.status == '' }}"
    )
    smoke_fallback = _step(alert_job, "Alert when live-site smoke setup fails")
    assert smoke_fallback["env"]["GH_TOKEN"] == "${{ github.token }}"
    smoke_fallback_run = _step_run(alert_job, "Alert when live-site smoke setup fails")
    assert "make ci-alert-issue" in smoke_fallback_run
    assert "state=setup-failure" in smoke_fallback_run

    assert set(_workflow_on(refresh)) == {"schedule", "workflow_dispatch"}
    assert _workflow_on(refresh)["schedule"] == [{"cron": "0 3 1 * *"}]
    refresh_job = _job(refresh, "refresh")
    commit_uses = _step_uses(refresh_job, "Commit changes (verified)")
    assert commit_uses == "./.github/actions/verified-commit"
    assert _step_uses(refresh_job, "Set up Python").startswith("actions/setup-python@")
    assert _step_run(refresh_job, "Update action SHAs").strip() == "make refresh-action-shas"
    update_token = _step(refresh_job, "Update action SHAs")["env"]["GH_TOKEN"]
    assert update_token == "${{ steps.escalation-token.outputs.token }}"


def test_deploy_failure_alert_workflow_opens_and_closes_issue() -> None:
    """The deploy-failure alert reacts to the main pipeline and syncs one issue."""
    workflow = _load_workflow("deploy-failure-alert.yml")
    on_block = _workflow_on(workflow)

    assert set(on_block) == {"workflow_run"}
    assert on_block["workflow_run"]["workflows"] == ["Update Artifacts & Deploy"]
    assert on_block["workflow_run"]["types"] == ["completed"]

    assert set(_jobs(workflow)) == {"alert"}
    alert = _job(workflow, "alert")
    # The filter also requires a non-PR event and the same head repository.
    assert alert["if"] == (
        "github.event.workflow_run.head_branch == 'main' && "
        "github.event.workflow_run.event != 'pull_request' && "
        "github.event.workflow_run.head_repository.full_name == github.repository"
    )
    assert alert["timeout-minutes"] == 10
    assert alert["permissions"] == {"actions": "write", "contents": "read", "issues": "write"}

    open_step = _step(alert, "Open or update deploy failure issue")
    assert open_step["if"] == "github.event.workflow_run.conclusion == 'failure'"
    assert open_step["env"]["GH_TOKEN"] == "${{ github.token }}"
    open_run = _step_run(alert, "Open or update deploy failure issue")
    assert "make ci-alert-issue" in open_run
    assert "state=open" in open_run
    assert "TITLE=" in open_run
    assert "|" in open_run

    close_step = _step(alert, "Close deploy failure issue when a main run succeeds")
    assert close_step["if"] == "github.event.workflow_run.conclusion == 'success'"
    assert close_step["env"]["GH_TOKEN"] == "${{ github.token }}"
    close_run = _step_run(alert, "Close deploy failure issue when a main run succeeds")
    assert "make ci-alert-issue" in close_run
    assert "state=close" in close_run

    # Redeploys a cancelled main run when it is still the tip of main.
    redeploy = _step(alert, "Redeploy main when its run was cancelled")
    assert redeploy["if"] == "github.event.workflow_run.conclusion == 'cancelled'"
    assert redeploy["env"]["GH_TOKEN"] == "${{ github.token }}"
    redeploy_run = _step_run(alert, "Redeploy main when its run was cancelled")
    assert 'if [ "$main_sha" != "$RUN_SHA" ]; then' in redeploy_run
    assert "gh workflow run update.yml" in redeploy_run
    assert "--ref main" in redeploy_run


def test_schedule_watchdog_runs_from_push_and_syncs_alert_issue() -> None:
    """The schedule watchdog runs from a push context and syncs one alert issue."""
    workflow = _load_workflow("schedule-watchdog.yml")
    on_block = _workflow_on(workflow)

    # Triggers on push, not on schedule.
    assert set(on_block) == {"push", "workflow_dispatch"}
    assert on_block["push"]["branches"] == ["main"]

    assert set(_jobs(workflow)) == {"watchdog"}
    watchdog = _job(workflow, "watchdog")
    assert watchdog["permissions"] == {
        "actions": "read",
        "contents": "read",
        "issues": "write",
    }

    setup = _step(watchdog, "CI setup")
    assert setup["uses"] == "./.github/actions/ci-setup"
    assert setup["with"]["install-deps"] == "true"
    check_run = _step_run(watchdog, "Check scheduled workflow enabled states")
    assert "make ci-schedule-watchdog" in check_run
    assert 'echo "status=$status" >> "$GITHUB_OUTPUT"' in check_run
    assert "checked" in check_run

    open_step = _step(watchdog, "Open or update disabled schedule issue")
    assert open_step["if"] == (
        "steps.watchdog.outputs.checked == 'true' && steps.watchdog.outputs.status != '0'"
    )
    open_run = _step_run(watchdog, "Open or update disabled schedule issue")
    assert "make ci-alert-issue" in open_run
    assert "state=open" in open_run
    assert "TITLE=" in open_run
    assert "< schedule-watchdog.txt" in open_run
    assert "detail_file=" not in open_run

    close_step = _step(watchdog, "Close watchdog issue when all schedules are active")
    assert close_step["if"] == (
        "steps.watchdog.outputs.checked == 'true' && steps.watchdog.outputs.status == '0'"
    )
    assert "state=close" in _step_run(
        watchdog, "Close watchdog issue when all schedules are active"
    )

    fallback = _step(watchdog, "Alert when watchdog setup fails")
    # The !cancelled() status function replaces implicit success(), so setup failures alert.
    assert fallback["if"] == "${{ !cancelled() && steps.watchdog.outputs.checked != 'true' }}"
    assert "state=setup-failure" in _step_run(watchdog, "Alert when watchdog setup fails")


def test_codeql_workflow_scans_supported_languages_with_shared_config() -> None:
    """CodeQL workflow scans JavaScript, Python, and Actions with the shared config."""
    workflow = _load_workflow("codeql.yml")
    on_block = _workflow_on(workflow)

    assert set(on_block) == {"workflow_dispatch", "push", "pull_request", "schedule"}
    assert on_block["push"]["branches"] == ["main"]
    assert on_block["pull_request"]["branches"] == ["main"]
    assert on_block["schedule"] == [{"cron": "30 6 * * 1"}]

    assert workflow["permissions"] == {
        "actions": "read",
        "contents": "read",
        "security-events": "write",
    }

    assert set(_jobs(workflow)) == {"analyze-javascript", "analyze-python", "analyze-actions"}

    languages = {
        "analyze-javascript": "javascript-typescript",
        "analyze-python": "python",
        "analyze-actions": "actions",
    }
    for job_name, language in languages.items():
        job = _job(workflow, job_name)
        init_inputs = _step_with(job, "Initialize CodeQL")
        assert init_inputs["languages"] == language
        assert init_inputs["config-file"] == "./.github/codeql/codeql-config.yml"
        assert _step_with(job, "Perform CodeQL Analysis")["category"] == f"/language:{language}"
        for step_name in ("Initialize CodeQL", "Autobuild", "Perform CodeQL Analysis"):
            uses = _step_uses(job, step_name)
            assert CODEQL_ACTION_SHA_PIN.fullmatch(uses), (
                f"Expected github/codeql-action pinned to a 40-char SHA, got {uses!r}"
            )


def test_codeql_config_ignores_generated_and_vendored_paths() -> None:
    """CodeQL config ignores generated and vendored paths."""
    config = yaml.safe_load(
        (REPO_ROOT / ".github" / "codeql" / "codeql-config.yml").read_text(encoding="utf-8")
    )
    assert isinstance(config, dict)
    assert config["paths-ignore"] == [
        "tests/**",
        "apps/*/js/vendor/**",
        "js/data.js",
        "js/gallery-config.js",
    ]


def _workflow_and_action_files() -> list[Path]:
    """Return every workflow file and composite action definition."""
    files = sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))
    files += sorted(ACTIONS_DIR.glob("*/action.yml")) + sorted(ACTIONS_DIR.glob("*/action.yaml"))
    return files


def _iter_uses_references() -> list[tuple[Path, int, str, str | None]]:
    """Return every ``uses:`` reference across workflows and composite actions."""
    references: list[tuple[Path, int, str, str | None]] = []
    for path in _workflow_and_action_files():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            match = USES_LINE_PATTERN.match(line)
            if match is not None:
                references.append((path, lineno, match.group(1), match.group(2)))
    return references


def test_all_action_references_are_pinned_or_local() -> None:
    """Every uses: reference is a local path or a SHA pin with a version comment."""
    references = _iter_uses_references()
    assert references, "expected at least one uses: reference to validate"
    setup_uv_refs = {ref for _, _, ref, _ in references if ref.startswith("astral-sh/setup-uv@")}
    assert setup_uv_refs, "expected setup-uv references to validate"
    assert len(setup_uv_refs) == 1, (
        f"all setup-uv references must use one centrally governed SHA: {sorted(setup_uv_refs)}"
    )

    for path, lineno, ref, comment in references:
        # Repo-relative path, so a failure names the exact file.
        location = f"{path.relative_to(REPO_ROOT)}:{lineno}"
        if ref.startswith("./"):
            continue
        assert SHA_PINNED_PATTERN.fullmatch(ref), (
            f"{location} action reference is not pinned to a 40-char commit SHA: {ref}"
        )
        assert comment is not None and comment.startswith("#"), (
            f"{location} SHA-pinned action reference must keep a version comment: {ref}"
        )


def test_no_python_heredocs_remain_in_workflows_or_actions() -> None:
    """No workflow or composite action embeds an inline Python heredoc."""
    # Also matches versioned interpreters such as python3.12.
    heredoc_pattern = re.compile(r"python3?(?:\.\d+)?\s+-\s*<<")
    files = _workflow_and_action_files()
    assert files, "expected at least one workflow or action file to validate"

    for path in files:
        assert not heredoc_pattern.search(path.read_text(encoding="utf-8")), (
            f"{path.relative_to(REPO_ROOT)} embeds an inline Python heredoc; "
            "move the logic into scripts/ and call it as a command instead"
        )


def test_dependency_audit_workflow_runs_audits_and_syncs_alert_issue() -> None:
    """Dependency audit workflow runs audits and syncs the alert issue."""
    workflow = _load_workflow("dependency-audit.yml")
    on_block = _workflow_on(workflow)

    assert set(on_block) == {"workflow_dispatch", "schedule"}
    assert on_block["schedule"] == [{"cron": "0 6 * * 1"}]

    assert set(_jobs(workflow)) == {"audit"}
    audit = _job(workflow, "audit")
    assert audit["permissions"] == {"contents": "read", "issues": "write"}
    assert _step_uses(audit, "CI setup") == "./.github/actions/ci-setup"
    assert _step_with(audit, "CI setup")["browser-engines"] == ""

    audit_run = _step_run(audit, "Run dependency audits")
    assert audit_run.startswith("set +e")
    for target in (
        "make audit-python",
        "make audit-node",
        "make audit-vendored",
        "make check-overrides",
    ):
        assert target in audit_run
    assert 'echo "status=$status" >> "$GITHUB_OUTPUT"' in audit_run
    assert audit_run.rstrip().endswith("exit 0")

    open_step = _step(audit, "Open or update dependency audit issue")
    assert open_step["if"] == "steps.audit.outputs.status != '0'"
    open_run = _step_run(audit, "Open or update dependency audit issue")
    assert "make ci-alert-issue" in open_run
    assert "state=open" in open_run
    assert "TITLE=" in open_run
    assert "|" in open_run

    close_step = _step(audit, "Close dependency audit issue when clean")
    assert close_step["if"] == "steps.audit.outputs.status == '0'"
    close_run = _step_run(audit, "Close dependency audit issue when clean")
    assert "make ci-alert-issue" in close_run
    assert "state=close" in close_run

    fail_step = _step(audit, "Fail workflow when audit detects issues")
    assert fail_step["if"] == "steps.audit.outputs.status != '0'"
    assert _step_run(audit, "Fail workflow when audit detects issues").strip() == "exit 1"

    fallback_step = _step(audit, "Alert when dependency audit setup fails")
    assert fallback_step["if"] == "failure() && steps.audit.outputs.status == ''"
    assert fallback_step["env"]["GH_TOKEN"] == "${{ github.token }}"
    fallback_run = _step_run(audit, "Alert when dependency audit setup fails")
    assert "make ci-alert-issue" in fallback_run
    assert "state=setup-failure" in fallback_run


def test_dependency_install_callers_choose_browser_environment_explicitly() -> None:
    """Require every dependency-installing CI caller to opt into browsers explicitly."""
    for workflow_path in sorted(WORKFLOWS_DIR.glob("*.yml")):
        workflow = _load_workflow(workflow_path.name)
        for job_name, job in _jobs(workflow).items():
            for step in _steps(job):
                if step.get("uses") != "./.github/actions/ci-setup":
                    continue
                inputs = step.get("with")
                assert isinstance(inputs, dict)
                if inputs.get("install-deps") == "true":
                    assert "browser-engines" in inputs, (
                        f"{workflow_path.name}:{job_name} must choose browser-engines explicitly"
                    )


def test_scheduled_maintenance_workflows_always_create_pull_requests() -> None:
    """Scheduled maintenance workflows always create pull requests."""
    workflows = {
        "refresh-action-shas.yml": "ci/refresh-action-shas",
        "refresh-locks.yml": "ci/refresh-locks",
        "refresh-playwright.yml": "ci/refresh-playwright",
    }

    for workflow_name, fallback_branch_prefix in workflows.items():
        workflow = _load_workflow(workflow_name)
        refresh = _job(workflow, "refresh")

        assert workflow["concurrency"] == {
            "group": "${{ github.workflow }}",
            "cancel-in-progress": False,
        }

        token_inputs = _step_with(refresh, "Create escalation token")
        token_uses = _step_uses(refresh, "Create escalation token")
        assert CREATE_APP_TOKEN_SHA_PIN.fullmatch(token_uses), (
            f"Expected actions/create-github-app-token pinned to a 40-char SHA, got {token_uses!r}"
        )
        assert token_inputs["client-id"] == "${{ vars.ESCALATION_APP_ID }}"
        assert token_inputs["private-key"] == "${{ secrets.ESCALATION_APP_PRIVATE_KEY }}"

        commit_inputs = _step_with(refresh, "Commit changes (verified)")
        assert commit_inputs["github-token"] == "${{ steps.escalation-token.outputs.token }}"
        assert commit_inputs["base-branch"] == "${{ github.event.repository.default_branch }}"
        assert commit_inputs["commit-mode"] == "force-pr"
        assert commit_inputs["fallback-branch-prefix"] == fallback_branch_prefix


def test_refresh_playwright_workflow_couples_the_lock_and_image_update() -> None:
    """The scheduled Playwright refresh owns one version-and-image maintenance PR."""
    workflow = _load_workflow("refresh-playwright.yml")
    assert set(_workflow_on(workflow)) == {"schedule", "workflow_dispatch"}
    assert _workflow_on(workflow)["schedule"] == [{"cron": "17 3 1 * *"}]
    refresh = _job(workflow, "refresh")
    assert _step_uses(refresh, "Set up uv").startswith("astral-sh/setup-uv@")
    assert _step_run(refresh, "Refresh Playwright package and image pins").strip() == (
        "make refresh-ci-pins"
    )
    detect = _step(refresh, "Detect workflow changes")
    assert "pyproject.toml" in detect["run"]
    assert "uv.lock" in detect["run"]
    commit = _step(refresh, "Commit changes (verified)")
    assert commit["with"]["fallback-branch-prefix"] == "ci/refresh-playwright"
    assert "locked Python Playwright package" in commit["with"]["pr-body"]


def test_setup_steps_cache_locked_environments_and_downloads() -> None:
    """Setup steps cache locked environments and their download fallbacks."""
    update = _load_workflow("update.yml")
    refresh_python = _load_workflow("refresh-python-locks.yml")
    refresh_all = _load_workflow("refresh-locks.yml")
    ci_setup = yaml.safe_load(
        (REPO_ROOT / ".github" / "actions" / "ci-setup" / "action.yml").read_text(encoding="utf-8")
    )

    for job_name in ("quick-gates", "heavy-checks", "root-browser", "app-shard", "assemble-site"):
        assert _step_uses(_job(update, job_name), "CI setup") == "./.github/actions/ci-setup"
        assert _step_with(_job(update, job_name), "CI setup")["install-deps"] == "true"
    for job_name in ("quick-gates", "heavy-checks", "root-browser", "app-shard", "assemble-site"):
        assert _step_with(_job(update, job_name), "CI setup")["browser-engines"] == ""
    # Publish caches browsers through ci-setup and has no duplicate step of its own.
    assert all(
        step.get("name") != "Cache Playwright browsers" for step in _job(update, "publish")["steps"]
    )
    ci_setup_cache = next(
        step
        for step in ci_setup["runs"]["steps"]
        if step.get("name") == "Cache Playwright browsers"
    )
    assert ci_setup_cache["if"] == "inputs.install-deps == 'true' && inputs.browser-engines != ''"
    assert ci_setup_cache["id"] == "playwright-cache"
    # Keyed on the installed package version and the engine set.
    assert ci_setup_cache["with"]["key"] == (
        "playwright-${{ runner.os }}-${{ runner.arch }}"
        "-${{ steps.playwright-version.outputs.version }}-${{ inputs.browser-engines }}"
    )
    # One browser input: an engine set that says both whether and what to install.
    assert "install-browsers" not in ci_setup["inputs"]
    assert ci_setup["inputs"]["browser-engines"]["default"] == ""
    venv_cache = next(
        step
        for step in ci_setup["runs"]["steps"]
        if step.get("name") == "Cache virtual environment"
    )
    assert venv_cache["with"]["path"] == ".venv"
    assert venv_cache["with"]["key"] == (
        "venv-${{ runner.os }}-${{ runner.arch }}"
        "-${{ steps.setup-python.outputs.python-version }}"
        "-${{ hashFiles('pyproject.toml', 'uv.lock') }}"
    )
    setup_python = next(
        step for step in ci_setup["runs"]["steps"] if step.get("name") == "Set up Python"
    )
    assert setup_python["id"] == "setup-python"
    assert "restore-keys" not in venv_cache["with"]
    node_modules_cache = next(
        step for step in ci_setup["runs"]["steps"] if step.get("name") == "Cache node modules"
    )
    assert node_modules_cache["with"]["path"] == "node_modules"
    assert node_modules_cache["with"]["key"] == (
        "node-modules-${{ runner.os }}-${{ runner.arch }}"
        "-${{ steps.node-version.outputs.version }}"
        "-${{ hashFiles('package.json', 'package-lock.json') }}"
    )
    assert "restore-keys" not in node_modules_cache["with"]
    setup_uv = next(step for step in ci_setup["runs"]["steps"] if step.get("name") == "Set up uv")
    # uv is installed on every run.
    assert setup_uv["if"] == "inputs.install-deps == 'true'"
    assert setup_uv["uses"].startswith("astral-sh/setup-uv@")
    assert setup_uv["with"]["enable-cache"] is False
    workspace_install = next(
        step
        for step in ci_setup["runs"]["steps"]
        if step.get("name") == "Install workspace dependencies"
    )
    for skip_guard in (
        'if [ "$VENV_CACHE_HIT" != "true" ]',
        'if [ -n "$NODE_VERSION" ] && [ "$NODE_MODULES_CACHE_HIT" != "true" ]',
        "make ci-prune-uv-cache",
    ):
        assert skip_guard in workspace_install["run"]
    browser_install = next(
        step
        for step in ci_setup["runs"]["steps"]
        if step.get("name") == "Install Playwright browsers"
    )
    for browser_guard in (
        'if [ "$PLAYWRIGHT_CACHE_HIT" = "true" ]',
        'make setup-playwright-engines engines="$BROWSER_ENGINES"',
    ):
        assert browser_guard in browser_install["run"]
    # On a cache hit, the system-deps pass is skipped only for the chromium engine set.
    assert "with_deps=1" in browser_install["run"]
    assert (
        '[ "$PLAYWRIGHT_CACHE_HIT" = "true" ] && [ "$BROWSER_ENGINES" = "chromium" ]'
        in browser_install["run"]
    )
    assert all(
        step.get("name") != "Install uv for live browser verification"
        for step in _job(update, "publish")["steps"]
    ), "publish installs uv through ci-setup under the shared version policy"

    for workflow, job_name in (
        (refresh_python, "refresh-locks"),
        (refresh_all, "refresh"),
    ):
        refresh_job = _job(workflow, job_name)
        refresh_python_step = _step(refresh_job, "Set up Python")
        assert "cache" not in refresh_python_step.get("with", {})
        assert "cache-dependency-path" not in refresh_python_step.get("with", {})
        refresh_uv_step = _step(refresh_job, "Set up uv")
        assert refresh_uv_step["with"]["enable-cache"] is False
    refresh_node_step = _step(_job(refresh_all, "refresh"), "Set up Node.js")
    assert "cache" not in refresh_node_step.get("with", {})

    ci_setup_steps = ci_setup["runs"]["steps"]
    setup_python = next(s for s in ci_setup_steps if s.get("name") == "Set up Python")
    # No pip cache: uv installs Python dependencies into .venv, and .venv is cached whole.
    assert "cache" not in setup_python.get("with", {})
    assert "cache-dependency-path" not in setup_python.get("with", {})
    ci_uv_cache = next(s for s in ci_setup_steps if s.get("name") == "Cache uv downloads")
    assert ci_uv_cache["uses"] == ("actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9")
    assert ci_uv_cache["with"]["path"] == "~/.cache/uv"
    assert ci_uv_cache["with"]["key"] == (
        "uv-${{ runner.os }}-${{ runner.arch }}"
        "-${{ steps.setup-python.outputs.python-version }}"
        "-${{ hashFiles('pyproject.toml', 'uv.lock') }}"
    )
    assert (
        "uv-${{ runner.os }}-${{ runner.arch }}"
        "-${{ steps.setup-python.outputs.python-version }}-" in ci_uv_cache["with"]["restore-keys"]
    )

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["tool"]["uv"]["required-version"] == ">=0.11.0"


def test_secret_scan_is_scoped_away_from_published_build_output() -> None:
    """The secret scan skips the built pr-preview/ copies kept on gh-pages.

    secret-scan checks out with fetch-depth 0, so it walks every branch,
    including gh-pages.
    """
    update = _load_workflow("update.yml")
    scan = _step(_job(update, "secret-scan"), "Scan for committed secrets")

    assert scan["env"]["GITLEAKS_CONFIG"] == "${{ github.workspace }}/.gitleaks.toml"

    config = tomllib.loads((REPO_ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))

    # The default rule set stays on; only the path scope narrows.
    assert config["extend"]["useDefault"] is True

    # The allowlist holds only pr-preview/, which CI builds from source that this
    # scan covers. The whole allowlist is asserted, so no other key can widen the scope.
    allowlist = config["allowlist"]
    assert allowlist["paths"] == ["^pr-preview/"]
    assert set(allowlist) <= {"description", "paths"}
    assert "rules" not in config

    # Reviewed findings are accepted by fingerprint, which pins rule, file, line,
    # and commit.
    fingerprints = [
        line
        for line in (REPO_ROOT / ".gitleaksignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert fingerprints
    for fingerprint in fingerprints:
        commit, path, rule, line_number = fingerprint.split(":")
        assert re.fullmatch(r"[0-9a-f]{40}", commit)
        assert path and rule and line_number.isdigit()


def test_ci_setup_restores_download_caches_only_when_an_install_will_run() -> None:
    """A download cache is restored only when the step that reads it will run.

    ``~/.cache/uv`` is read by ``make install`` and ``~/.npm`` by ``npm ci``.
    Neither runs on a ``.venv`` or ``node_modules`` cache hit.
    """
    ci_setup = yaml.safe_load(
        (REPO_ROOT / ".github" / "actions" / "ci-setup" / "action.yml").read_text(encoding="utf-8")
    )
    steps = ci_setup["runs"]["steps"]

    def step(name: str) -> dict[str, object]:
        return next(s for s in steps if s.get("name") == name)

    assert step("Cache uv downloads")["if"] == (
        "inputs.install-deps == 'true' && steps.venv-cache.outputs.cache-hit != 'true'"
    )
    node_cache = step("Cache node modules")
    assert node_cache["if"] == "inputs.install-deps == 'true' && inputs.node-version != ''"
    npm_cache = step("Cache npm downloads")
    # The guard matches the one on Set up Node.js, which is skipped when
    # node-version is empty.
    assert npm_cache["if"] == (
        "inputs.install-deps == 'true' && inputs.node-version != ''"
        " && steps.node-modules-cache.outputs.cache-hit != 'true'"
    )
    assert npm_cache["with"]["path"] == "~/.npm"
    assert npm_cache["with"]["key"] == (
        "npm-${{ runner.os }}-${{ runner.arch }}"
        "-${{ steps.node-version.outputs.version }}"
        "-${{ hashFiles('package.json', 'package-lock.json') }}"
    )
    install = step("Install workspace dependencies")
    assert install["env"]["NODE_VERSION"] == "${{ inputs.node-version }}"
    assert 'if [ -n "$NODE_VERSION" ]' in install["run"]

    # Each producer of a cache-hit output runs before the cache that reads it.
    order = [s.get("name") for s in steps]
    assert order.index("Cache virtual environment") < order.index("Cache uv downloads")
    assert order.index("Resolve Node.js version") < order.index("Cache node modules")
    assert order.index("Cache node modules") < order.index("Cache npm downloads")

    # setup-uv installs uv without its own cache.
    setup_uv = step("Set up uv")
    assert setup_uv["uses"].startswith("astral-sh/setup-uv@")
    assert setup_uv["with"]["enable-cache"] is False
    assert all(s.get("name") != "Cache uv installer download" for s in steps)
    assert all(s.get("name") != "Install uv" for s in steps)
    assert "uv-version" not in ci_setup["inputs"]

    # Browser cache resolution needs the installed dependency, then keys the
    # binaries on that exact package version and requested engine set.
    order = [s.get("name") for s in steps]
    assert order.index("Install workspace dependencies") < order.index("Resolve Playwright version")
    assert order.index("Resolve Playwright version") < order.index("Cache Playwright browsers")
    assert order.index("Cache Playwright browsers") < order.index("Install Playwright browsers")
