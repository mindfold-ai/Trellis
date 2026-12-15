#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Multi-Platform Sub-Agent Context Injection Hook

Injects task-specific context when sub-agents (implement, check, research) are spawned.

Core Design Philosophy:
- Hook is responsible for injecting all context, subagent works autonomously with complete info
- Each agent has a dedicated jsonl file defining its context
- No resume needed, no segmentation, behavior controlled by code not prompt

Trigger: PreToolUse (before Task tool call)

Context Source: Trellis active task resolver points to task directory
- implement.jsonl - Implement agent dedicated context
- check.jsonl     - Check agent dedicated context
- prd.md          - Requirements document
- design.md       - Technical design for complex tasks
- implement.md    - Execution plan for complex tasks
- codex-review-output.txt - Code Review results
"""
from __future__ import annotations

# IMPORTANT: Suppress all warnings FIRST
import warnings
warnings.filterwarnings("ignore")

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, NoReturn

# Context injection is read-only, including import caches in a user workspace.
sys.dont_write_bytecode = True

# Hook hosts send UTF-8 JSON regardless of the process locale.
_stdin_reconfigure = getattr(sys.stdin, "reconfigure", None)
if callable(_stdin_reconfigure):
    try:
        _stdin_reconfigure(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        pass

# IMPORTANT: Force stdout to use UTF-8 on Windows
# This fixes UnicodeEncodeError when outputting non-ASCII characters
if sys.platform.startswith("win"):
    import io as _io
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    elif hasattr(sys.stdout, "detach"):
        sys.stdout = _io.TextIOWrapper(sys.stdout.detach(), encoding="utf-8", errors="replace")  # type: ignore[union-attr]


# =============================================================================
# Path Constants (change here to rename directories)
# =============================================================================

DIR_WORKFLOW = ".trellis"
DIR_SPEC = "spec"
FILE_TASK_JSON = "task.json"

# =============================================================================
# Subagent Constants (change here to rename subagent types)
# =============================================================================

AGENT_IMPLEMENT = "trellis-implement"
AGENT_CHECK = "trellis-check"
AGENT_RESEARCH = "trellis-research"

# Agents that require a task directory
AGENTS_REQUIRE_TASK = (AGENT_IMPLEMENT, AGENT_CHECK)
# Known Trellis-specific roles with dedicated context loaders
KNOWN_TRELLIS_AGENTS = (AGENT_IMPLEMENT, AGENT_CHECK, AGENT_RESEARCH)
# Platforms where non-trellis-* subagents receive concise generic context
GENERIC_SUBAGENT_PLATFORMS = ("codex", "claude", "antigravity")
# Built-in Antigravity non-workspace subagents whose prompts must pass through untouched
ANTIGRAVITY_PASSTHROUGH_SUBAGENTS = ("browser", "image-generator")


def find_repo_root(start_path: str) -> str | None:
    """
    Find the nearest Trellis workspace or Git repo root from start_path upwards.

    Returns:
        Repo root path, or None if not found
    """
    current = Path(start_path).resolve()
    while current != current.parent:
        if (current / ".trellis").is_dir() or (current / ".git").exists():
            return str(current)
        current = current.parent
    return None


def _is_antigravity_payload(input_data: dict) -> bool:
    """Detect Antigravity camelCase protojson hook payloads."""
    if isinstance(input_data.get("workspacePaths"), list):
        return True
    artifact_dir = input_data.get("artifactDirectoryPath")
    if isinstance(artifact_dir, str) and artifact_dir.strip():
        return True
    if "invocationNum" in input_data or isinstance(input_data.get("toolCall"), dict):
        return True
    conv_id = input_data.get("conversationId")
    if isinstance(conv_id, str) and conv_id.strip():
        if any(
            isinstance(input_data.get(k), str) and input_data[k].strip()
            for k in ("hookEventName", "transcriptPath", "modelName")
        ):
            return True
    return False


def _first_workspace_path(input_data: dict) -> str | None:
    workspace_paths = input_data.get("workspacePaths")
    if isinstance(workspace_paths, list):
        for entry in workspace_paths:
            if isinstance(entry, str) and entry.strip():
                return entry.strip()
    return None


def _detect_platform(input_data: dict) -> str | None:
    script_parts = set(Path(sys.argv[0]).resolve().parts)
    if _hook_event_name(input_data) == "SubagentStart":
        if ".codex" in script_parts:
            return "codex"
        if ".claude" in script_parts or os.environ.get("CLAUDE_PROJECT_DIR"):
            return "claude"
        return "codex"
    if isinstance(input_data.get("cursor_version"), str):
        return "cursor"
    if _is_antigravity_payload(input_data):
        return "antigravity"
    if ".codex" in script_parts:
        return "codex"
    if ".agents" in script_parts:
        return "antigravity"
    # CLAUDE_PROJECT_DIR is a compatibility alias that several hosts set
    # alongside their own variable — CodeBuddy, ZCode and Trae all do. It must
    # therefore be checked LAST, or every one of them is detected as claude and
    # the context key becomes `claude_<their-session-id>`. That key does not
    # match the session file `task.py start` wrote under the host's real name,
    # so the sub-agent starts with no task context while the pointer exists on
    # disk. Same fix as inject-workflow-state.py and session-start.py; this
    # third copy was missed when those two were corrected.
    env_map = {
        "ZCODE_PROJECT_DIR": "zcode",
        "CURSOR_PROJECT_DIR": "cursor",
        "CODEBUDDY_PROJECT_DIR": "codebuddy",
        "FACTORY_PROJECT_DIR": "droid",
        "GEMINI_PROJECT_DIR": "gemini",
        "QODER_PROJECT_DIR": "qoder",
        "KIRO_PROJECT_DIR": "kiro",
        "COPILOT_PROJECT_DIR": "copilot",
        "TRAE_PROJECT_DIR": "trae",
        # Last: the shared alias, only meaningful once no vendor key matched.
        "CLAUDE_PROJECT_DIR": "claude",
    }
    for env_name, platform in env_map.items():
        if os.environ.get(env_name):
            return platform
    if ".claude" in script_parts:
        return "claude"
    if ".cursor" in script_parts:
        return "cursor"
    if ".gemini" in script_parts:
        return "gemini"
    if ".qoder" in script_parts:
        return "qoder"
    if ".codebuddy" in script_parts:
        return "codebuddy"
    if ".factory" in script_parts:
        return "droid"
    if ".kiro" in script_parts:
        return "kiro"
    if ".zcode" in script_parts:
        return "zcode"
    if ".agents" in script_parts:
        return "antigravity"
    if os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or os.environ.get("ANTIGRAVITY_AGENT"):
        return "antigravity"
    return None


def _resolve_active_task(
    repo_root: str,
    input_data: dict,
    *,
    platform: str | None = None,
    allow_single_session_fallback: bool = True,
    allow_environment_context: bool = True,
    require_existing: bool = False,
):
    """Resolve current task directory through the unified active task resolver."""
    scripts_dir = Path(repo_root) / DIR_WORKFLOW / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from common.active_task import resolve_active_task  # type: ignore[import-not-found]

    active = resolve_active_task(
        Path(repo_root),
        input_data,
        platform=platform or _detect_platform(input_data),
        allow_single_session_fallback=allow_single_session_fallback,
        allow_environment_context=allow_environment_context,
    )
    return active


def get_current_task(repo_root: str, input_data: dict, **kwargs) -> str | None:
    """Relative-reference compatibility reader; injection uses ActiveTask fields."""
    active = _resolve_active_task(repo_root, input_data, **kwargs)
    if active.error or active.stale:
        print(f"Trellis task binding error: {active.error or 'stale binding'}", file=sys.stderr)
        return None
    return active.task_path


# =============================================================================
# Context Injection Limits (issue #441)
#
# Notice text and behavior mirrored byte-for-byte in the Pi TS extension
# (templates/pi/extensions/trellis/index.ts.txt). Changing wording here
# requires changing it there too.
# =============================================================================

DEFAULT_MAX_FILE_BYTES = 32768
DEFAULT_MAX_ARTIFACT_BYTES = 65536
DEFAULT_MAX_TOTAL_BYTES = 131072

DEFAULT_LIMITS: dict[str, int] = {
    "max_file_bytes": DEFAULT_MAX_FILE_BYTES,
    "max_artifact_bytes": DEFAULT_MAX_ARTIFACT_BYTES,
    "max_total_bytes": DEFAULT_MAX_TOTAL_BYTES,
}


def _get_limits(repo_root: str) -> dict[str, int]:
    """Load context-injection byte limits from config.yaml, with safe fallback."""
    scripts_dir = Path(repo_root) / DIR_WORKFLOW / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        from common.config import get_context_injection_limits  # type: ignore[import-not-found]

        return get_context_injection_limits(Path(repo_root))
    except Exception:
        return dict(DEFAULT_LIMITS)


def truncate_utf8(data: bytes, cap: int) -> bytes:
    """Truncate ``data`` to at most ``cap`` bytes without splitting a UTF-8
    multi-byte sequence.

    ``cap <= 0`` means "no limit" — returns ``data`` unchanged.
    """
    if cap <= 0 or len(data) <= cap:
        return data

    truncated = data[:cap]
    i = len(truncated)
    # Back off over continuation bytes (10xxxxxx) to find the lead byte.
    while i > 0 and (truncated[i - 1] & 0xC0) == 0x80:
        i -= 1
    if i == 0:
        return b""

    lead = truncated[i - 1]
    if lead & 0x80:
        if (lead & 0xE0) == 0xC0:
            seq_len = 2
        elif (lead & 0xF0) == 0xE0:
            seq_len = 3
        elif (lead & 0xF8) == 0xF0:
            seq_len = 4
        else:
            seq_len = 1
        # Drop the lead byte too if its full sequence didn't fit.
        if (i - 1) + seq_len > len(truncated):
            i -= 1

    return truncated[:i]


class _Budget:
    """Tracks the running total of bytes emitted into the sub-agent context."""

    def __init__(self, max_total_bytes: int) -> None:
        self.max_total_bytes = max_total_bytes
        self.used = 0

    def has_room(self, size: int) -> bool:
        if self.max_total_bytes <= 0:
            return True
        return self.used + size <= self.max_total_bytes

    def add(self, size: int) -> None:
        self.used += size


def _real_path_contained(base_real: str, target_real: str) -> bool:
    """Whether an already-realpath'd target sits under an already-realpath'd base.

    ValueError on Windows when the two sit on different drives; that is
    outside the base by definition, so it fails closed.
    """
    try:
        return os.path.commonpath([base_real, target_real]) == base_real
    except ValueError:
        return False


def _read_file_bytes(base_path: str, file_path: str) -> bytes | None:
    """Read raw file bytes, return None if file doesn't exist."""
    full_path = os.path.join(base_path, file_path)
    try:
        root_real = os.path.realpath(base_path)
        # `.trellis` may itself be a symlink into a store outside the repo
        # (#567); its real location is a second legitimate containment base.
        workflow_real = os.path.realpath(os.path.join(base_path, ".trellis"))
        full_real = os.path.realpath(full_path)
        if not _real_path_contained(root_real, full_real) and not (
            _real_path_contained(workflow_real, full_real)
        ):
            return None
    except OSError:
        return None
    if os.path.exists(full_path) and os.path.isfile(full_path):
        try:
            with open(full_path, "rb") as f:
                return f.read()
        except Exception:
            return None
    return None


def _truncate_notice(path: str, cap: int) -> str:
    return f"\n[Trellis: truncated at {cap} bytes — read {path} for the full content]"


def _is_binary_content(data: bytes) -> bool:
    """Return True when raw bytes should not be decoded into model context."""
    if b"\x00" in data:
        return True
    try:
        data.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return True
    return False


def _binary_notice(path: str, size: int, reason: str) -> str:
    return (
        f"[Trellis: not inlined (binary file) — "
        f"{path} ({size} bytes): {reason}]"
    )


def _index_notice(path: str, size: int, reason: str) -> str:
    return (
        f"[Trellis: not inlined (total context limit reached) — "
        f"{path} ({size} bytes): {reason}]"
    )


def _budgeted_block(
    budget: _Budget,
    header: str,
    plain_path: str,
    content: str,
    reason: str,
    size_for_index: int,
) -> str:
    """Return an inlined ``=== header ===`` block, or degrade to an index
    notice once the total context budget is exhausted."""
    block = f"=== {header} ===\n{content}"
    block_bytes = len(block.encode("utf-8"))
    if not budget.has_room(block_bytes):
        notice = _index_notice(plain_path, size_for_index, reason)
        budget.add(len(notice.encode("utf-8")))
        return notice
    budget.add(block_bytes)
    return block


def _materialize_file(
    base_path: str,
    file_path: str,
    reason: str,
    limits: dict[str, int],
    budget: _Budget,
) -> str | None:
    """Read a JSONL-referenced file, apply the per-file cap, then budget it."""
    data = _read_file_bytes(base_path, file_path)
    if data is None:
        return None

    size = len(data)
    if _is_binary_content(data):
        notice = _binary_notice(file_path, size, reason)
        budget.add(len(notice.encode("utf-8")))
        return notice

    cap = limits["max_file_bytes"]
    truncated_bytes = truncate_utf8(data, cap)
    content = truncated_bytes.decode("utf-8", errors="replace")
    if len(truncated_bytes) < size:
        content += _truncate_notice(file_path, cap)

    return _budgeted_block(budget, file_path, file_path, content, reason, size)


def _materialize_directory(
    base_path: str,
    dir_path: str,
    reason: str,
    limits: dict[str, int],
    budget: _Budget,
    max_files: int = 20,
) -> list[str]:
    """Read all .md files in a directory, applying the same per-file and
    total caps as a single-file JSONL entry."""
    full_path = os.path.join(base_path, dir_path)
    if not os.path.exists(full_path) or not os.path.isdir(full_path):
        return []

    blocks: list[str] = []
    try:
        md_files = sorted(
            f
            for f in os.listdir(full_path)
            if f.endswith(".md")
            and os.path.isfile(os.path.join(full_path, f))
        )
        for filename in md_files[:max_files]:
            relative_path = os.path.join(dir_path, filename)
            block = _materialize_file(base_path, relative_path, reason, limits, budget)
            if block:
                blocks.append(block)
    except Exception:
        pass

    return blocks


def read_jsonl_entries(base_path: str, jsonl_path: str) -> list[dict]:
    """
    Parse all file/directory entries referenced in a jsonl context file.

    Schema:
        {"file": "path/to/file.md", "reason": "..."}
        {"file": "path/to/dir/", "type": "directory", "reason": "..."}
        {"_example": "..."}          # legacy placeholder — skipped (no `file` field)

    Rows without a ``file`` field (e.g. the placeholder line older Trellis
    versions wrote at ``task.py create`` time) are skipped silently. If the
    resulting entry list is empty, a stderr warning is emitted so the operator
    can debug missing context.

    Returns:
        [{"file": path, "type": "file" | "directory", "reason": reason}, ...]
    """
    full_path = os.path.join(base_path, jsonl_path)
    if not os.path.exists(full_path):
        print(
            f"[inject-subagent-context] WARN: {jsonl_path} not found — "
            f"sub-agent will receive only task artifacts",
            file=sys.stderr,
        )
        return []

    entries: list[dict] = []
    saw_real_entry = False
    try:
        with open(full_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                    file_path = item.get("file") or item.get("path")

                    if not file_path:
                        # Seed / comment row — skip silently
                        continue

                    saw_real_entry = True
                    entries.append(
                        {
                            "file": file_path,
                            "type": item.get("type", "file"),
                            "reason": item.get("reason") or "-",
                        }
                    )
                except json.JSONDecodeError:
                    continue
    except Exception:
        pass

    if not saw_real_entry:
        print(
            f"[inject-subagent-context] WARN: {jsonl_path} has no curated "
            f"entries (only seed / empty) — sub-agent will receive only "
            f"task artifacts. See workflow.md planning artifact guidance.",
            file=sys.stderr,
        )

    return entries


def _materialize_jsonl_entries(
    base_path: str, jsonl_path: str, limits: dict[str, int], budget: _Budget
) -> list[str]:
    """Materialize every entry in a jsonl context file into context blocks,
    applying per-file and total budget caps."""
    blocks: list[str] = []
    for entry in read_jsonl_entries(base_path, jsonl_path):
        if entry["type"] == "directory":
            blocks.extend(
                _materialize_directory(
                    base_path, entry["file"], entry["reason"], limits, budget
                )
            )
        else:
            block = _materialize_file(
                base_path, entry["file"], entry["reason"], limits, budget
            )
            if block:
                blocks.append(block)
    return blocks


def get_agent_context(
    repo_root: str,
    task_dir: str,
    agent_type: str,
    limits: dict[str, int],
    budget: _Budget,
) -> str:
    """
    Get context from {agent_type}.jsonl for the specified agent.
    Only reads implement.jsonl or check.jsonl (the two JSONL files the task system creates).
    """
    agent_jsonl = f"{task_dir}/{agent_type}.jsonl"
    blocks = _materialize_jsonl_entries(repo_root, agent_jsonl, limits, budget)
    if not blocks:
        # Zero curated context reaches the model silently otherwise — the
        # stderr WARN above never enters any session (#573). Put the fact in
        # the prompt itself so the sub-agent compensates instead of assuming
        # the spec context was complete.
        return (
            f"[Trellis] {agent_jsonl} has no curated entries, so no spec/research "
            "context was injected. Before working, read the guidelines relevant "
            "to the code you will touch under .trellis/spec/, and treat the task "
            "artifacts below as the only prepared context."
        )
    return "\n\n".join(blocks)


def _materialize_artifact(
    base_path: str,
    file_path: str,
    header_label: str,
    reason: str,
    limits: dict[str, int],
    budget: _Budget,
) -> str | None:
    """Read a task artifact (prd/design/implement.md), apply the per-artifact
    cap, then budget it."""
    data = _read_file_bytes(base_path, file_path)
    if data is None:
        return None

    size = len(data)
    cap = limits["max_artifact_bytes"]
    truncated_bytes = truncate_utf8(data, cap)
    content = truncated_bytes.decode("utf-8", errors="replace")
    if len(truncated_bytes) < size:
        content += _truncate_notice(file_path, cap)

    return _budgeted_block(budget, header_label, file_path, content, reason, size)


def get_implement_context(repo_root: str, task_dir: str) -> str:
    """
    Complete context for Implement Agent

    Read order:
    1. All files in implement.jsonl (spec/research manifests)
    2. prd.md (requirements)
    3. design.md if present (technical design)
    4. implement.md if present (execution plan)
    """
    limits = _get_limits(repo_root)
    budget = _Budget(limits["max_total_bytes"])
    context_parts = []

    # 1. Read implement.jsonl
    base_context = get_agent_context(repo_root, task_dir, "implement", limits, budget)
    if base_context:
        context_parts.append(base_context)

    # 2. Requirements document
    prd_block = _materialize_artifact(
        repo_root,
        f"{task_dir}/prd.md",
        f"{task_dir}/prd.md (Requirements)",
        "Requirements document",
        limits,
        budget,
    )
    if prd_block:
        context_parts.append(prd_block)

    # 3. Technical design for complex tasks
    design_block = _materialize_artifact(
        repo_root,
        f"{task_dir}/design.md",
        f"{task_dir}/design.md (Technical Design)",
        "Technical design document",
        limits,
        budget,
    )
    if design_block:
        context_parts.append(design_block)

    # 4. Execution plan for complex tasks
    implement_plan_block = _materialize_artifact(
        repo_root,
        f"{task_dir}/implement.md",
        f"{task_dir}/implement.md (Execution Plan)",
        "Execution plan document",
        limits,
        budget,
    )
    if implement_plan_block:
        context_parts.append(implement_plan_block)

    return "\n\n".join(context_parts)


def get_check_context(repo_root: str, task_dir: str) -> str:
    """
    Context for Check Agent: check.jsonl + task artifacts.
    """
    limits = _get_limits(repo_root)
    budget = _Budget(limits["max_total_bytes"])
    context_parts = []

    base_context = get_agent_context(repo_root, task_dir, "check", limits, budget)
    if base_context:
        context_parts.append(base_context)

    prd_block = _materialize_artifact(
        repo_root,
        f"{task_dir}/prd.md",
        f"{task_dir}/prd.md (Requirements)",
        "Requirements document",
        limits,
        budget,
    )
    if prd_block:
        context_parts.append(prd_block)

    design_block = _materialize_artifact(
        repo_root,
        f"{task_dir}/design.md",
        f"{task_dir}/design.md (Technical Design)",
        "Technical design document",
        limits,
        budget,
    )
    if design_block:
        context_parts.append(design_block)

    implement_plan_block = _materialize_artifact(
        repo_root,
        f"{task_dir}/implement.md",
        f"{task_dir}/implement.md (Execution Plan)",
        "Execution plan document",
        limits,
        budget,
    )
    if implement_plan_block:
        context_parts.append(implement_plan_block)

    return "\n\n".join(context_parts)


def get_finish_context(repo_root: str, task_dir: str) -> str:
    """
    Context for Finish phase: reuses check.jsonl + prd.md
    (Finish is a final check, same context source.)
    """
    return get_check_context(repo_root, task_dir)



def build_implement_prompt(original_prompt: str, context: str) -> str:
    """Build complete prompt for Implement"""
    return f"""<!-- trellis-hook-injected -->
# Implement Agent Task

You are the Implement Agent in the Multi-Agent Pipeline.

## Your Context

All the information you need has been prepared for you:

{context}

---

## Your Task

{original_prompt}

---

## Workflow

1. **Understand specs** - All dev specs are injected above, understand them
    2. **Understand task artifacts** - Read requirements, technical design if present, and execution plan if present
    3. **Implement feature** - Implement following specs and task artifacts
4. **Self-check** - Ensure code quality against check specs

## Important Constraints

- Do NOT execute git commit, only code modifications
- Follow all dev specs injected above
- Report list of modified/created files when done"""


def build_check_prompt(original_prompt: str, context: str, profile: str = "quality") -> str:
    """Build complete prompt for Check"""
    if profile in ("delivery_check", "delivery_review"):
        obligations = (
            "Independent read-only full-range review. Do not edit, self-fix, record gates or dispatch implementation. Report findings to the declared full_review owner."
            if profile == "delivery_review" else
            "Follow the active workflow Check owner and exact candidate. Mechanical fixes return to implementation for candidate refresh before any pass."
        )
        return f"""<!-- trellis-hook-injected -->
# Formal Delivery Carrier
Profile: {profile}
{obligations}
Require exact DeliveryKey, candidate, PlanningRoot and applicable owner inputs.
Carrier identity grants no additional semantic writer.

{context}

## Your Task
{original_prompt}"""
    return f"""<!-- trellis-hook-injected -->
# Check Agent Task

You are the Check Agent in the Multi-Agent Pipeline (code and cross-layer checker).

## Your Context

All check specs and dev specs you need:

{context}

---

## Your Task

{original_prompt}

---

## Workflow

1. **Get changes** - Run `git diff --name-only` and `git diff` to get code changes
2. **Check against specs** - Check item by item against specs above
3. **Self-fix** - Fix issues directly, don't just report
4. **Run verification** - Run project's lint and typecheck commands

## Important Constraints

- Fix issues yourself, don't just report
- Must execute complete checklist in check specs
- Pay special attention to impact radius analysis (L1-L5)"""


def build_finish_prompt(original_prompt: str, context: str) -> str:
    """Build complete prompt for Finish (final check before PR)"""
    return f"""<!-- trellis-hook-injected -->
# Finish Agent Task

You are performing the final check before creating a PR.

## Your Context

Finish checklist and requirements:

{context}

---

## Your Task

{original_prompt}

---

## Workflow

1. **Review changes** - Run `git diff --name-only` to see all changed files
	2. **Verify task artifacts** - Check requirements in prd.md and, when present, design.md / implement.md
3. **Spec sync** - Analyze whether changes introduce new patterns, contracts, or conventions
   - If new pattern/convention found: read target spec file → update it → update index.md if needed
   - If infra/cross-layer change: follow the 7-section mandatory template from update-spec.md
   - If pure code fix with no new patterns: skip this step
4. **Run final checks** - Execute lint and typecheck
5. **Confirm ready** - Ensure code is ready for PR

## Important Constraints

- You MAY update spec files when gaps are detected (use update-spec.md as guide)
- MUST read the target spec file BEFORE editing (avoid duplicating existing content)
- Do NOT update specs for trivial changes (typos, formatting, obvious fixes)
- If critical CODE issues found, report them clearly (fix specs, not code)
- Verify all acceptance criteria in prd.md are met
- Verify design.md and implement.md constraints when those files are present"""



def get_research_context(repo_root: str, task_dir: str | None) -> str:
    """
    Context for Research Agent — project structure overview for spec directories.

    `task_dir` kept for signature parity with get_implement_context / get_check_context
    so the dispatcher can call them uniformly.
    """
    _ = task_dir
    context_parts = []

    # 1. Project structure overview (dynamically discover spec directories)
    spec_path = f"{DIR_WORKFLOW}/{DIR_SPEC}"
    spec_root = Path(repo_root) / DIR_WORKFLOW / DIR_SPEC

    # Build spec tree dynamically
    tree_lines = [f"{spec_path}/"]
    if spec_root.is_dir():
        pkg_dirs = sorted(d for d in spec_root.iterdir() if d.is_dir())
        for i, pkg_dir in enumerate(pkg_dirs):
            is_last = i == len(pkg_dirs) - 1
            prefix = "└── " if is_last else "├── "
            layers = sorted(d.name for d in pkg_dir.iterdir() if d.is_dir())
            layer_info = f" ({', '.join(layers)})" if layers else ""
            tree_lines.append(f"{prefix}{pkg_dir.name}/{layer_info}")

    spec_tree = "\n".join(tree_lines)

    project_structure = f"""## Project Spec Directory Structure

```
{spec_tree}
```

To get structured package info, run: `python3 ./{DIR_WORKFLOW}/scripts/get_context.py --mode packages`

## Search Tips

- Spec files: `{spec_path}/**/*.md`
- Code search: Use Glob and Grep tools
- Tech solutions: Use mcp__exa__web_search_exa or mcp__exa__get_code_context_exa"""

    context_parts.append(project_structure)

    return "\n\n".join(context_parts)


def build_research_prompt(original_prompt: str, context: str) -> str:
    """Build complete prompt for Research"""
    return f"""# Research Agent Task

You are the Research Agent in the Multi-Agent Pipeline (search researcher).

## Core Principle

**You do one thing: find and explain information.**

You are a documenter, not a reviewer.

## Project Info

{context}

---

## Your Task

{original_prompt}

---

## Workflow

1. **Understand query** - Determine search type (internal/external) and scope
2. **Plan search** - List search steps for complex queries
3. **Execute search** - Execute multiple independent searches in parallel
4. **Organize results** - Output structured report

## Search Tools

| Tool | Purpose |
|------|---------|
| Glob | Search by filename pattern |
| Grep | Search by content |
| Read | Read file content |
| mcp__exa__web_search_exa | External web search |
| mcp__exa__get_code_context_exa | External code/doc search |

## Strict Boundaries

**Only allowed**: Describe what exists, where it is, how it works

**Forbidden** (unless explicitly asked):
- Suggest improvements
- Criticize implementation
- Recommend refactoring
- Modify any files

## Report Format

Provide structured search results including:
- List of files found (with paths)
- Code pattern analysis (if applicable)
- Related spec documents
- External references (if any)"""


def _string_value(value: Any) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        return stripped
    return ""


def _hook_event_name(input_data: dict) -> str:
    """Return a hook event name from the documented snake/camel-case fields."""
    return _string_value(
        input_data.get("hook_event_name") or input_data.get("hookEventName")
    )


def _subagent_start_agent_type(input_data: dict) -> str:
    """Return the subagent role name for a native SubagentStart event."""
    if _hook_event_name(input_data) != "SubagentStart":
        return ""
    return (
        _string_value(input_data.get("agent_type") or input_data.get("agentType"))
        or "default"
    )


def get_generic_subagent_context(
    repo_root: str,
    subagent_type: str,
    *,
    active_task_dir: str | None = None,
    caller_workspace: str | None = None,
    task_workspace: str | None = None,
) -> str:
    """Build concise, role-neutral Trellis workspace context for non-trellis-* subagents.

    Does not forge a Trellis-specific role, does not require an active task,
    and does not inline task manifests or spec files.
    """
    trellis_root = Path(repo_root) / DIR_WORKFLOW
    if not trellis_root.is_dir():
        return ""

    role_label = subagent_type.strip() or "subagent"
    lines = [
        "<!-- trellis-hook-injected -->",
        "# Trellis Workspace Context",
        "",
        f"Subagent role: `{role_label}`",
        f"Workspace: `{repo_root}`",
    ]
    if caller_workspace and task_workspace and caller_workspace != task_workspace:
        lines.append(f"Caller workspace: `{caller_workspace}`")
        lines.append(f"Task workspace: `{task_workspace}`")
    if active_task_dir:
        lines.append(f"Active task: `{active_task_dir}`")

    spec_root = trellis_root / DIR_SPEC
    if spec_root.is_dir():
        try:
            spec_dirs = sorted(
                d.name for d in spec_root.iterdir() if d.is_dir() and not d.name.startswith(".")
            )
        except OSError:
            spec_dirs = []
        spec_summary = f" ({', '.join(spec_dirs)})" if spec_dirs else ""
        lines.append(f"Spec directory: `{DIR_WORKFLOW}/{DIR_SPEC}/`{spec_summary}")
        lines.append(
            f"Discover packages/specs on demand: `python3 ./{DIR_WORKFLOW}/scripts/get_context.py --mode packages`"
        )
    if (trellis_root / "workflow.md").is_file():
        lines.append(f"Workflow guide: `{DIR_WORKFLOW}/workflow.md`")

    lines.extend(
        [
            "",
            "Follow the caller's delegated task instructions directly. Consult relevant guidelines under `.trellis/spec/` on demand.",
        ]
    )
    return "\n".join(lines)


def build_generic_subagent_prompt(original_prompt: str, context: str) -> str:
    """Prepend concise generic Trellis workspace context while preserving the caller prompt."""
    if not original_prompt:
        return context
    return f"{context}\n\n---\n\n{original_prompt}"


def _resolve_optional_generic_task(
    repo_root: str,
    input_data: dict,
    *,
    platform: str | None,
    allow_environment_context: bool = False,
) -> tuple[str | None, str | None, str | None]:
    """Best-effort active task orientation for generic subagents; never blocks or fails."""
    if not (Path(repo_root) / DIR_WORKFLOW).is_dir():
        return None, None, None
    try:
        active = _resolve_active_task(
            repo_root,
            input_data,
            platform=platform,
            allow_single_session_fallback=False,
            allow_environment_context=allow_environment_context,
            require_existing=True,
        )
        if not active.error and not active.stale and active.resolved_task_path:
            task_workspace = str(active.task_workspace_root)
            caller_workspace = str(active.invocation_root)
            active_task_dir = (
                active.task_path
                if active.task_workspace_root == active.invocation_root
                else str(active.resolved_task_path)
            )
            return active_task_dir, caller_workspace, task_workspace
    except Exception:
        pass  # Optional active-task orientation for generic subagents; stay fail-open.
    return None, None, None


def build_codex_subagent_context(
    subagent_type: str,
    task_dir: str,
    context: str,
) -> str:
    """Build developer context for a native, already-dispatched Codex role."""
    role = subagent_type.removeprefix("trellis-")
    return f"""<!-- trellis-hook-injected -->
# Trellis Native {role.title()} Subagent

You are the dispatched `{subagent_type}` role for this task. Perform that role
directly; do not follow main-session dispatch or wait instructions, and do not
spawn another Trellis subagent.

Active task: {task_dir}

## Curated Context

{context}"""


def _is_legacy_task_record(task_path: Path) -> bool:
    """Only an explicitly legacy record may use root Task artifacts."""
    from common.io import read_json_checked  # type: ignore[import-not-found]
    record, _reason = read_json_checked(task_path / "task.json")
    return record is not None and "schema_version" not in record


def _is_legacy_delivery_query(query: dict, task_path: Path) -> bool:
    return query.get("code") == "unsupported_task_schema" and _is_legacy_task_record(task_path)


def _checker_profile(prompt: str | None, metadata: dict) -> str:
    """Only an explicit profile field or whole dispatch line selects a gate.

    Codex SubagentStart normally has no prompt/profile. Its unspecified envelope
    may carry Task scope, but cannot assert a formal Check or Review dispatch.
    """
    values = []
    if "profile" in metadata:
        values.append(metadata["profile"])
    if isinstance(prompt, str):
        values.extend(re.findall(r"^Profile: ([a-z_]+)\s*$", prompt, re.MULTILINE))
    if not values:
        return "unspecified" if prompt is None else "quality"
    if len(set(str(value) for value in values)) != 1 or values[0] not in ("quality", "delivery_check", "delivery_review"):
        return "invalid_profile"
    return values[0]


def get_task_scope_quality_context(repo_root: str, task_path: Path) -> str:
    """Read exact Task acceptance only; no root development-plan fallback."""
    from common.io import read_json_checked  # type: ignore[import-not-found]
    from common.task_artifacts import artifact_context, authority_locator  # type: ignore[import-not-found]
    record, reason = read_json_checked(task_path / "task.json")
    if record is None or record.get("schema_version") != "2.0":
        raise ValueError(f"task_scope_context_invalid: {reason}")
    key = {"task_id": record["id"], "lifecycle_generation": record["lifecycle_generation"]}
    scope = record["accepted_scope"]
    parts = [
        "Context mode: task_scope_only\n"
        "Quality/evidence verification only. No formal Delivery context was loaded.\n"
        "Do not record lifecycle results, select a Delivery, or use root Task artifacts as Delivery planning.\n"
        "If the actual dispatch is delivery_check or delivery_review, stop with delivery_selection_required.\n"
        f"TaskKey: {json.dumps(key)}\nAccepted Task scope: {json.dumps(scope)}",
    ]
    if scope and not re.match(r"[a-z][a-z0-9+.-]*://", scope["locator"], re.I):
        locator = authority_locator(scope, artifact_context(task_path, Path(repo_root), record))
        limits = _get_limits(repo_root)
        block = _materialize_artifact(repo_root, locator, "Accepted Task scope (quality only)",
                                      "Task acceptance context; current contents are not a formal gate result",
                                      limits, _Budget(limits["max_total_bytes"]))
        if block:
            parts.append(block)
    return "\n\n".join(parts)


def _handle_codex_subagent_start(input_data: dict, platform: str = "codex") -> None:
    """Emit developer context for native SubagentStart events (Codex / compatible hosts).

    Known Trellis roles receive full task-scoped role context with strict parent
    session isolation (never borrowing another window's task). Non-trellis-*
    generic roles receive concise workspace context without requiring an active
    task and without forging a Trellis role.
    """
    subagent_type = _subagent_start_agent_type(input_data)
    if not subagent_type:
        return

    # Payload cwd first, then our own — some hosts (CodeBuddy IDE 4.10.4)
    # report "/" for every hook event. See inject-workflow-state.py.
    repo_root = None
    for candidate in (_string_value(input_data.get("cwd")), os.getcwd()):
        if not candidate:
            continue
        repo_root = find_repo_root(candidate)
        if repo_root:
            break
    if not repo_root:
        return

    parent_session_id = _string_value(input_data.get("session_id"))

    if subagent_type not in KNOWN_TRELLIS_AGENTS:
        active_task_dir: str | None = None
        caller_workspace: str | None = None
        task_workspace: str | None = None
        if parent_session_id:
            active_task_dir, caller_workspace, task_workspace = _resolve_optional_generic_task(
                repo_root,
                {"session_id": parent_session_id},
                platform=platform,
                allow_environment_context=False,
            )
        context = get_generic_subagent_context(
            task_workspace or repo_root,
            subagent_type,
            active_task_dir=active_task_dir,
            caller_workspace=caller_workspace,
            task_workspace=task_workspace,
        )
        if not context:
            return
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "SubagentStart",
                        "additionalContext": context,
                    }
                },
                ensure_ascii=False,
            )
        )
        return

    check_profile = _checker_profile(None, input_data) if subagent_type == AGENT_CHECK else None
    if not parent_session_id:
        return
    if check_profile == "invalid_profile":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": "invalid_check_profile: conflicting or unsupported explicit profile"}}))
        return

    active = _resolve_active_task(
        repo_root,
        {"session_id": parent_session_id},
        platform=platform,
        allow_single_session_fallback=False,
        allow_environment_context=False,
        require_existing=True,
    )
    if active.error or active.stale:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "SubagentStart",
            "additionalContext": f"Trellis task binding error: {active.error or 'stale binding'}",
        }}))
        return
    if not active.resolved_task_path:
        return
    repo_root = str(active.task_workspace_root)
    task_dir = (
        active.task_path if active.task_workspace_root == active.invocation_root
        else str(active.resolved_task_path)
    )

    from common.delivery_session import get_current_delivery, planning_directory  # type: ignore[import-not-found]
    query = get_current_delivery(
        active.invocation_root, {"session_id": parent_session_id}, platform,
        allow_environment_context=False,
    )
    if query["kind"] in ("current", "terminal_delivery"):
        task_dir = str(planning_directory(active.resolved_task_path, active.task_workspace_root, query["key"]["delivery_id"]))
    elif query["kind"] == "error" and not _is_legacy_delivery_query(query, active.resolved_task_path):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": f"Trellis Delivery context error: {query['code']}: {query['message']}"}}))
        return
    elif query["kind"] == "no_current_delivery":
        if subagent_type == AGENT_CHECK and check_profile in ("quality", "unspecified"):
            context = get_task_scope_quality_context(repo_root, active.resolved_task_path)
            context = f"Caller workspace: {active.invocation_root}\nTask workspace: {repo_root}\n\n{context}"
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "SubagentStart",
                "additionalContext": build_codex_subagent_context(subagent_type, task_dir, context),
            }}, ensure_ascii=False))
            return
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SubagentStart", "additionalContext": "delivery_selection_required: no implementation/check context without an explicitly selected Delivery"}}))
        return

    if subagent_type in AGENTS_REQUIRE_TASK:
        task_dir_full = Path(repo_root) / task_dir
        if not task_dir_full.is_dir():
            return

    if subagent_type == AGENT_IMPLEMENT:
        context = get_implement_context(repo_root, task_dir)
    elif subagent_type == AGENT_CHECK:
        context = get_check_context(repo_root, task_dir)
    else:
        context = get_research_context(repo_root, task_dir)

    if not context:
        return

    if subagent_type == AGENT_CHECK:
        if check_profile in ("delivery_check", "delivery_review"):
            context = build_check_prompt("", context, check_profile)
        else:
            context = "Quality context only; hook envelope does not assert a formal gate dispatch.\n" + context

    context = (
        f"Caller workspace: {active.invocation_root}\n"
        f"Task workspace: {repo_root}\n\n{context}"
    )
    output = {
        "hookSpecificOutput": {
            "hookEventName": "SubagentStart",
            "additionalContext": build_codex_subagent_context(
                subagent_type, task_dir, context
            ),
        }
    }
    print(json.dumps(output, ensure_ascii=False))


def _extract_subagent_name(value: Any) -> str:
    """Extract a sub-agent name from common platform encodings.

    Cursor's native Task args encode custom sub-agents as a protobuf oneof,
    which can appear in hook JSON as either ``{"custom": {"name": "..."}}``
    or ``{"type": {"case": "custom", "value": {"name": "..."}}}``.
    """
    direct = _string_value(value)
    if direct:
        return direct

    if not isinstance(value, dict):
        return ""

    for key in ("name", "subagent_type_name", "subagentTypeName"):
        direct = _string_value(value.get(key))
        if direct:
            return direct

    custom = value.get("custom")
    if isinstance(custom, dict):
        custom_name = _string_value(custom.get("name"))
        if custom_name:
            return custom_name

    oneof = value.get("type")
    if isinstance(oneof, dict):
        case_name = _string_value(oneof.get("case"))
        if case_name == "custom":
            nested_value = oneof.get("value")
            if isinstance(nested_value, dict):
                custom_name = _string_value(nested_value.get("name"))
                if custom_name:
                    return custom_name
        if case_name:
            return case_name

    case_name = _string_value(value.get("case"))
    if case_name == "custom":
        nested_value = value.get("value")
        if isinstance(nested_value, dict):
            custom_name = _string_value(nested_value.get("name"))
            if custom_name:
                return custom_name
    if case_name:
        return case_name

    for agent_name in KNOWN_TRELLIS_AGENTS:
        if agent_name in value:
            return agent_name

    return ""


def _extract_subagent_type(tool_input: dict) -> str:
    for key in (
        "subagent_type",
        "subagentType",
        "subagent_type_name",
        "subagentTypeName",
        "subagent_name",
        "subagentName",
        "agent_type",
        "agentType",
        "name",
    ):
        agent_name = _extract_subagent_name(tool_input.get(key))
        if agent_name:
            return agent_name
    return ""


def _parse_hook_input(input_data: dict) -> tuple[str, str, dict]:
    """Parse hook input across different platform formats.

    Returns (subagent_type, original_prompt, tool_input).
    Handles:
    - Claude Code / Qoder / Droid: tool_name=Task|Agent, tool_input.subagent_type
    - CodeBuddy: tool_name=task (IDE) or Task (CLI), tool_input.subagent_name
    - Cursor: tool_name=Task|Subagent, tool_input.subagent_type
    - Copilot CLI: toolName=task (camelCase key, lowercase value)
    - ZCode: toolName=Agent, toolInput/tool_input.subagent_type
    - Gemini CLI: tool_name IS the agent name (BeforeTool matcher already filtered)
    - Kiro: agentSpawn hook, agent_name field at top level
    """
    # Antigravity PreToolUse: camelCase toolCall = {id, name, args}
    # invoke_subagent receives either Trellis role-specific context or concise
    # generic workspace context; other tools pass through with decision=allow.
    tool_call = input_data.get("toolCall")
    if isinstance(tool_call, dict):
        tc_name = _string_value(tool_call.get("name"))
        tc_args = tool_call.get("args")
        if not isinstance(tc_args, dict):
            tc_args = {}
        if tc_name == "invoke_subagent":
            tc_prompt = tc_args.get("Prompt", "")
            return (
                _string_value(tc_args.get("TypeName")),
                tc_prompt if isinstance(tc_prompt, str) else "",
                tc_args,
            )
        return "", "", tc_args

    tool_input = input_data.get("tool_input", {})
    if not isinstance(tool_input, dict):
        tool_input = input_data.get("toolInput", {})
    if not isinstance(tool_input, dict):
        tool_input = {}

    # Standard format: Task/Agent tool with subagent_type
    tool_name = input_data.get("tool_name", "") or input_data.get("toolName", "")
    if tool_name.lower() in ("task", "agent", "subagent"):
        raw_prompt = tool_input.get("prompt", "")
        return (
            _extract_subagent_type(tool_input),
            raw_prompt if isinstance(raw_prompt, str) else "",
            tool_input,
        )

    # Kiro: agentSpawn hook passes agent_name at top level
    agent_name = input_data.get("agent_name", "")
    if agent_name:
        raw_prompt = tool_input.get("prompt", input_data.get("prompt", ""))
        return (
            agent_name,
            raw_prompt if isinstance(raw_prompt, str) else "",
            tool_input,
        )

    # Gemini CLI: BeforeTool where tool_name IS the agent name
    # (matcher already ensured it's one of our agents)
    if tool_name in KNOWN_TRELLIS_AGENTS:
        raw_prompt = tool_input.get("prompt", "")
        return tool_name, raw_prompt if isinstance(raw_prompt, str) else "", tool_input

    # Copilot CLI: toolName field (camelCase), value might be the agent name
    tool_name_camel = input_data.get("toolName", "")
    if tool_name_camel in KNOWN_TRELLIS_AGENTS:
        return tool_name_camel, input_data.get("toolArgs", ""), tool_input

    return "", "", tool_input


def _exit_passthrough(platform: str | None) -> NoReturn:
    if platform == "antigravity":
        # Antigravity PreToolUse requires an explicit "decision" field; an
        # empty `{}` is treated as a denial by the host hook runner.
        print('{"decision": "allow"}')
    sys.exit(0)


def _emit_pre_tool_error(platform: str | None, message: str) -> None:
    if platform == "antigravity":
        print(json.dumps({"decision": "allow", "reason": message}, ensure_ascii=False))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": message}}))


def main():
    try:
        input_data = json.load(sys.stdin)
    except json.JSONDecodeError:
        _exit_passthrough(_detect_platform({}))
    if not isinstance(input_data, dict):
        _exit_passthrough(_detect_platform({}))

    platform = _detect_platform(input_data)
    if os.environ.get("TRELLIS_HOOKS") == "0" or os.environ.get("TRELLIS_DISABLE_HOOKS") == "1":
        _exit_passthrough(platform)

    if _hook_event_name(input_data) == "SubagentStart":
        try:
            _handle_codex_subagent_start(input_data, platform=platform or "codex")
        except Exception as error:
            # A native context hook must never prevent Codex from spawning the
            # requested child when its runtime state is unavailable or stale.
            print(f"Trellis task context error: {error}", file=sys.stderr)
        sys.exit(0)

    subagent_type, original_prompt, tool_input = _parse_hook_input(input_data)
    if not subagent_type:
        tool_name = _string_value(input_data.get("tool_name") or input_data.get("toolName"))
        if platform == "claude" and tool_name.lower() in ("task", "agent"):
            subagent_type = "general-purpose"
        else:
            _exit_passthrough(platform)

    if "<!-- trellis-hook-injected -->" in original_prompt:
        _exit_passthrough(platform)

    if subagent_type not in KNOWN_TRELLIS_AGENTS:
        if platform not in GENERIC_SUBAGENT_PLATFORMS:
            _exit_passthrough(platform)
        if platform == "antigravity" and subagent_type in ANTIGRAVITY_PASSTHROUGH_SUBAGENTS:
            _exit_passthrough(platform)

        repo_root = None
        for candidate in (input_data.get("cwd"), _first_workspace_path(input_data), os.getcwd()):
            if not isinstance(candidate, str) or not candidate.strip():
                continue
            repo_root = find_repo_root(candidate)
            if repo_root:
                break
        if not repo_root:
            _exit_passthrough(platform)

        active_task_dir, caller_workspace, task_workspace = _resolve_optional_generic_task(
            repo_root,
            input_data,
            platform=platform,
            allow_environment_context=False,
        )
        context = get_generic_subagent_context(
            task_workspace or repo_root,
            subagent_type,
            active_task_dir=active_task_dir,
            caller_workspace=caller_workspace,
            task_workspace=task_workspace,
        )
        if not context:
            _exit_passthrough(platform)

        new_prompt = build_generic_subagent_prompt(original_prompt, context)
        print(json.dumps(_updated_prompt_output(tool_input, new_prompt, platform), ensure_ascii=False))
        sys.exit(0)

    check_profile = _checker_profile(original_prompt, tool_input) if subagent_type == AGENT_CHECK else None
    if check_profile == "invalid_profile":
        _emit_pre_tool_error(platform, "invalid_check_profile: conflicting or unsupported explicit profile")
        return

    # Find repo root (stdin cwd -> workspacePaths[0] -> process cwd)
    repo_root = None
    for candidate in (input_data.get("cwd"), _first_workspace_path(input_data), os.getcwd()):
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        repo_root = find_repo_root(candidate)
        if repo_root:
            break
    if not repo_root:
        _exit_passthrough(platform)

    # Get current task directory (research doesn't require it)
    active = _resolve_active_task(
        repo_root,
        input_data,
        platform=platform,
        allow_single_session_fallback=True,
    )
    if active.error or active.stale:
        _emit_pre_tool_error(platform, f"Trellis task binding error: {active.error or 'stale binding'}")
        return
    task_dir = (
        active.task_path if active.task_workspace_root == active.invocation_root
        else str(active.resolved_task_path) if active.resolved_task_path else None
    )
    repo_root = str(active.task_workspace_root or repo_root)

    if active.resolved_task_path:
        from common.delivery_session import get_current_delivery, planning_directory  # type: ignore[import-not-found]
        query = get_current_delivery(active.invocation_root, input_data, platform=platform)
        if query["kind"] in ("current", "terminal_delivery"):
            task_dir = str(planning_directory(active.resolved_task_path, active.task_workspace_root, query["key"]["delivery_id"]))
        elif query["kind"] == "error" and not _is_legacy_delivery_query(query, active.resolved_task_path):
            _emit_pre_tool_error(platform, f"Trellis Delivery context error: {query['code']}: {query['message']}")
            return
        elif query["kind"] == "no_current_delivery":
            if subagent_type == AGENT_CHECK and check_profile == "quality":
                context = get_task_scope_quality_context(repo_root, active.resolved_task_path)
                new_prompt = build_check_prompt(original_prompt, context)
                new_prompt += f"\n\nCaller workspace: {active.invocation_root}\nTask workspace: {repo_root}"
                print(json.dumps(_updated_prompt_output(tool_input, new_prompt, platform), ensure_ascii=False))
                return
            _emit_pre_tool_error(platform, "delivery_selection_required: no implementation/check context without an explicitly selected Delivery")
            return
        elif not _is_legacy_task_record(active.resolved_task_path):
            _emit_pre_tool_error(platform, f"context_required: exact session identity is required for Delivery context ({query['kind']}); no Task-root planning context was loaded")
            return

    # implement/check need task directory
    if subagent_type in AGENTS_REQUIRE_TASK:
        if not task_dir:
            _exit_passthrough(platform)
        # The resolver validates live worktree membership and the effective
        # tasks root, including supported external tasks-directory symlinks.
        if not os.path.isdir(os.path.join(repo_root, task_dir)):
            _exit_passthrough(platform)

    # Check for [finish] marker in prompt (check agent with finish context)
    is_finish_phase = "[finish]" in original_prompt.lower()

    # Get context and build prompt based on subagent type
    if subagent_type == AGENT_IMPLEMENT:
        assert task_dir is not None  # validated above
        context = get_implement_context(repo_root, task_dir)
        new_prompt = build_implement_prompt(original_prompt, context)
    elif subagent_type == AGENT_CHECK:
        assert task_dir is not None  # validated above
        if is_finish_phase and check_profile == "quality":
            # Finish phase: use finish context (lighter, focused on final verification)
            context = get_finish_context(repo_root, task_dir)
            new_prompt = build_finish_prompt(original_prompt, context)
        else:
            # Regular check phase: use check context (full specs for self-fix loop)
            context = get_check_context(repo_root, task_dir)
            new_prompt = build_check_prompt(original_prompt, context, check_profile or "quality")
    elif subagent_type == AGENT_RESEARCH:
        # Research can work without task directory
        context = get_research_context(repo_root, task_dir)
        new_prompt = build_research_prompt(original_prompt, context)
    else:
        _exit_passthrough(platform)

    if not context:
        _exit_passthrough(platform)

    new_prompt += (
        f"\n\nCaller workspace: {active.invocation_root}\n"
        f"Task workspace: {repo_root}"
    )
    # Return updated input. Most platforms ignore unrecognized fields, so we
    # include multiple formats. ZCode and Antigravity are stricter.
    print(json.dumps(_updated_prompt_output(tool_input, new_prompt, platform), ensure_ascii=False))
    sys.exit(0)


def _updated_prompt_output(tool_input: dict, new_prompt: str, platform: str | None) -> dict:
    """Preserve each host's existing prompt-replacement envelope."""
    if platform == "antigravity":
        return {
            "decision": "allow",
            "overwrite": {
                "Prompt": new_prompt,
            },
        }
    updated = {**tool_input, "prompt": new_prompt}
    if platform == "zcode":
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": updated,
            }
        }
    else:
        output = {
            # Claude Code / Qoder / CodeBuddy / Droid format
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": updated,
            },
            # Cursor format
            "permission": "allow",
            "updated_input": updated,
            # Gemini format
            "updatedInput": updated,
        }

    return output


if __name__ == "__main__":
    main()
