"""The commit stamp describes the index, even during a partial commit."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from showwork.audit import audit_file
from showwork.cli import main


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True,
                          text=True, timeout=30).stdout.strip()


def cli(root, *args):
    return main(["--root", str(root), *args])


@pytest.fixture
def repo(tmp_path, monkeypatch):
    # Exercise only this fixture's local hooks and identity.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "stamp project"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.name", "Stamp test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "config", "core.autocrlf", "false")
    (root / "app.txt").write_bytes(b"ready\n")
    return root


def commit(root, *paths):
    git(root, "add", "--", *paths)
    git(root, "commit", "-qm", "A change", "-m", "Reviewed-by: Reviewer")
    message = git(root, "log", "-1", "--format=%B")
    assert message.startswith("A change\n\nReviewed-by: Reviewer\n")
    return message.splitlines()[-1]


def finish(root, *, passed=True, flags=()):
    assert cli(root, "init", "--commit-stamp") == 0
    assert cli(root, "start", "--session", "work") == 0
    assert cli(root, "require", "--session", "work", "--id", "tests-pass",
               "--scope", "artifact", "--description", "app is ready",
               "--type", "file_contains", "--path", "app.txt",
               "--pattern", "ready" if passed else "missing") == 0
    assert cli(root, "finish", "--session", "work", *flags) == (0 if passed else 2)
    return audit_file(root / ".showwork/sessions/work.jsonl")["head"][:12]


@pytest.mark.parametrize("passed", [True, False])
def test_stamp_names_receipt_and_failed_requirement(repo, passed):
    head = finish(repo, passed=passed)
    verdict = "PASS 1/1 checks" if passed else "REFUSED 0/1 checks (tests-pass failed)"
    assert commit(repo, "app.txt", ".showwork") == f"Showwork: {verdict}, receipt {head}"


def test_stamp_is_opt_in_and_none_is_searchable(repo):
    hook = repo / ".git/hooks/commit-msg"
    assert cli(repo, "init") == 0
    prepare = repo / ".git/hooks/prepare-commit-msg"
    assert not hook.exists() and not prepare.exists()
    assert cli(repo, "init", "--commit-stamp", "--preview") == 0
    assert not hook.exists() and not prepare.exists()
    assert cli(repo, "init", "--commit-stamp") == 0
    assert commit(repo, ".") == "Showwork: none"
    assert git(repo, "log", "--grep", "Showwork: none", "--format=%s") == "A change"
    assert cli(repo, "init", "--commit-stamp", "--uninstall") == 0
    assert not hook.exists() and not prepare.exists()
    assert (repo / ".claude/settings.json").is_file()


def test_index_still_matches_after_an_unstaged_edit(repo):
    head = finish(repo)
    git(repo, "add", "app.txt")
    (repo / "app.txt").write_bytes(b"later\n")
    git(repo, "commit", "-qm", "Only the index")
    assert git(repo, "log", "-1", "--format=%B").endswith(
        f"Showwork: PASS 1/1 checks, receipt {head}")
    assert git(repo, "show", "HEAD:app.txt") == "ready"
    assert (repo / "app.txt").read_bytes() == b"later\n"


def test_unstaged_success_cannot_certify_staged_failure(repo):
    (repo / "app.txt").write_bytes(b"broken\n")
    git(repo, "add", "app.txt")
    (repo / "app.txt").write_bytes(b"ready\n")
    finish(repo)
    git(repo, "commit", "-qm", "Only the index")
    assert git(repo, "log", "-1", "--format=%B").endswith("Showwork: none")
    assert git(repo, "show", "HEAD:app.txt") == "broken"


@pytest.mark.parametrize("change", ["new", "edited", "reopened", "bad receipt"])
def test_stale_evidence_never_stamps_pass(repo, change):
    finish(repo)
    if change == "new":
        (repo / "extra").write_bytes(b"not checked")
    elif change == "edited":
        (repo / "app.txt").write_bytes(b"different\n")
    elif change == "reopened":
        assert cli(repo, "start", "--session", "work") == 0
    else:
        (repo / ".showwork/sessions/work.jsonl").write_bytes(b"bad record\n")
    assert commit(repo, ".") == "Showwork: none"


@pytest.mark.parametrize("flags", [("--status", "blocked"), ("--no-verify",), ("--checks-only",)])
def test_non_outcome_close_gets_none(repo, flags):
    finish(repo, flags=flags)
    assert commit(repo, ".") == "Showwork: none"


def test_foreign_hook_is_preserved_even_with_force(repo):
    hook = repo / ".git/hooks/commit-msg"
    hook.write_bytes(b"existing hook\n")
    assert cli(repo, "init", "--commit-stamp", "--force") == 0
    assert cli(repo, "init", "--commit-stamp", "--uninstall") == 0
    assert hook.read_bytes() == b"existing hook\n"
    assert not (repo / ".git/hooks/prepare-commit-msg").exists()


def test_stamp_failure_never_blocks_commit(repo):
    finish(repo)
    (repo / ".git/showwork-commit-stamp.json").write_bytes(b"{broken")
    assert commit(repo, ".") == "Showwork: none"


def test_new_parent_cannot_reuse_a_pass_on_an_identical_tree(repo):
    head = finish(repo)
    assert commit(repo, ".").endswith(f"receipt {head}")
    git(repo, "commit", "--allow-empty", "-qm", "No new session")
    assert git(repo, "log", "-1", "--format=%B") == "No new session\n\nShowwork: none"


def test_hook_respects_custom_hooks_path(repo):
    git(repo, "config", "core.hooksPath", "local-hooks")
    assert cli(repo, "init", "--commit-stamp") == 0
    assert not (repo / ".git/hooks/commit-msg").exists()
    assert not (repo / "local-hooks").exists()


def test_stale_staged_receipt_cannot_back_a_pass(repo):
    assert cli(repo, "start", "--session", "work") == 0
    git(repo, "add", ".showwork")
    finish(repo)
    assert commit(repo, "app.txt") == "Showwork: none"


@pytest.mark.parametrize("passed", [True, False])
def test_gated_wrapper_stamps_outcome_without_replaying_commands(repo, passed):
    assert cli(repo, "init", "--commit-stamp") == 0
    (repo / "check.py").write_text(
        "from pathlib import Path\n"
        "with Path('.git/calls').open('a') as log: log.write('called')\n"
        f"raise SystemExit({0 if passed else 1})\n")
    assert cli(repo, "start", "--session", "wrapped") == 0
    assert cli(repo, "require", "--session", "wrapped", "--id", "suite", "--scope", "behavior",
               "--description", "check runs", "--type", "command", "--command-arg", "python",
               "--command-arg", "check.py") == 0
    code = cli(repo, "run", "--session", "wrapped", "--gate", "--", sys.executable, "-c", "pass")
    assert code == (0 if passed else 2)
    head = audit_file(repo / ".showwork/sessions/wrapped.jsonl")["head"][:12]
    verdict = "PASS 1/1 checks" if passed else "REFUSED 0/1 checks (suite failed)"
    assert commit(repo, ".") == f"Showwork: {verdict}, receipt {head}"
    assert (repo / ".git/calls").read_text() == "called"


def test_receipt_may_remain_local(repo):
    (repo / ".gitignore").write_bytes(b".showwork/\n")
    head = finish(repo)
    assert commit(repo, ".") == f"Showwork: PASS 1/1 checks, receipt {head}"
    assert ".showwork" not in git(repo, "ls-tree", "--name-only", "HEAD")


def test_reused_message_keeps_other_trailers_and_replaces_the_stamp(repo):
    finish(repo)
    git(repo, "config", "trailer.another.cmd", "echo unexpected")
    git(repo, "add", ".")
    message = "A change\n\nShowwork: an example in the body\n\nSigned-off-by: A Person <a@example.invalid>"
    git(repo, "commit", "-qm", message)
    previous = git(repo, "log", "-1", "--format=%B")
    assert previous.startswith(message + "\nShowwork: PASS ")
    assert "unexpected" not in previous
    git(repo, "commit", "-q", "--allow-empty", "-C", "HEAD")
    assert git(repo, "log", "-1", "--format=%B") == message + "\nShowwork: none"
    assert git(repo, "log", "-1", "--format=%B", "HEAD^") == previous


def test_empty_message_still_aborts(repo):
    assert cli(repo, "init", "--commit-stamp") == 0
    git(repo, "add", "app.txt")
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "commit", "-m", "")
    assert not git(repo, "rev-parse", "--revs-only", "HEAD")


def test_preserves_handwritten_showwork_line(repo):
    assert cli(repo, "init", "--commit-stamp") == 0
    git(repo, "add", "app.txt")
    message = "A change\n\nShowwork: describe the local experiment"
    git(repo, "commit", "-qm", message)
    assert git(repo, "log", "-1", "--format=%B") == message + "\nShowwork: none"


def test_unavailable_interpreter_does_not_block_commit(repo, monkeypatch):
    monkeypatch.setattr(sys, "executable", str(repo / "missing interpreter"))
    assert cli(repo, "init", "--commit-stamp") == 0
    git(repo, "add", "app.txt")
    git(repo, "commit", "-qm", "Keep this message")
    assert git(repo, "log", "-1", "--format=%B") == "Keep this message"


@pytest.mark.parametrize("intent", [True, False])
@pytest.mark.parametrize("tracked", [False, True])
def test_stamp_checks_whether_an_empty_file_is_actually_committed(repo, intent, tracked):
    if tracked:
        (repo / "marker").write_bytes(b"old\n")
        git(repo, "add", "marker")
        git(repo, "commit", "-qm", "Initial marker")
        git(repo, "rm", "--cached", "marker")
    (repo / "marker").write_bytes(b"")
    git(repo, "add", "app.txt")
    git(repo, "add", "-N" if intent else "--", "marker")
    assert cli(repo, "init", "--commit-stamp") == 0
    assert cli(repo, "start", "--session", "empty") == 0
    assert cli(repo, "require", "--session", "empty", "--id", "marker", "--scope", "artifact",
               "--description", "marker exists", "--type", "file_exists", "--path", "marker") == 0
    assert cli(repo, "finish", "--session", "empty") == 0
    git(repo, "commit", "-qm", "Check the empty file")
    assert git(repo, "ls-tree", "--name-only", "HEAD", "--", "marker") == ("" if intent else "marker")
    head = audit_file(repo / ".showwork/sessions/empty.jsonl")["head"][:12]
    stamp = "none" if intent else f"PASS 1/1 checks, receipt {head}"
    assert git(repo, "log", "-1", "--format=%B").endswith(f"Showwork: {stamp}")


def test_another_python_path_can_record_a_refusal_and_uninstall(repo, monkeypatch):
    finish(repo)
    monkeypatch.setattr(sys, "executable", str(repo / "another-python"))
    assert cli(repo, "start", "--session", "later") == 0
    assert cli(repo, "require", "--session", "later", "--id", "missing", "--scope", "artifact",
               "--description", "output exists", "--type", "file_exists", "--path", "output") == 0
    assert cli(repo, "finish", "--session", "later") == 2
    head = audit_file(repo / ".showwork/sessions/later.jsonl")["head"][:12]
    assert commit(repo, "app.txt") == f"Showwork: REFUSED 0/1 checks (missing failed), receipt {head}"
    assert cli(repo, "init", "--commit-stamp", "--uninstall") == 0
    assert not (repo / ".git/hooks/commit-msg").exists()


@pytest.mark.parametrize("late_write", [False, True])
def test_overlapping_finish_cannot_mask_the_later_refusal(repo, monkeypatch, late_write):
    # Interleave two actual finishes without timing a race.
    from showwork import commit_stamp, ledger
    assert cli(repo, "init", "--commit-stamp") == 0
    for session, path in (("fast", "app.txt"), ("slow", "missing")):
        assert cli(repo, "start", "--session", session) == 0
        assert cli(repo, "require", "--session", session, "--id", "file", "--scope", "artifact",
                   "--description", "file exists", "--type", "file_exists", "--path", path) == 0
    if late_write:
        # The older PASS reaches disk after the other close has already refused.
        outcomes = []
        replace = commit_stamp._replace

        def delay(path, data):
            if path == repo / commit_stamp.CACHE and b"PASS" in data:
                outcomes.append(ledger.finish_session(repo, "slow")[0])
            replace(path, data)

        monkeypatch.setattr(commit_stamp, "_replace", delay)
        assert ledger.finish_session(repo, "fast")[0] == 0
        assert outcomes == [2]
        assert commit(repo, "app.txt") == "Showwork: none"
        return
    verify = ledger.verify_session

    def overlap(root, session, **kwargs):
        if session == "slow":
            assert ledger.finish_session(root, "fast")[0] == 0
        return verify(root, session, **kwargs)

    monkeypatch.setattr(ledger, "verify_session", overlap)
    assert ledger.finish_session(repo, "slow")[0] == 2
    head = audit_file(repo / ".showwork/sessions/slow.jsonl")["head"][:12]
    assert commit(repo, "app.txt") == f"Showwork: REFUSED 0/1 checks (file failed), receipt {head}"


@pytest.mark.parametrize("checkout", [("-b", "different"), ("--detach",)])
def test_receipt_is_bound_to_the_branch_even_with_the_same_parent(repo, checkout):
    git(repo, "add", "app.txt")
    git(repo, "commit", "-qm", "base")
    git(repo, "checkout", "-qb", "original")
    assert cli(repo, "init", "--commit-stamp") == 0
    assert cli(repo, "start", "--session", "here") == 0
    assert cli(repo, "require", "--session", "here", "--id", "branch", "--scope", "artifact",
               "--description", "on original", "--type", "git_state", "--branch", "original") == 0
    assert cli(repo, "finish", "--session", "here") == 0
    git(repo, "checkout", "-q", *checkout)
    git(repo, "commit", "--allow-empty", "-qm", "Another checkout")
    assert git(repo, "log", "-1", "--format=%B").endswith("Showwork: none")


@pytest.mark.parametrize("configured", [True, False])
def test_untouched_template_still_aborts_and_edited_template_is_stamped(repo, monkeypatch, configured):
    template = ".git/template"
    (repo / template).write_bytes(b"Replace this message\n")
    args = () if configured else ("-t", template)
    if configured:
        git(repo, "config", "commit.template", template)
    monkeypatch.setenv("GIT_EDITOR", ":")
    git(repo, "add", "app.txt")
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "commit", "-q", *args)
    assert cli(repo, "init", "--commit-stamp") == 0
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "commit", "-q", *args)
    assert not git(repo, "rev-parse", "--revs-only", "HEAD")
    monkeypatch.setenv("GIT_EDITOR", "printf 'Edited message\\n' >")
    git(repo, "commit", "-q", *args)
    assert git(repo, "log", "-1", "--format=%B") == "Edited message\n\nShowwork: none"


@pytest.mark.parametrize("message", ["#211 implement verification\n\nDetails", "Implement verification\n\n#211"])
def test_message_argument_keeps_hash_lines_before_the_stamp(repo, message):
    assert cli(repo, "init", "--commit-stamp") == 0
    git(repo, "add", "app.txt")
    git(repo, "commit", "-qm", message)
    assert git(repo, "log", "-1", "--format=%B") == message + "\n\nShowwork: none"


def test_existing_prepare_hook_is_preserved_and_installation_skips_both_hooks(repo):
    prepare = repo / ".git/hooks/prepare-commit-msg"
    prepare.write_bytes(b"other hook\n")
    assert cli(repo, "init", "--commit-stamp", "--force") == 0
    assert not (repo / ".git/hooks/commit-msg").exists()
    assert cli(repo, "init", "--commit-stamp", "--uninstall") == 0
    assert prepare.read_bytes() == b"other hook\n"


def test_partial_install_preserves_a_racing_foreign_hook(repo, monkeypatch):
    # A user installs their own second hook after the initial existence check.
    prepare = repo / ".git/hooks/prepare-commit-msg"
    final = repo / ".git/hooks/commit-msg"
    path_type = type(final)
    original = path_type.open

    def race(path, mode="r", *args, **kwargs):
        if path == final and mode == "xb":
            final.write_bytes(b"other hook\n")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(path_type, "open", race)
    assert cli(repo, "init", "--commit-stamp") == 0
    assert not prepare.exists()
    assert not (repo / ".git/showwork-commit-stamp.owner").exists()
    assert final.read_bytes() == b"other hook\n"


def test_unavailable_prepare_phase_leaves_template_and_edited_hook_alone(repo, monkeypatch):
    finish(repo)
    prepare = repo / ".git/hooks/prepare-commit-msg"
    prepare.write_bytes(b"#!/bin/sh\nexit 0\n")
    (repo / ".git/template").write_bytes(b"Draft only\n")
    monkeypatch.setenv("GIT_EDITOR", ":")
    git(repo, "add", "app.txt")
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "commit", "-qt", ".git/template")
    git(repo, "commit", "-qm", "Manual message")
    assert git(repo, "log", "-1", "--format=%B") == "Manual message"
    assert cli(repo, "init", "--commit-stamp", "--uninstall") == 0
    assert prepare.read_bytes() == b"#!/bin/sh\nexit 0\n"


def test_hash_only_message_is_left_to_git_when_cleanup_is_ambiguous(repo):
    # The hooks cannot tell whether -m was paired with --cleanup=strip.
    assert cli(repo, "init", "--commit-stamp") == 0
    git(repo, "add", "app.txt")
    git(repo, "commit", "-qm", "#211 implement verification")
    assert git(repo, "log", "-1", "--format=%B") == "#211 implement verification"


@pytest.mark.parametrize("args", [
    ("--cleanup=strip", "-m", "#211"), ("-e", "-m", "#211"), ("-e", "-m", ""), ("-m", "#211"),
])
def test_stamp_cannot_turn_a_cleaned_empty_message_into_a_commit(repo, monkeypatch, args):
    if args == ("-m", "#211"):
        git(repo, "config", "commit.cleanup", "strip")
    monkeypatch.setenv("GIT_EDITOR", ":")
    git(repo, "add", "app.txt")
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "commit", "-q", *args)
    assert cli(repo, "init", "--commit-stamp") == 0
    with pytest.raises(subprocess.CalledProcessError):
        git(repo, "commit", "-q", *args)
    assert not git(repo, "rev-parse", "--revs-only", "HEAD")


def test_verbose_editor_keeps_the_stamp_before_the_cut_line(repo, monkeypatch):
    assert cli(repo, "init", "--commit-stamp") == 0
    monkeypatch.setenv("GIT_EDITOR", ":")
    git(repo, "add", "app.txt")
    git(repo, "commit", "-qve", "-m", "Entered message")
    assert git(repo, "log", "-1", "--format=%B") == "Entered message\n\nShowwork: none"


@pytest.mark.parametrize(("args", "trailer"), [
    (("-c", "HEAD"), "Reviewed-by: Reviewer"),
    (("-s", "-e", "-m", "A change"), "Signed-off-by: Stamp test <test@example.invalid>"),
    (("-e", "-m", "A change", "-m", "Co-authored-by: Co <co@example.invalid>"),
     "Co-authored-by: Co <co@example.invalid>"),
])
def test_editor_keeps_existing_trailers_on_first_stamp(repo, monkeypatch, args, trailer):
    git(repo, "commit", "--allow-empty", "-qm", "A change", "-m", "Reviewed-by: Reviewer")
    assert cli(repo, "init", "--commit-stamp") == 0
    monkeypatch.setenv("GIT_EDITOR", ":")
    git(repo, "add", "app.txt")
    git(repo, "commit", "-q", *args)
    assert git(repo, "log", "-1", "--format=%B") == f"A change\n\n{trailer}\nShowwork: none"


@pytest.mark.parametrize("args", [("-c", "HEAD"), ("--amend",), ("-v", "--amend")])
def test_editor_copy_replaces_a_stale_pass_and_keeps_other_trailers(repo, monkeypatch, args):
    finish(repo)
    assert commit(repo, ".").startswith("Showwork: PASS ")
    (repo / "app.txt").write_bytes(b"broken\n")
    git(repo, "add", "app.txt")
    git(repo, "config", "core.commentChar", ";")
    monkeypatch.setenv("GIT_EDITOR", ":")
    git(repo, "commit", "-q", *args)
    assert git(repo, "log", "-1", "--format=%B") == (
        "A change\n\nReviewed-by: Reviewer\nShowwork: none")


def test_reusing_unverified_message_does_not_pollute_none_query(repo, monkeypatch):
    assert cli(repo, "init", "--commit-stamp") == 0
    assert commit(repo, ".") == "Showwork: none"
    (repo / "app.txt").write_bytes(b"ready now\n")
    head = finish(repo)
    git(repo, "add", ".")
    monkeypatch.setenv("GIT_EDITOR", ":")
    git(repo, "commit", "-qc", "HEAD")
    assert git(repo, "log", "-1", "--format=%B") == (
        f"A change\n\nReviewed-by: Reviewer\nShowwork: PASS 1/1 checks, receipt {head}")
    assert git(repo, "log", "--format=%H", "--grep=Showwork: none") == git(repo, "rev-parse", "HEAD^")


@pytest.mark.parametrize("failure, code", [("missing", 127), ("timeout", 2), ("keep", 1)])
def test_failed_gated_run_cannot_reuse_a_pass_from_another_session(repo, monkeypatch, failure, code):
    (repo / ".gitignore").write_bytes(b".showwork/\n")
    finish(repo)
    args = ["run", "--gate", "--session", "later"]
    if failure == "missing":
        args += ["--", "./no-such-command"]
    elif failure == "timeout":
        args += ["--max-seconds", "0.1", "--", sys.executable, "-c", "import time; time.sleep(2)"]
    else:
        monkeypatch.setattr("showwork.cli._keep_lines", lambda *a: ("error", "filter unavailable"))
        args += ["--keep", "ready", "--", sys.executable, "-c", "print('ready')"]
    assert cli(repo, *args) == code
    assert commit(repo, ".") == "Showwork: none"


def test_observation_only_run_does_not_replace_gated_result(repo):
    (repo / ".gitignore").write_bytes(b".showwork/\n")
    head = finish(repo)
    assert cli(repo, "run", "--session", "observe", "--", sys.executable, "-c", "pass") == 0
    assert commit(repo, ".") == f"Showwork: PASS 1/1 checks, receipt {head}"
