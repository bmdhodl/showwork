# Changelog

All notable changes to showwork are recorded here.

## Unreleased
- The same-session rule and `tests_intact` close more gaps found in a second
  review of the #198 follow-up (details in the private advisory). A
  class-level addition is compared with the start copy's names in both the
  plain and the mangled form of a private name, so an addition can no longer
  replace a private helper or constant under its other spelling. A new
  definition may not hold an assignment expression in its decorators,
  defaults, annotations or bases, and a fixture made through a name the file
  binds to `pytest.fixture` may not take `autouse=` or `name=` either. A
  fixture whose name starts with `test` keeps its exact body like any other
  fixture; the rule finds one by its decorator, an alias of it, or a
  function in the file that requests it. A bare `@unittest.skip` on a new
  test now counts only for that test, so that honest change is no longer
  refused. SPEC.md and `docs/locked-checks.md` now say plainly that the rule
  stops edits to existing code, not hostile additions, and that a new
  fixture can replace one another fixture requests; lock the test files to
  refuse that.
- The same-session rule and `tests_intact` close more gaps found in review of
  the #198 follow-up (details in the private advisory). A statement appended
  to an existing test may no longer bind a name the test already reads,
  because Python then treats that name as local in the whole test. An
  assignment expression in a new statement, decorator or default counts as a
  binding. A `**` argument in a new decorator, and a fixture made by an
  assignment with `autouse=`, `name=` or `**`, are refused. A skip that runs
  at import inside a definition (a decorator, default value, class base or
  class body) now counts against every test in the module for
  `tests_intact`, and the rule refuses it in a new definition; a marker on a
  new test still counts only for that test. `IsolatedAsyncioTestCase`
  attributes count as hooks. SPEC.md and `docs/locked-checks.md` now state
  that code in a directory the snapshot skips is not judged as changed code,
  that `--base` does not excuse a covered test file, and how to import a new
  name that collides with an attribute name.
- The same-session rule of `showwork lock` and `tests_intact` now checks what
  a covered test file holds, not only its `assert` statements (#198
  follow-up). In a locked or `tests_intact` session that also changed
  non-test code, a covered test file must keep all of its session-start code.
  New tests, statements after an existing test's last statement, new import
  names and new parametrize cases may be added; changed data, constants,
  helpers, fixtures, decorators or test bodies, new hooks and shadowing
  definitions are refused with `tests_weakened`. A deleted, renamed,
  symlinked or unparsable covered test file now fails instead of being
  skipped. `tests_intact` and the rule read Git objects with replace refs off
  and check each object against its ID. `session.start` records
  `git_commit`, so a new test committed before `finish` in an unlocked
  `tests_intact` session passes. A gate in a shallow clone that lacks the
  start or lock commit reports the missing history instead of a rewrite, and
  a checkout with other line endings no longer counts as a code change. Test
  files now include `test*.py` (so `tests.py`), and a class that defines
  `test*` methods counts as a test class. The gate's other reads of a
  trusted revision (`--base`, `--require-tracked`, changed sessions and the
  legacy baseline) also ignore replace refs. SPEC.md and
  `docs/locked-checks.md` state the rule and its limits, including that new
  code is not analyzed.
- New `showwork lock` and `tests_intact` check type refuse a clean close when
  the agent moved its own finish line (#179). `lock` records a `session.lock`
  event with the requirements digest and the SHA-256 of each command script
  and of every file an explicit `--path` glob matches. A later edit, deletion
  or new file there, or a requirement added after the lock, fails `verify`,
  `finish` and `gate` with `refuse_reason: locked_checks_changed`, even when a
  claim names the file. `tests_intact` pins a base commit and compares Python
  test files with `ast`: a deleted test file or test, a new skip or xfail
  marker, or fewer assertions or literal parametrize cases fail with
  `tests_weakened`. Adding tests passes. In a locked or `tests_intact`
  session, if a test file covered by a declared check is rewritten in the
  same session as the code, finish refuses and names the test file and the
  check. That rewrite is judged against the session-start copy of the test
  file, read from the first `tests_intact` base, lock commit or `HEAD` that
  holds it. A commit before `lock` or `finish` does not hide a rewrite, and a
  new test in a file newer than the base passes. Other sessions can
  update an assertion with the code. Finish events of a locked session carry
  `lock_check`. Both readers accept the new event and check type, and the
  badge reruns the lock's file comparison. Counts are not meaning: a weaker
  assertion with the same count still passes `tests_intact` alone. See
  `docs/locked-checks.md`; SPEC.md documents both. This supersedes the stale
  closed PR #182.
- `showwork init` detects an obvious test command (pytest, `npm test`,
  `go test ./...`, `cargo test`) and writes a default contract that `start`
  applies, so `finish` can PASS or REFUSE without a handwritten `require` /
  `claim`. If nothing is detected, it says so and writes no contract.
  Existing config is still skipped unless `--force` (#178).
  The session's hash-chained requirement holds the detected command, so an
  edit to `.showwork/contract.json` after `start` cannot change the check.
  A close refuses when `.showwork/run_default_check.py` differs from the
  packaged template. The runner finds `npm` and other programs on `PATH`,
  so `npm.cmd` runs on Windows. showwork runs the runner with `python -I`,
  so a module planted in `.showwork/` (for example `subprocess.py`) cannot
  replace one the runner imports and fake a pass.
- A failed `command` check now shows a bounded, redacted tail of each stream
  that has output. Before, any text on stderr hid stdout, so a one-line
  warning hid pytest's failure, which pytest prints on stdout (#174).

- Add an opt-in unittest comparison runner to the acceptance-review example.
  The same checks run on copied broken and repaired fixtures. Always-passing
  checks are insensitive; setup errors, skips, empty suites and timeouts are
  inconclusive. Reports record input and output hashes without claiming test
  adequacy, independent review or sandboxing. Existing outcome gates are unchanged.

- On Python 3.10 the comparison runner counts a failed subtest in a test
  method as a failure. Before, Python 3.10 reported it as an error, so a check
  that caught the defect read INCONCLUSIVE. Python 3.10 reports subtest
  outcomes after the test method returns, so on 3.10 the runner now follows
  the frame that entered `subTest` to its callers. A failed subtest in
  `setUp`, `tearDown` or a cleanup stays an error. On 3.10 a failed subtest
  that an async test method or a generator, such as a `contextmanager`
  helper, enters also stays an error. Results on Python 3.11 and later do
  not change.

- The read-only receipts badge now honors a sound supersession as `verify`
  does. Before, a session that claimed `notes/v1-*.md` and closed GREEN read
  FAILED on its badge with "count 0 !== 1" after a later session renamed the
  note and superseded the claim; `verify` skipped the same claim. The badge
  now skips it and shows "Superseded claim: ...; superseded by session B:
  <reason>". With no marker the badge still fails the claim, and a broken
  marker stays a checker error in the superseding session's badge. The Python
  and JavaScript label readers never check claims again, so their labels do
  not change; both now disclose `supersessions` (claim, ts, by, reason). The
  readers still write nothing. SPEC.md states the reader contract.
- New `showwork supersede` records that a later session's change replaced
  another session's claim. On 2026-10-05 the 0.6.6 release changed a line that
  an earlier session had claimed the same day, so CI's `verify` went RED. A
  retraction appended to the earlier session's claims file, and its receipt
  then failed the gate with "receipt manifest differs". The supersession goes
  to the superseding session's own claims file and pins one claim record by
  `ts`. `verify` for the day or for the earlier session skips that record and
  shows the superseding session and the reason; `gate` prints it as a note.
  The earlier receipt stays byte-identical. A contradiction with no
  supersession, or the same claim made again later, stays RED. A broken marker
  is a checker error. A supersession does not count as a false done. SPEC.md
  adds a Supersessions section; older readers keep such claims RED.
- The `gate` supersession note no longer quotes the claim with Python repr.
  The text gate printed `claim &#x27;...&#x27;:` because the step summary
  escapes each quote as an HTML entity. The note now reads
  `supersedes <session> claim: <claim>; reason: <reason>`. The summary escape
  stays, so claim and reason text still cannot render as HTML or Markdown in
  the step summary; `--json` keeps the exact text.
- `finish` and `verify --session` take `--base REV`, resolved as `gate --base`
  resolves it. A session that merged `main` and had to finish again (for
  example after it added a claim, which changes the receipt manifest) read
  every file `main` changed as an undeclared change, and the close was
  refused. The 0.6.6 release session had to add a claim for each such file.
  The base excuses the same exact matches only: an edit by the session, an
  edit inside the merge, a revert, and the deletion of a file the base never
  tracked stay RED. A base that already contains HEAD is rejected, and the
  rejected `finish` writes no event. `verify --base` needs `--session`.
- `gate` text output and the CI step summary show `'` and `"` as plain
  characters. The summary escaped them as HTML entities, so every command
  requirement row printed `stdout has &#x27;passed&#x27;`, and errors such as
  `cannot resolve base 'x'` and claims with apostrophes did the same. `<`, `>`
  and `&` stay escaped, so text cannot open an HTML tag or an autolink.
  `[ ] ( )` stay backslash-escaped, so text cannot form a link or a link
  title. No summary text goes into a URL or an HTML attribute. This replaces
  the decision to keep the quote escape in 0.6.6 and in the supersession note
  entry above; the HTML and Markdown escapes stay.

## 0.6.6 - 2026-10-05

- `gate --base REV` takes a trusted base revision. `--changed-since` sets it,
  and passing both is refused. A file that changed since session start but now
  equals the base is the base's change, so the gate no longer calls it an
  undeclared change. Branch protection that needs an up-to-date branch made
  every such PR merge `main` after its session started, and the receipt job
  then read RED on `main`'s edits. The gate lists each excused file as a note.
- The base excuses only exact matches. An edit by the session, an edit made
  inside the merge, a revert to an older version, and the deletion of a file
  the base never tracked all stay RED. A base that already contains HEAD is
  refused. Without a base, the gate and `finish` behave as before.
- `init --ci` writes a workflow that pins `actions/verify` to `19f249f`, which
  has the trusted-base excusal and the summary fixes below. The old pin,
  `0c1e527`, still read RED on `main`'s edits after a merge. The Action runs
  the showwork code at its pin, so an existing workflow keeps the old
  behavior until its pin changes.
- `gate` text output is a Markdown summary. The first line still reads
  `showwork outcome gate: <verdict>`. Each session shows its requirements,
  scope, result, observed revision, exit code, stdout hash and a receipt link.
  `actions/verify` shows it as Markdown, not as a code block. The summary
  formats the gate result and runs no check again. `--json` is unchanged.
- `gate` text output and the CI step summary show each error once. The gate
  copies every session error to the top level, so a RED session printed each
  error twice. The top-level list now shows only the errors that no displayed
  session showed, such as a selection or Git error.
- The note for a file that equals the base now ends "counted as a change from
  the base, not from this session". The summary escapes an apostrophe as an
  HTML entity, so the terminal printed `the base&#x27;s change`. The terminal
  output stays identical to the step summary, and the escape stays.
- `start --ignore GLOB` freezes a snapshot exclusion for a file that a
  background writer changes. Repeat it per glob, up to 32. The first `start`
  binds the patterns into the snapshot digest, and a reopen with other
  patterns is refused. A bad pattern exits 2 before any receipt is written.
  `verify` lists the frozen exclusions, and command source checks use them.
- The snapshot skips `next-env.d.ts` and `*.tsbuildinfo`. Next and the
  TypeScript compiler rewrite them on every build, so they showed as
  undeclared changes. Ordinary `.ts` and custom `.d.ts` files stay covered.
- New `host-stop-hook --host codex|claude|cursor`. It reads up to 32 KiB of
  Stop payload and the receipt named by `SHOWWORK_SESSION`, and reports to
  stderr. It always exits 0 with host-valid JSON. It writes no event and runs
  no check.
- `init --claude` installs `host-stop-hook --host claude` with a 5 s timeout.
  An existing `stop-hook` entry is kept, and the legacy command still works.
  `init --cursor`, and so plain `init`, also writes `.cursor/hooks.json`. New
  `init --codex` writes `.codex/hooks.json` and
  `.agents/skills/showwork-receipts/SKILL.md`.
- `init --preview` writes nothing. `init --uninstall` removes only unchanged
  generated files and hook entries. `init` merges into host JSON and refuses
  malformed JSON, even with `--force`.
- `init --claude` finds an existing showwork Stop hook by its parsed command
  (`python3`, `py -3`, a full path, `showwork.cli`). A second `init` no longer
  adds a duplicate. An `echo` of the arguments does not count as a hook.
- `showwork --version` (`-V`) prints the version and needs no workspace. A
  missing subcommand now names `COMMAND`.
- A failed `command` check shows the Python version, the interpreter and the
  last six lines of stderr (stdout when stderr is empty), with secrets and
  paths redacted. The exit code and hashes still decide the result.
- Command evidence `argv` records the interpreter and script that ran. Command
  checks run the script with showwork's own interpreter, so install showwork
  in the project's environment.
- With `--showwork-session`, the pytest plugin keeps
  `pytest-<uuid>-started.json` and `pytest-<uuid>.json` for each run. At start
  it marks `pytest-last.json` as `running` with `passed: null`, so a killed
  run cannot leave an old pass current. A finished record counts pass, fail,
  skip, error, xfail and xpass reports and hashes the arguments. Old
  three-field reports stay readable.
- New `showwork.reader.inspect_session(workspace, session)` reads a receipt
  with no Git, child process, network or write. It always reports
  `current_outcome: UNVERIFIED`. Reads stop at 4 MiB per file, 32 MiB in total
  and 1,024 files.
- `showwork receipts` starts no process and uses `--root`, `SHOWWORK_ROOT` or
  the cwd, with no Git lookup. It no longer observes `file_contains`, so that
  check stays unknown. A verified badge needs a matching recorded close.
- The 5 s `file_contains` budget starts after the regex child is up. A slow
  start was reported as an unbounded pattern. A child that does not start in
  60 s now gives an error that says the host stalled.
- `run --keep` starts the pattern's deadline after the filter's interpreter
  is up. Under `showwork finish` a child took more than 5 s to start. The
  wrapper then said the pattern did not finish, and wrote no receipt. The
  pattern never ran.
- `--max-seconds` bounds the wrapped command and the `--keep` pattern's own
  run. It does not count the filter's start-up. A 60 s start-up backstop
  bounds a filter that never starts, so a run can take `--max-seconds` plus
  60 s. A stalled filter fails the run with its own message (exit 1 when the
  command passed), and the wrapper does not blame the pattern. The finish
  record still reports the full wall clock.
- After a command timeout, a filter that fails writes no receipt and says so.
  It used to write an empty receipt ("kept 0 line(s)"), so a line the command
  had printed was lost.
- When the command spends the whole budget, the wrapper says the pattern did
  not run. It no longer says the pattern did not finish.
- A kept line now matches the printed line. The filter child got its text in
  the console code page, so a check mark came back as `?` on Windows.
- The receipt manifest resolves the root before it names files. A Windows
  short name or macOS `/var` alias made `relative_to` raise. Receipt bytes do
  not change.

## 0.6.5 - 2026-09-27

- The Claude Code Stop hook no longer appends the same `session.finish` on
  every stop. It writes again when the verdict, the unverified claims, the
  binding, or the latest event changes.
- `start` and `run` record `CLAUDE_CODE_SESSION_ID` as `host_session`. The Stop
  hook binds to the latest open session started from that host session and
  stamps `session_bound_from: host_session`. Other hosts' sessions, stale open
  sessions, and same-second ties are not bound.
- An `export SHOWWORK_SESSION` inside a tool call never reached the hook. The
  docs no longer suggest it.
- Select PR receipts from the merge base, so unrelated receipts added on main
  do not appear as deletions by the PR. Real receipt deletions remain selected.
- Check receipts on the PR head, independently of normal merge-result CI.
- Add explicit advisory action mode with warnings and original verdict outputs.
  Enforcement remains the action default; showwork's own receipt job uses advisory
  mode while tests and local outcome gates remain required.
- Replace contradictory historical CI examples with current setup and recovery steps.
- Give each test-runner invocation its own system-temp directory and clean it up
  afterward, avoiding shared scratch directories across verification runs.

## 0.6.4 - 2026-09-22

- add(2, 2) returned 5. The test expected 4. finish exited 2 and refused the close. The repair returned a + b. The same check then passed 3 of 3.
- require and claim now reject a bad flag before they write a record. --absent is valid on file_contains only.
- A receipt shows the requirement, the check, the result, and the old finish. The text and the JSON match. A bad receipt stays unverified.
- A second process can read that receipt. It does not run the recorded command. It does not inherit the close.
- The opt-in pilot count is 0 activations and 0 repeat users.
- Reject unsupported `require`/`claim` flag combinations before a record is
  written. `--absent` is valid on `file_contains` only. `--check-json` cannot
  mix with `--type` or other check flags. Those rejections exit 2.
- Document the flag table and the split among artifact checks, behavior
  acceptance, integrity, current reruns, and read-only views.
- Publish the SW-02 eight-case fixture and a dated readout versus pytest and
  Agent Verify. The measured gap is undeclared deletion.
- Add a behavior quickstart: a broken `add` function, a standard-library test,
  a refused close, a repair, and a fresh-directory rerun. Ten minutes is a
  target, not a measured time.
- Add an opt-in pilot page, a public report form, and an SW-04 count of
  0/3 activations and 0/2 repeat users. Issue #64 is not an activation.
  No cold outreach.
- Add a Codex-to-Claude handoff example. A second process reads the
  receipt, the local decision, and the recorded command limit. It does not
  run the command, and it does not inherit a close.
- Show the same receipt explanation in text and JSON: requirement, check,
  scope, result, evidence reference, revision, and unassessed limits.
  A disabled or unsupported check is not labeled as a failure. Share text
  redacts secrets and local paths.

## 0.6.3 - 2026-09-17

- `require` accepts the same check flags as `claim` (`--type`, `--path`,
  `--command-arg`, and the rest of the check surface). `--check-json` stays
  optional for scripts that already pass a check object.
- Shipped examples declare that check before the first claim. The Cursor walk
  no longer claims first. After 0.6.0 that order rejected `require` and left
  `finish` refused.

## 0.6.2 - 2026-09-14

- Allow runners to set `SHOWWORK_COMMAND_TIMEOUT_SECONDS` from 1 through 3600
  seconds. The default remains 120 seconds. This lets a full suite run on slower
  machines without removing acceptance checks.
- Reject invalid limits before running project code and record the effective
  limit in command evidence. Timeouts still terminate the process tree and fail
  verification, even when the claim expects a timeout-like exit code.

## 0.6.1 - 2026-09-14

- Audit ledger integrity after acceptance commands. A command that corrupts a
  receipt can no longer run after the gate's final integrity observation.
- Add opt-in `gate --legacy-integrity-baseline FULL_COMMIT_ID` for adopting
  per-session receipts in a repository with damaged shared legacy history.
  Every legacy file at that ancestor stays present and unchanged. The report
  retains its historical RED result and lists each acknowledged file.
- Never acknowledge current per-session corruption or a selected session in
  the baseline. New, edited, deleted and renamed legacy files still fail.
- Expose the same explicit input in the GitHub Action, with passing and
  intentionally broken clean-room cases. Strict behavior stays the default.

This is an acknowledgement of lost historical integrity, not its repair.
Protect the pinned commit and its review as part of the repository's CI policy.
See [legacy adoption](docs/legacy-baseline.md).

## 0.6.0 - 2026-09-14

GolfFly exposed a verification gap: a claim about a working model passed when
a file contained `m.weights`. Another claim about tests and HDR passed when a
handwritten JSON file contained `2360`. Those checks did not prove the claims.

- Add declared acceptance requirements with separate artifact and behavior scopes.
  Behavior requires an executed Python check. Matching text cannot substitute.
- Refuse an outcome close without passing acceptance checks. The explicit
  `--checks-only` close remains available and cannot pass the release gate.
- Preserve requirements independently of claim retractions. Reject duplicate IDs
  and attempts to change the acceptance check in place.
- Capture exit codes, output hashes, test script hashes, verifier version,
  Git revision and a bounded source fingerprint when checking behavior.
- Bind each close to its claim files and requirements. The CI gate rejects missing
  or changed receipt files and checks that they were committed at HEAD.
- Gate the receipts changed by the current PR. Disabled command checks fail
  even when the previous action's `strict` input is false.
- Show each result's scope and leave unlisted requirements unknown.
  Read-only badges no longer promote loose file claims to verified outcomes.
- Add `showwork doctor` to expose stale imports and package-version mismatches.
- Run test, conformance and publishing jobs on GitHub-hosted runners.

Migration: declare acceptance checks with `showwork require` before recording
completion claims. See [the incident and migration guide](docs/evidence-scope.md).
Older ledgers remain readable. Their check results do not retroactively become
acceptance evidence. The [reproduction](examples/evidence_scope_demo.py) runs
without the GolfFly game or an external service.

Limits: showwork cannot determine whether an author's requirements cover the
whole request, or whether a test is adequate. A trivial script can still pass
a command check. Test review remains necessary. This release enforces evidence
scope and receipt completeness; it does not detect arbitrary false statements.

## 0.5.0 - 2026-09-13

- Reject nonfinite, boolean, and fractional budget limits that cannot enforce
  the advertised ceilings.
- Preserve the original damage baseline when a session slug is reopened.
  Refuse snapshot paths that escape the ledger through symlinks.
- Require publish tags to select current main and match the package version.
- Keep supervisor receipt inspection read-only: no workspace commands, Git,
  or network checks run. Unverified ledger integrity produces UNKNOWN.
- Isolate pytest evidence per session so another run cannot overwrite proof.
- Terminate ordinary process descendants when a wrapper or command check
  times out. Captured output no longer waits on inherited pipes.
- Correct frozen-application interpreter guidance and contain long badge text
  at phone, tablet, and desktop widths.


- **Artifact hygiene** - `verify` and `finish` warn YELLOW for every file under
  `.showwork/artifacts/<session>/` that no active claim names. A receipt
  nothing cites still ships in the PR and still proves nothing. It warns and
  never refuses, so existing sessions keep closing.
- **`showwork run --keep REGEX`** - keeps only the output lines matching REGEX
  in `.showwork/artifacts/<session>/<--keep-as>.txt`. A `file_contains` claim
  then cites one line instead of a whole test log. `--keep-as` is validated as
  a single safe file name so it cannot escape the ledger.
- **`session_artifacts_dir(root, session)`** - the artifact directory is now a
  showwork concept with a path helper, not a convention with no code behind it.
- **Synthetic rows are not proof** - `has_minimum_proof` now ignores rows the
  checker wrote itself. Without this a session with no claims and one stray
  artifact would satisfy the minimum-proof gate and close clean.
- **The artifacts helper cannot fail open** - an artifacts path that escapes the
  ledger is now its own RED row, and `verify` still runs the undeclared-change
  gate. Previously it returned early, so a planted escaping symlink bought a
  GREEN close on a damaged tree.
- **`--keep` is bounded by `--max-seconds`** - the match runs in a killable
  child, so a catastrophic pattern cannot hang an unattended wrapper. A daemon
  thread does not work here: CPython holds the GIL through a single
  `re.search`, so `join(timeout=...)` blocks until the match finishes.
- **`--keep` survives a timeout** - the wrapper replays the child's partial
  output and writes any matching line it already produced.
- **`run` resolves a bare command name** - `subprocess` does not apply PATHEXT,
  so `showwork run -- pnpm test` died with WinError 2 on Windows where the file
  on PATH is `pnpm.cmd`. `run` now resolves a bare name through `shutil.which`
  and leaves an explicit path alone.
- **Supervisor receipts API** - `showwork.receipts` maps a workspace session
  to verified / claimed / failed / unknown. The UI process never appends.
  `showwork receipts --json|--html` is the CLI. BMD copies
  `examples/bmd/`. Empty workspace is unknown, never green.

## 0.4.0 - 2026-09-03

- **Empty-dir quickstart** - the README paste now claims a missing file
  first. `finish --status ok` exits 2. Recovery is a retract plus a real
  file. `python -m showwork` works. `tests/test_quickstart.py` runs that
  walk in CI.
- **Undeclared damage (issue #64, spec-v0.4)** - `session.start` snapshots
  the tree. `verify` / `finish` go RED when a file that existed at start is
  deleted or changed and no active claim named that path. Old ledgers
  without `tree_snapshot` stay readable.
- **`showwork init`** - Cursor rule, Claude Stop hook, CI draft under
  `docs/ci/` (does not write `.github/workflows/`).
- **pytest plugin** - opt-in `--showwork-session`. Silent without the flag.

- **Empty check is invalid** - `record_claim(..., check={})` is rejected at
  claim time. Only `check=None` is prose.
- **Hashed stems use an `h-` prefix** - a mixed-case id cannot collide with a
  lowercase id that looks like `{cleaned}-{digest}` on Windows.
- **Split session files merge by first-record timestamp** - keep append
  order inside each file so a clock rollback cannot hide a later re-claim.
  The current write-path stream is last. Writers reuse a leftover file
  for that session when the current stem has no file yet.
- **Per-session ledger files (`spec-v0.3`)** - new writes go to
  `.showwork/sessions/<id>.jsonl` and `.showwork/claims/<id>.jsonl`. Two agents
  with distinct slugs no longer share a hash-chained file. Leftover
  `sessions.jsonl` and `claims-YYYY-MM-DD.jsonl` stay readable. Package 0.4.0.
- **Worktree-local receipts** - linked worktrees write `.showwork/` in that
  worktree so the receipt ships with the branch. This reverses the 0.3.1 origin
  remap (commit 0873ca3).
- **Claim-time shape validation** - `validate_check_shape` rejects invalid
  `command` / `glob_count` checks before append; command lock errors point at
  `scripts/run_tests.py` + `stdout_contains=passed`.
- **Minimum-proof finish** - `finish --status ok` refuses empty or prose-only
  sessions; refused events stamp `claims_unverified` and `refuse_reason`.
- **`showwork status` / `showwork report`** - open-session view and FDR/usage
  window (`--since`, `--exclude-campaign`); FDR core lives in `showwork.report`.
- **Stop-hook session binding** - prefers `SHOWWORK_SESSION`; stamps
  `session_unbound` when falling back to the host payload id.
- **PyPI publish workflow pinning** - pinned checkout, Python setup, and PyPI
  publishing actions to audited commit SHAs; the owner-gated release path keeps
  the same behavior while avoiding floating action refs.
- **Blocked close stamps `claims_verdict`** - `finish --status blocked` still
  verifies and records the verdict so FDR does not count a RED blocked close
  as a clean close.
- **CI clean-room fixtures** - the tamper case edits the per-session session
  file; the fork-safe case claims a locked `python scripts/ok.py` instead of
  `python -c`.
- **Injective session stems** - rewritten or truncated session ids keep a
  short hash of the original id so `foo/bar` and `foo?bar` do not share a
  file.
- **Gated `run` matches finish** - `showwork run --gate` refuses a successful
  command with no check-backed claims, same as `finish --status ok`.
- **Status reopen** - `showwork status` reports a slug as open after a later
  `session.start`.
- **Claim-time shape for every checker** - `file_exists` without `path` (and
  the same class of missing fields on other types) is rejected before append.
- **FDR script source bootstrap** - `scripts/false_done_rate.py` adds `src/`
  to `sys.path` so a clean checkout can run the documented reproduce command.

## 0.3.1 - 2026-08-14

Correctness and security hardening, plus production hygiene on the self-hosted CI runner.

- **`showwork run --max-seconds N`** - wall-clock ceiling for the run wrapper; the
  child is terminated and `budget_exceeded` is recorded when the envelope trips
  (commit e8fa3fc).
- **ReDoS defense in `file_contains`** - regex evaluation is bounded against
  catastrophic backtracking; patterns exceeding the safety limit are rejected
  upfront (commit f8000bb).
- **Audit-report coloring** - a GREEN session no longer paints RED in the report
  header when the file also contains other sessions' retractions (commit d09027a).
- **Worktree receipt persistence** - claims recorded from a git linked worktree now
  persist correctly to the canonical `.showwork/` directory instead of the
  worktree-local path (commit 0873ca3).
- **CI runner optimization** - self-hosted WSL runner hygiene: cached workflow
  directories are pruned, lightweight checks run outside the machine build slot,
  and the local runner setup is optimized (commits 7e54596, a7013ea, 2d12d08).
- **Documentation** - added ARCHITECTURE.md situating showwork's layers (commit
  94a8348); pinned the verify action example to `@v0.3.0` instead of `@main`
  (commit ae4fe94); and positioned showwork against the "Code as Agent Harness"
  survey's verification problem (commit 59cb472).
- **Public calibration dashboard** - sanitized aggregate metrics page (commit
  5d6cb19).
- **Adoption example correction** - the retraction workflow now uses the
  shipped `--claim` flag instead of an unsupported `--claim-index` flag.
- **Frontmatter boundary hardening** - frontmatter checks require exact opening
  and closing delimiter lines, preventing malformed blocks from becoming proof.
- **Packaging metadata cleanup** - use the SPDX `MIT` license expression and
  explicit license file metadata, removing deprecated packaging warnings ahead
  of the 0.3.1 distribution build.
- **HTTP probe checker** - verify bounded HTTP(S) status and optional body
  evidence without following redirects; network checks are disabled by default
  in the GitHub Action.
- **Git state checker** - verify local clean/dirty status, exact branch, or a
  non-vacuous commit prefix using fixed Git queries.

All changes are backward-compatible. The ledger format (spec-v0.2) is unchanged.

## 0.3.0 - 2026-07-18

Adds the enforcement half. The ledger proved what an agent claimed; this stops
the agent before it does damage worth proving.

- **`showwork.guards`** - stuck detection over the tool-call stream. Three
  signatures: `repeat` (identical call, unchanged args), `alternation` (A-B-A-B
  that never converges), `no_progress` (consecutive calls that mutate nothing).
  Every trip returns a `StuckVerdict` carrying the evidence that justified it.
- **`showwork.control`** - Claude Code adapters. `PreToolUse` approval gates for
  risky actions (CI workflows, secrets, migrations, force-push, recursive force
  delete, publishing) and `PostToolUse` stuck-halt. Deterministic patterns, not
  a model judging a model.
- **`showwork.budgets`** - `RunBudget`: wall-clock, total tool-call, and
  per-tool rate ceilings, with an injectable clock so budgets are testable
  without sleeping.
- **`showwork.dashboard`** + `showwork dashboard [--serve]` - static runs /
  status / interventions / proof-of-work view. No service, no signup, no
  database. Serving binds loopback only; it renders real session ids and tool
  arguments.
- **`showwork guard --event pre|post`** - the hook entry point. One
  `settings.json` entry enables live enforcement; see `docs/live-enforcement.md`.
- **`scripts/replay_transcripts.py`** - replay recorded sessions through the
  detector to calibrate thresholds against your own workload.

### Calibration

Defaults come from replaying **4,674 recorded Claude Code sessions** (2,757 with
tool calls), not from fixtures:

| signature | flagged | read |
|---|---|---|
| `repeat` (3, window 12) | 14 (0.5%) | plausible true positives |
| `no_progress` (6) | 2,281 (82.7%) | noise |
| `alternation` (3) | 0 | never fired |

`no_progress` was written with a default of 6 and would have killed four out of
five real sessions - reading a dozen files before an edit is ordinary work, not
a stall. It is **off by default**, pinned by `test_no_progress_is_off_by_default`.
Every synthetic test passed while that default was wrong.

A mutation clears the detector window, so `edit -> test -> edit -> test` is never
killed: repeating a command after a real change is convergent work, repeating it
with nothing changed in between is a loop. That distinction is what a
dollar-metering gateway structurally cannot see.

### Deliberately absent

No token or cost budgets. Claude Code hooks receive no usage data
(anthropics/claude-code#11008), and Anthropic's gateway and Cloudflare AI Gateway
both enforce spend natively and for free.

The guard fails open on its own internal errors. A guard that crashes the agent
it protects is a worse outage than the loop it watched for.

- **Cross-implementation dialect freeze**: the Python reference auditor and
  `js/showwork-audit` diverged on hostile/degenerate input because they used
  different JSON and line-segmentation dialects. Python `json.loads` accepted
  the bare tokens `NaN`/`Infinity`/`-Infinity` (which `JSON.parse` rejects), and
  `str.splitlines()` split on U+2028/U+2029/U+0085/VT/FF/FS-RS and a lone CR
  (which a `JSON.parse`-based reader never treats as a line boundary). A record
  with a raw U+2028 inside a JSON string, or non-strict number literals, audited
  to different verdicts in each implementation. Both now split on `\r?\n` only
  and reject non-standard JSON constants as parse errors (`audit.py` and
  `ledger.py` share `split_record_lines`/`strict_json_loads`). Four new frozen
  conformance fixtures (`nonfinite-constant`, `u2028-in-string`, `lone-cr`,
  `nlcr-break-numbering`) bind both implementations verdict-for-verdict; SPEC.md
  "Storage and framing" now specifies the split rule and the strict dialect. No
  record-format change; well-formed linear ledgers audit identically.
- **Fork-tolerant audit**: concurrent sessions appending in separate git
  worktrees and merging produce a *fork* — two record blocks chaining off the
  same parent line — which a linear walk mis-read as a chain break (RED). The
  audit now accepts a `prev` that re-anchors to any earlier line as a fork
  (GREEN), reports the fork count and every branch head, and still goes RED on
  real tampering, deletion, reorder, or an unchained append. `showwork audit
  --strict` forbids forks for repos that want single-history. A `.gitattributes`
  `merge=union` stanza makes concurrent appends concatenate instead of writing
  conflict markers. No record format change; existing linear ledgers audit
  identically. Mirrored in `js/showwork-audit`; two new conformance fixtures
  (`forked`, `forked-tampered`) bind both implementations. Rationale and the
  2026-07-16 bmdpat incident: docs/concurrency.md.

## 0.2.0 (2026-07-16)

Five moves, one arc: provable -> enforced -> ubiquitous -> famous -> paid.

- **Integrity chain (`spec-v0.2`)**: every appended record carries `prev`
  (SHA-256 of the previous record line; EOL-agnostic; per-file genesis
  anchor). New `showwork audit` re-derives every chain: tampering, deletion,
  or unchained appends RED at the exact line; per-file head hashes let one
  published hash anchor all history behind it. Pre-chain (v0.1) records are
  anchored by the first chained append.
- **CI gate**: `actions/verify` composite GitHub Action - fails a job on
  chain break, failed session claims, missing exit-gate close, or a
  `--no-verify` bypass stamp. Installs from its own ref. Fork-PR safety via
  `SHOWWORK_NO_COMMANDS` (command checks refuse to execute repo code and the
  verdict degrades honestly to YELLOW). Own CI dogfoods it.
- **Universal wrapper**: `showwork run --session S [--gate] -- <cmd>` wraps
  any agent process in a session; gate mode exits 2 on "command says
  success, receipts say RED".
- **Second implementation**: `js/showwork-audit`, a zero-dependency Node
  auditor for the spec's reading half; 8 frozen conformance fixtures bind
  both implementations verdict-for-verdict.
- **False Done Rate**: `scripts/false_done_rate.py` + pre-registered
  methodology (docs/false-done-rate.md) + real day-0 fleet report: 21
  eligible sessions, 42.9% contained a false done - every one caught by the
  gate (docs/false-done-rate-day0.md).
- **Evidence packs**: `scripts/evidence_pack.py` maps date-ranged,
  chain-verified receipts to EU AI Act Art. 12/26(6), SOC 2 CC8.1/CC7.x,
  HIPAA 164.312(b)/164.316(b); refuses tampered ledgers; `--redact`
  (docs/compliance.md + a real sample pack).

Suite: 75 tests. Every phase closed through the exit gate; the ledger's own
history now includes the gate refusing its author's mangled claim twice
during phase 1 - dogfood at its most literal.

## 0.1.0

- Add six deterministic claim checkers with anti-vacuous validation.
- Add append-only claims, retractions, and session lifecycle records.
- Add a clean-finish exit gate that refuses failed RED claims.
- Add a Claude Code/Codex-compatible Stop-hook observer.
- Publish the portable `spec-v0.1` ledger specification and conformance map.
- Publish a sanitized, reproducible production case study.
- Add self-hosted GitHub Actions CI that verifies the committed genesis receipt.
