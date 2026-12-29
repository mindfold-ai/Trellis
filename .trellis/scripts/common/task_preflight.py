"""Read-only task creation checks. Disk is authoritative for live workspaces."""
from __future__ import annotations

import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

from . import git_objects, task_utils
from .path_boundary import ProjectPathError, require_project_path
from .paths import FILE_TASK_JSON, get_tasks_dir
from .session_storage import (
    RepositoryFacts, SessionBindingError, _git, _workspace_identity, git_environment,
    repository_facts, validate_workspace, workspace_roots,
)
from .task_utils import TASK_ID_PATTERN, TaskIdentityError, TaskReservation, task_blob_reservation


class TaskCreationError(TaskIdentityError, SessionBindingError):
    """Structured diagnostics with project-relative locators and native CLI prose."""

    def __init__(self, code: str, message: str, *, source: str = "argument",
                 workspace: Path | None = None, ref: str | None = None, path: str | None = None):
        super().__init__(message)
        self.code = code
        self.source = source
        self.workspace = workspace
        self.ref = ref
        self.path = path


@dataclass(frozen=True)
class TaskPreflight:
    """Descriptive facts only. No public writer accepts this as authorization."""
    repo_root: Path
    common_dir: Path | None
    task_id: str
    dir_name: str | None
    task_ref: str | None
    git_root: Path | None


def _target_name(dir_name: str | None, task_ref: str | None) -> str | None:
    if task_ref is not None:
        if isinstance(task_ref, str) and dir_name is None:
            dir_name = task_ref.removeprefix(".trellis/tasks/")
        if not isinstance(task_ref, str) or task_ref != f".trellis/tasks/{dir_name}":
            raise TaskCreationError("invalid_task_ref", f"invalid_task_ref: {task_ref!r}")
    if dir_name is not None and (
        not isinstance(dir_name, str) or not dir_name.strip() or dir_name in (".", "archive")
        or ".." in dir_name or any(c in dir_name for c in ("/", "\\", "\0"))
    ):
        raise TaskCreationError("invalid_task_ref", f"invalid_task_ref: {dir_name!r}")
    return dir_name


@contextmanager
def _workspace_errors(workspace: Path, path: str = ".git") -> Iterator[None]:
    try:
        yield
    except TaskCreationError:
        raise
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        if isinstance(exc, SessionBindingError) and exc.workspace is not None:
            workspace = exc.workspace
        if isinstance(exc, ProjectPathError) or isinstance(exc.__cause__, ProjectPathError):
            code = "unsafe_path"
            if path == ".git":
                path = ".trellis"
        else:
            code = "invalid_workspace"
        raise TaskCreationError(code, str(exc), source="workspace", workspace=workspace, path=path) from exc


def _check_link(path: Path, workspace: Path) -> None:
    with _workspace_errors(workspace, path.relative_to(workspace).as_posix()):
        require_project_path(path, workspace)


def _store_exists(path: Path, workspace: Path) -> bool:
    if path.is_dir():
        return True
    if os.path.lexists(path):
        raise TaskCreationError("invalid_workspace", f"expected directory: {path}",
                                source="workspace", workspace=workspace, path=path.relative_to(workspace).as_posix())
    return False


def _children(parent: Path, workspace: Path, *, active: bool = False) -> Iterator[Path]:
    # A validated parent plus one literal, non-link entry stays inside the
    # same boundary. Only links need another complete path traversal.
    with os.scandir(parent) as entries:
        ordered = sorted(entries, key=lambda entry: entry.name)
    for entry in ordered:
        if active and entry.name == "archive":
            continue
        if entry.is_symlink() or os.name == "nt":
            _check_link(Path(entry.path), workspace)
        if entry.is_dir():
            yield Path(entry.path)


def _directories(tasks: Path, workspace: Path, name: str | None) -> Iterator[Path]:
    def check_target(parent: Path) -> None:
        if name is not None and os.path.lexists(parent / name):
            path = (parent / name).relative_to(workspace).as_posix()
            raise TaskCreationError("task_ref_occupied", f"task_ref_occupied: {workspace / path}",
                                    source="workspace", workspace=workspace, path=path)

    check_target(tasks)
    yield from _children(tasks, workspace, active=True)
    archive = tasks / "archive"
    _check_link(archive, workspace)
    if _store_exists(archive, workspace):
        for month in _children(archive, workspace):
            check_target(month)
            yield from _children(month, workspace)


def _check_workspace(workspace: Path, requested: str, name: str | None) -> None:
    tasks = get_tasks_dir(workspace)
    if not _store_exists(tasks, workspace):
        return
    conflicts: list[str] = []
    first = None
    for directory in _directories(tasks, workspace, name):
        metadata = directory / FILE_TASK_JSON
        if metadata.is_symlink() or os.name == "nt":
            _check_link(metadata, workspace)
        try:
            task_id, reason = task_utils.read_task_id_reservation(metadata)
            task_utils.check_reservation(requested, tasks, directory, task_id, reason, conflicts)
        except (ValueError, RecursionError) as exc:
            raise TaskCreationError("invalid_task_metadata", str(exc), source="workspace",
                                    workspace=workspace, path=metadata.relative_to(workspace).as_posix()) from exc
        if conflicts and first is None:
            first = metadata.relative_to(workspace).as_posix()
    if conflicts:
        raise TaskCreationError("task_id_collision", f"task_id_collision: {requested!r}: {'; '.join(conflicts)}",
                                source="workspace", workspace=workspace, path=first)


_TASK_METADATA = re.compile(r"(?:archive/.+/)?[^/]+/task\.json", re.DOTALL)


def _blob_reservation(stream: BinaryIO, size: int) -> TaskReservation:
    return task_blob_reservation(stream.read(size))


def _check_history(facts: RepositoryFacts, requested: str, name: str | None) -> None:
    root = facts.git_root
    assert root is not None
    prefix = get_tasks_dir(facts.invocation_root).relative_to(root).as_posix()
    env = dict(git_environment(), GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")
    ref = None
    locator = ".trellis/tasks"
    try:
        rows = subprocess.run(
            ["git", "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/remotes"],
            cwd=root, env=env, capture_output=True, check=True,
        ).stdout.splitlines()
        refs = [(oid.decode("ascii"), os.fsdecode(branch)) for oid, branch in
                (row.split(b" ", 1) for row in rows)]
        # Check detached object availability too, but never reserve a detached
        # commit's old identity over the current bytes of its checkout.
        tips = [oid for oid, _ in refs] + list(facts._worktree_heads.values())
        trees = git_objects.resolve_subtrees(root, tips, prefix, env=env)
        history: dict[str, tuple[str, str | None]] = {}
        for oid, branch in refs:
            if oid in trees:
                tree, commit = trees[oid]
                history.setdefault(tree, (commit, branch))
        for oid in facts._worktree_heads.values():
            if oid in trees:
                tree, commit = trees[oid]
                history.setdefault(tree, (commit, None))

        reservations: dict[str, TaskReservation] = {}
        folded = requested.casefold()
        for tree, (commit, ref) in history.items():
            locator = ".trellis/tasks"
            entries = git_objects.read_tree(root, tree, env=env)
            metadata = {path: entry for path, entry in entries.items()
                        if entry.kind != "tree" and _TASK_METADATA.fullmatch(path)}
            missing = [entry.oid for entry in metadata.values()
                       if entry.kind == "blob" and entry.oid not in reservations]
            if missing:
                reservations.update(git_objects.read_blob_facts(
                    root, missing, _blob_reservation, env=env, stream_only=True,
                ))
            if ref is None:
                continue
            if name is not None:
                for path in entries:
                    parts = path.split("/")
                    if path == name or (len(parts) == 3 and parts[0] == "archive" and parts[2] == name):
                        raise TaskCreationError("task_ref_occupied", f"task_ref_occupied: {path} at {commit}",
                                                source="history", ref=ref, path=f".trellis/tasks/{path}")
            for path, entry in metadata.items():
                locator = f".trellis/tasks/{path}"
                if entry.kind == "blob":
                    reserved_id = reservations[entry.oid].historical_id
                else:
                    payload = subprocess.run(
                        ["git", "show", f"{commit}:{prefix}/{path}"], cwd=root,
                        env=env, capture_output=True, check=True,
                    ).stdout
                    reserved_id = task_blob_reservation(payload).historical_id
                if reserved_id == folded:
                    raise TaskCreationError("task_id_collision", f"task_id_collision: {requested!r}: {locator} at {commit}",
                                            source="history", ref=ref, path=locator)
    except TaskCreationError:
        raise
    except (OSError, ValueError, RecursionError, subprocess.SubprocessError) as exc:
        raise TaskCreationError("history_unavailable", str(exc), source="history", ref=ref, path=locator) from exc


def preflight_task_creation(repo_root: Path, task_id: str, *, dir_name: str | None = None,
                            task_ref: str | None = None) -> TaskPreflight:
    """Check live reservations and branch tips without creating any resources."""
    if not isinstance(task_id, str) or not TASK_ID_PATTERN.fullmatch(task_id):
        raise TaskCreationError("invalid_task_id", f"invalid_task_id: {task_id!r}")
    name = _target_name(dir_name, task_ref)
    if not isinstance(repo_root, (str, Path)) or not str(repo_root):
        raise TaskCreationError("invalid_workspace", f"invalid_workspace: {repo_root!r}")
    root = Path(repo_root)
    with _workspace_errors(root):
        facts = repository_facts(root)
        workspaces = workspace_roots(facts, use_registrations=True)

    def inspect(workspace: Path) -> None:
        with _workspace_errors(workspace, ".trellis/tasks"):
            _check_workspace(workspace, task_id, name)

    if len(workspaces) == 1:
        inspect(workspaces[0])
    else:
        # Overlap independent disk reads. map surfaces errors in workspace order
        # and shutdown joins every reader before returning to the caller.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for _ in pool.map(inspect, workspaces):
                pass
    if facts.common_dir is not None:
        _check_history(facts, task_id, name)
    return TaskPreflight(facts.invocation_root, facts.common_dir, task_id, name,
                         f".trellis/tasks/{name}" if name else None, facts.git_root)


def _registered_target(top: Path, common: Path) -> bool:
    """A copied .git pointer can resolve the right common directory at an unlisted path."""
    admin = Path(_git(top, "rev-parse", "--absolute-git-dir").rstrip("\r\n")).resolve()
    if admin == common:
        return top / ".git" == common
    if admin.parent != common / "worktrees":
        return False
    # Git may write a relative backlink. Compare the parent before following
    # the marker itself so a symlink to another checkout cannot pass.
    backlink = os.fsdecode((admin / "gitdir").read_bytes().rstrip(b"\r\n"))
    marker = admin / backlink
    return marker.name == ".git" and marker.parent.resolve() == top


def target_workspace_facts(root: Path, common_dir: Path | None) -> RepositoryFacts:
    """Observe only the selected checkout, including one acquired after preflight."""
    root = root.resolve()
    if common_dir is None:
        facts = repository_facts(root)
        if facts.common_dir is None:
            return facts
    else:
        top, common = _workspace_identity(root)
        if common == common_dir and _registered_target(top, common):
            facts = RepositoryFacts(root, common, (top,), top, {root: (top, common)},
                                    {top: _git(top, "branch", "--show-current").strip()})
            validate_workspace(root, facts)
            return facts
    raise TaskCreationError("foreign_workspace", f"foreign_workspace: {root}",
                            source="workspace", workspace=root)


def require_creation_target(checked: TaskPreflight, target_checkout: Path) -> RepositoryFacts:
    """Verify repository, write boundary and live target reservations exactly once."""
    if not isinstance(target_checkout, (str, Path)) or not str(target_checkout):
        raise TaskCreationError("invalid_workspace", f"invalid_workspace: {target_checkout!r}")
    target = Path(target_checkout)
    with _workspace_errors(target):
        target = target.resolve()
        if checked.common_dir is None and target != checked.repo_root:
            raise TaskCreationError("foreign_workspace", f"foreign_workspace: {target}",
                                    source="workspace", workspace=target)
        facts = target_workspace_facts(target, checked.common_dir)
        if (checked.git_root and facts.git_root
                and checked.repo_root.relative_to(checked.git_root) != target.relative_to(facts.git_root)):
            raise TaskCreationError("foreign_workspace", f"different project path: {target}",
                                    source="workspace", workspace=target)
    with _workspace_errors(target, ".trellis/tasks"):
        tasks = get_tasks_dir(target)
        for boundary in (tasks.parent, tasks, tasks / "archive"):
            if not boundary.resolve().is_relative_to(target):
                raise TaskCreationError("unsafe_path", f"path resolves outside the project: {boundary}",
                                        source="workspace", workspace=target, path=boundary.relative_to(target).as_posix())
        _check_workspace(target, checked.task_id, checked.dir_name)
        return facts
