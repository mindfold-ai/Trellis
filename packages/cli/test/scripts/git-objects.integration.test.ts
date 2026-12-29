import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const scripts = path.resolve(__dirname, "../../src/templates/trellis/scripts");
const python = process.platform === "darwin" ? "/usr/bin/python3" : "python3";
const available = spawnSync(python, ["--version"]).status === 0;

describe.skipIf(!available)("operation-local Git object reader", () => {
  let root: string;
  beforeEach(() => {
    root = fs.mkdtempSync(path.join(os.tmpdir(), "trellis-git-objects-"));
    const git = (...args: string[]) => execFileSync("git", args, { cwd: root, stdio: "pipe" });
    git("init", "-q");
    fs.writeFileSync(path.join(root, "with\nnewline"), Buffer.alloc(2 * 1024 * 1024, 0x61));
    fs.writeFileSync(path.join(root, "empty"), "");
    git("add", ".");
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "batch fixture");
  });
  afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

  it("skips external and local gitlink prefixes while resolving trees across batches", () => {
    const result = spawnSync(python, ["-c", `
import subprocess
from pathlib import Path
from common.git_objects import BATCH_SIZE, resolve_subtrees

prefix = ".trellis/tasks"
local = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
links = {1: "f" * len(local), 2: local}
count = BATCH_SIZE // 2 + 1
# Import distinct commits sharing a tree, with two gitlinks amid normal rows.
commands = []
for i in range(count):
    commands.extend(["commit refs/heads/batch", "committer Fixture <fixture@example.invalid> 1700000000 +0000",
                     "data 1", "x", "deleteall"])
    if i in links:
        commands.append(f"M 160000 {links[i]} {prefix}")
    else:
        commands.extend([f"M 100644 inline {prefix}/file", "data 1", "x"])
    commands.append("")
subprocess.run(["git", "fast-import", "--quiet"], input="\\n".join(commands).encode("ascii"), check=True)
heads = subprocess.check_output(["git", "rev-list", "--reverse", "batch"], text=True).splitlines()
tree = subprocess.check_output(["git", "rev-parse", "batch:" + prefix], text=True).strip()
assert len(heads) == count

batches = []
run = subprocess.run
def record(command, **kwargs):
    if "--batch-check" in command:
        batches.append(len(kwargs["input"].splitlines()))
    return run(command, **kwargs)
subprocess.run = record
resolved = resolve_subtrees(Path.cwd(), heads, prefix)
assert resolved == {head: (tree, head) for i, head in enumerate(heads) if i not in links}
assert batches == [BATCH_SIZE, 2], batches
`], { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONPATH: scripts } });
    expect(result.status, result.stderr).toBe(0);
  });

  it("peels annotated tags and distinguishes absent paths from missing objects", () => {
    const result = spawnSync(python, ["-c", `
import subprocess
from pathlib import Path
from common.git_objects import resolve_subtrees
root = Path.cwd()
def git(*args):
    return subprocess.check_output(["git", "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
        "-c", "tag.gpgsign=false", *args], text=True).strip()
prefix = "nested [project]/scope\\nline"
directory = Path(prefix)
directory.mkdir(parents=True)
(directory / "file").write_text("payload")
git("add", ".")
git("commit", "-qm", "add scope")
git("commit", "--allow-empty", "-qm", "same tree")
git("tag", "-a", "snapshot", "-m", "snapshot")
tag = git("rev-parse", "snapshot")
head = git("rev-parse", "HEAD")
tree = git("rev-parse", "HEAD:" + prefix)
assert resolve_subtrees(root, [tag, "HEAD~~", head], prefix) == {
    tag: (tree, head), head: (tree, head)}
assert not resolve_subtrees(root, [head], "empty")
try:
    resolve_subtrees(root, ["0" * len(head)], prefix)
except ValueError:
    pass
else:
    raise AssertionError("missing commit treated as absent path")
for oid in (tree, git("rev-parse", "HEAD:nested [project]")):
    (root / ".git/objects" / oid[:2] / oid[2:]).unlink()
    try:
        resolve_subtrees(root, [head], prefix)
    except subprocess.CalledProcessError:
        pass
    else:
        raise AssertionError("missing tree treated as absent path")
`], { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONPATH: scripts } });
    expect(result.status, result.stderr).toBe(0);
  });

  it("reaps streaming readers and preserves Git and observer failures without spooling", () => {
    const result = spawnSync(python, ["-c", `
import subprocess
from pathlib import Path
from unittest import TestCase, mock
from common.git_objects import read_blob_facts
root = Path.cwd()
head, oid = subprocess.check_output(["git", "rev-parse", "HEAD", "HEAD:empty"], text=True).splitlines()
check = TestCase()
def consume(stream, size):
    return stream.read(size)
def reject(stream, size):
    raise LookupError("observer stopped")

with mock.patch("tempfile.TemporaryFile", side_effect=AssertionError("temporary write")):
    with check.assertRaises(ValueError):
        read_blob_facts(root, ["0" * len(oid)], consume, stream_only=True)
    with check.assertRaises(LookupError):
        read_blob_facts(root, [oid], reject, stream_only=True)
    with check.assertRaises(ValueError):
        read_blob_facts(root, [oid], consume, stream_only=True, exact_commit=head)
    absent = root / "absent"
    expected = subprocess.run(["git", "-C", str(absent), "cat-file", "--batch"], capture_output=True)
    with check.assertRaises(subprocess.CalledProcessError) as failure:
        read_blob_facts(absent, [oid], consume, stream_only=True)
    assert expected.stderr and failure.exception.stderr == expected.stderr

# Exercise the timeout path without a wall-clock assertion or a sleeping child.
children = []
class TimeoutOnShutdown(subprocess.Popen):
    def wait(self, timeout=None):
        if timeout is not None:
            children.append(self)
            raise subprocess.TimeoutExpired(self.args, timeout)
        return super().wait()
    def kill(self):
        self.killed = True
        super().kill()

with mock.patch("subprocess.Popen", TimeoutOnShutdown):
    with check.assertRaises(subprocess.TimeoutExpired) as failure:
        read_blob_facts(root, [oid], consume, stream_only=True)
    assert failure.exception.timeout == 20
    child, = children
    assert child.killed and child.returncode is not None
    assert child.stdin.closed and child.stdout.closed and child.stderr.closed
`], { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONPATH: scripts } });
    expect(result.status, result.stderr).toBe(0);
  });

  it("reads exact NUL paths and unique blobs with bounded reads, closing temporary files on success and ordinary parse failure", () => {
    const result = spawnSync(python, ["-c", `
import hashlib,json,sys
from pathlib import Path
from common import git_objects
root=Path.cwd()
tree=git_objects.read_tree(root,'HEAD')
assert 'with\\nnewline' in tree and 'empty' in tree
files=[];original=git_objects.tempfile.TemporaryFile
def temporary(*args,**kwargs):
    file=original(*args,**kwargs);files.append(file);return file
git_objects.tempfile.TemporaryFile=temporary
calls=[]
def consume(stream,size):
    calls.append(size);value=hashlib.sha256()
    while size:
        chunk=stream.read(min(size,65536));assert chunk;size-=len(chunk);value.update(chunk)
    return value.hexdigest()
oids=[tree['with\\nnewline'].oid,tree['empty'].oid]
facts=git_objects.read_blob_facts(root,oids+oids,consume)
assert len(facts)==2 and sorted(calls)==[0,2*1024*1024]
assert all(file.closed for file in files)
before=len(files)
calls.clear()
assert git_objects.read_blob_facts(root,oids+oids,consume,stream_only=True)==facts
assert sorted(calls)==[0,2*1024*1024] and len(files)==before
git_objects.verify_blob_objects(root,oids+oids)
assert all(file.closed for file in files)
def invalid_json(stream,size): return json.loads(stream.read(size).decode('utf-8'))
try: git_objects.read_blob_facts(root,oids[:1],invalid_json)
except json.JSONDecodeError: pass
else: raise AssertionError('invalid JSON accepted')
assert all(file.closed for file in files)
try: git_objects.read_blob_facts(root,['0'*40],consume)
except ValueError: pass
else: raise AssertionError('missing object accepted')
assert all(file.closed for file in files)
try: git_objects.verify_blob_objects(root,['0'*40])
except ValueError: pass
else: raise AssertionError('missing metadata object accepted')
assert all(file.closed for file in files)
print('ok')
`], { cwd: root, encoding: "utf8", env: { ...process.env, PYTHONPATH: scripts } });
    expect(result.status, result.stderr).toBe(0);
    expect(result.stdout.trim()).toBe("ok");
  });
});

it.skipIf(!available)("expands each task tree once across worktrees and refs, reading each metadata blob once", () => {
  const result = spawnSync(python, [path.join(__dirname, "fixtures/create_counts.py"), scripts], {
    encoding: "utf8",
  });
  expect(result.status, result.stderr).toBe(0);
  const counts = JSON.parse(result.stdout.trim().split("\n").pop() ?? "");
  expect(counts).toMatchObject({ trees: 2, disk: 500, blobs: 100, probes: 0 });
}, 30_000);
