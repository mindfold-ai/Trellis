# Design: Multi-Platform Lifecycle Hooks & Generic Subagent Injection (#75)

## 1. Template Wiring Changes

### 1.1 `packages/cli/src/templates/codex/hooks.json`
- Add `SessionStart` without a narrow matcher so both `startup` and `resume` invoke `{{PYTHON_CMD}} -X utf8 .codex/hooks/session-start.py` with `timeout: 30` (meets `MIN_SESSION_START_S = 30` in `hook-timeouts.test.ts`).
- Remove `"matcher": "^(?:trellis-implement|trellis-check|trellis-research)$"` from `SubagentStart` so all Codex subagent types (`trellis-*`, `default`, `explorer`, custom roles) trigger `inject-subagent-context.py`.
- Keep `UserPromptSubmit` unchanged.

### 1.2 `packages/cli/src/templates/codex/hooks/session-start.py`
- Harden project-root discovery to walk up from `hook_input.get("cwd")` / `"."` via `_find_trellis_project_dir(...)` (matching `shared-hooks/session-start.py`) while keeping exact fallback to `first_resolved or Path(".").resolve()` when `.trellis` is absent, and guarding against non-string/null `cwd` values.

### 1.3 `packages/cli/src/templates/claude/settings.json`
- Add a fourth `SessionStart` entry with `"matcher": "resume"` invoking `{{PYTHON_CMD}} .claude/hooks/session-start.py` with `"timeout": 30`.
- Keep existing `startup`, `clear`, `compact`, `PreToolUse` (`Task`, `Agent`), and `UserPromptSubmit` entries unchanged.

## 2. Generic Subagent Context Injection (`packages/cli/src/templates/shared-hooks/inject-subagent-context.py`)

### 2.1 Role Classification & Platform Boundaries
- Replace the hard-gate whitelist semantics of `AGENTS_ALL` with `KNOWN_TRELLIS_AGENTS = (AGENT_IMPLEMENT, AGENT_CHECK, AGENT_RESEARCH)` (used strictly to dispatch role-specific task/spec/research context, never to block generic roles on enabled platforms).
- Define `GENERIC_SUBAGENT_PLATFORMS = ("codex", "claude", "antigravity")`.
  - Cursor (and untouched platforms such as CodeBuddy, Droid, Kiro, ZCode) keep their existing behavior for non-`trellis-*` subagents (`_exit_passthrough`), satisfying "不修改 Cursor 现有 hook 行为" and preserving the existing Cursor generic-subagent regression test.
- Improve `_detect_platform(input_data)`:
  - Check `script_parts` for `.codex` as well as `.claude` / `.agents` / etc.
  - On `SubagentStart`, prefer `.codex` if present in `script_parts`, check `.claude` if present in `script_parts` or `CLAUDE_PROJECT_DIR` when not under `.codex`, and default to `"codex"` so both Codex and (if ever invoked) Claude `SubagentStart` resolve accurately.

### 2.2 Generic Subagent Context Payload
Helper functions:
- `get_generic_subagent_context(repo_root: str, subagent_type: str, active_task_dir: str | None = None, caller_workspace: str | None = None, task_workspace: str | None = None) -> str`
  - Only runs when `(Path(repo_root) / DIR_WORKFLOW).is_dir()` is true (no-op in non-Trellis repos).
  - Emits a concise, role-neutral block starting with `<!-- trellis-hook-injected -->`:
    - `# Trellis Workspace Context`
    - `Subagent role: <subagent_type>`
    - `Workspace: <repo_root>` (or `Caller workspace` + `Task workspace` when they differ)
    - Optional `Active task: <active_task_dir>` ONLY when an active task resolved cleanly (non-stale, no error); omitted when no task is active. Never loads `implement.jsonl` / `check.jsonl` and never emits `delivery_selection_required` or `Trellis task binding error` for generic roles.
    - Concise spec discovery pointer: `.trellis/spec/` (with 1-line top-level subdirectory list if present) and `python3 ./.trellis/scripts/get_context.py --mode packages`, plus `.trellis/workflow.md` if present.
    - Neutral guidance: follow the caller's delegated instructions directly; consult `.trellis/spec/` on demand.
  - Strictly avoids mentioning `trellis-implement`, `trellis-check`, `trellis-research`, or adding budgets/ledgers/guards.
- `build_generic_subagent_prompt(original_prompt: str, context: str) -> str`
  - Prepends `context` before `original_prompt` separated by `---` (or returns `context` alone if `original_prompt` is empty).

### 2.3 Per-Platform Dispatch Flow
1. **Codex `SubagentStart`** (`_handle_codex_subagent_start`):
   - Extract raw `agent_type` (fallback `"default"` if empty).
   - If `agent_type in KNOWN_TRELLIS_AGENTS`: execute the exact existing known-role path (requires valid `parent_session_id`, strict `allow_single_session_fallback=False, allow_environment_context=False`, Delivery checks, role context + `build_codex_subagent_context`).
   - Otherwise (non-`trellis-*` role):
     - Find `repo_root` (from `cwd` -> `os.getcwd()`). Return silently if not a Trellis repo.
     - Best-effort active task lookup ONLY when `parent_session_id` is present, still strictly with `allow_single_session_fallback=False, allow_environment_context=False` so unrelated Codex sessions never leak. If absent/stale/error, leave `active_task_dir = None`.
     - Emit `{"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": context}}`.
2. **Claude Code `PreToolUse` (`Task` | `Agent`)**:
   - Extract `subagent_type` from `tool_input`; if empty on `Task`/`Agent` and `platform == "claude"`, default to `"general-purpose"`.
   - If `subagent_type in KNOWN_TRELLIS_AGENTS`: exact existing path unchanged.
   - Else if `platform in GENERIC_SUBAGENT_PLATFORMS`:
     - Guard idempotency (`<!-- trellis-hook-injected -->` in `original_prompt` -> `_exit_passthrough`).
     - Resolve `repo_root`; if no `.trellis/` dir -> `_exit_passthrough`.
     - Best-effort active task lookup (ignore errors/stale, never block); build concise generic prompt via `build_generic_subagent_prompt` and emit via `_updated_prompt_output`.
3. **Antigravity `PreToolUse` (`invoke_subagent`)**:
   - Parse `toolCall.name == "invoke_subagent"` -> `(TypeName, Prompt, args)`; non-`invoke_subagent` tools return `""` and hit `_exit_passthrough("antigravity")` -> `{"decision": "allow"}`.
   - Even malformed/non-dict stdin when detected as Antigravity (via `.agents` in `sys.argv[0]` or env) exits via `_exit_passthrough("antigravity")` -> `{"decision": "allow"}`.
   - Known Trellis roles keep exact existing behavior (`trellis-implement`/`trellis-check` require active task, `trellis-research` works without active task).
   - Non-`trellis-*` roles (e.g. `self`, `research`, `browser`, `image-generator`, custom roles) get concise generic workspace context via `{"decision": "allow", "overwrite": {"Prompt": ...}}` without requiring an active task.
   - Already-injected prompts pass through with `{"decision": "allow"}` (no `overwrite`).

## 3. `init` / `update` / `uninstall` & `.template-hashes.json`
- `.codex/hooks.json` and `.codex/hooks/session-start.py` are already collected by `collectCodexTemplates()`, hashed into `.template-hashes.json`, protected on `update`, and scrubbed on `uninstall` via `scrubHooksJson(..., "nested")`.
- `.claude/settings.json` is already collected by `collectClaudeTemplates()`, hashed into `.template-hashes.json`, protected on `update` (preserving `statusLine` and user modifications), and scrubbed on `uninstall` via `scrubHooksJson(..., "nested")`.
- `.agents/hooks.json` preserves user top-level hook blocks and `trellis.enabled` on `init`/`update` and scrubs only `"trellis"` on `uninstall`.
- `.cursor/hooks.json` remains untouched.
- Add dedicated multi-platform `init`/`update`/`uninstall` user-hook preservation tests covering Antigravity, Claude, Codex, and Cursor.
