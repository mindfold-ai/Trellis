import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { getAllScripts } from "../../src/templates/trellis/index.js";

describe("public Python task creation", () => {
  it("imports and preflights from the installed script bundle", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "task-api-"));
    try {
      const scripts = path.join(root, ".trellis", "scripts");
      for (const [name, content] of getAllScripts()) {
        const file = path.join(scripts, name);
        fs.mkdirSync(path.dirname(file), { recursive: true });
        fs.writeFileSync(file, content);
      }
      const result = spawnSync(
        "python3",
        [
          "-I",
          "-B",
          "-c",
          `
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd() / ".trellis/scripts"))
from common import preflight_task_creation, task_creation
assert preflight_task_creation(Path.cwd(), "installed").task_id == "installed"
`,
        ],
        { cwd: root, encoding: "utf8" },
      );
      expect(result.status, result.stderr).toBe(0);
      expect(fs.existsSync(path.join(root, ".trellis/tasks"))).toBe(false);
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });

  it.each(["Preflight", "Creation"])("%s contract", (suite) => {
    const result = spawnSync(
      "python3",
      [
        "-B",
        path.join(import.meta.dirname, "fixtures/task_creation.py"),
        suite,
      ],
      {
        encoding: "utf8",
        env: {
          ...Object.fromEntries(
            Object.entries(process.env).filter(
              ([key]) => !key.startsWith("GIT_"),
            ),
          ),
          TRELLIS_CONTEXT_ID: "creation-test",
          GIT_CONFIG_NOSYSTEM: "1",
          GIT_CONFIG_GLOBAL: process.platform === "win32" ? "NUL" : "/dev/null",
          TZ: "UTC",
        },
      },
    );
    expect(result.status, result.stderr).toBe(0);
  });
});
