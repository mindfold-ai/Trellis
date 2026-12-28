import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

const cli = path.resolve(
  import.meta.dirname,
  "../../src/templates/trellis/scripts/task.py",
);
const project = "nested project";
const tasks = `${project}/.trellis/tasks`;
const file = `${tasks}/existing/task.json`;
let sandbox: string;
let main: string;
let sibling: string;
let env: NodeJS.ProcessEnv;

function git(cwd: string, ...args: string[]) {
  return execFileSync("git", args, { cwd, env, encoding: "utf8" }).trim();
}

function write(name: string, data: string | Buffer) {
  const target = path.join(sibling, name);
  fs.mkdirSync(path.dirname(target), { recursive: true });
  fs.writeFileSync(target, data);
}

function commit() {
  git(sibling, "add", ".");
  git(sibling, "commit", "-qm", "Detached task records");
  expect(git(sibling, "status", "--porcelain")).toBe("");
}

function reject(id: string, reason: string, hookEnv: NodeJS.ProcessEnv = {}) {
  const result = spawnSync(
    "python3",
    [
      "-B",
      cli,
      "create",
      "Other",
      "--description",
      "Preflight",
      "--slug",
      "other",
      "--task-id",
      id,
    ],
    {
      cwd: path.join(main, project),
      encoding: "utf8",
      env: { ...env, TRELLIS_CONTEXT_ID: "create-test", ...hookEnv },
    },
  );
  expect(result.status, result.stderr).toBe(1);
  expect(result.stderr).toContain(reason);
  expect(fs.existsSync(path.join(main, tasks))).toBe(false);
  expect(fs.existsSync(path.join(main, ".git/trellis/sessions"))).toBe(false);
  return result.stderr;
}

// A clean tree and disk can return the same collision. Observe the actual
// metadata open and how far checkout inspection went, without replacing Git.
function expectDisk(stage: "direct" | "attributes" | "tree") {
  fs.writeFileSync(
    path.join(sandbox, "sitecustomize.py"),
    `
import os, sys
def audit(event, args):
    if event == "open" and args[0] == os.environ["METADATA"]:
        print("probe:disk", file=sys.stderr)
    if event == "subprocess.Popen":
        for command in ("status", "ls-tree"):
            if command in args[1]:
                print("probe:" + command, file=sys.stderr)
sys.addaudithook(audit)
`,
  );
  const trace = reject("original", "exact TaskId 'original'", {
    PYTHONPATH: sandbox,
    METADATA: path.join(sibling, file),
  });
  expect(trace).toContain("probe:disk");
  expect(trace.includes("probe:status")).toBe(stage !== "direct");
  expect(trace.includes("probe:ls-tree")).toBe(stage === "tree");
}

describe("create across registered worktrees", () => {
  beforeEach(() => {
    sandbox = fs.realpathSync(
      fs.mkdtempSync(path.join(os.tmpdir(), "create-worktrees-")),
    );
    main = path.join(sandbox, "main");
    sibling = path.join(sandbox, "sibling");
    env = {
      ...Object.fromEntries(
        Object.entries(process.env).filter(([key]) =>
          [
            "PATH",
            "Path",
            "SYSTEMROOT",
            "SystemRoot",
            "WINDIR",
            "PATHEXT",
          ].includes(key),
        ),
      ),
      HOME: sandbox,
      USERPROFILE: sandbox,
      GIT_CONFIG_NOSYSTEM: "1",
      GIT_AUTHOR_NAME: "Fixture",
      GIT_AUTHOR_EMAIL: "fixture@example.invalid",
      GIT_COMMITTER_NAME: "Fixture",
      GIT_COMMITTER_EMAIL: "fixture@example.invalid",
    };
    fs.mkdirSync(path.join(main, project, ".trellis"), { recursive: true });
    git(main, "init", "-q", "-b", "main");
    git(main, "config", "maintenance.auto", "false");
    git(main, "config", "gc.auto", "0");
    git(main, "commit", "--allow-empty", "-qm", "Base");
    git(main, "worktree", "add", "-q", "--detach", sibling);
  });

  afterEach(() => fs.rmSync(sandbox, { recursive: true, force: true }));

  it("uses the sibling checkout despite the caller's Git hook environment", () => {
    write(file, '{"id":"original"}');
    commit();
    const inherited = {
      GIT_DIR: path.join(main, ".git"),
      GIT_WORK_TREE: main,
      GIT_COMMON_DIR: path.join(main, ".git"),
      GIT_INDEX_FILE: path.join(main, ".git/index"),
    };
    write(file, '{"id":"modified"}');
    reject("modified", "exact TaskId 'modified'", inherited);
    git(sibling, "add", file);
    reject("modified", "exact TaskId 'modified'", inherited);
    git(sibling, "reset", "--hard", "HEAD");
    write(`${tasks}/new/task.json`, '{"id":"Untracked"}');
    reject("untracked", "case-fold TaskId 'Untracked'", {
      ...inherited,
      GIT_LITERAL_PATHSPECS: "1",
    });
  });

  it.each([
    ["undecodable", Buffer.from([0xff])],
    ["invalid", "\ufeff{}"],
    ["invalid", "{"],
    ["empty", "{}"],
    ["not-object", "[]"],
    ["invalid-task-id", '{"id":5}'],
    ["invalid-task-id", '{"id":"../unsafe"}'],
  ] as const)(
    "rejects clean active metadata (%s, row %#) before creating resources",
    (reason, data) => {
      write(file, data);
      commit();
      reject("fresh", `task_metadata_${reason}: ${path.join(sibling, file)}`);
    },
  );

  it("checks only task directories, with sorted active collisions before archived ones", () => {
    write(`${tasks}/z/task.json`, '{"id":"one"}');
    write(`${tasks}/b/task.json`, '{"id":"One"}');
    write(`${tasks}/archive/month/a/task.json`, '{"id":"ONE"}');
    write(`${tasks}/one`, "regular file");
    commit();
    const base = path.join(sibling, tasks);
    reject(
      "one",
      [
        `${path.join(base, "b")}: case-fold TaskId 'One'`,
        `${path.join(base, "z")}: exact TaskId 'one'`,
        `${path.join(base, "archive/month/a")}: case-fold TaskId 'ONE'`,
      ].join("; "),
    );
  });

  it("reserves clean detached active and archived identities, including visible directory names", () => {
    write(file, '{"id":"Active"}');
    write(`${tasks}/archive/2026-01/old/task.json`, '{"id":"Old"}');
    write(`${tasks}/archive/2026-01/01-01-Straße/task.json`, "{");
    write(`${tasks}/archive/2026-01/01-02-missing/prd.md`, "retained");
    write(`${tasks}/01-03-incomplete/prd.md`, "retained");
    commit();
    reject("Active", "exact TaskId 'Active'");
    reject("old", "case-fold TaskId 'Old'");
    reject("STRASSE", "unreadable task.json (invalid)");
    reject("missing", "unreadable task.json (missing)");
    reject("incomplete", "unreadable task.json (missing)");
  });

  it.each(["--assume-unchanged", "--skip-worktree"])(
    "reads disk through %s",
    (flag) => {
      write(file, '{"id":"original"}');
      commit();
      git(sibling, "update-index", flag, file);
      write(file, '{"id":"hidden"}');
      expect(git(sibling, "status", "--porcelain")).toBe("");
      reject("hidden", "exact TaskId 'hidden'");
    },
  );

  it("finds empty task directories and ignored task files omitted from ordinary status", () => {
    write(file, '{"id":"original"}');
    write(".gitignore", "ignored/\n");
    commit();
    fs.mkdirSync(path.join(sibling, tasks, "empty"));
    expect(git(sibling, "status", "--porcelain")).toBe("");
    reject("empty", "unreadable task.json (missing)");
    fs.rmdirSync(path.join(sibling, tasks, "empty"));
    write(`${tasks}/ignored/task.json`, '{"id":"secret"}');
    expect(git(sibling, "status", "--porcelain")).toBe("");
    reject("secret", "exact TaskId 'secret'");
  });

  it("uses filesystem semantics for a directory in place of metadata", () => {
    write(`${file}/retained`, "directory");
    commit();
    reject("fresh", `task_metadata_unreadable: ${path.join(sibling, file)}`);
  });

  it("respects host case sensitivity for alternate metadata spelling", () => {
    write(`${tasks}/existing/TASK.JSON`, '{"id":"Upper"}');
    commit();
    if (fs.existsSync(path.join(sibling, file))) {
      reject("Upper", "exact TaskId 'Upper'");
    } else {
      reject("existing", "unreadable task.json (missing)");
    }
  });

  it("uses checked-out bytes for clean files with working-tree encoding", () => {
    write(".gitattributes", "task.json working-tree-encoding=UTF-16LE\n");
    write(file, Buffer.from('{"id":"original"}', "utf16le"));
    commit();
    expect(git(sibling, "show", `HEAD:${file}`)).toBe('{"id":"original"}');
    reject("fresh", "task_metadata_invalid:");
  });

  it.each(["ident", "filter=custom"])(
    "reads clean metadata with %s from disk",
    (attribute) => {
      write(".gitattributes", `task.json ${attribute}\n`);
      write(file, '{"id":"original"}');
      commit();
      expectDisk("attributes");
    },
  );

  it.each(["Archive", "folded siblings", "gitlink"])(
    "reads a clean tree containing %s from disk",
    (kind) => {
      write(file, '{"id":"original"}');
      if (kind === "Archive") {
        write(`${tasks}/Archive/month/old/task.json`, '{"id":"old"}');
      } else if (kind === "gitlink") {
        fs.mkdirSync(path.join(sibling, tasks, "link"));
        const oid = git(sibling, "rev-parse", "HEAD");
        git(
          sibling,
          "update-index",
          "--add",
          "--cacheinfo",
          `160000,${oid},${tasks}/link`,
        );
      } else {
        // Keep both index entries even on a case-insensitive volume.
        for (const name of ["note", "NOTE"]) {
          write(`${tasks}/${name}`, "same");
          const oid = git(sibling, "hash-object", "-w", `${tasks}/${name}`);
          git(
            sibling,
            "-c",
            "core.ignoreCase=false",
            "update-index",
            "--add",
            "--cacheinfo",
            `100644,${oid},${tasks}/${name}`,
          );
        }
      }
      commit();
      expectDisk("tree");
    },
  );

  it("scans an unborn sibling directly on disk", () => {
    git(sibling, "switch", "-q", "--orphan", "unborn");
    write(file, '{"id":"original"}');
    expectDisk("direct");
  });

  it.skipIf(process.platform === "win32").each([`${project}/.trellis`, tasks])(
    "scans a linked %s directly on disk",
    (name) => {
      const link = path.join(sibling, name);
      fs.mkdirSync(path.dirname(link), { recursive: true });
      const backing = path.join(sibling, project, "backing");
      fs.mkdirSync(backing);
      fs.symlinkSync(backing, link);
      write(file, '{"id":"original"}');
      expectDisk("direct");
    },
  );

  it.skipIf(process.platform === "win32")(
    "checks clean metadata links against the project boundary",
    () => {
      write(file, '{"id":"safe"}');
      const link = path.join(sibling, tasks, "linked/task.json");
      fs.mkdirSync(path.dirname(link));
      fs.symlinkSync("../existing/task.json", link);
      commit();
      reject("safe", `${path.dirname(link)}: exact TaskId 'safe'`);
      fs.unlinkSync(link);
      fs.symlinkSync(path.join(sandbox, "external.json"), link);
      commit();
      reject("fresh", "path resolves outside the project");
    },
  );
});
