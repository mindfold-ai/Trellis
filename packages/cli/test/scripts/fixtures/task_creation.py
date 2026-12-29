"""Exercise the shipped Python API from a caller outside the target repository."""
from __future__ import annotations

import json
import os
import pickle
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / "src/templates/trellis/scripts"
sys.path.insert(0, str(SCRIPTS))
from common import TaskCreationError, preflight_task_creation, task_creation
from common.session_storage import SessionBindingError
from common.task_utils import TaskIdentityError

TASKS = ".trellis/tasks"
NAME = "02-03-feature"
REF = f"{TASKS}/{NAME}"
ID = "stable"
ARGS = dict(title="Feature", description="Create inside caller transaction",
            slug="feature", task_id=ID, base_branch="main", schema_version="legacy",
            source={"kind": "issue", "repo_ref": "castbox/Trellis",
                    "number": 82, "disposition": "exact_source"},
            date_prefix="02-03", scope="cli", no_start=True)


def git(root, *args, data=None):
    return subprocess.run(["git", *args], cwd=root, input=data, check=True,
                          capture_output=True, text=True).stdout.strip()


def snapshot(root):
    return {p.relative_to(root): (p.lstat().st_mode, os.readlink(p) if p.is_symlink()
                                 else p.read_bytes() if p.is_file() else None)
            for p in root.rglob("*")}


# Observe real file and process boundaries without wrapping implementation helpers.
events = []


def audit(event, args):
    if event in ("open", "os.mkdir", "os.remove", "os.rename", "os.scandir",
                 "os.listdir", "subprocess.Popen", "os.putenv", "os.unsetenv"):
        events.append((event, args[:3]))


sys.addaudithook(audit)


class Repository(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "main"
        self.peer = self.base / "peer"
        (self.root / ".trellis").mkdir(parents=True)
        (self.root / ".trellis/config.yaml").write_text("hooks:\n  after_create:\n    - echo created > hook.log\n")
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Fixture")
        git(self.root, "config", "user.email", "fixture@example.invalid")
        git(self.root, "config", "maintenance.auto", "false")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "base")

    @contextmanager
    def rejected(self, code, **fields):
        before = snapshot(self.base)
        with self.assertRaises(TaskCreationError) as caught:
            yield
        error = caught.exception
        if code == "task_id_collision":
            self.assertIsInstance(error, TaskIdentityError)
        if code == "foreign_workspace":
            self.assertIsInstance(error, SessionBindingError)
        self.assertEqual(error.code, code, str(error))
        for key, value in fields.items():
            self.assertEqual(getattr(error, key), value, str(error))
        self.assertEqual(snapshot(self.base), before)


class Preflight(Repository):
    def test_read_only_including_git_objects_and_aborted_contexts(self):
        old = self.root / TASKS / "old/task.json"
        old.parent.mkdir(parents=True)
        old.write_text('{"id":"existing"}')
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "history")
        before = snapshot(self.base)
        events.clear()
        result = preflight_task_creation(self.root, ID, task_ref=REF)
        self.assertEqual((result.repo_root, result.common_dir, result.task_id,
                          result.dir_name, result.task_ref),
                         (self.root, self.root / ".git", ID, NAME, REF))
        with task_creation(self.root, ID, dir_name=NAME) as unused:
            pass
        with self.assertRaises(InterruptedError):
            with task_creation(self.root, ID, task_ref=REF) as aborted:
                raise InterruptedError("caller rolls back")
        self.assertEqual([(name, args) for name, args in events
                          if name in ("os.mkdir", "os.remove", "os.rename")
                          or (name == "open" and isinstance(args[0], (str, bytes))
                              and os.fsdecode(args[0]) != os.devnull
                              and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))], [])
        self.assertEqual(snapshot(self.base), before)
        for handle in (unused, aborted):
            with self.rejected("creation_inactive"):
                handle.create(self.root, **ARGS)

    def test_invalid_inputs_before_caller_allocation(self):
        for task_id, target, code in [
            (ID, {}, "invalid_argument"),
            ("../bad", {"dir_name": NAME}, "invalid_task_id"),
            (ID, {"dir_name": "../bad"}, "invalid_task_ref"),
            (ID, {"task_ref": f"{REF}/task.json"}, "invalid_task_ref"),
            (ID, {"dir_name": NAME, "task_ref": REF + "-other"}, "invalid_task_ref"),
        ]:
            with self.subTest(target=target), self.rejected(code, source="argument"):
                with task_creation(self.root, task_id, **target):
                    self.fail("entered caller allocation")

    def test_detached_workspace_errors_and_obsolete_registration(self):
        git(self.root, "worktree", "add", "-q", "--detach", self.peer)
        file = self.peer / TASKS / "different/task.json"
        file.parent.mkdir(parents=True)
        for data, code in [(b'{"id":"stable"}', "task_id_collision"),
                           (b'{"id":"STABLE"}', "task_id_collision"),
                           (b"\xff", "invalid_task_metadata"),
                           (b'\xef\xbb\xbf{"id":"other"}', "invalid_task_metadata")]:
            file.write_bytes(data)
            with self.subTest(data=data), self.rejected(
                code, source="workspace", workspace=self.peer, path=f"{TASKS}/different/task.json"
            ):
                preflight_task_creation(self.root, ID)
        (self.peer / ".git").unlink()
        self.assertIn("prunable", git(self.root, "worktree", "list", "--porcelain"))
        before = snapshot(self.base)
        preflight_task_creation(self.root, ID)
        self.assertEqual(snapshot(self.base), before)
        (self.peer / ".git").write_text("broken")
        with self.rejected("invalid_workspace", workspace=self.peer, path=".git"):
            preflight_task_creation(self.root, ID)

    def test_non_git_and_archived_visible_name(self):
        (self.peer / ".trellis").mkdir(parents=True)
        self.assertIsNone(preflight_task_creation(self.peer, ID).common_dir)
        path = self.peer / TASKS / "archive/2025-01/01-02-Straße/task.json"
        path.parent.mkdir(parents=True)
        for payload in (None, b"{"):
            if payload:
                path.write_bytes(payload)
            with self.rejected("task_id_collision", source="workspace", workspace=self.peer):
                preflight_task_creation(self.peer, "STRASSE")
        with task_creation(self.peer, ID, task_ref=REF) as handle:
            self.assertEqual(handle.create(self.peer, **ARGS), self.peer / REF)

    def test_unreadable_historical_gitlink(self):
        locator = f"{TASKS}/old/task.json"
        missing = "f" * len(git(self.root, "rev-parse", "HEAD"))
        git(self.root, "update-index", "--add", "--cacheinfo", f"160000,{missing},{locator}")
        git(self.root, "commit", "-qm", "foreign gitlink")
        with self.rejected("history_unavailable", source="history", ref="refs/heads/main", path=locator):
            preflight_task_creation(self.root, ID)

    def test_history_only_identity_and_occupancy(self):
        # Build a genuine empty tree alongside a differently named metadata blob.
        def tree(*entries):
            return git(self.root, "mktree", data="".join(f"040000 tree {oid}\t{name}\n" for name, oid in entries))

        blob = git(self.root, "hash-object", "-w", "--stdin", data='{"id":"Straße"}')
        other = git(self.root, "mktree", data=f"100644 blob {blob}\ttask.json\n")
        empty = tree()
        archive = tree(("2025-03", tree(("archived", empty))))
        tasks = tree((NAME, empty), ("other", other), ("archive", archive))
        commit = git(self.root, "commit-tree", tree((".trellis", tree(("tasks", tasks)))), "-m", "tip")
        for ref in ("refs/heads/local", "refs/remotes/origin/remote"):
            git(self.root, "update-ref", ref, commit)
            with self.subTest(ref=ref):
                with self.rejected("task_id_collision", source="history", ref=ref, path=f"{TASKS}/other/task.json"):
                    preflight_task_creation(self.root, "STRASSE")
                for target in (NAME, "other", "archive/2025-03/archived"):
                    with self.rejected("task_ref_occupied", source="history", ref=ref, path=f"{TASKS}/{target}"):
                        with task_creation(self.root, ID, dir_name=Path(target).name):
                            self.fail("entered caller allocation for occupied path")
            git(self.root, "update-ref", "-d", ref)


class Creation(Repository):
    def test_single_scan_new_checkout_and_immediate_visibility(self):
        # An untracked record in the original checkout makes a redundant scan observable.
        old = self.root / TASKS / "existing/task.json"
        old.parent.mkdir(parents=True)
        old.write_text('{"id":"existing"}')
        for no_start in (True, False):
            with self.subTest(no_start=no_start):
                self.create_and_verify(no_start)
            git(self.root, "worktree", "remove", "--force", self.peer)

    def create_and_verify(self, no_start):
        events.clear()
        with task_creation(self.root, ID, task_ref=REF) as handle:
            with self.assertRaises(TypeError):
                pickle.dumps(handle)
            git(self.root, "worktree", "add", "-q", "--detach", self.peer)
            (self.peer / ".codex").mkdir()
            boundary = len(events)
            directory = handle.create(self.peer, **{**ARGS, "no_start": no_start})
            commands = [args[1] for name, args in events if name == "subprocess.Popen"]
            self.assertEqual(sum("for-each-ref" in cmd for cmd in commands), 1)
            scans = [str(args[0]) for name, args in events if name in ("os.scandir", "os.listdir")]
            self.assertEqual(scans.count(str(self.root / TASKS)), 1)
            for name, args in events[boundary:]:
                if name == "subprocess.Popen":
                    self.assertFalse({"for-each-ref", "cat-file", "ls-tree"}.intersection(args[1]))
                if name in ("open", "os.scandir", "os.listdir"):
                    self.assertFalse(str(args[0]).startswith(str(self.root / TASKS)), args)
                if name in ("os.putenv", "os.unsetenv"):
                    self.assertNotIn(args[0], ("TZ", b"TZ"))
            self.assertEqual(os.environ["TZ"], "UTC")
            self.assertEqual(directory, self.peer / REF)
            metadata = json.loads((directory / "task.json").read_text())
            for field in ("title", "description", "scope", "base_branch", "source"):
                self.assertEqual(metadata[field], ARGS[field])
            self.assertEqual(metadata["id"], ID)
            self.assertIn(ARGS["title"], (directory / "prd.md").read_text())
            for name in ("implement.jsonl", "check.jsonl"):
                self.assertEqual((directory / name).read_bytes(), b"")
            self.assertEqual((self.peer / "hook.log").read_text().strip(), "created")
            sessions = list((self.root / ".git/trellis/sessions").glob("*.json"))
            self.assertEqual(len(sessions), 0 if no_start else 1)
            if sessions:
                self.assertEqual(json.loads(sessions[0].read_text())["task_id"], ID)
            with self.rejected("creation_inactive"):
                handle.create(self.peer, **ARGS)
        with self.rejected("task_id_collision", workspace=self.peer, path=f"{REF}/task.json"):
            preflight_task_creation(self.root, ID)
        cli = subprocess.run([sys.executable, "-B", str(SCRIPTS / "task.py"), "create",
                              "Different", "--description", "Repeat", "--task-id", ID],
                             cwd=self.root, capture_output=True, text=True)
        self.assertEqual(cli.returncode, 1, cli.stderr)
        self.assertIn("task_id_collision", cli.stderr)
        self.assertEqual([p.name for p in (self.root / TASKS).iterdir()], ["existing"])

    def test_delivery_task_uses_target_declaration(self):
        with task_creation(self.root, ID, task_ref=REF) as handle:
            git(self.root, "worktree", "add", "-q", "--detach", self.peer)
            workflow = self.peer / ".trellis/workflow.md"
            workflow.write_bytes((SCRIPTS.parent / "workflow-delivery-v1.md").read_bytes())
            directory = handle.create(self.peer, **{**ARGS, "schema_version": "2.0"})
        record = json.loads((directory / "task.json").read_text())
        self.assertEqual(record["schema_version"], "2.0")
        self.assertEqual(record["deliveries"], [])
        self.assertNotIn("status", record)
        self.assertIn("whole-Task", (directory / "prd.md").read_text())

    def test_target_only_recheck(self):
        git(self.root, "worktree", "add", "-q", "--detach", self.peer)
        for path, code in [(REF, "task_ref_occupied"),
                           (f"{TASKS}/archive/2025-03/{NAME}", "task_ref_occupied"),
                           (f"{TASKS}/different", "task_id_collision")]:
            with self.subTest(path=path), task_creation(self.root, ID, dir_name=NAME) as handle:
                directory = self.peer / path
                directory.mkdir(parents=True)
                if code == "task_id_collision":
                    (directory / "task.json").write_text('{"id":"stable"}')
                locator = f"{path}/task.json" if code == "task_id_collision" else path
                with self.rejected(code, source="workspace", workspace=self.peer, path=locator):
                    handle.create(self.peer, **ARGS)
                with self.rejected("creation_inactive"):
                    handle.create(self.root, **ARGS)
                with self.rejected(code, workspace=self.peer):
                    preflight_task_creation(self.root, ID, dir_name=NAME)
                (directory / "task.json").unlink(missing_ok=True)
                directory.rmdir()

    def test_unregistered_checkout_copy_is_not_a_creation_target(self):
        git(self.root, "worktree", "add", "-q", "--detach", self.peer)
        copy = self.base / "unregistered"
        (copy / ".trellis").mkdir(parents=True)
        (copy / ".git").write_bytes((self.peer / ".git").read_bytes())
        self.assertEqual(Path(git(copy, "rev-parse", "--git-common-dir")).resolve(), self.root / ".git")
        with task_creation(self.root, ID, task_ref=REF) as handle:
            with self.rejected("foreign_workspace", workspace=copy):
                handle.create(copy, **ARGS)

    def test_foreign_checkout_and_mismatched_requests(self):
        (self.peer / ".trellis").mkdir(parents=True)
        git(self.peer, "init", "-q")
        nested = self.root / "other project"
        (nested / ".trellis").mkdir(parents=True)
        for target in (self.peer, nested):
            with self.subTest(target=target), task_creation(self.root, ID, task_ref=REF) as handle:
                with self.rejected("foreign_workspace", workspace=target):
                    handle.create(target, **ARGS)
        for change in ({"date_prefix": "02-04"}, {"task_id": "different"}, {"slug": "other"}):
            with self.subTest(change=change), task_creation(self.root, ID, dir_name=NAME) as handle:
                with self.rejected("creation_mismatch"):
                    handle.create(self.root, **{**ARGS, **change})

    @unittest.skipIf(os.name == "nt", "creating symlinks may require elevation")
    def test_link_escape_after_entry(self):
        with task_creation(self.root, ID, task_ref=REF) as handle:
            outside = self.base / "external storage"
            outside.mkdir()
            (self.root / TASKS).symlink_to(outside, target_is_directory=True)
            with self.rejected("unsafe_path", workspace=self.root, path=TASKS):
                handle.create(self.root, **ARGS)
            (self.root / TASKS).unlink()
        with task_creation(self.root, ID, task_ref=REF) as handle:
            directory = self.root / TASKS / "other"
            directory.mkdir(parents=True)
            (directory / "task.json").symlink_to(self.base / "outside")
            with self.rejected("unsafe_path", workspace=self.root, path=f"{TASKS}/other/task.json"):
                handle.create(self.root, **ARGS)


if __name__ == "__main__":
    unittest.main()
