import { describe, expect, it } from "vitest";
import fs from "node:fs";
import os from "node:os";
import { execFileSync, execSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  getAllAgents,
  getConfigTemplate,
  getHooksConfig,
} from "../../src/templates/codex/index.js";
import { resolveAllAsSkills } from "../../src/configurators/shared.js";
import { AI_TOOLS } from "../../src/types/ai-tools.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, "../../../..");

const EXPECTED_AGENT_NAMES = [
  "trellis-check",
  "trellis-implement",
  "trellis-research",
];

const EMPTY_EXCEPT_PASS_RE = /except[^\n]*:\n\s*pass\s*$/m;

// Shared skills are now sourced from common/ via resolveAllAsSkills
describe("codex shared skills (from common source)", () => {
  it("resolves all common templates for codex context", () => {
    const skills = resolveAllAsSkills(AI_TOOLS.codex.templateContext);
    expect(skills.length).toBeGreaterThan(0);
    for (const skill of skills) {
      expect(skill.content).toContain("description:");
      expect(skill.content).toContain(`name: ${skill.name}`);
    }
  });

  it("does not include platform-specific syntax in resolved output", () => {
    const skills = resolveAllAsSkills(AI_TOOLS.codex.templateContext);
    for (const skill of skills) {
      // Codex uses $ prefix, not /trellis:
      expect(skill.content).not.toContain("/trellis:");
      expect(skill.content).not.toContain(".claude/");
      expect(skill.content).not.toContain(".cursor/");
    }
  });
});

describe("codex getAllAgents", () => {
  it("returns the expected custom agent set", () => {
    const agents = getAllAgents();
    const names = agents.map((agent) => agent.name);
    expect(names).toEqual(EXPECTED_AGENT_NAMES);
  });

  it("each agent has required fields (name, description, developer_instructions)", () => {
    for (const agent of getAllAgents()) {
      expect(agent.content.length).toBeGreaterThan(0);
      expect(agent.content).toContain("name = ");
      expect(agent.content).toContain("description = ");
      expect(agent.content).toContain("developer_instructions = ");
    }
  });
});

describe("codex native sub-agent hooks", () => {
  it("keeps repository and generated hook launchers aligned", () => {
    const ownHooks = JSON.parse(
      fs.readFileSync(path.join(repoRoot, ".codex", "hooks.json"), "utf8"),
    ).hooks;
    const templateHooks = JSON.parse(getHooksConfig()).hooks;
    for (const event of ["UserPromptSubmit", "SubagentStart"]) {
      expect(ownHooks[event][0].hooks[0].command).toBe(
        templateHooks[event][0].hooks[0].command.replace(
          "{{PYTHON_CMD}}",
          "python3",
        ),
      );
    }
  });

  it.each([true, false])(
    "runs the nearest installed hooks with git=%s",
    (withGit) => {
      const root = fs.mkdtempSync(
        path.join(os.tmpdir(), "trellis nested install "),
      );
      try {
        if (withGit) execFileSync("git", ["init", "--quiet"], { cwd: root });
        const project = path.join(root, "packages", "app");
        const nested = path.join(project, "src", "nested");
        const scripts = path.join(project, ".codex", "hooks");
        const outerScripts = path.join(root, ".codex", "hooks");
        fs.mkdirSync(scripts, { recursive: true });
        fs.mkdirSync(outerScripts, { recursive: true });
        fs.mkdirSync(nested, { recursive: true });
        const hooks = JSON.parse(getHooksConfig()).hooks;
        for (const [event, script] of [
          ["UserPromptSubmit", "inject-workflow-state.py"],
          ["SubagentStart", "inject-subagent-context.py"],
        ] as const) {
          fs.writeFileSync(
            path.join(scripts, script),
            'import sys\nprint("' + event + ':" + sys.stdin.read())\n',
          );
          fs.writeFileSync(
            path.join(outerScripts, script),
            'print("wrong installation")\n',
          );
          const command = hooks[event][0].hooks[0].command.replace(
            "{{PYTHON_CMD}}",
            process.platform === "win32" ? "python" : "python3",
          );
          for (const cwd of [project, nested]) {
            const output = execSync(command, {
              cwd,
              input: "fixture",
              encoding: "utf8",
            });
            expect(output.trim()).toBe(event + ":fixture");
          }
        }
      } finally {
        fs.rmSync(root, { force: true, recursive: true });
      }
    },
  );

  it("runs the installed hooks from a nested working directory", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "trellis codex hooks "));
    try {
      execFileSync("git", ["init", "--quiet"], { cwd: root });
      const scripts = path.join(root, ".codex", "hooks");
      const nested = path.join(root, "src", "nested");
      fs.mkdirSync(scripts, { recursive: true });
      fs.mkdirSync(nested, { recursive: true });
      const hooks = JSON.parse(getHooksConfig()).hooks;
      for (const [event, script] of [
        ["UserPromptSubmit", "inject-workflow-state.py"],
        ["SubagentStart", "inject-subagent-context.py"],
      ] as const) {
        fs.writeFileSync(
          path.join(scripts, script),
          'import sys\nprint("' + event + ':" + sys.stdin.read())\n',
        );
        const command = hooks[event][0].hooks[0].command.replace(
          "{{PYTHON_CMD}}",
          process.platform === "win32" ? "python" : "python3",
        );
        const output = execSync(command, {
          cwd: nested,
          input: "fixture",
          encoding: "utf8",
        });
        expect(output.trim()).toBe(event + ":fixture");
      }
    } finally {
      fs.rmSync(root, { force: true, recursive: true });
    }
  });

  it("preserves main-session workflow injection and scopes SubagentStart to Trellis roles", () => {
    const config = JSON.parse(getHooksConfig()) as {
      hooks: Record<
        string,
        { matcher?: string; hooks: { command: string }[] }[]
      >;
    };

    expect(config.hooks.UserPromptSubmit).toHaveLength(1);
    expect(config.hooks.UserPromptSubmit[0]?.hooks[0]?.command).toContain(
      ".codex/hooks/inject-workflow-state.py",
    );

    expect(config.hooks.SubagentStart).toHaveLength(1);
    const subagentStart = config.hooks.SubagentStart[0];
    expect(subagentStart?.matcher).toBe(
      "^(?:trellis-implement|trellis-check|trellis-research)$",
    );
    const matcher = new RegExp(subagentStart?.matcher ?? "");
    expect(matcher.test("trellis-implement")).toBe(true);
    expect(matcher.test("trellis-check")).toBe(true);
    expect(matcher.test("trellis-research")).toBe(true);
    expect(matcher.test("trellis-implement-extra")).toBe(false);
    expect(subagentStart?.hooks[0]?.command).toContain(
      ".codex/hooks/inject-subagent-context.py",
    );
  });
});

describe("codex getConfigTemplate", () => {
  it("returns project config.toml content", () => {
    const config = getConfigTemplate();
    expect(config.targetPath).toBe("config.toml");
    expect(config.content).toContain("project_doc_fallback_filenames");
    expect(config.content).toContain("AGENTS.md");
  });

  // The structured [features.multi_agent_v2] table form is only accepted by
  // Codex CLI 0.131+. On 0.130 and earlier — including the codex CLI bundled
  // in the Codex desktop app — it aborts the whole config load with
  // `data did not match any variant of untagged enum FeatureToml`. Trellis
  // no longer writes the block; this test guards against reintroducing it.
  it("does not write a [features.multi_agent_v2] block (Codex 0.130 compat)", () => {
    const config = getConfigTemplate();
    expect(config.content).not.toMatch(/^\[features\.multi_agent_v2\]/m);
  });

  // #445 removed the per-agent `[features] multi_agent = false` guard (the
  // #240/#241 wait_agent-deadlock structural fix), relying on Codex's default
  // `agents.max_depth = 1`. That key is global/user-level, not settable inside
  // an individual agent's .toml, so pin it here in the project config Trellis
  // owns — this is the config surface that outranks a user's global override.
  it("pins agents.max_depth = 1 to guard against recursion reopening (#240, #241, #445)", () => {
    const config = getConfigTemplate();
    expect(config.content).toMatch(/^\[agents\]\s*\nmax_depth = 1/m);
  });
});

// =============================================================================
// Issue #234 — Codex sub-agent recursion guard
// =============================================================================
//
// trellis-implement / trellis-check agent toml MUST contain a hard recursion
// guard that tells the sub-agent it is already the dispatched agent and must
// not spawn another trellis-implement / trellis-check sub-agent. Without this,
// SessionStart's "dispatch trellis-implement" guidance leaks into sub-agent
// sessions and causes infinite recursion (see PRD).
describe("codex sub-agent recursion guard (issue #234)", () => {
  for (const name of ["trellis-implement", "trellis-check"] as const) {
    it(`${name}.toml developer_instructions forbids spawning trellis-implement / trellis-check`, () => {
      const tomlPath = path.join(
        repoRoot,
        "packages/cli/src/templates/codex/agents",
        `${name}.toml`,
      );
      const content = fs.readFileSync(tomlPath, "utf-8");
      // Hard prohibition keyword
      expect(content).toMatch(/MUST NOT spawn/i);
      // Mentions both sibling agent kinds explicitly
      expect(content).toContain("trellis-implement");
      expect(content).toContain("trellis-check");
      // Mentions the leakage source so the reader knows why
      expect(content).toMatch(/SessionStart|dispatch.*main session|breadcrumb/i);
    });
  }
});

describe("codex two-channel sub-agent context (native SubagentStart)", () => {
  for (const name of [
    "trellis-implement",
    "trellis-check",
    "trellis-research",
  ] as const) {
    it(`${name}.toml uses a marker-gated active-task fallback without legacy collaboration disables`, () => {
      const tomlPath = path.join(
        repoRoot,
        "packages/cli/src/templates/codex/agents",
        `${name}.toml`,
      );
      const content = fs.readFileSync(tomlPath, "utf-8");

      const savedOutputNotice = content.indexOf(
        "Full hook output saved to: <path>",
      );
      const injectionMarker = content.indexOf(
        "<!-- trellis-hook-injected -->",
      );

      expect(savedOutputNotice).toBeGreaterThan(-1);
      expect(injectionMarker).toBeGreaterThan(savedOutputNotice);
      expect(content).toMatch(/read the referenced\s+file/i);
      expect(content).toMatch(/referenced file cannot be read/i);
      expect(content).toMatch(/marker is absent/i);
      expect(content).toContain("<!-- trellis-hook-injected -->");
      expect(content).toContain("Active task: <path>");
      expect(content).not.toContain("[features]");
      expect(content).not.toContain("multi_agent = false");
      expect(content).not.toContain("[features.multi_agent_v2]");
    });
  }

  it("keeps implement and check pull fallbacks role-specific", () => {
    for (const [name, manifest] of [
      ["trellis-implement", "implement.jsonl"],
      ["trellis-check", "check.jsonl"],
    ] as const) {
      const tomlPath = path.join(
        repoRoot,
        "packages/cli/src/templates/codex/agents",
        `${name}.toml`,
      );
      const content = fs.readFileSync(tomlPath, "utf-8");

      expect(content).toContain(`<path>/${manifest}`);
      expect(content).toContain("<path>/prd.md");
      expect(content).toContain("<path>/design.md");
      expect(content).toContain("<path>/implement.md");
    }
  });

  it("keeps research task resolution role-isolated from implement/check manifests", () => {
    const researchPath = path.join(
      repoRoot,
      "packages/cli/src/templates/codex/agents/trellis-research.toml",
    );
    const content = fs.readFileSync(researchPath, "utf-8");

    expect(content).toContain("Do not load `implement.jsonl` or `check.jsonl`");
    expect(content).not.toContain(
      "Run `python3 ./.trellis/scripts/task.py current --source`",
    );
  });
});

describe("codex session-start.py compact SessionStart context", () => {
  const hookPath = path.join(
    repoRoot,
    "packages/cli/src/templates/codex/hooks/session-start.py",
  );

  it("uses compact task artifact guidance instead of sub-agent dispatch prose", () => {
    const content = fs.readFileSync(hookPath, "utf-8");
    expect(content).toContain("Trellis compact SessionStart context");
    expect(content).toContain("Task context order for implementation/check");
    expect(content).toContain("design.md if present");
    expect(content).not.toContain("<sub-agent-notice>");
    expect(content).not.toContain("guides (inlined");
    expect(content).not.toContain("Project spec indexes are listed by path below");
  });

  it("documents fail-open exception suppression", () => {
    const content = fs.readFileSync(hookPath, "utf-8");
    expect(content).not.toMatch(EMPTY_EXCEPT_PASS_RE);
  });
});
