# Execution
1. Add immutable object resolution and isolated checkout facts, then wire create and shared collision rules in both script trees.
2. Run real Git CLI regressions for counts, dirty and special checkouts, historical objects, errors and no writes. Compare identical fixtures with 313ff7a0.
3. Verify with pnpm --filter ./packages/cli exec vitest run test/scripts, repository CI and diff -rq .trellis/scripts packages/cli/src/templates/trellis/scripts -x __pycache__. Review independently, update the lifecycle spec and submit for merge review. Stop before merge.

## Verification
- Implementation 97ada3fe, PR https://github.com/castbox/Trellis/pull/81 against main at 313ff7a0. Independent review fixed multiline project paths and ran 64 focused checks.
- Run `python3 packages/cli/test/scripts/fixtures/create_counts.py <scripts>` on each version. Five worktrees, twenty tips, two trees and one hundred shared archive blobs gave 20 → 2 recursive expansions, 500 → 0 disk reservations and 100 → 100 blob bodies. Three local create times in seconds were 0.798/0.768/1.442 and 0.663/0.602/0.915. No timing threshold.
- Build, lint, typecheck, Python static checks (0 errors), script parity and diff checks passed. Full pre-commit with Node 20 / Python 3.9 passed 2528 CLI and 531 Core tests, one Core skip. Isolated host session variables and disabled Git background maintenance for the test process after observing fixture cleanup races.
- Remote checks belong to the current PR head. Merge and release remain outside this task.
