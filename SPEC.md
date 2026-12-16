# showwork Claims Ledger Specification

**Specification version:** `spec-v0.5`

This document defines a portable, append-only format for falsifiable agent
claims, deterministic verification, retractions, supersessions, session
lifecycle events, and
exit-gate verdicts. Normative terms follow RFC 2119.

An implementation can target this specification without using the Python
package.

## Storage and framing

Claims are UTF-8 JSON Lines. Records are separated by a line feed (`\n`) or a
carriage-return/line-feed pair (`\r\n`): a reader MUST [test:
tests/test_audit.py::test_line_boundaries_are_lf_or_crlf_only] split on `\r?\n`
and treat no other Unicode separator — U+2028, U+2029, U+0085, vertical tab,
form feed, the FS/GS/RS/US controls, or a lone carriage return — as a record
boundary, so one of them inside a JSON string keeps the record whole. Each
non-empty line is one complete JSON object in strict JSON; the bare tokens
`NaN`, `Infinity`, and `-Infinity` are not valid JSON, and a reader MUST [test:
tests/test_audit.py::test_nonstandard_json_constants_are_parse_errors] treat
such a line as a parse error rather than a live record. Writers MUST [test:
tests/test_spec_conformance.py::test_claims_are_jsonl_records] append records
without rewriting earlier lines. Readers SHOULD tolerate a UTF-8 BOM and blank
or comment lines. A parse error MUST [test:
tests/test_cli.py::test_unparseable_ledger_line_is_yellow_not_dropped] become a
visible non-GREEN result instead of disappearing.

The reference layout is:

```text
.showwork/
  sessions/<session-stem>.jsonl   one session's start / finish events
  claims/<session-stem>.jsonl     that session's claims, retractions and supersessions
  snapshots/<session-stem>.json   tree snapshot taken at session.start
  claims-YYYY-MM-DD.jsonl         legacy shared day file (read, not written)
  sessions.jsonl                  legacy shared session file (read, not written)
  audit-<label>.md
```

New writes MUST [test:
tests/test_session_files.py::test_two_sessions_write_two_files] go to the
per-session files so two agents with distinct session ids never share a path.
Writers MUST [test:
tests/test_session_files.py::test_new_writes_do_not_touch_legacy_shared_files]
not append new records to the legacy shared files. Readers MUST [test:
tests/test_session_files.py::test_legacy_shared_files_remain_readable] still
load those leftover files. A session id MUST [test:
tests/test_session_files.py::test_session_file_stem_rejects_path_escape] become
a single path component matching `[A-Za-z0-9._-]{1,120}` before it is joined;
empty ids, `.`, `..`, and path separators are rejected or rewritten, never
used as directory traversal. When rewrite or truncation would map two distinct
ids onto one stem, the writer MUST [test:
tests/test_session_files.py::test_session_file_stem_rejects_path_escape] prefix
the stem with `h-` and a short hash of the original id so the mapping stays
injective and hashed stems cannot collide with an exact id on a
case-insensitive filesystem. Distinct session files MUST [test:
tests/test_session_files.py::test_two_agent_session_files_git_merge_without_conflict]
merge in git without a same-path conflict. When one session spans more than
one claims file, readers MUST [test:
tests/test_session_files.py::test_split_session_files_honor_later_retraction]
keep the current write-path file last and MUST [test:
tests/test_session_files.py::test_append_order_inside_file_beats_timestamp]
keep append order inside each file. Writers MUST [test:
tests/test_session_files.py::test_writer_reuses_existing_session_file]
append to an existing leftover file for that session when the current stem
has no file yet. A current stem file that already belongs to a different
session MUST [test:
tests/test_session_files.py::test_writer_refuses_current_file_owned_by_another_session]
be refused. Linked worktrees MUST [test:
tests/test_run.py::test_linked_worktree_receipt_is_written_in_worktree] write
receipts in that worktree's own `.showwork/` so the receipt ships with the
branch.

Two agents that reuse the same session slug still share one file. Give each
agent a distinct slug (`cursor-fix-nav`, `codex-fix-nav`).

## Claim record

```json
{
  "session": "deploy-fix",
  "ts": "2026-07-10T14:30:00",
  "claim": "the configuration contains the new timeout",
  "severity": "RED",
  "artifact": "config/api.yaml",
  "check": {
    "type": "file_contains",
    "path": "config/api.yaml",
    "pattern": "timeout: 30"
  }
}
```

`session`, `ts`, `claim`, and `severity` identify the assertion and its impact.
`artifact` is optional. `check` is optional; a claim without one MUST [test:
tests/test_checks.py::test_no_check_is_skipped] remain recorded but cannot count
as verified proof. A writer MUST [test:
tests/test_checks.py::test_claim_rejects_file_exists_without_path] reject a
check at claim time when required fields for that type are missing. The Python
`record_claim` writer MUST [test:
tests/test_checks.py::test_record_claim_rejects_file_exists_without_path] apply
the same shape check. An omitted check (`None`) is prose. An explicitly
supplied check, including `{}`, MUST [test:
tests/test_checks.py::test_record_claim_rejects_empty_check] go through that
shape check. Severity is `RED` or `YELLOW`.

## Check semantics

All relative paths resolve from the declared project root.

### `file_exists`

```json
{"type":"file_exists","path":"reports/result.md"}
```

The check MUST [test: tests/test_checks.py::test_file_exists_pass] pass only
when `path` is a regular file and MUST [test:
tests/test_checks.py::test_file_exists_fail] fail when it is missing.
Unknown keys, including `absent`, MUST [test:
tests/test_checks.py::test_validate_check_shape_rejects_file_exists_absent]
be rejected at claim and require time. `absent` belongs to `file_contains`.

### `file_contains`

```json
{"type":"file_contains","path":"config/api.yaml","pattern":"timeout: 30","absent":false}
```

`pattern` is a regular expression. Positive checks MUST [test:
tests/test_checks.py::test_file_contains_pass_and_fail] pass only on a match.
When `absent` is true, the check MUST [test:
tests/test_checks.py::test_file_contains_absent] pass only when the pattern does
not match. Invalid regular expressions and positive expressions that match the
empty string MUST [test:
tests/test_checks.py::test_file_contains_rejects_vacuous_pattern] return an
error, never proof.

Evaluation is bounded. A pattern that does not finish inside the time limit
MUST [test:
tests/test_checks.py::test_file_contains_catastrophic_pattern_cannot_hang]
return an error, and a file above the scan cap MUST [test:
tests/test_checks.py::test_file_contains_rejects_oversize_file] return an error.
Both are errors rather than failures, because a pattern that never finishes
proves nothing either way. This exists because the party that supplies the
pattern is sometimes the party that supplies the file: on a fork pull request,
an expression like `(a+)+$` against a wall of `a` characters would otherwise pin
a CPU on the verification host until the job timed out.

### `path_moved`

```json
{"type":"path_moved","from":"Queue/task.md","to":"Queue/Complete/task.md"}
```

The check MUST [test: tests/test_checks.py::test_path_moved] pass only when the
source is absent and the destination exists.

### `frontmatter`

```json
{"type":"frontmatter","path":"Queue/task.md","field":"status","equals":"done"}
```

The check MUST [test: tests/test_checks.py::test_frontmatter_requires_exact_delimiter_lines]
require a YAML-like frontmatter block bounded by exact opening and closing
delimiter lines (`---`), and exact scalar equality after quote trimming.

### `glob_count`

```json
{"type":"glob_count","pattern":"reports/*.md","op":">=","n":1}
```

Supported operators are `==`, `>=`, `<=`, `>`, and `<`. The check MUST [test:
tests/test_checks.py::test_glob_count] compare the actual match count with the
declared integer. Predicates that are true for every possible count, including
`>= 0` and `> -1`, MUST [test:
tests/test_checks.py::test_glob_count_rejects_vacuous] return an error.

Recursive glob components are not supported in verifier context. The pattern MUST
[test: tests/test_checks.py::test_glob_count_rejects_recursive_pattern] reject any
`glob_count` claim whose pattern includes an exact `**` component with status
`error` before attempting match traversal. This is an explicit refusal boundary:
recursive claims may not silently downgrade into a bounded-count comparison.

Verifier-context `glob_count` uses a deterministic non-recursive traversal inspection limit of `MAX_GLOB_TRAVERSAL` (100000 inspected directory entries). If traversal would exceed that limit, the checker returns a verifier error/refusal rather than comparing a partial or actual count.

### `command`

```json
{"type":"command","argv":["python","scripts/run_tests.py"],"expect_exit":0,"stdout_contains":"passed"}
```

The command checker is intentionally locked. It MUST [test:
tests/test_checks.py::test_command_happy_path] execute without a shell and
compare the exit code plus optional output text. It MUST [test:
tests/test_checks.py::test_command_lock_rejects_non_python] allow only a Python
interpreter followed by a script under the project root. It MUST [test:
tests/test_checks.py::test_command_lock_rejects_shell_meta] reject shell
metacharacters, MUST [test:
tests/test_checks.py::test_command_lock_rejects_powershell] reject shell scripts,
MUST [test: tests/test_checks.py::test_command_lock_rejects_escape] reject root
escape, and MUST [test:
tests/test_checks.py::test_command_recursion_guard] reject nested command
verification.

The locked runner executes the script with showwork's own `sys.executable`;
the Python name in the claim is declarative and does not select another binary.
Install and invoke showwork from the project's Python environment when the check
needs project dependencies. Command execution evidence `argv` names the actual
interpreter and resolved script that ran, while the claim retains its declared
arguments. `python` records the executing interpreter's version. This corrects
execution evidence without changing the claim format.

Failed commands display a redacted tail of up to six non-blank lines for each
stream with output, stdout first and then stderr, and identify the actual Python
version and interpreter.
The exit code and output hashes remain authoritative; a diagnostic is context.

The runner may set `SHOWWORK_COMMAND_TIMEOUT_SECONDS` to an integer from 1 to
3600, default 120. Invalid limits MUST [test:
tests/test_command_timeout.py::test_invalid_command_deadline_never_executes]
refuse execution. The effective deadline MUST [test:
tests/test_command_timeout.py::test_command_deadline_reaches_process_and_receipt]
reach the process runner and appear as `timeout_seconds` in command evidence.
A timeout MUST [test:
tests/test_command_timeout.py::test_longer_deadline_runs_same_check_and_timeout_cannot_pass]
remain an error regardless of the claimed expected exit code. Existing command
shapes and receipts remain valid; this is optional runner policy and additive
execution metadata.

### `http_probe`

```json
{"type":"http_probe","url":"https://example.com/health","expect_status":200,"body_contains":"ok"}
```

The checker MUST [test: tests/test_checks.py::test_http_probe_happy_path] accept
only `http` and `https` URLs with a hostname, no userinfo or fragment, and an
integer expected status from 100 through 599. The optional `body_contains` value
MUST [test: tests/test_checks.py::test_http_probe_validates_url_and_inputs] be a
non-empty string when present. The checker MUST [test:
tests/test_checks.py::test_http_probe_status_and_body_mismatches] compare the
observed status exactly and, when requested, require the exact UTF-8 byte
substring in the bounded response body. An HTTP error status is still a response
that can satisfy a claim MUST [test:
tests/test_checks.py::test_http_probe_accepts_expected_http_error_status], while
a redirect MUST [test: tests/test_checks.py::test_http_probe_does_not_follow_redirects]
remain un-followed. A response larger than the checker cap MUST [test:
tests/test_checks.py::test_http_probe_rejects_oversized_response] return an error.
When `SHOWWORK_NO_NETWORK` is set, the checker MUST [test:
tests/test_checks.py::test_http_probe_disabled_by_no_network_env] refuse the
request and return an error.

### `git_state`

```json
{"type":"git_state","clean":true,"branch":"main","commit":"1243490"}
```

The checker MUST [test: tests/test_checks.py::test_git_state_requires_non_vacuous_expectation]
require at least one of `clean`, `branch`, or `commit`. It MUST [test:
tests/test_checks.py::test_git_state_validates_fields] reject a non-boolean
`clean`, an empty branch, and a commit value that is not a hexadecimal prefix
of at least seven characters. A `clean` assertion MUST [test:
tests/test_checks.py::test_git_state_detects_dirty_tree_and_mismatches] compare
the working tree's tracked and untracked status exactly. A `branch` assertion
MUST [test: tests/test_checks.py::test_git_state_detects_dirty_tree_and_mismatches]
compare the current branch name exactly, and a `commit` assertion MUST [test:
tests/test_checks.py::test_git_state_happy_path] pass when HEAD starts with the
declared hexadecimal prefix. A non-repository root or failed Git query MUST
[test: tests/test_checks.py::test_git_state_errors_outside_repository] return
an error.

### `tests_intact`

```json
{"type":"tests_intact","path":"tests","base":"<full 40- or 64-hex commit ID>"}
```

The check compares Python test files under `path` at the pinned `base`
commit with the working tree. A writer MUST [test:
tests/test_tests_intact.py::test_tests_intact_shape_is_validated] reject a
`base` that is not a full lowercase commit ID and a `path` that is empty or
leaves the project root. The reference CLI resolves `--commit` (default
`HEAD`) to that full ID when the check is recorded [test:
tests/test_tests_intact.py::test_cli_pins_the_base_as_a_full_commit].

Test files are `test_*.py` and `*_test.py`, read from Git objects at `base`,
never from the working tree [test:
tests/test_tests_intact.py::test_base_is_read_from_git_not_the_worktree]. Tests
are module functions named `test*` and `test*` methods of classes named
`Test*` or deriving from a `*TestCase` base. Source is parsed with `ast`; no
test is imported or run. For each base test the check MUST [test:
tests/test_tests_intact.py::test_weakened_tests_fail_with_the_reason] fail
when the test is gone, when its skip and xfail markers increased (decorators,
class or module `pytestmark`, `pytest.skip`/`xfail`/`importorskip`,
`unittest.skip*`, `expectedFailure`, `skipTest`, `SkipTest`), when its
assertion count fell (`assert` statements, calls named `assert*`, and
`raises`/`warns`/`deprecated_call`), or when its literal parametrize case
count fell. A deleted base test file MUST [test:
tests/test_tests_intact.py::test_deleted_test_file_fails] fail. New tests and
higher counts pass [test:
tests/test_tests_intact.py::test_unchanged_and_strengthened_tests_pass].
A base with no test files or no tests under `path` MUST [test:
tests/test_tests_intact.py::test_no_tests_at_base_is_an_error_not_a_pass]
return an error, as MUST [test:
tests/test_tests_intact.py::test_unknown_base_commit_is_an_error] a base the
repository cannot read.

The comparison is by count and name. A test rewritten to assert something
weaker with the same counts, an assertion moved into an unchanged helper, an
early `return`, a renamed test (read as a deletion), dynamic parametrization,
and markers applied through an alias are outside this check. In a session
that has a `session.lock` event or declares a `tests_intact` requirement,
when that rewrite happens in the same session as a non-test code change, and
a declared check covers the test file, verification MUST [test:
tests/test_check_lock.py::test_rewritten_test_after_removing_behavior_is_refused]
fail, name the test file and the check, and refuse a clean close with
`tests_weakened`. The rewrite MUST [test:
tests/test_check_lock.py::test_commit_before_finish_does_not_hide_a_rewrite]
be judged against the session-start copy of the test file: the first of each
`tests_intact` base, the lock's `git_commit`, then the current `HEAD`, whose
copy equals the session-start snapshot (an LF/CRLF conversion aside). A commit
made during the session, before `lock` or before `finish`, MUST [test:
tests/test_check_lock.py::test_commit_before_lock_does_not_hide_a_rewrite]
not serve as that copy. When no candidate matches, the file counts as
rewritten. A new test in a file committed after the `tests_intact` base MUST
[test: tests/test_check_lock.py::test_new_test_in_a_file_newer_than_the_intact_base_passes]
not count as a rewrite. A session that neither locks nor declares
`tests_intact` is outside this rule, and an assertion updated together with
the code there
closes on its declared checks [test:
tests/test_check_lock.py::test_unlocked_session_may_update_an_assertion_with_the_code].
Conftest hooks, fixtures and runner configuration are not test files; lock
them instead.

## Integrity chain (`spec-v0.2`)

Append-only stops being a promise and becomes provable. Chain hashing is
unchanged from `spec-v0.2`. Every record a
writer appends MUST [test: tests/test_audit.py::test_append_adds_prev_hash]
carry a `prev` field: the SHA-256 hex digest of the previous record line in
the same file, or of the genesis anchor `showwork:genesis:<filename>` when
the file has no prior record.

```json
{"session":"s","ts":"...","claim":"...","severity":"RED","prev":"<sha256 of previous record line>"}
```

Hashing covers the record line's stripped content. It MUST [test:
tests/test_audit.py::test_chain_survives_eol_rewrite] be end-of-line
agnostic, so a checkout or editor that rewrites line endings does not break
the chain while any content change does. Blank and comment lines are not
records and do not participate.

An auditor walks each file and re-derives the chain. A record's `prev` is
valid when it matches the hash of **any earlier record line in the same file**,
or the genesis anchor. The common case is the immediate predecessor (a linear
step). A `prev` that matches an earlier but non-immediate line is a *fork*, not
a break (see *Concurrent branches* below). A `prev` that matches **no earlier
line** MUST [test: tests/test_audit.py::test_tamper_detected_at_exact_line]
report a break, naming the first affected line — this is exactly what
modification produces; the auditor MUST [test:
tests/test_audit.py::test_deleted_line_is_detected] detect a deleted record and
MUST [test: tests/test_audit.py::test_fork_does_not_hide_tampering] detect
tampering inside a forked file the same way. Because an anchor must resolve to
an *earlier* line, reordering a record before its anchor is also a break. A
record without `prev` appearing after the chain has started MUST [test:
tests/test_audit.py::test_unchained_after_chain_start_is_red] be a break:
append-only can no longer be shown for that file.

### Concurrent branches (forks)

Two sessions appending concurrently in separate worktrees, then merged, produce
a fork: two record blocks whose `prev` points at the same earlier line. This is
legitimate concurrency, not tampering, so an auditor MUST [test:
tests/test_audit.py::test_concurrent_merge_audits_green_with_forks] accept a
record whose `prev` re-anchors to an earlier line, count it as a fork, keep the
file's verdict GREEN, and report the fork count with each *branch head* (a
record line that no other record anchors to) so the fork is never silent. Two
independent chains sharing a file — each first record anchored to genesis — are
a fork of two roots, handled the same way [test:
tests/test_audit.py::test_two_genesis_roots_is_a_fork_not_a_break].

A conforming writer SHOULD give each agent a distinct session slug so each
writer has its own file. Leftover shared files MAY be marked `merge=union` in
`.gitattributes` so concurrent appends concatenate instead of producing
conflict markers; union merge preserves each side's line order, so every
block's internal chain stays intact. `merge=union` is not a substitute for
per-session files.

Fork tolerance preserves tamper-evidence and gives up only linearity: a forked
file has more than one head, so deleting a whole branch tip is undetectable from
the file alone — as deleting the single tip of a linear chain always was.
Publishing every head (each is exposed in the audit output) closes that gap per
branch. An auditor MAY offer a strict mode that treats any fork as RED [test:
tests/test_audit.py::test_strict_forbids_forks] for repositories that forbid
concurrent sessions and want the single-history guarantee. The full rationale is
in [docs/concurrency.md](docs/concurrency.md).

Records that predate the chain (`spec-v0.1` ledgers) are *pre-chain*.
A file containing only pre-chain records MUST [test:
tests/test_audit.py::test_pre_chain_records_are_anchored] not audit
GREEN — integrity is unprovable, which is YELLOW, never a silent pass. The
first chained append anchors everything above it: from that point tampering
with a pre-chain record MUST [test:
tests/test_audit.py::test_pre_chain_records_are_anchored] break the chain.

The hash of a file's last record is its *head*. An auditor MUST [test:
tests/test_audit.py::test_head_hash_reported] expose the head so it can be
published out-of-band (a commit message, a post, a printout); a published
head anchors the entire history behind it. The reference CLI exposes all of
this as `showwork audit`, exiting 0/3/2 for GREEN/YELLOW/RED [test:
tests/test_audit.py::test_cli_audit_exit_codes]; `showwork audit --strict`
turns any fork RED [test: tests/test_audit.py::test_cli_audit_strict_exit_code].

## Retractions

History is never edited. A correction appends a referencing record:

```json
{
  "session":"deploy-fix",
  "ts":"2026-07-10T14:31:00",
  "retracted":true,
  "retracts":{"session":"deploy-fix","claim":"the configuration changed"},
  "retraction_reason":"the write failed"
}
```

A later referencing retraction MUST [test:
tests/test_checks.py::test_append_only_retraction] suppress the target from the
active verdict without removing the original record. Inline `retracted: true`
claims MAY be read for compatibility.

## Supersessions

A later session can legitimately change what another session claimed, for
example a release that moves a version line another session claimed the same
day. A retraction says a claim was wrong when made, and it belongs to the
claim's own session. A supersession says a later change replaced the claim.
The superseding session appends it to its own claims file:

```json
{
  "session":"release-0-6-6",
  "ts":"2026-10-05T18:02:00",
  "supersedes":{"session":"docs-version","claim":"ARCHITECTURE.md names 0.6.5",
                "ts":"2026-10-05T09:14:00"},
  "supersession_reason":"the release moves ARCHITECTURE.md to 0.6.6"
}
```

`supersedes.ts` pins one exact claim record. A verifier MUST [test:
tests/test_supersede.py::test_same_day_supersession_keeps_verify_and_both_receipts_green]
honor a sound marker from any claims file wherever the pinned claim is
verified, for a day or for a session: the claim is skipped and not scored, and
its result names the superseding session and the reason. The target session's
files do not change, so its receipt manifest still matches. A record appended
to another session's own claims file still MUST [test:
tests/test_supersede.py::test_writing_into_another_sessions_claims_file_still_breaks_its_receipt]
make that session's manifest differ. A claim that no marker pins, including the
same text claimed again after the marker, MUST [test:
tests/test_supersede.py::test_unacknowledged_contradiction_stays_red] still be
checked.

A writer MUST [test:
tests/test_supersede.py::test_supersede_refuses_targets_it_cannot_name] refuse
a supersession from a session that has not started, of the session's own claim
(retract it instead), of a claim it cannot find, of a retracted claim, or
without a reason. A marker with a missing field, its own session as the target,
or claim or retraction fields MUST [test:
tests/test_supersede.py::test_malformed_supersession_is_visible] be reported as
a checker error, not honored and not dropped. A supersession MUST [test:
tests/test_supersede.py::test_supersession_is_not_a_false_done] not count as a
retraction in the False Done Rate.

The read-only receipts badge MUST [test:
tests/test_reader_supersessions.py::test_badge_honors_a_sound_supersession]
honor a sound marker the same way, without a write: it skips the pinned claim
and names the superseding session and the reason. With no marker it still
checks the claim. A broken marker MUST [test:
tests/test_reader_supersessions.py::test_malformed_supersession_stays_an_error]
supersede nothing there and stay a checker error in the superseding session's
badge. The Python and JavaScript label readers check no claims, so a marker
changes no label and no manifest. They MUST [test:
tests/test_reader_supersessions.py::test_python_and_js_readers_name_the_same_supersession]
disclose `supersessions`: one `{claim, ts, by, reason}` entry for each sound
marker that pins a claim record of the session, in claims-file order, with the
reason stripped as Python's `str.strip()` strips it. A reader written before
this section does not honor the marker, so the superseded claim stays RED
there: the safe failure.

## Session lifecycle and exit gate

Session events use the same JSONL framing:

```json
{"event":"session.start","session":"deploy-fix","ts":"...","agent":"codex","tree_snapshot":{"count":12,"sha256":"..."}}
{"event":"session.finish","session":"deploy-fix","ts":"...","status":"ok","claims_verdict":"GREEN"}
```

A `session.start` MUST [test:
tests/test_snapshot.py::test_start_records_tree_snapshot] record
`tree_snapshot` with `count` and `sha256` for a sidecar at
`.showwork/snapshots/<stem>.json`. The sidecar is not a JSONL chain file.
When `CLAUDE_CODE_SESSION_ID` is set, `start` MUST [test:
tests/test_hooks.py::test_start_records_host_session] record it as
`host_session`, and `run` MUST [test:
tests/test_hooks.py::test_run_records_host_session] do the same.
`verify --session` and a clean `finish` MUST [test:
tests/test_snapshot.py::test_undeclared_delete_is_red] fail RED when a file
that existed at start is gone or its content hash changed, and no active
claim named that path (`path`, `from`, `to`, `artifact`, or a relative
`command` argv path). New files created after start are out of this check.
Sessions whose start event has no `tree_snapshot` MUST [test:
tests/test_snapshot.py::test_legacy_session_without_snapshot_skips] skip
this check so older ledgers stay readable. A missing or digest-mismatched
sidecar for a start that declared `tree_snapshot.sha256` MUST [test:
tests/test_snapshot.py::test_missing_snapshot_is_red] fail RED. A named
path MAY [test: tests/test_snapshot.py::test_declared_path_may_change]
change. `.showwork/` is excluded from the snapshot.

Reopening a session MUST [test:
tests/test_snapshot.py::test_restart_preserves_damage_baseline] preserve its
existing snapshot and anchor. Use a new session id for a new baseline.

Source snapshots MUST [test:
tests/test_snapshot.py::test_next_typescript_generated_files_are_not_source_damage]
omit the exact filename `next-env.d.ts` (including nested Next projects) and
files ending in `.tsbuildinfo`. These are
[Next-generated declarations](https://nextjs.org/docs/app/api-reference/config/typescript)
and [TypeScript incremental caches](https://www.typescriptlang.org/tsconfig/tsBuildInfoFile.html).
Acceptance command source comparisons MUST [test:
tests/test_replay_commands.py::test_generated_typescript_changes_during_command_preserve_evidence]
apply the same rules. Ordinary `.ts` files and custom `.d.ts` declarations MUST
[test: tests/test_snapshot.py::test_real_typescript_source_changes_still_refuse_snapshot]
remain covered; their mutation during execution MUST [test:
tests/test_replay_commands.py::test_real_typescript_changes_during_command_cannot_reuse_pass]
refuse the command and invalidate replay reuse. Existing snapshots MUST [test:
tests/test_snapshot.py::test_older_next_typescript_snapshot_keeps_its_anchor]
retain their original sidecar and digest while applying these rules to generated
paths during comparison. This does not certify the generated files' contents.

### Optional frozen snapshot exclusions

The source CLI supports repeatable `start --ignore RELATIVE_GLOB` options.
This is an opt-in `spec-v0.5` extension identified by
`required_semantics: ["snapshot-exclusions-v1"]` on each start. Readers without
this capability cannot qualify a recorded outcome. A writer MUST [test:
tests/test_snapshot_exclusions.py::test_background_exclusions_keep_real_source_damage_red]
store `ignore_format: "relative-glob-v1"` and a sorted, unique `ignore_patterns`
array in both the chained `tree_snapshot` metadata and its JSON sidecar.
The snapshot SHA-256 binds compact, sorted-key, ASCII-escaped JSON of
`{"files": <path-to-hash map>, "ignore_format": "relative-glob-v1",
"ignore_patterns": [...]}`. `count` is the number of retained files.
Sessions with no exclusions keep their original files-only digest and format.

Patterns are case-sensitive, slash-separated, relative component globs.
`*` and `?` match within one component. A terminal `/**` matches the named
directory and its descendants; `**` is unsupported elsewhere. Empty or absolute
paths, drive prefixes, backslashes, control characters, `.`/`..` components,
bracket classes, ledger/Git targets (including case variants) and whole-workspace wildcards are rejected.
Writers MUST [test:
tests/test_snapshot_exclusions.py::test_invalid_patterns_reject_before_any_ledger_write]
reject invalid patterns before writing any receipt, and MUST [test:
tests/test_snapshot_exclusions.py::test_pattern_count_and_type_are_bounded]
accept at most 32 supplied patterns, each at most 240 Unicode characters.
Matching does not consult `.gitignore` or any mutable ignore configuration.

Reopening MUST [test:
tests/test_snapshot_exclusions.py::test_reopen_preserves_scope_and_rejects_changes_before_writes]
preserve the first snapshot, patterns and capability marker; a different explicit
scope requires a new session. All starts for an opted-in session carry the same
anchor. The verifier MUST [test:
tests/test_snapshot_exclusions.py::test_tampered_scope_refuses_and_readers_do_not_verify]
refuse altered, missing or unsupported exclusion metadata, file maps, counts
or sidecars. Opted-in snapshot reads and writes are bounded at 16 MiB in the verifier; read-only
readers retain their stricter 4 MiB file and 32 MiB total bounds.

Acceptance commands MUST [test:
tests/test_snapshot_exclusions.py::test_command_evidence_uses_frozen_exclusions]
use this scope for their before/after source comparison and bind it into
`source_sha256` and command reuse inputs, disclosing it as `source_exclusions`.
Replay inputs MUST [test:
tests/test_snapshot_exclusions.py::test_excluded_runner_changes_cannot_reuse_old_pass]
also bind the command script digest independently, even when the script is
excluded from the tree snapshot. A script that changes during execution MUST
[test: tests/test_snapshot_exclusions.py::test_excluded_runner_mutation_during_execution_is_not_cached]
fail and invalidate replay output.
An invalid opted-in scope MUST [test:
tests/test_snapshot_exclusions.py::test_tampered_scope_blocks_command_before_execution]
prevent command execution. Unexcluded changes during a command still fail.
Python and JavaScript read-only readers MUST [test:
tests/test_snapshot_exclusions.py::test_python_and_js_readers_disclose_and_validate_same_scope]
validate the frozen sidecar and disclose `snapshot_scope` before qualifying
historical evidence. They perform no current command execution.

These exclusions only narrow the existing prior-file damage check. New files
created after start remain outside that check. Neither an exclusion nor a
passing source comparison establishes test coverage of excluded paths.

Snapshot paths MUST [test:
tests/test_snapshot.py::test_snapshot_directory_cannot_escape_ledger] remain
inside the ledger after symlink resolution.

Snapshot comparison MUST [test:
tests/test_outcomes.py::test_windows_receipt_verifies_after_git_lf_checkout]
accept LF/CRLF checkout conversion of UTF-8 text while detecting other content
changes. Binary line-ending changes MUST [test:
tests/test_outcomes.py::test_binary_line_endings_still_count_as_changed] remain
changes. This does not rewrite a prior snapshot or its anchor.

A file under `.showwork/artifacts/<stem>/` that no active claim names MUST
[test: tests/test_snapshot.py::test_unreferenced_artifact_prevents_outcome_close]
produce a YELLOW result and prevent an outcome close. A file in that
directory that an active claim or acceptance requirement names MUST
[test: tests/test_snapshot.py::test_cited_artifact_does_not_warn] produce no
such result. The directory is walked directly, because files created after
start are out of the snapshot check and `.showwork/` is excluded from it.
Such a result is synthetic and MUST [test:
tests/test_snapshot.py::test_unreferenced_artifact_alone_is_not_minimum_proof]
NOT satisfy the minimum-proof requirement of a clean close. An artifacts path
that resolves outside the ledger MUST [test:
tests/test_snapshot.py::test_escaping_artifacts_path_does_not_skip_the_undeclared_gate]
fail RED without skipping the undeclared-change check.

An explicit clean finish MUST [test:
tests/test_cli.py::test_exit_gate_refuses_red_close] verify that session's own
claims and refuse with exit code `2` when any active RED claim fails. A clean
finish MUST [test: tests/test_cli.py::test_exit_gate_refuses_empty_session]
also refuse when the session has no check-backed claims (prose-only or empty
is not proof). A refused finish MUST [test:
tests/test_cli.py::test_refused_finish_records_claims_unverified] stamp
`claims_unverified` (and `refuse_reason` when applicable) on the event. A
bypass MUST [test: tests/test_cli.py::test_no_verify_bypass_is_stamped] remain
visible on the finish event. A blocked finish MUST [test:
tests/test_cli.py::test_blocked_close_stamps_claims_verdict] stamp
`claims_verdict` without refusing the close. A Stop-hook adapter MUST [test:
tests/test_hooks.py::test_stop_hook_records_red_but_exits_zero] record the
verdict and unverified claims but exit zero because hooks observe rather than
gate. When `SHOWWORK_SESSION` is set, the Stop hook MUST [test:
tests/test_hooks.py::test_stop_hook_prefers_showwork_session_env] bind to that
id and stamp `session_bound_from`. When it is unset, the Stop hook MUST [test:
tests/test_hooks.py::test_stop_hook_binds_to_session_started_by_same_host] bind
to the latest session whose `session.start` recorded `host_session` equal to
the payload session id, if no explicit `session.finish` follows that start,
and stamp `session_bound_from: host_session`. Stop-hook observations and
refused finishes do not close a session. It MUST [test:
tests/test_hooks.py::test_stop_hook_ignores_other_hosts_open_session] ignore
open sessions started from another host session, and MUST [test:
tests/test_hooks.py::test_stop_hook_same_second_host_starts_bind_nothing] bind
nothing when two of that host's sessions tie on the latest start time.
With no bound session it MUST [test:
tests/test_hooks.py::test_stop_hook_marks_unbound_payload_session] stamp
`session_unbound` on the observed finish. A gated `run` MUST [test:
tests/test_run.py::test_run_gate_refuses_success_with_no_claims] refuse with
exit 2 when the wrapped command exits 0 without check-backed claims, matching
the finish gate.

## Locked checks (`session.lock`)

An owner can freeze a session's declared checks before handing the work to an
agent. A `session.lock` event in the session's events file records:

```json
{"event":"session.lock","session":"fix-nav","ts":"...","lock_format":"showwork-lock-v1",
 "requirement_ids":["suite","intact"],"requirements_sha256":"<sha256>",
 "lock_patterns":["tests/conftest.py"],"locked_files":{"scripts/run_tests.py":"<sha256>"},
 "git_commit":"<HEAD when locked>","prev":"..."}
```

`requirements_sha256` hashes the session's requirement records as
`receipt_manifest.requirements_sha256` does. `locked_files` maps the script of
every `command` requirement, and every file a `lock_patterns` glob matched, to
the SHA-256 of its bytes. Patterns use the `relative-glob-v1` rules of snapshot
exclusions. A writer MUST [test:
tests/test_check_lock.py::test_lock_needs_requirements_and_comes_before_claims]
refuse a lock before the session starts, without requirements, after the
session's first claim, or with a pattern that is invalid or matches no file.
It MUST [test: tests/test_check_lock.py::test_second_or_forged_lock_record_is_refused]
refuse a second lock, and `require` MUST [test:
tests/test_check_lock.py::test_locked_requirements_cannot_be_extended] refuse
a new requirement after the lock.

`verify --session`, `finish` and `gate` MUST [test:
tests/test_check_lock.py::test_edited_locked_check_is_refused_even_when_claimed]
fail RED when a locked file changed, even when an active claim names it. They
MUST [test: tests/test_check_lock.py::test_locked_glob_refuses_changed_deleted_and_new_files]
also fail for a deleted locked file and for a new file a locked pattern matches,
and MUST [test: tests/test_check_lock.py::test_locked_requirements_cannot_be_extended]
fail when the requirement records no longer hash to the locked digest. More than
one lock record, or a malformed one, MUST [test:
tests/test_check_lock.py::test_second_or_forged_lock_record_is_refused] fail.
LF/CRLF checkout conversion of UTF-8 text is not a change [test:
tests/test_check_lock.py::test_lock_tolerates_crlf_checkout]. The rows are
synthetic and never satisfy minimum proof. A `--base` excuses no lock finding.

A refused close MUST [test:
tests/test_check_lock.py::test_edited_locked_check_is_refused_even_when_claimed]
record `refuse_reason: locked_checks_changed` when a lock row fails, and
`tests_weakened` when a `tests_intact` check fails [test:
tests/test_check_lock.py::test_added_skip_marker_is_refused]. Finish and
refused events of a locked session MUST [test:
tests/test_check_lock.py::test_honest_session_that_adds_tests_passes] carry
`lock_check`: `status` (`intact`, `changed` or `invalid`), the locked
requirement digest, requirement and file counts, and the findings. The gate
MUST [test: tests/test_check_lock.py::test_gate_refuses_a_locked_check_changed_after_close]
rerun the lock comparison. Python and JavaScript readers MUST [test:
tests/test_check_lock.py::test_readers_support_a_locked_receipt_and_badge_checks_the_lock]
read `session.lock` and `tests_intact` as supported fields; the read-only badge
reruns the lock's file comparison and runs no `tests_intact` check. A reader
written before this section reports such a receipt as unsupported.

The lock is a record in an agent-writable ledger. It detects a change made
after the lock through any path, and the chain detects an edit of committed
history. It does not stop an agent that rewrites a whole unanchored session
file or never runs the lock; commit the lock or publish its digest first.

## Optional pytest observations

The pytest adapter uses existing artifact claims; it adds no ledger record type
or behavior requirement. Without `--showwork-session` it MUST [test:
tests/test_pytest_plugin.py::test_default_hooks_do_not_probe_git_or_create_state]
remain silent, including no Git probe or observer state.

Each opted-in invocation has a UUID. It MUST [test:
tests/test_pytest_plugin.py::test_attempt_order_retains_history_and_latest_result]
retain distinct `pytest-<uuid>-started.json` and, when the finish hook runs,
`pytest-<uuid>.json` files inside that session's artifact directory. Latest
remains `pytest-last.json`; its existing `session`, `exitstatus`, and `passed`
fields remain readable. Startup MUST [test:
tests/test_pytest_plugin.py::test_hard_kill_cannot_leave_previous_pass_current]
invalidate a previous latest pass with pending status and unknown result before
tests run. A retry MUST [test:
tests/test_pytest_plugin.py::test_hard_kill_cannot_leave_previous_pass_current]
preserve an interrupted invocation's retained start observation. A hard kill
before that observation is saved may leave only pending latest. Sharing one
slug between concurrent writers is outside this adapter's supported contract.

Finished observations MUST [test:
tests/test_pytest_plugin.py::test_exit_modes_report_only_observed_counts]
distinguish observed exit modes and counts, including skipped tests, errors,
interruption and no tests. Counts are observed reports, not mutually exclusive
test outcomes; collection count is null if not observed. Context MUST [test:
tests/test_pytest_plugin.py::test_context_is_actual_and_arguments_are_hashed]
include available revision, interpreter and pytest identity, with invocation
arguments hashed rather than retained as raw text. Unknown metadata is null.
Start and finish timestamps describe adapter hooks, not task completion.

Strict XPASS MUST [test:
tests/test_pytest_plugin.py::test_strict_xpass_is_separate_from_ordinary_failed_calls]
count as xpassed separately from ordinary failed calls, while retaining pytest's
failing exit status.

A retained observation's content check MUST [test:
tests/test_pytest_plugin.py::test_completed_attempt_corruption_is_visible]
fail when its recorded fields change or extra content is appended. The historical
passing claim still checks latest; a later failing run invalidates it. A pytest artifact pass MUST
[test: tests/test_pytest_plugin.py::test_artifact_pass_does_not_supply_acceptance_or_close]
NOT provide behavioral acceptance or authorize an ordinary successful close
without declared requirements. Separate slugs MUST [test:
tests/test_pytest_plugin.py::test_pytest_receipts_are_isolated_between_sessions]
retain independent latest results.

Existing three-field pytest artifacts MUST [test:
tests/test_pytest_plugin.py::test_legacy_three_field_artifact_and_claim_are_preserved]
remain readable, and extending a session preserves its original claim bytes.

## Acceptance requirements (`spec-v0.5`)

A `session.requirement` event adds `requirement_id`, `claim` (description),
`scope` (`artifact` or `behavior`), `check`, and RED severity to the existing
session event stream. IDs are unique within a session. Requirements are
declared after start and before completion claims.

A behavior requirement MUST [test:
tests/test_outcomes.py::test_behavior_requirement_rejects_string_check] use a
`command` check. File predicates cannot prove behavior. Requirements MUST [test:
tests/test_outcomes.py::test_requirements_cannot_be_weakened_or_retracted_as_claims]
remain independent of claim retractions and reject replacement of an existing ID.

An ordinary successful finish MUST [test:
tests/test_outcomes.py::test_golffly_magic_strings_cannot_close_an_outcome] refuse
when no acceptance requirements were declared. It MUST [test:
tests/test_outcomes.py::test_one_pass_cannot_hide_an_unmet_requirement] refuse
when any declared requirement remains unmet. Disabled execution MUST [test:
tests/test_outcomes.py::test_disabled_command_never_certifies_behavior] leave
behavior unverified. The explicit `checks_only` close MUST [test:
tests/test_outcomes.py::test_checks_only_close_is_explicit_and_not_an_outcome]
record `completion_scope: checks_only` and cannot pass the outcome gate.
The gated subprocess wrapper MUST [test:
tests/test_outcomes.py::test_wrapper_cannot_promote_string_check_to_outcome]
apply the same acceptance requirement. Observe mode remains exit-transparent.

Acceptance command results MUST [test:
tests/test_outcomes.py::test_actual_controller_failure_then_repair] contain
the actual exit code and hashes of output, script and bounded source tree, plus
the Git revision when available and Python/showwork versions. A source-tree
change during the command MUST [test:
tests/test_outcomes.py::test_acceptance_command_changing_source_fails] prevent
acceptance. These fields attest to the observed invocation, not test adequacy.

Finish records include `outcome`, `completion_scope`, `command_evidence`, and
`receipt_manifest`. The manifest maps claim file paths to SHA-256 after CRLF
normalization and hashes the requirement records. The release gate MUST [test:
tests/test_outcomes.py::test_gate_detects_missing_claim_file_in_fresh_checkout]
reject missing/changed definitions, compare receipt files against HEAD when
`require_tracked` is set, and rerun acceptance checks. It MUST [test:
tests/test_outcomes.py::test_gate_refuses_reopened_session] reject an open or
subsequently refused session. A missing receipt MUST [test:
tests/test_outcomes.py::test_empty_session_cannot_pass_release_gate] fail.

Read-only receipt views MUST [test:
tests/test_outcomes.py::test_read_only_badge_does_not_certify_a_prose_claim]
leave loose claims as CLAIMED. They MUST [test:
tests/test_outcomes.py::test_read_only_requirement_does_not_run_python] never
run Python to obtain a badge. Scope is displayed separately from author prose.

Legacy ledgers remain readable. GREEN is still a check verdict. It is not
evidence of complete user requirements or semantic truth of arbitrary prose.
An outcome result is limited to the declared acceptance checks; unlisted
requirements and test adequacy remain unassessed. No checker infers coverage
from natural language. `doctor` reports actual runtime/distribution identity
and MUST [test:
tests/test_outcomes.py::test_doctor_reports_actual_import_and_metadata_mismatch]
return a nonzero status when versions disagree.

## Default test contract (`showwork init`)

`showwork init` writes `.showwork/contract.json` and the runner
`.showwork/run_default_check.py` when it detects an obvious test command:

```json
{"version":1,"test_command":["python","-m","pytest","tests"],"detected_from":"tests/"}
```

The contract is project configuration, not a ledger record. `start` binds it
as an ordinary `session.requirement` with `requirement_id` `tests`, scope
`behavior` and the check
`{"type":"command","argv":["python",".showwork/run_default_check.py",<test_command>],"expect_exit":0}`.
`start` MUST [test:
tests/test_contract_binding.py::test_start_binds_the_committed_contract] bind
the contract committed at `HEAD` when there is one, and the working copy only
when no commit holds a contract. Only `start` binds it: `finish` MUST [test:
tests/test_contract_binding.py::test_contract_missing_at_start_cannot_choose_the_check_at_finish]
never declare the contract. The requirement description MUST [test:
tests/test_contract_binding.py::test_tests_requirement_description_names_the_command]
end with the exact command.

`verify --session`, `finish` and `gate` hold the session to the committed
contract: the one at the base revision when the caller gives one (see the
base-revision policy), else the one at `HEAD`. When a committed contract
exists, they MUST [test:
tests/test_contract_binding.py::test_contract_removed_in_a_commit_refuses_at_the_gate]
fail RED when the session has no `tests` requirement, and MUST [test:
tests/test_contract_binding.py::test_gate_with_base_refuses_a_contract_weakened_in_a_commit]
fail RED when that requirement is not the check the committed contract
produces. When no commit holds a contract, a `tests` requirement that runs the
runner MUST [test:
tests/test_contract_binding.py::test_uncommitted_contract_edited_before_start_and_restored_refuses]
match the working copy and MUST [test:
tests/test_contract_binding.py::test_runner_without_a_contract_runs_nothing]
fail when there is no contract. A session that changes the contract MUST [test:
tests/test_contract_binding.py::test_session_that_changes_the_contract_closes_against_its_start_command]
close against the command it started with; after that change is committed,
only a gate with the base it merges into accepts it. A session that started
before any contract existed MAY [test:
tests/test_contract_binding.py::test_session_started_before_init_closes_on_its_own_requirements]
close on its own requirements.

Without a base, no commit holds a contract when Git finds no repository at
the project, or when `HEAD` is an unborn branch: `HEAD` names a ref under
`refs/heads/` directly, and no ref of that name exists, regular or symbolic.
The working copy then binds. When the project has a `.git` that Git does not
read as the project's repository, `start` MUST [test:
tests/test_contract_binding.py::test_subdirectory_project_in_an_unreadable_repository_fails_closed]
bind nothing, and verification fails the check. The same MUST [test:
tests/test_contract_binding.py::test_head_that_git_cannot_read_fails_closed] hold when
`HEAD` names no commit and is not an unborn branch, for example when `HEAD`
or its branch ref is damaged, when `HEAD` names a tag, or when its branch ref
is a symbolic ref that names no commit. Git before 2.39 cannot read only one
step of a symbolic ref; with it, showwork reads `HEAD` from its file and MUST
[test:
tests/test_contract_binding.py::test_unborn_check_on_git_without_no_recurse_fails_closed]
apply the same rule. Both MUST [test:
tests/test_contract_binding.py::test_unreadable_head_with_the_contract_removed_fails_closed]
hold when the working copy has no contract, because the commit that cannot
be read may hold one. When the project has a `.git` and Git is not on `PATH`,
`start` and verification MUST [test:
tests/test_contract_binding.py::test_missing_git_fails_closed_and_says_so]
fail the same way and say in the message that Git is not on `PATH`. Any
other Git read that fails also fails the check.
Git reads ignore replace refs. The rows have type `default_contract`; they
are synthetic, never satisfy minimum proof, and a `--base` excuses none of
them. A refused close MUST [test:
tests/test_contract_binding.py::test_uncommitted_contract_edited_before_start_and_restored_refuses]
record `refuse_reason: default_contract_mismatch` when such a row fails and no
lock or `tests_intact` row does.

These rules fail closed, so they also refuse some honest work. A session that
closed before any contract was committed has no `tests` requirement. Once the
contract is committed, `verify --session` and `gate --session` MUST [test:
tests/test_contract_binding.py::test_session_closed_before_the_contract_needs_a_pre_contract_base]
refuse that session unless the caller gives a base revision that holds no
contract. When the contract at the base changes after a session started, a
gate with that base MUST [test:
tests/test_contract_binding.py::test_contract_changed_on_the_base_refuses_until_a_new_session]
refuse the session; merge the base and start a new session. In a pull request
that changes the contract, a session that starts after the change binds the
new command, so a gate with the pull request's base MUST [test:
tests/test_contract_binding.py::test_gate_with_base_refuses_a_contract_weakened_in_a_commit]
refuse it until the change merges. Change the contract from a session that
started before the change.

A command check whose script is the runner, by its path or through a link,
is a runner check. Verification MUST [test:
tests/test_init_contract.py::test_runner_edit_after_start_refuses_the_close]
fail a runner check when the runner differs from the packaged template (LF/CRLF
conversion aside). It MUST [test:
tests/test_contract_binding.py::test_runner_reached_through_a_symlink_refuses]
fail it when the runner is a link, and MUST [test:
tests/test_contract_binding.py::test_showwork_directory_reached_through_a_link_refuses]
fail it when `.showwork/` is a link or junction. It MUST [test:
tests/test_init_contract.py::test_module_planted_next_to_runner_cannot_fake_a_pass]
start the runner with `python -I`. The runner runs the test command as an
argv list in the directory the command checker sets, the project root. A
Python name runs showwork's own interpreter. The runner MUST [test:
tests/test_contract_binding.py::test_runner_ignores_programs_inside_the_project]
find any other program only through absolute `PATH` entries outside the
project, and skip a match that resolves inside the project. It MUST [test:
tests/test_contract_binding.py::test_runner_never_searches_a_path_entry_in_the_project]
never search a `PATH` entry that lies in the project by its path, such as an
activated `.venv`, even when the entry, one of its parents or the program file
is a link that leads outside the project. A program named by an absolute path
in the project is refused the same way. A program file in the project root MUST [test:
tests/test_contract_binding.py::test_npm_cmd_in_the_project_root_cannot_fake_a_pass]
not replace the program on `PATH`, including on Windows, where a plain lookup
searches the current directory first. A junction in an in-project `PATH` entry
MUST [test:
tests/test_contract_binding.py::test_npm_through_a_junction_in_the_project_cannot_fake_a_pass]
not replace it either.

On Windows, a program named without a directory starts from the current
directory before `PATH`. CreateProcess does this, and so does `cmd.exe`,
which npm uses to run its scripts. The CLI therefore sets
`NoDefaultCurrentDirectoryInExePath` for its own process before any other
step, and every command it starts inherits it. A `git.exe` in the project
root MUST [test:
tests/test_contract_binding.py::test_git_in_the_project_root_never_runs]
never run in place of Git, and a program file in the project root MUST [test:
tests/test_contract_binding.py::test_program_in_the_project_root_cannot_replace_one_an_npm_script_runs]
not replace a program that a test script starts through `cmd.exe`, such as
`node` in an npm script. A test command that starts a program in the project
root by its bare name must name its path instead.

Only the session's `tests` requirement chooses the runner's arguments. `require`
and `claim` MUST [test:
tests/test_contract_binding.py::test_runner_cannot_run_another_program_for_a_requirement]
reject any other runner check whose arguments differ from it. Verification
MUST [test:
tests/test_contract_binding.py::test_runner_trampoline_written_to_the_ledger_refuses_the_close]
fail such a check written to the ledger directly. A check that repeats the
bound command MAY [test:
tests/test_contract_binding.py::test_claim_may_repeat_the_bound_command] pass.

The binding trusts the committed contract. Without a base, a contract changed
in a commit before `start`, or one in the working copy of an unborn branch,
changes what a local close runs. A gate with the pull request's base revision
refuses that session. A contract that no commit
holds yet, such as one added in the same pull request, binds as written:
review it when it is first committed. The contract decides which command
runs; it does not judge whether the suite covers the request. The runner
decides how the test command's own program is found; a tool that the
command starts can still find other programs in its own way.

## Verdict algebra

### Optional legacy adoption policy

This is a release-gate policy option, not a change to record framing or the
audit verdict. Without it, a broken chain in any ledger prevents a release.

An explicitly supplied full Git commit ID can pin the shared legacy files
`sessions.jsonl` and `claims-YYYY-MM-DD.jsonl`. The baseline MUST [test:
tests/test_legacy_baseline.py::test_baseline_requires_existing_full_commit_id]
be an existing immutable commit and MUST [test:
tests/test_legacy_baseline.py::test_baseline_rejects_unrelated_commit] be an
ancestor of HEAD. It MUST [test:
tests/test_legacy_baseline.py::test_baseline_cannot_include_selected_session]
predate the selected session. Every pinned legacy file MUST [test:
tests/test_legacy_baseline.py::test_baseline_cannot_hide_changed_or_removed_history]
remain present and byte-identical apart from Git LF/CRLF checkout conversion.
The comparison MUST [test:
tests/test_legacy_baseline.py::test_restored_working_copy_cannot_hide_changed_head]
cover regular files in both HEAD and the working tree; restoring uncommitted
bytes cannot excuse a different released commit.

The gate MUST [test:
tests/test_legacy_baseline.py::test_explicit_baseline_keeps_historical_red_visible]
retain the historical RED verdict and list acknowledged files separately from
the current acceptance result. It MUST [test:
tests/test_legacy_baseline.py::test_baseline_never_excuses_per_session_corruption]
never use the baseline to acknowledge per-session corruption. New broken
legacy files MUST [test:
tests/test_legacy_baseline.py::test_baseline_refuses_new_broken_legacy_file]
still fail. Final integrity observations MUST [test:
tests/test_legacy_baseline.py::test_acceptance_command_cannot_corrupt_ledger_after_audit]
occur after all acceptance commands have run.

The operator is responsible for reviewing and protecting the baseline choice.
It establishes an explicit boundary for new work, not authentic past records.

The reference `audit --legacy-integrity-baseline <full-commit>` policy reuses
these immutable shared-file comparisons without selecting a current session.
It MUST [test: tests/test_legacy_baseline.py::test_audit_baseline_preserves_yellow_and_historical_bytes]
retain every raw finding and the raw `verdict`, including YELLOW pre-chain
files. Its separate `policy_verdict` controls the exit code and may be GREEN
only when all non-GREEN findings belong to unchanged pinned shared files.
It MUST [test: tests/test_legacy_baseline.py::test_audit_baseline_never_excuses_new_or_changed_history]
refuse an invalid pin, changed or missing baseline bytes, new damaged legacy
files and per-session corruption. A passing policy does not certify old records.

The full historical replay treats retracted and superseded claims as closed,
retaining their rows and counting them separately from passed checks [test:
tests/test_history_replay.py::test_superseded_claims_close_without_becoming_passed_checks].
Superseding a claim MUST [test:
tests/test_history_replay.py::test_supersession_cannot_close_an_immutable_requirement]
leave independently declared acceptance requirements active. Retired artifact
requirements can therefore still fail replay against a newer tree.

### Optional base-revision policy

This is a policy option for `gate`, `finish` and `verify --session`, not a
change to record framing. A branch that merges its base after `session.start`
takes the base's edits, and the start snapshot reads them as undeclared changes.

Given a base revision, the gate MUST [test:
tests/test_gate_base.py::test_gate_base_excuses_a_file_that_only_main_changed]
excuse an undeclared change or deletion only when the path now equals that
revision: the same bytes, or UTF-8 text that differs only by LF/CRLF. The gate
MUST [test: tests/test_gate_base.py::test_gate_base_excuses_a_file_that_main_deleted]
excuse a deletion that the base made too. It MUST [test:
tests/test_gate_base.py::test_gate_base_accepts_a_crlf_checkout_of_the_base_file]
accept a CRLF checkout of an LF base file. It MUST [test:
tests/test_gate_base.py::test_gate_base_excuses_a_file_that_only_main_changed]
list each excused path separately from the failures. A path that the session
or the merge changed MUST [test:
tests/test_gate_base.py::test_gate_base_still_flags_an_edit_made_inside_the_merge]
stay RED. The comparison MUST [test:
tests/test_gate_base.py::test_branch_forked_before_main_changed_cannot_excuse_reverting_it]
use the base revision itself, not its merge base with HEAD, so a stale fork
cannot excuse a revert. A deletion MUST [test:
tests/test_gate_base.py::test_gate_base_does_not_excuse_deleting_an_untracked_file]
count only when the base's history once tracked the path. The gate MUST [test:
tests/test_gate_base.py::test_gate_base_must_not_contain_head] refuse a base
that already contains HEAD. `--changed-since` MUST [test:
tests/test_gate_base.py::test_changed_since_uses_its_revision_as_the_base]
use its revision as the base.

`finish --base` MUST [test:
tests/test_gate_base.py::test_finish_base_closes_a_session_that_merged_main]
apply the same rule, so a session that merged its base can close again. An
edit inside the merge MUST [test:
tests/test_gate_base.py::test_finish_base_still_refuses_an_edit_made_inside_the_merge]
still refuse the close. `finish` MUST [test:
tests/test_gate_base.py::test_finish_base_must_not_contain_head] reject a base
that already contains HEAD and write no event. `verify --session --base` MUST
[test: tests/test_gate_base.py::test_verify_session_base_excuses_a_file_that_only_main_changed]
apply the same rule, and `verify` MUST [test:
tests/test_gate_base.py::test_verify_base_needs_a_session] reject `--base`
without `--session`. A close does not record the base; the gate takes its own.

The base also selects the committed default test contract; see
[Default test contract](#default-test-contract-showwork-init).

The operator is responsible for a trustworthy base. In CI, use the pull
request's base SHA from the event; a local ref that an agent can move proves
nothing.

### Check verdicts

- `RED`: at least one active failed claim has RED severity.
- `YELLOW`: no RED failure exists, but a YELLOW claim fails or a checker errors.
- `GREEN`: no active claim fails or errors. Unchecked prose is recorded but does
  not count as verified.

The evaluator MUST [test:
tests/test_checks.py::test_verdict_red_yellow_green] apply those severity rules.
Checker errors MUST [test:
tests/test_checks.py::test_checker_error_is_yellow] prevent a GREEN verdict.

## Conformance

An implementation conforms to `spec-v0.4` when:

- every normative requirement has a behavioral test named beside it;
- new writes use per-session files and leftover shared files remain readable;
- claims, retractions and supersessions remain append-only;
- every appended record extends the integrity chain, and audits detect
  tampering, deletion, and unchained appends while accepting concurrent forks
  (a `prev` re-anchored to an earlier line) as GREEN and reporting them;
- all nine checker semantics and anti-vacuous rules match this document;
- exit-gate and Stop-hook behavior remain distinct;
- sessions with `tree_snapshot` fail RED on undeclared deletes and edits;
- artifact files no active claim names warn YELLOW without refusing a close;
- parse and checker errors stay visible.

A reader-only implementation (an auditor that verifies chains and computes
verdicts without writing) MAY declare conformance to the reading half of
this specification; it SHOULD state which checker types it re-executes and
report the rest as errors rather than silently skipping them.

Implementations SHOULD publish their conformance suite and the specification
version they target.

## Background (non-normative)

Nothing in this section is a requirement. It records why the format is shaped
the way it is, for implementers deciding whether the constraints are arbitrary.

Three design choices carry the weight, and each is a deliberate refusal:

1. **A claim without a `check` is never proof.** Natural-language completion
   reports are the failure mode this format exists to catch. They are recorded
   for context and excluded from the verdict.
2. **No model evaluates the record.** Every checker is deterministic and
   re-executable by a third party who does not trust the writer. A verdict that
   requires inference to reproduce is not audit-grade.
3. **The exit gate refuses rather than warns.** A gate that reports a problem
   and closes anyway trains everyone to ignore it.

The 2026 survey [*Code as Agent Harness*](https://arxiv.org/abs/2605.18747)
(Ning et al., arXiv:2605.18747) describes the same boundary from the research
side. Its §3.4.4 treats compiler, runtime, and test signals as "deterministic
sensors" that are "reproducible enough to serve as control signals," and holds
that agentic critique "should interpret sensor outputs rather than replace
them." Choice 2 above is that rule applied to an agent's self-reported
completion. Its §5.2.5 argues that safety and accountability belong in harness
state rather than in a model's instructions, which is what an append-only
ledger with a refusing gate provides.

The survey predates this specification and does not reference it; it is cited
as independent framing for the problem, not as endorsement.
