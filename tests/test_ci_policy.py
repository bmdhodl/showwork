"""Regression tests for the fork-safe receipt-action policy surface."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from showwork import checks


ROOT = Path(__file__).resolve().parents[1]


def read_repo_file(*parts: str) -> str:
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def input_block(action: str, name: str) -> str:
    match = re.search(
        rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [A-Za-z0-9_-]+:|^runs:)",
        action,
    )
    assert match, f"action input block missing: {name}"
    return match.group(0)


def assert_job_command_budgets(workflow: str) -> None:
    """Check the literal job/step budgets in this repository's CI workflow."""
    jobs = re.findall(
        r"(?ms)^  ([A-Za-z0-9_-]+):\n(.*?)(?=^  [A-Za-z0-9_-]+:|\Z)",
        workflow,
    )
    assert jobs, "CI workflow must declare jobs"
    for name, job in jobs:
        budgets = re.findall(
            r'^          SHOWWORK_COMMAND_TIMEOUT_SECONDS: ["\']?([0-9]+)["\']?$',
            job,
            re.MULTILINE,
        )
        if not budgets:
            continue
        cap = re.search(r"(?m)^    timeout-minutes: ([0-9]+)$", job)
        assert cap, f"{name}: declare a job cap for command checks"
        assert int(cap.group(1)) * 60 >= max(map(int, budgets)), (
            f"{name}: job cap is smaller than its declared command budget"
        )


def test_ci_job_caps_cover_declared_command_budgets():
    # REGRESSION: a 15-minute job could not deliver its 1800-second command budget.
    assert_job_command_budgets(read_repo_file(".github", "workflows", "ci.yml"))


@pytest.mark.parametrize("cap,budget", [(9, 600), (10, 601)])
def test_ci_job_budget_guard_rejects_lower_cap_or_higher_budget(cap, budget):
    # The earlier, larger job must not lend its cap to this job.
    workflow = f'''jobs:
  earlier:
    timeout-minutes: 60
    steps:
      - run: showwork verify
        env:
          SHOWWORK_COMMAND_TIMEOUT_SECONDS: "1800"
  later:
    timeout-minutes: {cap}
    steps:
      - run: showwork verify
        env:
          SHOWWORK_COMMAND_TIMEOUT_SECONDS: "{budget}"
'''
    with pytest.raises(AssertionError, match="later: job cap is smaller"):
        assert_job_command_budgets(workflow)
    # Equality is sufficient for this guard; setup headroom is a separate choice.
    assert_job_command_budgets(
        workflow.replace(f"timeout-minutes: {cap}", "timeout-minutes: 10")
        .replace(f'"{budget}"', '"600"')
    )


def test_fork_prs_get_isolated_behavior_and_clean_room_checks():
    # REGRESSION: all behavioral jobs were skipped for external contributions.
    clean_room = read_repo_file(".github", "workflows", "clean-room-action.yml")
    workflow = read_repo_file(".github", "workflows", "ci.yml")
    ordinary = workflow.split("  receipts:", 1)[0]
    for content in (clean_room, ordinary):
        assert "head.repo.full_name" not in content
        assert "permissions:\n  contents: read" in content
        assert "persist-credentials: false" in content
        assert "pull_request_target" not in content
        assert "self-hosted" not in content


def test_nightly_package_matrix_never_publishes():
    workflow = read_repo_file(".github", "workflows", "nightly.yml")
    for platform in ("ubuntu-latest", "windows-latest", "macos-latest"):
        assert platform in workflow
    for version in ("3.10", "3.11", "3.12", "3.13"):
        assert version in workflow
    assert "scripts/smoke_release.py" in workflow
    assert "scripts/run_tests.py" in workflow
    assert "schedule:" in workflow
    assert "contents: read" in workflow
    assert "id-token: write" not in workflow
    assert "gh-action-pypi-publish" not in workflow


def test_nightly_audit_pins_legacy_history_and_retains_its_findings():
    workflow = read_repo_file(".github", "workflows", "nightly.yml")
    audit = workflow.split("  ledger-audit:", 1)[1].split("  package:", 1)[0]
    assert "fetch-depth: 0" in audit
    assert re.search(r"python -m showwork audit --json --legacy-integrity-baseline [0-9a-f]{40} > ledger-audit.json", audit)
    assert "path: ledger-audit.json" in audit
    assert "if: always()" in audit
    assert "continue-on-error" not in audit and "|| true" not in audit


def test_clean_room_tamper_uses_per_session_event_file():
    workflow = read_repo_file(".github", "workflows", "clean-room-action.yml")
    assert ".showwork/sessions/${SESSION}.jsonl" in workflow
    assert ".showwork/sessions.jsonl" not in workflow


def test_clean_room_fork_safe_uses_locked_python_script():
    workflow = read_repo_file(".github", "workflows", "clean-room-action.yml")
    assert "command-arg=-c" not in workflow
    assert "scripts/ok.py" in workflow


def test_receipt_action_sensitive_inputs_default_to_refusal():
    action = read_repo_file("actions", "verify", "action.yml")
    for name in ("allow-commands", "allow-network"):
        assert 'default: "false"' in input_block(action, name)
    assert "SHOWWORK_NO_COMMANDS" in action
    assert "SHOWWORK_NO_NETWORK" in action


def test_ci_receipt_job_reviews_changed_committed_outcomes_on_trusted_branches():
    workflow = read_repo_file(".github", "workflows", "ci.yml")
    assert 'allow-commands: "true"' in workflow
    assert 'require-tracked: "true"' in workflow
    assert 'changed-since:' in workflow
    assert 'github.event.pull_request.head.repo.full_name == github.repository' in workflow
    assert "allow-network" not in workflow
    receipts = workflow.split("  receipts:", 1)[1]
    assert "mode: advisory" in receipts
    assert "ref: ${{ github.event.pull_request.head.sha || github.sha }}" in receipts
    assert "continue-on-error" not in receipts


def test_receipt_replay_has_the_full_suite_command_budget():
    # REGRESSION: advisory CI went green while its receipt replay timed out at 120s.
    workflow = read_repo_file(".github", "workflows", "ci.yml")
    step = workflow.split("- name: Review the receipts shipped by this change", 1)[1]
    assert 'env:\n          SHOWWORK_COMMAND_TIMEOUT_SECONDS: "600"' in step


def test_daily_verify_has_the_documented_full_suite_budget(tmp_path, monkeypatch):
    # REGRESSION: today's full-suite claims inherited a 120-second deadline.
    workflow = read_repo_file(".github", "workflows", "ci.yml")
    step = workflow.split("- name: Verify today's claims", 1)[1].split("\n  conformance-js:", 1)[0]
    setting = re.search(r'(?m)^        env:\n          SHOWWORK_COMMAND_TIMEOUT_SECONDS: "([0-9]+)"$', step)
    assert setting, "daily verification must configure its own command budget"
    timeout = setting.group(1)
    assert timeout == "1800"
    assert f"SHOWWORK_COMMAND_TIMEOUT_SECONDS={timeout}" in read_repo_file("AGENTS.md")
    assert "run: .venv/bin/showwork verify" in step
    monkeypatch.setenv("SHOWWORK_COMMAND_TIMEOUT_SECONDS", timeout)
    runner = tmp_path / "scripts" / "run_tests.py"
    runner.parent.mkdir()
    runner.write_text("print('passed')\n", encoding="utf-8")
    seen = []

    def run(argv, **kwargs):
        seen.append(kwargs["timeout"])
        if kwargs["timeout"] < 300:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, "passed\n", "")

    monkeypatch.setattr(checks, "run_process", run)
    evidence = {}
    result = checks.chk_command({"type": "command", "argv": ["python", "scripts/run_tests.py"],
                                 "expect_exit": 0, "stdout_contains": "passed"}, tmp_path, evidence=evidence)
    assert result[0] == "pass"
    assert seen == [1800]
    assert evidence["timeout_seconds"] == 1800
    assert evidence["argv"][1] == str(runner)


def test_ci_and_publishing_use_github_hosted_runners():
    workflow = read_repo_file(".github", "workflows", "ci.yml")
    assert "actions/setup-node@" in workflow
    assert 'node-version: "24"' in workflow
    for name in ("ci.yml", "publish.yml", "clean-room-action.yml"):
        assert "self-hosted" not in read_repo_file(".github", "workflows", name)


def workflow_jobs(workflow: str) -> dict[str, str]:
    body = workflow.split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", body)
    return dict(zip(parts[1::2], parts[2::2]))


def test_browser_jobs_run_on_an_image_playwright_supports():
    # REGRESSION: on 2026-12-15 ubuntu-latest gave Ubuntu 26.04, and
    # `playwright install --with-deps chromium` failed there in the test and
    # receipts jobs, so every pull request was blocked.
    browser_jobs = []
    for name in ("ci.yml", "nightly.yml"):
        jobs = workflow_jobs(read_repo_file(".github", "workflows", name))
        for job, block in jobs.items():
            if "playwright install" in block:
                browser_jobs.append(job)
                assert "runs-on: ubuntu-24.04" in block, f"{name}:{job}"
                assert "runs-on: ubuntu-latest" not in block, f"{name}:{job}"
    assert sorted(browser_jobs) == ["historical-replay", "receipts", "test"]


def test_action_defaults_to_enforcement():
    action = read_repo_file("actions", "verify", "action.yml")
    assert 'args=(--root "$SW_ROOT" gate)' in action
    assert 'exit "$code"' in action
    assert 'default: "true"' in input_block(action, "require-tracked")
    assert 'default: "enforce"' in input_block(action, "mode")


def test_ci_checkout_and_documentation_preserve_pin_boundary():
    workflow = read_repo_file(".github", "workflows", "clean-room-action.yml")
    docs = read_repo_file("docs", "ci.md")
    assert re.search(r"uses: actions/checkout@[0-9a-f]{40}", workflow)
    assert "Do not run `@main` in a gate you trust." in docs


def test_publish_workflow_pins_external_actions():
    workflow = read_repo_file(".github", "workflows", "publish.yml")
    expected = {
        "actions/checkout": "11bd71901bbe5b1630ceea73d27597364c9af683",
        "actions/setup-python": "a26af69be951a213d495a4c3e4e4022e16d87065",
        "pypa/gh-action-pypi-publish": "dc37677b2e1c63e2034f94d8a5b11f265b73ba33",
    }
    for action, sha in expected.items():
        assert f"{action}@{sha}" in workflow
    assert not re.search(
        r"^\s+uses:\s+[^@\s]+@(?:v\d|release/)", workflow, re.MULTILINE
    )
