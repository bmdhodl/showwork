# showwork build plan

## One-command first value — 2026-10-23  [status: in progress]

- [x] `showwork init` detects an obvious test command and writes a default contract (#178)
- [x] `start` / `finish` apply that contract so a close can PASS or REFUSE without `require` / `claim`
- [x] #205 follow-up: only `start` binds the contract (the committed copy); verify, finish and
  gate refuse a session whose `tests` requirement is missing or differs from the contract at
  `--base` or `HEAD`; the runner refuses links, ignores programs inside the project, and runs
  only the bound command
- [x] #216 review round 1: the runner never searches a `PATH` entry inside the project, even
  through a link; a `HEAD` that Git cannot read fails the check; SPEC and README name the
  honest sessions that the binding refuses
- [x] #216 review round 2: on Windows, the CLI turns off the current-directory program search
  for itself and its commands (`git.exe`, and `node.cmd` under npm's `cmd.exe`); an unborn
  branch must be a missing ref under `refs/heads/`; a missing Git is named in the refusal
- [x] Tests cover detection, idempotency, no-overwrite, and fail-then-pass finish
- [x] PR for #178 (do not merge)

## #179 lock checks and refuse weakened tests — 2026-10-22

- [x] `showwork lock` freezes declared requirements and their files
- [x] `tests_intact` refuses deleted tests, new skip/xfail, and assertion drops
- [x] Same-session rewrite of a covered test plus code change is REFUSED in a
  locked or `tests_intact` session, judged against the session-start copy
  of the test file
- [x] Honest session that adds tests still PASSes
- [x] Reviewed under the owner's 2026-12-15 delegation to review and decide
  open PRs: two review passes, then the session-start base fix (no publish)

## v0.6.6 release — 2026-10-05  [status: released]

- [x] Merging main no longer fails the agent's gate (#166); summary dedupe (#167)
- [x] `init --ci` pins `actions/verify` to `19f249f`
- [x] Slop scan passed at 0.0 for notes, X, LinkedIn, video lines and alt text
- [x] HDR10 and SDR release video, story run on PyPI 0.6.5 and 0.6.6
- [x] Tag v0.6.6, PyPI, GitHub release (`docs/reports/release-0.6.6/`)
- [ ] Posts for 0.6.6 (drafts only; owner approves)

## v0.6.5 release — 2026-09-27  [status: released]

- [x] Stop hook binds to the task session; one verdict per change, not one per turn
- [x] Slop scan passed at 0.0 for notes, X, LinkedIn, and every image string
- [x] Tag v0.6.5, PyPI, GitHub release, posts (`docs/reports/release-0.6.5/`)

## v0.6.4 release — 2026-09-22  [status: released]

- [x] Slop scan passed at 0.0 for notes, X, LinkedIn, video lines, and the README line
- [x] HDR demo encoded with hevc_nvenc on the 5090
- [x] Tag v0.6.4, PyPI, GitHub release
- [ ] Posts for 0.6.4 (not confirmed in this repo)

## SW-06 Codex-to-Claude handoff — 2026-09-21  [status: merged]

- [x] Example: Codex records a check and its limit; a second process reads it
- [x] Changed code, missing evidence, a superseded decision, and a bad session stay unapproved
- [ ] PR + second-model QA for #91 (no PyPI tag)

## SW-05 receipt explanations — 2026-09-21  [status: merged]

- [x] Text and JSON share requirement, check, scope, result, evidence, revision
- [x] Separate rerun, integrity, disabled checks, and unknown evidence
- [x] Incomplete receipts stay unverified; share text redacts paths and secrets
- [x] PR + second-model QA for #90 (no PyPI tag)

## SW-04 opt-in pilot — 2026-09-21  [status: merged]

- [x] Public pilot report form
- [x] Opt-in page; no cold outreach
- [x] Readout publishes 0/3 and 0/2; issue #64 is not an activation
- [x] PR + second-model QA for #89 (no PyPI tag)

## SW-03 behavior quickstart — 2026-09-20  [status: merged]

- [x] Document fail / repair / rerun on Windows and Linux
- [x] Tests for refusal, recovery, and a fresh checkout
- [x] PR + second-model QA for #88 (no PyPI tag)

## SW-02 benchmark — 2026-09-18  [status: merged]

- [x] Freeze eight cases in `examples/sw-02-bench/`
- [x] Measure pytest, showwork, and Agent Verify 1.2.0
- [x] Label Agent Receipts and native hooks untested
- [x] Choose undeclared deletion as the measured advantage
- [x] PR + second-model QA for #87 (no PyPI tag)

## SW-01 CLI contract — 2026-09-18  [status: merged]

- [x] Reject `--absent` on `file_exists` and extra check keys at record time
- [x] Flag truth table in `docs/cli-check-flags.md`
- [x] Qualify pytest plugin, JS reader, and compliance wording
- [x] PR + second-model QA for #86

## v0.6.3 require flags — 2026-09-17  [status: published 0.6.3]

- [x] `require` uses the same check flags as `claim`
- [x] `--check-json` stays optional
- [x] README, Cursor walk, agent prompt, and Cursor rule declare require before claim
- [x] Advertised require lines have no JSON braces (PowerShell-safe)
- [ ] Owner: publish 0.6.3, tag `v0.6.3`, GitHub release
- [ ] Owner: post LinkedIn / X from `docs/reports/release-0.6.3/`

## v0.4.0 stranger onboarding — 2026-09-03  [status: released]

- [x] README quickstart refuses in an empty directory, then recovers
- [x] `python -m showwork` (`__main__.py`)
- [x] issue #64 undeclared delete/edit is RED (`spec-v0.4` tree snapshot)
- [x] `showwork init` for Cursor, Claude Stop hook, docs/ci draft
- [x] pytest plugin, opt-in `--showwork-session`
- [x] `docs/walks/cursor.md`, `docs/ci/verify.yml`, launch drafts
- [x] Owner: publish 0.4.0, tag, GitHub release

## BMD supervisor overlay — 2026-09-03  [status: in tree]

- [x] `showwork.receipts` read-only overlay (verified/claimed/failed/unknown)
- [x] `showwork receipts --json|--html`
- [x] Dispatch env + prompt helpers; no `--gate`
- [x] `examples/bmd/` pin, hiddenimports, copy-paste for the private BMD repo
- [x] Track remaining BMD work as a vault request (`docs/requests/bmd-overlay-receipts.md`), not GitHub Projects
- [ ] BMD repo: import overlay in `lab/verification_badges.py` (private; vault card is the tracker)

## v0.2 five phases — DONE (2026-07-16)

See git history / CHANGELOG 0.2.0.

## Exit criteria (0.6.3)

- [x] Full suite green
- [x] Session `cursor-require-flags-063` closed GREEN through the gate
