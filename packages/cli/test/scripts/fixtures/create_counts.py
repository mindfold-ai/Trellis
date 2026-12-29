"""Run with a template scripts directory, including one extracted from a baseline."""
from __future__ import annotations

import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def measure(root: Path, scripts: Path) -> dict[str, float]:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "commit.gpgsign", "false")
    tasks = root / ".trellis/tasks"
    for index in range(100):
        directory = tasks / "archive/2025-01" / str(index)
        directory.mkdir(parents=True)
        (directory / "task.json").write_text(json.dumps({"id": f"old-{index}"}))
    git("add", ".trellis/tasks")
    # Two distinct task trees, with all metadata blobs shared between them.
    for index in range(20):
        if index == 10:
            (tasks / "archive/2025-01/0/prd.md").write_text("updated")
            git("add", ".trellis/tasks")
        git("commit", "--allow-empty", "-qm", str(index))
        namespace = "heads" if index % 2 else "remotes/origin"
        git("update-ref", f"refs/{namespace}/fixture-{index}", "HEAD")
        if index == 0:
            git("worktree", "add", "-q", "-b", "linked", str(root.parent / "linked"), "HEAD")
        elif index in (1, 10, 11):
            git("worktree", "add", "-q", "--detach", str(root.parent / str(index)), "HEAD")

    sys.path.insert(0, str(scripts))
    from common import git_objects, task_utils

    counts = {"trees": 0, "blobs": 0, "probes": 0}
    reads = []
    original_read = task_utils.read_task_id_reservation
    original_batch = git_objects.read_blob_facts

    def reservation(*args, **kwargs):
        reads.append(1)
        return original_read(*args, **kwargs)

    def batch(root, oids, observe, **kwargs):
        def count_body(stream, size):
            counts["blobs"] += 1
            return observe(stream, size)
        return original_batch(root, oids, count_body, **kwargs)

    def audit(event, args):
        if event == "subprocess.Popen" and ("status" in args[1] or "ls-files" in args[1]
                                            or ("rev-parse" in args[1] and "-C" in args[1]
                                                and Path(args[1][args[1].index("-C") + 1]).resolve() != root.resolve())):
            counts["probes"] += 1
        if event == "subprocess.Popen" and "ls-tree" in args[1] and "-r" in args[1]:
            counts["trees"] += 1

    task_utils.read_task_id_reservation = reservation
    git_objects.read_blob_facts = batch
    sys.addaudithook(audit)
    sys.argv = [str(scripts / "task.py"), "create", "Fresh", "--description", "Fixture",
                "--slug", "fresh", "--no-start"]
    previous = Path.cwd()
    os.chdir(root)
    start = time.monotonic()
    try:
        runpy.run_path(sys.argv[0], run_name="__main__")
    except SystemExit as exc:
        if exc.code != 0:
            raise
    finally:
        os.chdir(previous)
    assert len(list(tasks.glob("*-fresh/task.json"))) == 1
    return {**counts, "disk": len(reads), "seconds": time.monotonic() - start}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        print(json.dumps(measure(repo, Path(sys.argv[1]).resolve())))
