# Execution
1. Factor scan and creation boundaries in both script trees. Compare candidates on identical fixtures and select by correctness and observed cost.
2. Exercise real CLI and Python callers, error provenance, context lifetime and object/process counts. Run pnpm --filter ./packages/cli exec vitest run test/scripts and repository CI.
3. Review independently, document public contract and measured evidence. Verify diff -rq .trellis/scripts packages/cli/src/templates/trellis/scripts -x __pycache__ and git diff --check. Commit and submit against main. Stop before merge.

## Reproduction
Run from the repository root on an idle host. This is a manual measurement, with no CI timing threshold.

```sh
bench=$(mktemp -d)
mkdir "$bench/base"
git archive 5bac960a .trellis/scripts | tar -x -C "$bench/base"
fixture=packages/cli/test/scripts/fixtures/create_scale.py
python3 -B "$fixture" setup "$bench/repo"
python3 -B "$fixture" baseline "$bench/repo" "$bench/base/.trellis/scripts"
python3 -B "$fixture" reuse "$bench/repo" "$bench/base/.trellis/scripts"
python3 -B "$fixture" direct "$bench/repo" .trellis/scripts
```

The same 350 checkouts (349 detached) contain 500 archived records each. 1,250 local and 1,250 remote-tracking refs point at distinct commits sharing two task trees. Time covers the scan only. Count Git launches with Python audit events and count blob bodies as observed by the reader. B substitutes verified registration links in this ordinary fixture for per-worktree identity processes while retaining #80 clean checks. A reads live disk with four workers, consumes results in workspace order and checks the requested directory too. Both retain batched object reads.

| Darwin arm64, Python 3.15.3, Apple Git 2.54 | Seconds | Git | Tree expansions | Bodies / unique blobs |
| --- | ---: | ---: | ---: | ---: |
| 5bac960a | 44.02 | 1448 | 2 | 500 / 500 |
| B, clean-tree reuse prototype | 36.60 | 1099 | 2 | 500 / 500 |
| A, selected | 7.67 | 49 | 2 | 500 / 500 |

A trades 175,000 disk reads for removal of ordinary per-checkout Git launches. Serial disk trials took 16.64–20.16 s. Storage and competing load affect elapsed time.

## Local verification
Implementation 2f2af4ad against main 5bac960a. Independent review identified a copied Git pointer that could write an unregistered checkout. The writer now verifies its backlink. The full installation suite exposed an omitted template registration. A manifest assertion and real installs with legacy and schema 2 both verify the fix.

- Node 20 / Python 3.9 pre-commit passed 2544 CLI and 531 Core tests with one Core skip. Host session variables were isolated for test processes.
- pnpm typecheck, lint, build, Python syntax, basedpyright (0 errors, 48 warnings), build artifacts, script parity and diff checks passed.
- Review remote checks on the PR head before merge. No downstream adoption or release.
