#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Session Start Hook - Inject structured context
"""
from __future__ import annotations

# IMPORTANT: Suppress all warnings FIRST
import warnings
warnings.filterwarnings("ignore")

import json
import os
import re
import shlex
import subprocess
import sys
from io import StringIO
from pathlib import Path


def _normalize_windows_shell_path(path_str: str) -> str:
    """Normalize Unix-style shell paths to real Windows paths.

    On Windows, shells like Git Bash / MSYS2 / Cygwin may report paths like
    `/d/Users/...` or `/cygdrive/d/Users/...`. `Path.resolve()` will misinterpret
    these as `D:/d/Users...` on drive D: (or similar), breaking repo root
    detection.

    This function is intentionally conservative: it only rewrites patterns that
    unambiguously represent a drive letter mount.
    """
    if not isinstance(path_str, str) or not path_str:
        return path_str

    # Only relevant on Windows; keep other platforms untouched.
    if not sys.platform.startswith("win"):
        return path_str

    p = path_str.strip()

    # Already a Windows drive path (C:\... or C:/...)
    if re.match(r"^[A-Za-z]:[\/]", p):
        return p

    # MSYS/Git-Bash style: /c/Users/... or /d/Work/...
    m = re.match(r"^/([A-Za-z])/(.*)", p)
    if m:
        drive, rest = m.group(1).upper(), m.group(2)
        rest = rest.replace('/', '\\')
        return f"{drive}:\\{rest}"

    # Cygwin style: /cygdrive/c/Users/...
    m = re.match(r"^/cygdrive/([A-Za-z])/(.*)", p)
    if m:
        drive, rest = m.group(1).upper(), m.group(2)
        rest = rest.replace('/', '\\')
        return f"{drive}:\\{rest}"

    # WSL mounted drive (sometimes leaked into env): /mnt/c/Users/...
    m = re.match(r"^/mnt/([A-Za-z])/(.*)", p)
    if m:
        drive, rest = m.group(1).upper(), m.group(2)
        rest = rest.replace('/', '\\')
        return f"{drive}:\\{rest}"

    return path_str


_FIRST_REPLY_NOTICE_HEAD = """<first-reply-notice>
On the first visible assistant reply in this session, briefly acknowledge that Trellis SessionStart context loaded."""

_FIRST_REPLY_NOTICE_TAIL = """Choose the acknowledgment language in this order:
1. Use the language of the user's current request (the user message that triggered this reply).
2. If that request has no clear natural language, use an explicitly established project communication language.
3. If neither provides a language, output the language-neutral fallback exactly: `Trellis SessionStart ✓`.
Continue directly with the user's request after the acknowledgment.
The acknowledgment must not alter the language used for the remainder of the response.
This notice is one-shot: do not repeat it after the first visible assistant reply in this session.
</first-reply-notice>"""

FIRST_REPLY_NOTICE = f"{_FIRST_REPLY_NOTICE_HEAD}\n{_FIRST_REPLY_NOTICE_TAIL}"


def _build_first_reply_notice(update_hint: str | None) -> str:
    """First-reply notice, carrying the Trellis update reminder when there is one.

    The reminder has to reach the *user*, not just the model's context — a line
    buried in SessionStart context is exactly how the update step kept getting
    skipped. This block is already the payload's one "say it out loud" channel,
    so the hint rides along instead of growing a second mechanism.

    With no hint the notice is byte-identical to the plain constant: no empty
    block, no placeholder line.
    """
    if not update_hint:
        return FIRST_REPLY_NOTICE
    return (
        f"{_FIRST_REPLY_NOTICE_HEAD}\n"
        f"Also relay this Trellis maintenance notice on its own line in that same reply: {update_hint}\n"
        f"{_FIRST_REPLY_NOTICE_TAIL}"
    )


# Force UTF-8 on stdin/stdout/stderr on Windows. Default codepage there is
# cp936 / cp1252 / etc. — non-ASCII content (Chinese task names, prd snippets)
# both in stdin (hook payload from host CLI) and stdout (our emitted blocks)
# raises UnicodeDecodeError / UnicodeEncodeError. Equivalent to `python -X utf8`
# but applied per-stream so we don't depend on host CLI's command wiring.
if sys.platform.startswith("win"):
    import io as _io
    for _stream_name in ("stdin", "stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is None:
            continue
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
            except Exception:
                pass  # Optional Windows stream setup; keep hook startup non-fatal.
        elif hasattr(_stream, "detach"):
            try:
                setattr(sys, _stream_name, _io.TextIOWrapper(_stream.detach(), encoding="utf-8", errors="replace"))
            except Exception:
                pass  # Optional Windows stream setup; keep hook startup non-fatal.



def _has_curated_jsonl_entry(jsonl_path: Path, repo_root: Path) -> bool:
    """Return True iff jsonl has at least one row with a ``file`` field.

    A newly created jsonl is empty, and older tasks may still carry a
    ``{"_example": ...}`` placeholder row (no ``file`` key) — neither is
    "ready". Readiness requires at least one curated entry. Matches the
    contract used by hook-inject and pull-based sub-agent context loaders.
    """
    try:
        for line in read_file(jsonl_path, repo_root).splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("file"):
                return True
    except (OSError, UnicodeDecodeError):
        return False
    return False


def should_skip_injection() -> bool:
    """Check if any platform's non-interactive flag is set, or if Trellis
    hooks are explicitly disabled via TRELLIS_HOOKS=0 / TRELLIS_DISABLE_HOOKS=1.
    """
    if os.environ.get("TRELLIS_HOOKS") == "0":
        return True
    if os.environ.get("TRELLIS_DISABLE_HOOKS") == "1":
        return True
    non_interactive_vars = [
        "CLAUDE_NON_INTERACTIVE",
        "QODER_NON_INTERACTIVE",
        "CODEBUDDY_NON_INTERACTIVE",
        "FACTORY_NON_INTERACTIVE",
        "CURSOR_NON_INTERACTIVE",
        "GEMINI_NON_INTERACTIVE",
        "KIRO_NON_INTERACTIVE",
        "COPILOT_NON_INTERACTIVE",
        "TRAE_NON_INTERACTIVE",
        "ZCODE_NON_INTERACTIVE",
    ]
    return any(os.environ.get(var) == "1" for var in non_interactive_vars)


def _is_project_path(path: Path, repo_root: Path) -> bool:
    scripts_dir = repo_root / ".trellis" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from common.path_boundary import is_project_path  # type: ignore[import-not-found]

    return is_project_path(path, repo_root)


def read_file(path: Path, repo_root: Path, fallback: str = "") -> str:
    scripts_dir = repo_root / ".trellis" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from common.path_boundary import ProjectPathError, require_project_path  # type: ignore[import-not-found]

    try:
        require_project_path(path, repo_root)
        return path.read_text(encoding="utf-8")
    except (FileNotFoundError, PermissionError, ProjectPathError):
        return fallback


def _repo_relative(repo_root: Path, path: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return str(path)


def _run_git(repo_root: Path, args: list[str]) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            cwd=str(repo_root),
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, PermissionError):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


def _format_git_state(repo_root: Path) -> str:
    branch = _run_git(repo_root, ["branch", "--show-current"]) or "(detached)"
    dirty_lines = [
        line for line in _run_git(repo_root, ["status", "--porcelain", "--", "."]).splitlines()
        if line.strip()
    ]
    dirty_text = "clean" if not dirty_lines else f"dirty {len(dirty_lines)} paths"
    return f"Git: branch {branch}; {dirty_text}."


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


def _is_antigravity_subsession(input_data: dict) -> bool:
    """Return True when the Antigravity host natively marks a sub-agent session."""
    if input_data.get("isSubagent") is True:
        return True
    parent_id = input_data.get("parentConversationId")
    if isinstance(parent_id, str) and parent_id.strip():
        return True
    conv_id = input_data.get("conversationId")
    root_id = input_data.get("rootConversationId")
    if (
        isinstance(conv_id, str)
        and isinstance(root_id, str)
        and conv_id.strip()
        and root_id.strip()
        and conv_id.strip() != root_id.strip()
    ):
        return True
    raw_meta = os.environ.get("ANTIGRAVITY_SOURCE_METADATA")
    if raw_meta:
        try:
            meta = json.loads(raw_meta)
        except (json.JSONDecodeError, ValueError):
            meta = None
        if isinstance(meta, dict):
            m_conv = meta.get("conversationId")
            m_root = meta.get("rootConversationId")
            if (
                isinstance(m_conv, str)
                and isinstance(m_root, str)
                and m_conv.strip()
                and m_root.strip()
                and m_conv.strip() != m_root.strip()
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


def _find_trellis_project_dir(start: Path) -> Path | None:
    cur = start.resolve()
    while True:
        if (cur / ".trellis").is_dir():
            return cur
        if cur == cur.parent:
            return None
        cur = cur.parent


def _detect_platform(input_data: dict) -> str | None:
    if isinstance(input_data.get("cursor_version"), str):
        return "cursor"
    if _is_antigravity_payload(input_data):
        return "antigravity"
    # CLAUDE_PROJECT_DIR is a compatibility alias that several hosts set
    # alongside their own variable — CodeBuddy, ZCode and Trae all do. It must
    # therefore be checked LAST, or every one of them is detected as claude and
    # the context key becomes `claude_<their-session-id>`. That key does not
    # match the session file `task.py start` wrote under the host's real name,
    # so every turn reports no_task while the pointer exists on disk.
    # Observed on CodeBuddy IDE 4.10.4: session file `codebuddy_ae54840e….json`
    # alongside marker `update-check-claude_ae54840e….marker`, same id.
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
    script_parts = set(Path(sys.argv[0]).resolve().parts)
    if ".claude" in script_parts:
        return "claude"
    if ".cursor" in script_parts:
        return "cursor"
    if ".codex" in script_parts:
        return "codex"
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
    if ".trae" in script_parts:
        return "trae"
    if ".zcode" in script_parts:
        return "zcode"
    if ".agents" in script_parts:
        return "antigravity"
    if os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or os.environ.get("ANTIGRAVITY_AGENT"):
        return "antigravity"
    return None


def _resolve_context_key(trellis_dir: Path, input_data: dict) -> str | None:
    scripts_dir = trellis_dir / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from common.active_task import resolve_context_key  # type: ignore[import-not-found]

    return resolve_context_key(input_data, platform=_detect_platform(input_data))


def _persist_context_key_for_bash(context_key: str | None, repo_root: Path) -> None:
    """Expose Trellis session identity to later Claude Code Bash commands.

    Claude Code SessionStart hooks can append exports to CLAUDE_ENV_FILE; those
    variables are then available to Bash tools in the same conversation. Without
    this bridge, `task.py start` has hook stdin during SessionStart but no
    session identity when the AI later runs it as a normal shell command.

    CLAUDE_ENV_FILE is user-owned (conda init, proxy settings, ...) and the host
    shell sources it for every command, so an unconditional append grows it
    without bound — one line per SessionStart forever. Skip the write when the
    *last* existing TRELLIS_CONTEXT_ID export already assigns this value. Last
    wins in shell, so only the final assignment describes the effective state:
    "the value appears somewhere in the file" would wrongly skip after a switch
    A -> B -> A, leaving the shell on B.
    """
    if not context_key:
        return
    env_file = os.environ.get("CLAUDE_ENV_FILE")
    if not env_file:
        return
    if not _is_project_path(Path(os.path.abspath(env_file)), repo_root):
        print("[WARN] CLAUDE_ENV_FILE must be inside the project.", file=sys.stderr)
        return
    export_line = f"export TRELLIS_CONTEXT_ID={shlex.quote(context_key)}"
    try:
        if _last_context_key_export(env_file) == export_line:
            return
        with open(env_file, "a", encoding="utf-8") as handle:
            handle.write(f"{export_line}\n")
    except OSError:
        pass  # Optional shell bridge; keep session-start non-fatal.


def _last_context_key_export(env_file: str) -> str | None:
    """Return the last `export TRELLIS_CONTEXT_ID=` line in env_file, if any.

    A missing file means "no previous export" (the caller then creates it).
    `errors="replace"` matters: a user env file with non-UTF-8 bytes would
    otherwise raise UnicodeDecodeError, which is a ValueError — not an OSError —
    and would escape the caller's non-fatal guard.
    """
    last_export = None
    try:
        with open(env_file, "r", encoding="utf-8", errors="replace") as handle:
            for raw_line in handle:
                stripped = raw_line.strip()
                if stripped.startswith("export TRELLIS_CONTEXT_ID="):
                    last_export = stripped
    except FileNotFoundError:
        return None
    return last_export


def _resolve_update_hint(trellis_dir: Path, context_key: str | None) -> str | None:
    """Ask common.session_context whether a Trellis update is available.

    Throttling lives there: the first SessionStart of a session writes a marker
    under `.trellis/.runtime/`, and later ones (clear, compact) return without
    spawning `trellis --version`. The resolved `context_key` is passed through so
    the marker is scoped to the same session identity the rest of the hook uses,
    rather than session_context's environment-only fallback.

    Best-effort: a missing scripts dir, an import error, or anything raised while
    probing versions leaves the rest of the payload untouched.
    """
    scripts_dir = trellis_dir / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        from common.session_context import get_update_hint  # type: ignore[import-not-found]

        return get_update_hint(trellis_dir.parent, context_key)
    except Exception:
        return None  # Optional reminder; keep session-start non-fatal.


def _resolve_active_task(trellis_dir: Path, input_data: dict, *, platform: str | None = None):
    scripts_dir = trellis_dir / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from common.active_task import resolve_active_task  # type: ignore[import-not-found]

    return resolve_active_task(
        trellis_dir.parent,
        input_data,
        platform=platform or _detect_platform(input_data),
    )


def run_script(script_path: Path, context_key: str | None = None) -> str:
    try:
        if script_path.suffix == ".py":
            # Add PYTHONIOENCODING to force UTF-8 in subprocess
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            if context_key:
                env["TRELLIS_CONTEXT_ID"] = context_key
            cmd = [sys.executable, "-W", "ignore", str(script_path)]
        else:
            env = os.environ.copy()
            if context_key:
                env["TRELLIS_CONTEXT_ID"] = context_key
            cmd = [str(script_path)]

        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            cwd=script_path.parent.parent.parent,
            env=env,
        )
        return result.stdout if result.returncode == 0 else "No context available"
    except (subprocess.TimeoutExpired, FileNotFoundError, PermissionError):
        return "No context available"


def _normalize_task_ref(task_ref: str) -> str:
    normalized = task_ref.strip()
    if not normalized:
        return ""

    path_obj = Path(normalized)
    if path_obj.is_absolute():
        return str(path_obj)

    normalized = normalized.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]

    if normalized.startswith("tasks/"):
        return f".trellis/{normalized}"

    return normalized


def _resolve_task_dir(trellis_dir: Path, task_ref: str) -> Path:
    normalized = _normalize_task_ref(task_ref)
    path_obj = Path(normalized)
    if path_obj.is_absolute():
        return path_obj
    if normalized.startswith(".trellis/"):
        return trellis_dir.parent / path_obj
    return trellis_dir / "tasks" / path_obj


def _load_task_data(trellis_dir: Path, task_dir: Path) -> dict:
    """Read task metadata through the shared historical-data boundary."""
    scripts_dir = trellis_dir / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from common.tasks import load_task  # type: ignore[import-not-found]

    task = load_task(task_dir, trellis_dir.parent)
    return task.raw if task is not None else {}


def _get_task_status(trellis_dir: Path, input_data: dict) -> str:
    """Return compact active-task status, artifact presence, and next action."""
    platform = _detect_platform(input_data)
    active = _resolve_active_task(trellis_dir, input_data, platform=platform)

    if getattr(active, "error", None) or getattr(active, "stale", False):
        return f"Status: TASK ERROR\nError: {active.error or 'stale binding'}\nSource: {active.source}"

    if not active.task_path:
        return (
            "Status: NO ACTIVE TASK\n"
            "Next-Action: Classify the current turn before creating any Trellis task. "
            "Simple conversation / small task asks only whether this turn should create a Trellis task. "
            "Complex task asks whether task creation and planning are allowed."
        )

    task_ref = active.task_path
    task_dir = active.resolved_task_path
    trellis_dir = active.task_workspace_root / ".trellis"
    if active.stale or not task_dir.is_dir():
        return (
            f"Status: STALE POINTER\nTask: {task_ref}\n"
            f"Next-Action: Run `python3 ./.trellis/scripts/task.py finish` to clear the stale pointer, "
            "then ask the user what to work on next."
        )

    task_data = _load_task_data(trellis_dir, task_dir)

    if task_data.get("schema_version") == "2.0":
        from common.delivery_session import get_current_delivery  # type: ignore[import-not-found]
        query = get_current_delivery(active.invocation_root, input_data, platform=platform)
        view = {key: query[key] for key in ("kind", "key", "code", "message") if key in query}
        if query["kind"] in ("current", "terminal_delivery"):
            view.update(phase=query["delivery"]["phase"], planning_root=query["delivery"]["planning_root"])
        return f"Delivery query: {json.dumps(view, ensure_ascii=False)}\nNext: Load get_context.py --mode continuation; the active workflow owns routing."

    task_title = task_data.get("title", task_ref)
    task_status = task_data.get("status", "unknown")
    artifact_names = ("prd.md", "design.md", "implement.md", "implement.jsonl", "check.jsonl")
    present = [name for name in artifact_names if (task_dir / name).is_file()]
    if (task_dir / "research").is_dir():
        present.append("research/")
    present_line = ", ".join(present) if present else "(none)"

    if task_status == "completed":
        return (
            f"Status: COMPLETED\nTask: {task_title}\n"
            f"Present: {present_line}\n"
            "Next-Action: Run `/trellis:finish-work`. If the working tree is dirty, return to Phase 3.4 first."
        )

    has_prd = (task_dir / "prd.md").is_file()
    has_design = (task_dir / "design.md").is_file()
    has_implement_plan = (task_dir / "implement.md").is_file()
    implement_jsonl = task_dir / "implement.jsonl"
    check_jsonl = task_dir / "check.jsonl"
    jsonl_ready = (
        (not implement_jsonl.is_file() or _has_curated_jsonl_entry(implement_jsonl, trellis_dir.parent))
        and (not check_jsonl.is_file() or _has_curated_jsonl_entry(check_jsonl, trellis_dir.parent))
    )

    if task_status == "planning" and not has_prd:
        return (
            f"Status: PLANNING\nTask: {task_title}\n"
            f"Present: {present_line}\n"
            "Next-Action: Load `trellis-brainstorm` and write `prd.md`. Stay in planning."
        )

    if task_status == "planning":
        missing_complex = [
            name for name, exists in (
                ("design.md", has_design),
                ("implement.md", has_implement_plan),
            )
            if not exists
        ]
        next_bits: list[str] = []
        if missing_complex:
            next_bits.append(
                "Lightweight task can request start review with PRD-only; "
                f"complex task must add {', '.join(missing_complex)} before start"
            )
        else:
            next_bits.append("Planning artifacts are present; ask for review before `task.py start`")
        if not jsonl_ready:
            next_bits.append("curate `implement.jsonl` and `check.jsonl` before sub-agent mode start")
        return (
            f"Status: PLANNING\nTask: {task_title}\n"
            f"Present: {present_line}\n"
            f"Next-Action: {'; '.join(next_bits)}. Do not enter implementation until the user confirms start."
        )

    return (
        f"Status: {str(task_status).upper()}\nTask: {task_title}\n"
        f"Present: {present_line}\n"
        "Next-Action: Follow the matching per-turn workflow-state. "
        "Implementation/check context order is jsonl entries -> `prd.md` -> `design.md if present` -> `implement.md if present`."
    )


def _load_trellis_config(trellis_dir: Path, input_data: dict) -> tuple:
    """Load Trellis config for session-start decisions.

    Returns:
        (is_mono, packages_dict, spec_scope, task_pkg, default_pkg)
    """
    scripts_dir = trellis_dir / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))

    try:
        from common.config import get_default_package, get_packages, get_spec_scope, is_monorepo  # type: ignore[import-not-found]
        active = _resolve_active_task(trellis_dir, input_data)
        repo_root = getattr(active, "task_workspace_root", None) or trellis_dir.parent
        trellis_dir = repo_root / ".trellis"
        is_mono = is_monorepo(repo_root)
        packages = get_packages(repo_root) or {}
        scope = get_spec_scope(repo_root)

        # Get active task's package
        task_pkg = None
        if active.task_path and not active.error:
            data = _load_task_data(trellis_dir, active.resolved_task_path)
            tp = data.get("package")
            if isinstance(tp, str) and tp:
                task_pkg = tp

        default_pkg = get_default_package(repo_root)
        return is_mono, packages, scope, task_pkg, default_pkg
    except Exception:
        return False, {}, None, None, None


def _check_legacy_spec(trellis_dir: Path, is_mono: bool, packages: dict) -> str | None:
    """Check for legacy spec directory structure in monorepo.

    Returns warning message if legacy structure detected, None otherwise.
    """
    if not is_mono or not packages:
        return None

    spec_dir = trellis_dir / "spec"
    if not _is_project_path(spec_dir, trellis_dir.parent) or not spec_dir.is_dir():
        return None

    # Check for legacy flat spec dirs (spec/backend/, spec/frontend/ with index.md)
    has_legacy = False
    for legacy_name in ("backend", "frontend"):
        legacy_dir = spec_dir / legacy_name
        if (_is_project_path(legacy_dir / "index.md", trellis_dir.parent)
                and legacy_dir.is_dir() and (legacy_dir / "index.md").is_file()):
            has_legacy = True
            break

    if not has_legacy:
        return None

    # Check which packages are missing spec/<pkg>/ directory
    missing = [
        name for name in sorted(packages.keys())
        if not _is_project_path(spec_dir / name, trellis_dir.parent) or not (spec_dir / name).is_dir()
    ]

    if not missing:
        return None  # All packages have spec dirs

    if len(missing) == len(packages):
        return (
            f"[!] Legacy spec structure detected: found `spec/backend/` or `spec/frontend/` "
            f"but no package-scoped `spec/<package>/` directories.\n"
            f"Monorepo packages: {', '.join(sorted(packages.keys()))}\n"
            f"Please reorganize: `spec/backend/` -> `spec/<package>/backend/`"
        )
    return (
        f"[!] Partial spec migration detected: packages {', '.join(missing)} "
        f"still missing `spec/<pkg>/` directory.\n"
        f"Please complete migration for all packages."
    )


def _resolve_spec_scope(
    is_mono: bool,
    packages: dict,
    scope,
    task_pkg: str | None,
    default_pkg: str | None,
) -> set | None:
    """Resolve which packages should have their specs injected.

    Returns:
        Set of package names to include, or None for full scan.
    """
    if not is_mono or not packages:
        return None  # Single-repo: full scan

    if scope is None:
        return None  # No scope configured: full scan

    if isinstance(scope, str) and scope == "active_task":
        if task_pkg and task_pkg in packages:
            return {task_pkg}
        if default_pkg and default_pkg in packages:
            return {default_pkg}
        return None  # Fallback to full scan

    if isinstance(scope, list):
        valid = set()
        for entry in scope:
            if entry in packages:
                valid.add(entry)
            else:
                print(
                    f"Warning: spec_scope contains unknown package: {entry}, ignoring",
                    file=sys.stderr,
                )

        if valid:
            # Warn if active task is out of scope
            if task_pkg and task_pkg not in valid:
                print(
                    f"Warning: active task package '{task_pkg}' is out of configured spec_scope",
                    file=sys.stderr,
                )
            return valid

        # All entries invalid: fallback chain
        print(
            "Warning: all spec_scope entries invalid, falling back to task/default/full",
            file=sys.stderr,
        )
        if task_pkg and task_pkg in packages:
            return {task_pkg}
        if default_pkg and default_pkg in packages:
            return {default_pkg}
        return None  # Full scan

    return None  # Unknown scope type: full scan


def _collect_spec_index_paths(trellis_dir: Path, allowed_pkgs: set | None) -> list[str]:
    paths: list[str] = []
    repo_root = trellis_dir.parent
    if not _is_project_path(trellis_dir / "spec", repo_root):
        return paths
    guides_index = trellis_dir / "spec" / "guides" / "index.md"
    if _is_project_path(guides_index, repo_root) and guides_index.is_file():
        paths.append(".trellis/spec/guides/index.md")

    spec_dir = trellis_dir / "spec"
    if not spec_dir.is_dir():
        return paths

    for sub in sorted(spec_dir.iterdir()):
        if not _is_project_path(sub, repo_root) or not sub.is_dir() or sub.name.startswith(".") or sub.name == "guides":
            continue

        index_file = sub / "index.md"
        if _is_project_path(index_file, repo_root) and index_file.is_file():
            paths.append(f".trellis/spec/{sub.name}/index.md")
            continue

        if allowed_pkgs is not None and sub.name not in allowed_pkgs:
            continue
        for nested in sorted(sub.iterdir()):
            if not _is_project_path(nested, repo_root) or not nested.is_dir():
                continue
            nested_index = nested / "index.md"
            if _is_project_path(nested_index, repo_root) and nested_index.is_file():
                paths.append(f".trellis/spec/{sub.name}/{nested.name}/index.md")

    return paths


def _build_compact_current_state(
    trellis_dir: Path,
    input_data: dict,
    spec_index_paths: list[str],
) -> str:
    repo_root = trellis_dir.parent
    lines: list[str] = []

    try:
        from common.paths import get_tasks_dir  # type: ignore[import-not-found]
        from common.tasks import iter_active_tasks  # type: ignore[import-not-found]
    except Exception:
        get_tasks_dir = None  # type: ignore[assignment]
        iter_active_tasks = None  # type: ignore[assignment]

    lines.append(_format_git_state(repo_root))

    platform = _detect_platform(input_data)
    active = _resolve_active_task(trellis_dir, input_data, platform=platform)
    if getattr(active, "error", None) or getattr(active, "stale", False):
        lines.append(f"Current task: ERROR ({active.error or 'stale binding'}); source={active.source}.")
    elif active.task_path:
        task_dir = active.resolved_task_path
        status = "unknown"
        data = _load_task_data(active.task_workspace_root / ".trellis", task_dir)
        if data.get("schema_version") == "2.0":
            from common.delivery_session import get_current_delivery  # type: ignore[import-not-found]
            query = get_current_delivery(active.invocation_root, input_data, platform=platform)
            status = query["delivery"]["phase"] if query["kind"] in ("current", "terminal_delivery") else query["kind"]
            lines.append(f"Delivery selection: {query['kind']}; key={json.dumps(query.get('key'), ensure_ascii=False)}")
        else:
            status = str(data.get("status") or "unknown")
        lines.append(f"Current task: {_repo_relative(repo_root, task_dir)}; status={status}.")
        lines.append(f"Task workspace: {active.task_workspace_root}; caller workspace: {repo_root}.")
    else:
        lines.append("Current task: none.")

    if get_tasks_dir and iter_active_tasks:
        try:
            task_count = sum(1 for _ in iter_active_tasks(get_tasks_dir(repo_root), repo_root))
            lines.append(
                f"Project tasks: {task_count} total. Use `python3 ./.trellis/scripts/task.py list` only if needed."
            )
        except Exception:
            pass  # Optional task summary; keep compact state available.

    if spec_index_paths:
        lines.append(f"Spec indexes: {len(spec_index_paths)} available.")

    return "\n".join(lines)


def _extract_range(content: str, start_header: str, end_header: str) -> str:
    """Extract lines starting at `## start_header` up to (but excluding) `## end_header`.

    Both parameters are full header lines WITHOUT the `## ` prefix (e.g. "Phase Index").
    Returns empty string if start header is not found.
    End header missing → extracts to end of file.
    """
    lines = content.splitlines()
    start: int | None = None
    end: int = len(lines)
    start_match = f"## {start_header}"
    end_match = f"## {end_header}"
    for i, line in enumerate(lines):
        stripped = line.strip()
        if start is None and stripped == start_match:
            start = i
            continue
        if start is not None and stripped == end_match:
            end = i
            break
    if start is None:
        return ""
    return "\n".join(lines[start:end]).rstrip()


_BREADCRUMB_TAG_RE = re.compile(
    r"\[workflow-state:([A-Za-z0-9_-]+)\]\s*\n.*?\n\s*\[/workflow-state:\1\]",
    re.DOTALL,
)


def _strip_breadcrumb_tag_blocks(content: str) -> str:
    """Remove `[workflow-state:STATUS]...[/workflow-state:STATUS]` blocks.

    The tag blocks live inside `## Phase Index` (since v0.5.0-rc.0, when
    they were colocated with their phase summaries) and are consumed by the
    UserPromptSubmit hook (`inject-workflow-state.py`). The session-start
    payload already covers the full step bodies, so re-inlining the
    breadcrumbs here would just duplicate context.
    """
    stripped = _BREADCRUMB_TAG_RE.sub("", content)
    stripped = re.sub(r"<!--.*?-->", "", stripped, flags=re.DOTALL)
    stripped = re.sub(r"^\[(?!/?workflow-state:)/?[^\]\n]+\]\s*\n?", "", stripped, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", stripped).strip()


def _build_workflow_overview(workflow_path: Path) -> str:
    """Inject only the compact Phase Index summary for SessionStart."""
    content = read_file(workflow_path, workflow_path.parent.parent)
    if not content:
        return "No workflow.md found"

    out_lines = [
        "# Development Workflow - Session Summary",
        "Full guide: .trellis/workflow.md. Step detail: `python3 ./.trellis/scripts/get_context.py --mode phase --step <X.Y>`.",
        "",
    ]

    phases = _extract_range(content, "Phase Index", "Phase 1: Plan")
    if phases:
        out_lines.append(_strip_breadcrumb_tag_blocks(phases).rstrip())

    return "\n".join(out_lines).rstrip()


def main():
    try:
        hook_input = json.loads(sys.stdin.read())
        if not isinstance(hook_input, dict):
            hook_input = {}
    except (json.JSONDecodeError, ValueError):
        hook_input = {}

    platform = _detect_platform(hook_input)
    if should_skip_injection():
        if platform == "antigravity":
            print("{}", flush=True)
        sys.exit(0)

    if platform == "antigravity" and _is_antigravity_subsession(hook_input):
        print("{}", flush=True)
        return

    # Try platform-specific env vars, hook cwd, workspacePaths[0], fallback to cwd
    project_dir_env_vars = [
        "CLAUDE_PROJECT_DIR",
        "QODER_PROJECT_DIR",
        "CODEBUDDY_PROJECT_DIR",
        "FACTORY_PROJECT_DIR",
        "CURSOR_PROJECT_DIR",
        "GEMINI_PROJECT_DIR",
        "KIRO_PROJECT_DIR",
        "COPILOT_PROJECT_DIR",
        "TRAE_PROJECT_DIR",
        "ZCODE_PROJECT_DIR",
    ]
    project_dir = None
    for var in project_dir_env_vars:
        val = os.environ.get(var)
        if val:
            project_dir = Path(_normalize_windows_shell_path(val)).resolve()
            break
    if project_dir is None:
        candidates = [
            hook_input.get("cwd"),
            _first_workspace_path(hook_input),
            ".",
        ]
        first_resolved = None
        for raw_candidate in candidates:
            if not isinstance(raw_candidate, str) or not raw_candidate.strip():
                continue
            resolved = Path(_normalize_windows_shell_path(raw_candidate)).resolve()
            if first_resolved is None:
                first_resolved = resolved
            found = _find_trellis_project_dir(resolved)
            if found is not None:
                project_dir = found
                break
        if project_dir is None:
            project_dir = first_resolved or Path(".").resolve()

    trellis_dir = project_dir / ".trellis"
    if platform == "antigravity" and not trellis_dir.is_dir():
        print("{}", flush=True)
        return
    context_key = _resolve_context_key(trellis_dir, hook_input)
    _persist_context_key_for_bash(context_key, trellis_dir.parent)
    active = _resolve_active_task(trellis_dir, hook_input)
    task_trellis_dir = (getattr(active, "task_workspace_root", None) or project_dir) / ".trellis"

    # Load config for scope filtering and legacy detection
    is_mono, packages, scope_config, task_pkg, default_pkg = _load_trellis_config(
        trellis_dir,
        hook_input,
    )
    allowed_pkgs = _resolve_spec_scope(is_mono, packages, scope_config, task_pkg, default_pkg)

    output = StringIO()

    spec_index_paths = _collect_spec_index_paths(task_trellis_dir, allowed_pkgs)

    output.write("""<session-context>
Trellis compact SessionStart context. Use it to orient the session; load details on demand.
</session-context>

""")
    output.write(_build_first_reply_notice(_resolve_update_hint(trellis_dir, context_key)))
    output.write("\n\n")

    # Legacy migration warning
    legacy_warning = _check_legacy_spec(task_trellis_dir, is_mono, packages)
    if legacy_warning:
        output.write(f"<migration-warning>\n{legacy_warning}\n</migration-warning>\n\n")

    output.write("<current-state>\n")
    output.write(_build_compact_current_state(trellis_dir, hook_input, spec_index_paths))
    output.write("\n</current-state>\n\n")

    output.write("<trellis-workflow>\n")
    output.write(_build_workflow_overview(task_trellis_dir / "workflow.md"))
    output.write("\n</trellis-workflow>\n\n")

    output.write("<guidelines>\n")
    output.write(
        "Task context order for implementation/check: jsonl entries -> `prd.md` -> "
        "`design.md if present` -> `implement.md if present`. Missing optional artifacts "
        "are skipped for lightweight tasks.\n\n"
    )

    if spec_index_paths:
        output.write("## Available indexes (read on demand)\n")
        for p in spec_index_paths:
            output.write(f"- {p}\n")
        output.write("\n")

    output.write(
        "Discover more via: "
        "`python3 ./.trellis/scripts/get_context.py --mode packages`\n"
    )
    output.write("</guidelines>\n\n")

    # Check task status and inject structured tag
    task_status = _get_task_status(trellis_dir, hook_input)
    output.write(f"<task-status>\n{task_status}\n</task-status>\n\n")

    output.write("""<ready>
Context loaded. Follow <task-status>. Load workflow/spec/task details only when needed.
</ready>""")

    context_text = output.getvalue()

    # Kiro (CLI trellis agent agentSpawn) adds a hook's stdout directly to the
    # conversation context — no JSON envelope. Emit the bare overview text.
    # Conditionally isolated: all other platforms keep the JSON path below.
    if platform == "kiro":
        print(context_text, flush=True)
        return

    if platform == "antigravity":
        print(
            json.dumps(
                {
                    "injectSteps": [
                        {
                            "systemMessage": {
                                "systemMessage": context_text,
                            }
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return

    result: dict[str, object] = {
        # Claude Code / Qoder / CodeBuddy / Droid / Gemini / Copilot / Trae /
        # ZCode format.
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": context_text,
        },
    }
    # Cursor sessionStart format (top-level snake_case per Cursor docs).
    # ZCode reads BOTH `hookSpecificOutput.additionalContext` and top-level
    # `additional_context` without deduplication, so emitting both keys would
    # duplicate the context in the conversation. Keep the previous shared output
    # shape for every other platform.
    if platform != "zcode":
        result["additional_context"] = context_text

    # Output JSON - stdout is already configured for UTF-8
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
