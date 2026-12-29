# Implementation Plan: Issue #75

## Ordered Checklist
1. Update `packages/cli/src/templates/codex/hooks.json`:
   - Register `SessionStart` (`{{PYTHON_CMD}} -X utf8 .codex/hooks/session-start.py`, `timeout: 30`).
   - Remove `SubagentStart.matcher`.
2. Harden CWD root discovery in `packages/cli/src/templates/codex/hooks/session-start.py` (`_find_trellis_project_dir`, null/non-string `cwd` safety).
3. Update `packages/cli/src/templates/claude/settings.json`:
   - Add `SessionStart` entry with `"matcher": "resume"` (`timeout: 30`).
4. Update `packages/cli/src/templates/shared-hooks/inject-subagent-context.py`:
   - Replace `AGENTS_ALL` hard whitelist with `KNOWN_TRELLIS_AGENTS` + `GENERIC_SUBAGENT_PLATFORMS = ("codex", "claude", "antigravity")`.
   - Implement `get_generic_subagent_context` and `build_generic_subagent_prompt`.
   - Support generic non-`trellis-*` roles in `_handle_codex_subagent_start` and `main()` (`PreToolUse`) for Codex, Claude Code, and Antigravity without requiring an active Task and without forging Trellis roles.
   - Ensure every Antigravity `PreToolUse` exit explicitly emits `{"decision": "allow"}` (with `overwrite.Prompt` when injecting).
   - Keep Cursor non-`trellis-*` subagents untouched.
5. Update existing unit/regression tests and add thorough new tests:
   - `packages/cli/test/templates/codex.test.ts` (SessionStart registration, SubagentStart without matcher, CWD discovery / startup+resume behavior)
   - `packages/cli/test/templates/claude.test.ts` (`resume` matcher in SessionStart + Claude generic `Explore`/`general-purpose` PreToolUse injection)
   - `packages/cli/test/templates/hook-timeouts.test.ts` (enable Codex `SessionStart` timeout >= 30s check)
   - `packages/cli/test/templates/antigravity.test.ts` (non-`trellis-*` generic injection with explicit `decision: "allow"` + `overwrite.Prompt`, idempotency, non-`invoke_subagent` passthrough, known `trellis-*` regressions)
   - `packages/cli/test/regression.part-01.ts` (Claude SessionStart includes `resume`)
   - `packages/cli/test/regression.part-03.ts` (Codex generic `SubagentStart` receives concise generic context without forging `trellis-*` and without requiring an active task; Cursor generic subagent remains silent)
   - Multi-platform `init`/`update`/`uninstall` user-hook preservation test covering Antigravity, Claude, Codex, and Cursor.
6. Update docs/specs where contracts changed:
   - `.trellis/spec/cli/backend/platform-integration.md`
   - `packages/cli/src/configurators/codex.ts` comments (if describing hooks.json)
7. Run all validation gates:
   - `diff -rq .trellis/scripts packages/cli/src/templates/trellis/scripts -x __pycache__` (zero diff)
   - `pnpm --filter @mindfoldhq/trellis lint:py` (basedpyright)
   - `pnpm typecheck && pnpm lint && pnpm build && pnpm test`
   - Live host verification on `codex` (startup + `codex exec resume`) and `claude` (startup + `--resume`) in temporary isolated fixtures.
8. Independent code review (fresh subagent review of full diff against Issue #75 & specs).
9. Archive/update task state cleanly, commit, push branch, and create PR targeting `main`. Stop before PR merge.
