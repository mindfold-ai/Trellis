1. Reproduce on fef7ac6e, fix both object readers and exercise mixed batches.
2. Exercise standalone create against failed refs, corrupt trees, foreign Git state, nested gitlinks and special checkouts. Check that deleting specific gates causes regressions.
3. Run focused Vitest, independent review, lint, type checks, build, full tests, script diff and PR CI. Revert follow-up together if needed.

## Results at e8410647
- Reproduced the external prefix failure on fef7ac6e with Git 2.54. The same CLI invocation now creates the task. A nested metadata gitlink with an unavailable target still blocks creation.
- The four script suites passed 76 tests. Independent checks ran the 49 object, worktree and identity tests with Git 2.54 and 2.56. The 65-commit fixture asserts 128 and 2 batch requests and verifies every resolved pair.
- In disposable copies, removing each of the six isolated environment arguments, disabling checked ref enumeration, skipping lost-tree validation or removing each of eight checkout guards independently failed the matching test. The original controls passed.
- Full local pre-commit passed 2540 CLI and 531 Core tests with one Core skip. Build, lint, type checks and script parity passed. Check the latest PR 81 head for remote CI.
