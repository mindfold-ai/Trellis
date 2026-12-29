# PRD: Fix Two Upstream P1 Defects in Generic Subagent Hook Injection (Refs #75)

## Source
- Repository: `castbox/Trellis`
- Issue: `Refs #75` (`reference_only` — Issue #75 is already closed; do not reopen)
- Base: `origin/main` (`d58304c6617ef5e5fbf4fc1509decaf2c5ca3cb9`)

## Requirements

### P1-1: Prevent cross-session task bleed in Claude Code / Antigravity generic subagent `PreToolUse`
- In `packages/cli/src/templates/shared-hooks/inject-subagent-context.py` (`main()`, `PreToolUse` generic subagent branch): pass `allow_environment_context=False` to `_resolve_optional_generic_task(...)` (consistent with Codex `SubagentStart`), so ambient `TRELLIS_CONTEXT_ID` cannot override `platform_input` (`session_id` / `conversationId`) and borrow another session's task.
- Add regression tests covering both Claude Code and Antigravity generic subagents when an external `TRELLIS_CONTEXT_ID` is present in the environment (both when the current session is unbound and when the current session has its own bound task).

### P1-2: Pass through Antigravity non-workspace built-in subagents (`browser`, `image-generator`) without rewriting `Prompt`
- In `packages/cli/src/templates/shared-hooks/inject-subagent-context.py`: when `platform == "antigravity"` and `subagent_type` is `"browser"` or `"image-generator"`, immediately call `_exit_passthrough(platform)` (outputs `{"decision": "allow"}` without `overwrite.Prompt`).
- Preserve generic workspace context injection for `self`, `research`, and custom non-`trellis-*` workspace roles.
- Update `.trellis/spec/cli/backend/platform-integration.md` (around L242) to document this exact contract.
- Update `packages/cli/test/templates/antigravity.test.ts` and `packages/cli/test/templates/lifecycle-hooks-multiplatform.integration.test.ts` to cover `browser` / `image-generator` passthrough (with and without an active task) and `self` / `research` / custom workspace role injection.

## Constraints
- Preserve non-defensive design boundaries (no locks, budgets, ledgers, or fallback state machines).
- Keep `.trellis/scripts` and `packages/cli/src/templates/trellis/scripts` zero-diff.
- PR body references `Refs #75` only (never `Closes #75` / `Fixes #75`).
- Stop before PR merge for coordinator disposition.
