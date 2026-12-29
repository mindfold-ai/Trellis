"""Manual comparison. Run setup once in an empty directory, then measure per scripts tree."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path


def setup(root: Path) -> None:
    def git(*args: str, data: str = "") -> str:
        return subprocess.run(["git", "-C", str(root), *args], input=data, text=True,
                              check=True, capture_output=True).stdout.strip()

    root.mkdir()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "commit.gpgsign", "false")
    git("config", "gc.auto", "0")
    tasks = root / ".trellis/tasks/archive/2025-01"
    for index in range(500):
        directory = tasks / str(index)
        directory.mkdir(parents=True)
        (directory / "task.json").write_text(json.dumps({"id": f"old-{index}"}))
    refs = []
    for group in range(2):
        if group:
            (tasks / "0/prd.md").write_text("updated")
        git("add", ".trellis/tasks")
        tree = git("write-tree")
        for index in range(group * 1250, (group + 1) * 1250):
            oid = git("commit-tree", tree, "-m", str(index))
            namespace = "heads" if index % 2 else "remotes/origin"
            ref = "heads/main" if index == 2499 else f"{namespace}/test-{index}"
            refs.append(f"create refs/{ref} {oid}\n")
            if index % 2 == 0 and index < 698:
                git("worktree", "add", "-q", "--detach", str(root.parent / f"wt-{index}"), oid)
    git("update-ref", "--stdin", data="".join(refs))


def measure(root: Path, scripts: Path, reuse: bool) -> None:
    sys.path.insert(0, str(scripts))
    from common import git_objects, session_storage

    if reuse:
        # Candidate B on #80 only. For this controlled fixture verify ordinary
        # linked worktrees by their bidirectional administrative paths.
        identity = session_storage._workspace_identity

        def linked(path):
            if path == root:
                return identity(path)
            marker = path / ".git"
            admin = Path(marker.read_text().split(": ", 1)[1].strip())
            common = root / ".git"
            assert admin.parent == common / "worktrees"
            assert Path((admin / "gitdir").read_text().strip()) == marker
            assert (admin / (admin / "commondir").read_text().strip()).resolve() == common
            return path, common

        session_storage._workspace_identity = linked

    calls = Counter()
    reads = []
    blobs = []
    original = git_objects.read_blob_facts

    def batch(repo, oids, observe, **kwargs):
        def count(stream, size):
            calls["bodies"] += 1
            return observe(stream, size)
        facts = original(repo, oids, count, **kwargs)
        blobs.extend(facts)
        return facts

    def audit(event, args):
        if event == "subprocess.Popen" and args[0] == "git":
            calls["git"] += 1
            if "ls-tree" in args[1] and "-r" in args[1]:
                calls["trees"] += 1
        if event == "open" and str(args[0]).endswith("/task.json"):
            reads.append(1)

    git_objects.read_blob_facts = batch
    from common import task_store
    os.chdir(root)
    sys.addaudithook(audit)
    start = time.perf_counter()
    if hasattr(task_store, "_require_available_task_id"):
        task_store._require_available_task_id("fresh", root)
    else:
        from common import preflight_task_creation
        preflight_task_creation(root, "fresh", dir_name="01-01-fresh")
    elapsed = time.perf_counter() - start
    print(json.dumps({**calls, "disk": len(reads), "unique_blobs": len(set(blobs)), "seconds": elapsed}))


if __name__ == "__main__":
    repo = Path(sys.argv[2]).resolve()
    if sys.argv[1] == "setup":
        setup(repo)
    else:
        measure(repo, Path(sys.argv[3]).resolve(), sys.argv[1] == "reuse")
