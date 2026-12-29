# PRD: Multi-Platform Lifecycle Hooks & Generic Subagent Injection (Issue #75)

## Source
- Repository: `castbox/Trellis`
- Issue: `#75` (`exact_source`)
- Base: `origin/main` (`51c4adcfa9358bc0994bd42258fae6fb8a67c222`)

## Problem Statement
1. **Asymmetric SessionStart lifecycle hooks**:
   - `packages/cli/src/templates/codex/hooks.json` registers only `UserPromptSubmit` and `SubagentStart`, omitting `SessionStart` (even though `packages/cli/src/templates/codex/hooks/session-start.py` is bundled and Codex natively supports `SessionStart` on both `startup` and `resume` with a stable `session_id`).
   - `packages/cli/src/templates/claude/settings.json` registers `SessionStart` matchers for `startup`, `clear`, and `compact`, omitting `resume` (Claude Code `--resume` triggers `SessionStart` with `source=resume`).
2. **Hardcoded subagent role whitelist**:
   - `packages/cli/src/templates/codex/hooks.json` restricts `SubagentStart` via `matcher: "^(?:trellis-implement|trellis-check|trellis-research)$"`.
   - `packages/cli/src/templates/shared-hooks/inject-subagent-context.py` gates all subagents behind `AGENTS_ALL = (AGENT_IMPLEMENT, AGENT_CHECK, AGENT_RESEARCH)`, preventing generic/unknown subagent roles (Codex `default`/`explorer`, Claude `Explore`/`general-purpose`, Antigravity non-`trellis-*` roles) from receiving concise general workspace context.

## Goals & Scope
1. Register `SessionStart` in `packages/cli/src/templates/codex/hooks.json` invoking `{{PYTHON_CMD}} -X utf8 .codex/hooks/session-start.py` (timeout `30`) so Codex receives consistent session context on both `startup` and `resume`.
2. Add the `resume` matcher to `SessionStart` in `packages/cli/src/templates/claude/settings.json` invoking `{{PYTHON_CMD}} .claude/hooks/session-start.py` (timeout `30`).
3. Remove `SubagentStart.matcher` from `packages/cli/src/templates/codex/hooks.json` and decouple `packages/cli/src/templates/shared-hooks/inject-subagent-context.py` from the `AGENTS_ALL` hard whitelist:
   - Known Trellis roles (`trellis-implement`, `trellis-check`, `trellis-research`) keep existing task/spec/research context injection unchanged.
   - Generic / non-`trellis-*` roles across Codex, Claude Code, and Antigravity receive concise generic workspace context without forging Trellis roles and without requiring an active Task.
   - Antigravity `PreToolUse(invoke_subagent)` always returns explicit `{"decision": "allow"}` (with `overwrite.Prompt` when injecting).
4. Maintain `init`/`update`/`uninstall` template management and `.template-hashes.json` protection, preserving user custom hooks across Antigravity, Claude, Codex, and Cursor.

## Explicit Non-Goals
- No call budgets, activity-time/compaction counters, message quota ledgers, `20+3` wind-down interception, `handoff-write` alternate handoff storage, `30 KB` large-file read blocking, or cross-platform `spawn` parameter interception.
- Do not change Cursor's existing hook behavior (including generic Cursor subagents remaining untouched).
- Keep `.trellis/scripts/` and `packages/cli/src/templates/trellis/scripts/` zero-diff (`diff -rq .trellis/scripts packages/cli/src/templates/trellis/scripts -x __pycache__`).
- Preserve Issue #73's platform detection and Antigravity camelCase protojson protocol (`rootConversationId != conversationId` returning `{}` on `SessionStart` / `PreInvocation`).

## Acceptance Criteria
1. **Consistent SessionStart injection**: Unit tests and live host verification confirm Codex (`startup` and `codex exec resume`) and Claude Code (`startup` and `--resume`) trigger `SessionStart` and emit expected context; Antigravity main/sub-session `SessionStart` and `PreInvocation` regressions pass.
2. **All-role generic subagent injection**: After removing `SubagentStart` matcher and `AGENTS_ALL` gating, Codex `default`, Claude `Explore`, and Antigravity non-`trellis-*` roles receive concise generic context without being forged as `trellis-implement`/`trellis-check` and without requiring an active task; all Antigravity `PreToolUse` responses explicitly include `"decision": "allow"`; existing `trellis-implement`, `trellis-check`, `trellis-research` behavior passes full regression; Cursor generic subagent behavior remains unchanged.
3. **Engineering & upgrade gates**:
   - `diff -rq .trellis/scripts packages/cli/src/templates/trellis/scripts -x __pycache__` has zero diff.
   - `pnpm typecheck && pnpm lint && pnpm build && pnpm test` and `pnpm --filter @mindfoldhq/trellis lint:py` all pass.
   - `init` / `update` / `uninstall` user-hook preservation regressions pass across Antigravity, Claude, Codex, and Cursor.
