import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { getAllScripts } from "../../src/templates/trellis/index.js";

describe("public Python task creation", () => {
  it("installs the same preflight module exercised by the Python caller", () => {
    const file = "common/task_preflight.py";
    const source = path.resolve(
      import.meta.dirname,
      "../../src/templates/trellis/scripts",
      file,
    );
    expect(getAllScripts().get(file)).toBe(readFileSync(source, "utf8"));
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
