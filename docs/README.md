# showwork documentation

- [Project-local host recipes](host-recipes.md): Codex skill, bounded native Stop
  observation, preview/uninstall and explicit actual-host proof limits.

Start with the [README](../README.md). It leads with `showwork init`, then a
failed close and recovery in an empty directory.

## Learn by running it

- [Acceptance review](acceptance-review.md): identify fixture inputs and catch
  empty-write or cache-only implementations before trusting a passing close.

- [Python quickstart](quickstart-python.md): an example that works across shells.
- [Behavior quickstart](quickstart-behavior.md): a broken function, a refused close, repair, and a fresh rerun.
- [Codex to Claude handoff](handoff.md): a later process reads the receipt and does not inherit the close.
- [Cursor walkthrough](walks/cursor.md): integrate receipts into a coding session.
- [Claude Code adapter](claude-code.md): hook setup and its limits.

## Complete a task

- [Gate CI on receipts](ci.md)
- [Lock the checks and refuse weakened tests](locked-checks.md)
- [Wrap agent commands](adapters.md)
- [Keep concurrent writers separate](concurrency.md)
- [Adopt showwork across repositories](fleet-adoption.md)
- [Migrate damaged legacy ledgers](legacy-baseline.md)

## Look up the contract

- [Ledger specification](../SPEC.md): records, check shapes, integrity, and lifecycle.
- [require and claim flags](cli-check-flags.md): supported combinations and rejected extras.
- [Source metadata](../pyproject.toml): branch version and Python support.
- [Public Python API](../src/showwork/__init__.py)
- [Changelog](../CHANGELOG.md)
- Run `showwork --help` and `showwork <command> --help` for your installed CLI.

## Understand the evidence

- [Run three failure/repair examples](../examples/proof-kit/README.md)

- [Evidence scope and failure case](evidence-scope.md)
- [Process-free receipt readers and capability limits](readers.md)
- [Offline suite references, installed-package proof and BMD handoff](suite-evidence.md)
- [Historical suite reference proposal](suite-contract-proposal.md)
- [Current adoption, competitive replay and remaining roadmap gates](reports/roadmap-readout-20261003.md)
- [Release-announcement source review and approval packet](release-announcement-review.md)
- [Case study](case-study.md)
- [False Done Rate method](false-done-rate.md)
- [Evidence packs and their limits](compliance.md)
- [SW-02 benchmark vs pytest and Agent Verify](reports/sw-02-benchmark/README.md)
- [Opt-in pilot](pilot.md) and the [SW-04 count](reports/sw-04-pilot/README.md)

## Keep documentation current

- [Review release candidates without publication](release-candidates.md)

Change the guide with the feature. Link to the specification and package
metadata instead of repeating versions and defaults. Keep historical
measurements dated and separate from installation instructions.

CI executes the README quickstart and checks local links through
`tests/test_documentation.py`. It also runs the existing quickstart,
packaging, and specification tests. See [CONTRIBUTING.md](../CONTRIBUTING.md)
for the full suite and receipt requirements.
