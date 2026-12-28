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
  expect(counts).toMatchObject({ trees: 2, disk: 0, blobs: 100 });
}, 30_000);
