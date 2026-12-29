import { execFileSync, execSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { init } from "../../src/commands/init.js";
import { update } from "../../src/commands/update.js";
import {
  ANTIGRAVITY_HOOKS_PATH,
  collectAntigravityTemplates,
  mergeAntigravityHooksJson,
} from "../../src/configurators/antigravity.js";
import {
  collectPlatformTemplates,
  getConfiguredPlatforms,
} from "../../src/configurators/index.js";
import { getPythonCommandForPlatform } from "../../src/configurators/shared.js";
import { loadHashes, saveHashes } from "../../src/utils/template-hash.js";
import { scrubAntigravityHooksJson } from "../../src/utils/uninstall-scrubbers.js";
import { VERSION } from "../../src/constants/version.js";

function runPython(
  scriptPath: string,
  args: string[],
  options: {
    cwd: string;
    stdin?: string;
    env?: Record<string, string | undefined>;
  },
): string {
  const pythonCmd = getPythonCommandForPlatform();
  const [exe, ...prefix] = pythonCmd.split(" ");
  const env: Record<string, string | undefined> = {
    ...process.env,
    ...options.env,
  };
  for (const key of Object.keys(env)) {
    if (env[key] === undefined) {
      // eslint-disable-next-line @typescript-eslint/no-dynamic-delete
      delete env[key];
    }
  }
  return execFileSync(exe, [...prefix, scriptPath, ...args], {
    cwd: options.cwd,
    input: options.stdin,
    encoding: "utf-8",
    env: env as NodeJS.ProcessEnv,
  });
}

function initGitRepo(dir: string): void {
  execSync("git init -q -b main", { cwd: dir });
  execSync("git config user.email test@example.com", { cwd: dir });
  execSync("git config user.name Test", { cwd: dir });
  execSync("git config maintenance.auto false", { cwd: dir });
  execSync("git config gc.auto 0", { cwd: dir });
}

describe("Antigravity hooks.json pure helpers", () => {
  it("mergeAntigravityHooksJson preserves user top-level keys and trellis.enabled", () => {
    const template = JSON.stringify(
      {
        trellis: {
          SessionStart: [
            { type: "command", command: "python3 ./hooks/session-start.py" },
          ],
        },
      },
      null,
      2,
    );
    const existing = JSON.stringify(
      {
        "my-lint": {
          PostToolUse: [
            {
              matcher: "edit_file",
              hooks: [{ type: "command", command: "./lint.sh" }],
            },
          ],
        },
        trellis: {
          enabled: false,
          SessionStart: [{ type: "command", command: "old" }],
        },
      },
      null,
      2,
    );

    const mergedRaw = mergeAntigravityHooksJson(existing, template);
    expect(mergedRaw).not.toBeNull();
    const merged = JSON.parse(mergedRaw ?? "{}") as Record<string, unknown>;
    expect(merged["my-lint"]).toEqual(JSON.parse(existing)["my-lint"]);
    expect(merged.trellis).toEqual({
      enabled: false,
      SessionStart: [
        { type: "command", command: "python3 ./hooks/session-start.py" },
      ],
    });
  });

  it("mergeAntigravityHooksJson returns null on malformed JSON", () => {
    expect(mergeAntigravityHooksJson("{not-json", '{"trellis":{}}')).toBeNull();
    expect(mergeAntigravityHooksJson("[]", '{"trellis":{}}')).toBeNull();
  });

  it("scrubAntigravityHooksJson removes only trellis key and detects fullyEmpty", () => {
    const pure = JSON.stringify({ trellis: { SessionStart: [] } }, null, 2);
    expect(scrubAntigravityHooksJson(pure).fullyEmpty).toBe(true);

    const mixed = JSON.stringify(
      {
        "my-lint": { PostToolUse: [] },
        trellis: { SessionStart: [] },
      },
      null,
      2,
    );
    const scrubbed = scrubAntigravityHooksJson(mixed);
    expect(scrubbed.fullyEmpty).toBe(false);
    expect(JSON.parse(scrubbed.content)).toEqual({
      "my-lint": { PostToolUse: [] },
    });
    expect(scrubAntigravityHooksJson(scrubbed.content).content).toBe(
      scrubbed.content,
    );

    const malformed = "{broken";
    expect(scrubAntigravityHooksJson(malformed)).toEqual({
      content: malformed,
      fullyEmpty: false,
    });
  });
});

describe("Antigravity standalone init, coexistence, and upgrade migration", () => {
  let tmpDir: string;
  let originalCwd: string;

  beforeEach(() => {
    originalCwd = process.cwd();
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "trellis-antigravity-"));
    process.chdir(tmpDir);
  });

  afterEach(() => {
    process.chdir(originalCwd);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("standalone init --antigravity creates .agents/ layout with no .agent/.claude/.codex", async () => {
    await init({ yes: true, antigravity: true });

    expect(fs.existsSync(path.join(tmpDir, ".agents", "hooks.json"))).toBe(
      true,
    );
    expect(
      fs.existsSync(path.join(tmpDir, ".agents", "hooks", "session-start.py")),
    ).toBe(true);
    expect(
      fs.existsSync(
        path.join(tmpDir, ".agents", "hooks", "inject-workflow-state.py"),
      ),
    ).toBe(true);
    expect(
      fs.existsSync(
        path.join(tmpDir, ".agents", "hooks", "inject-subagent-context.py"),
      ),
    ).toBe(true);
    expect(
      fs.existsSync(
        path.join(
          tmpDir,
          ".agents",
          "skills",
          "trellis-meta",
          "SKILL.md",
        ),
      ),
    ).toBe(true);
    expect(fs.existsSync(path.join(tmpDir, ".agent"))).toBe(false);
    expect(fs.existsSync(path.join(tmpDir, ".claude"))).toBe(false);
    expect(fs.existsSync(path.join(tmpDir, ".codex"))).toBe(false);

    const hooksJson = JSON.parse(
      fs.readFileSync(path.join(tmpDir, ANTIGRAVITY_HOOKS_PATH), "utf-8"),
    ) as Record<string, Record<string, unknown>>;
    expect(Object.keys(hooksJson)).toEqual(["trellis"]);
    expect(Array.isArray(hooksJson.trellis.SessionStart)).toBe(true);
    expect(Array.isArray(hooksJson.trellis.PreInvocation)).toBe(true);
    expect(Array.isArray(hooksJson.trellis.PreToolUse)).toBe(true);

    expect([...getConfiguredPlatforms(tmpDir)]).toEqual(["antigravity"]);
  });

  it("installing only --codex does not falsely detect antigravity", async () => {
    await init({ yes: true, codex: true });
    const configured = getConfiguredPlatforms(tmpDir);
    expect(configured.has("codex")).toBe(true);
    expect(configured.has("antigravity")).toBe(false);
  });

  it("coexistence with --claude --codex --cursor --antigravity has byte-identical shared skills and preserves user hooks.json", async () => {
    const userHooks = {
      "project-guard": {
        PreToolUse: [
          {
            matcher: "run_command",
            hooks: [{ type: "command", command: "./guard.sh" }],
          },
        ],
      },
    };
    fs.mkdirSync(path.join(tmpDir, ".agents"), { recursive: true });
    fs.writeFileSync(
      path.join(tmpDir, ANTIGRAVITY_HOOKS_PATH),
      JSON.stringify(userHooks, null, 2) + "\n",
    );

    await init({
      yes: true,
      claude: true,
      codex: true,
      cursor: true,
      antigravity: true,
    });

    const configured = getConfiguredPlatforms(tmpDir);
    expect(configured.has("claude-code")).toBe(true);
    expect(configured.has("codex")).toBe(true);
    expect(configured.has("cursor")).toBe(true);
    expect(configured.has("antigravity")).toBe(true);
    expect(fs.existsSync(path.join(tmpDir, ".agent"))).toBe(false);

    // Shared skills written by codex and antigravity are byte-identical.
    const codexTemplates = collectPlatformTemplates("codex");
    expect(codexTemplates).toBeDefined();
    const antigravityTemplates = collectAntigravityTemplates();
    for (const [relPath, content] of antigravityTemplates) {
      if (relPath.startsWith(".agents/skills/") && codexTemplates?.has(relPath)) {
        expect(content).toBe(codexTemplates.get(relPath));
      }
    }

    // User top-level hook block is preserved alongside trellis.
    const mergedHooks = JSON.parse(
      fs.readFileSync(path.join(tmpDir, ANTIGRAVITY_HOOKS_PATH), "utf-8"),
    ) as Record<string, unknown>;
    expect(mergedHooks["project-guard"]).toEqual(userHooks["project-guard"]);
    expect(mergedHooks.trellis).toBeDefined();
  });

  it("trellis update cleans tracked legacy .agent/ projections, preserves user files and custom .agents/hooks.json", async () => {
    await init({ yes: true, claude: true });

    // Simulate legacy Antigravity installation tracked in .template-hashes.json
    const legacyWorkflow = ".agent/workflows/start.md";
    const legacySkill = ".agent/skills/trellis-check/SKILL.md";
    const userLegacyWorkflow = ".agent/workflows/my-custom.md";
    fs.mkdirSync(path.join(tmpDir, ".agent", "workflows"), { recursive: true });
    fs.mkdirSync(path.join(tmpDir, ".agent", "skills", "trellis-check"), {
      recursive: true,
    });
    fs.writeFileSync(path.join(tmpDir, legacyWorkflow), "# legacy start\n");
    fs.writeFileSync(path.join(tmpDir, legacySkill), "# legacy check\n");
    fs.writeFileSync(path.join(tmpDir, userLegacyWorkflow), "# user owned\n");

    // Pre-existing user .agents/hooks.json with custom top-level key and trellis disabled
    fs.mkdirSync(path.join(tmpDir, ".agents"), { recursive: true });
    fs.writeFileSync(
      path.join(tmpDir, ANTIGRAVITY_HOOKS_PATH),
      JSON.stringify(
        {
          "my-team-hook": { Stop: [{ type: "command", command: "./stop.sh" }] },
          trellis: { enabled: false },
        },
        null,
        2,
      ) + "\n",
    );

    const hashes = loadHashes(tmpDir);
    hashes[legacyWorkflow] = "legacy-hash-1";
    hashes[legacySkill] = "legacy-hash-2";
    saveHashes(tmpDir, hashes);
    fs.writeFileSync(path.join(tmpDir, ".trellis", ".version"), VERSION);

    expect(getConfiguredPlatforms(tmpDir).has("antigravity")).toBe(true);

    // Dry-run must surface legacy .agent/ paths without deleting them
    const logSpy = vi.spyOn(console, "log").mockImplementation(() => undefined);
    try {
      await update({ dryRun: true });
      const dryRunOutput = logSpy.mock.calls.map((c) => c.join(" ")).join("\n");
      expect(dryRunOutput).toContain(legacyWorkflow);
      expect(dryRunOutput).toContain(legacySkill);
    } finally {
      logSpy.mockRestore();
    }
    expect(fs.existsSync(path.join(tmpDir, legacyWorkflow))).toBe(true);
    expect(fs.existsSync(path.join(tmpDir, legacySkill))).toBe(true);

    await update({ force: true });

    // Managed legacy projections removed; unmanaged user file preserved
    expect(fs.existsSync(path.join(tmpDir, legacyWorkflow))).toBe(false);
    expect(fs.existsSync(path.join(tmpDir, legacySkill))).toBe(false);
    expect(fs.existsSync(path.join(tmpDir, ".agent", "skills"))).toBe(false);
    expect(fs.readFileSync(path.join(tmpDir, userLegacyWorkflow), "utf-8")).toBe(
      "# user owned\n",
    );

    // Legacy hash entries removed; new .agents/ layout installed
    const hashesAfter = loadHashes(tmpDir);
    expect(hashesAfter[legacyWorkflow]).toBeUndefined();
    expect(hashesAfter[legacySkill]).toBeUndefined();
    expect(hashesAfter[ANTIGRAVITY_HOOKS_PATH]).toBeDefined();
    expect(hashesAfter[".agents/hooks/session-start.py"]).toBeDefined();
    expect(hashesAfter[".agents/skills/trellis-check/SKILL.md"]).toBeDefined();

    // User custom top-level hook and trellis.enabled=false preserved
    const hooksAfter = JSON.parse(
      fs.readFileSync(path.join(tmpDir, ANTIGRAVITY_HOOKS_PATH), "utf-8"),
    ) as Record<string, Record<string, unknown>>;
    expect(hooksAfter["my-team-hook"]).toEqual({
      Stop: [{ type: "command", command: "./stop.sh" }],
    });
    expect(hooksAfter.trellis.enabled).toBe(false);
    expect(Array.isArray(hooksAfter.trellis.SessionStart)).toBe(true);
  });
});

describe("Antigravity live Python hooks: protocol, role decoupling, and session identity", () => {
  let tmpDir: string;
  let originalCwd: string;

  beforeEach(async () => {
    originalCwd = process.cwd();
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "trellis-agy-hooks-"));
    process.chdir(tmpDir);
    initGitRepo(tmpDir);
    await init({ yes: true, antigravity: true, workflow: "native" });
  });

  afterEach(() => {
    process.chdir(originalCwd);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("unifies active_task context_key between shell ANTIGRAVITY_CONVERSATION_ID and hook stdin conversationId", () => {
    const convId = "conv-antigravity-unified-001";
    const agentsDir = path.join(tmpDir, ".agents");
    const taskPy = path.join(tmpDir, ".trellis", "scripts", "task.py");

    // 1. Create and start a task via shell with ANTIGRAVITY_CONVERSATION_ID
    runPython(
      taskPy,
      [
        "create",
        "Antigravity Hook Task",
        "--description",
        "Verify unified session identity across shell and hooks",
        "--slug",
        "agy-hook-task",
      ],
      {
        cwd: tmpDir,
        env: {
          ANTIGRAVITY_CONVERSATION_ID: convId,
          TRELLIS_CONTEXT_ID: undefined,
        },
      },
    );

    const tasksDir = path.join(tmpDir, ".trellis", "tasks");
    const taskDirName = fs
      .readdirSync(tasksDir)
      .find((entry) => entry.endsWith("-agy-hook-task"));
    expect(taskDirName).toBeDefined();
    if (!taskDirName) {
      throw new Error("Expected task directory to be created");
    }

    // Antigravity-only repo should seed implement.jsonl & check.jsonl (or task dir exists)
    const taskAbsDir = path.join(tasksDir, taskDirName);
    fs.writeFileSync(
      path.join(taskAbsDir, "prd.md"),
      "# PRD\nImplement Antigravity native hook verification.\n",
    );
    fs.writeFileSync(
      path.join(taskAbsDir, "implement.jsonl"),
      JSON.stringify({
        file: ".trellis/spec/guides/index.md",
        reason: "guide",
      }) + "\n",
    );
    fs.writeFileSync(
      path.join(taskAbsDir, "check.jsonl"),
      JSON.stringify({
        file: ".trellis/spec/guides/index.md",
        reason: "guide",
      }) + "\n",
    );
    fs.mkdirSync(path.join(tmpDir, ".trellis", "spec", "guides"), {
      recursive: true,
    });
    fs.writeFileSync(
      path.join(tmpDir, ".trellis", "spec", "guides", "index.md"),
      "# Guides Index\nFollow minimal sufficient design.\n",
    );

    // Ensure task is active for this conversation
    const currentOut = runPython(taskPy, ["current", "--source"], {
      cwd: tmpDir,
      env: {
        ANTIGRAVITY_CONVERSATION_ID: convId,
        TRELLIS_CONTEXT_ID: undefined,
      },
    });
    expect(currentOut).toContain(`Source: session:antigravity_${convId}`);
    expect(currentOut).toContain(taskDirName);

    // 2. SessionStart hook invoked from .agents/ cwd with NO env var — stdin conversationId only
    const sessionStartRaw = runPython(
      path.join(agentsDir, "hooks", "session-start.py"),
      [],
      {
        cwd: agentsDir,
        stdin: JSON.stringify({
          conversationId: convId,
          workspacePaths: [tmpDir],
          hookEventName: "SessionStart",
          cwd: tmpDir,
        }),
        env: {
          ANTIGRAVITY_CONVERSATION_ID: undefined,
          ANTIGRAVITY_AGENT: undefined,
          TRELLIS_CONTEXT_ID: undefined,
        },
      },
    );
    const sessionStartJson = JSON.parse(sessionStartRaw) as {
      injectSteps: { systemMessage: { systemMessage: string } }[];
    };
    expect(sessionStartJson.injectSteps).toHaveLength(1);
    const startMsg = sessionStartJson.injectSteps[0].systemMessage.systemMessage;
    expect(startMsg).toContain(taskDirName);
    expect(startMsg).toContain("<trellis-workflow>");

    // SessionStart sub-session guard returns {}
    const subSessionStartRaw = runPython(
      path.join(agentsDir, "hooks", "session-start.py"),
      [],
      {
        cwd: agentsDir,
        stdin: JSON.stringify({
          conversationId: "child-conv-id",
          rootConversationId: convId,
          workspacePaths: [tmpDir],
          hookEventName: "SessionStart",
          cwd: tmpDir,
        }),
        env: {
          ANTIGRAVITY_CONVERSATION_ID: undefined,
          TRELLIS_CONTEXT_ID: undefined,
        },
      },
    );
    expect(JSON.parse(subSessionStartRaw)).toEqual({});

    // 3. PreInvocation hook: invocationNum == 0 injects <workflow-state>; >= 1 returns {}
    const preInv0Raw = runPython(
      path.join(agentsDir, "hooks", "inject-workflow-state.py"),
      [],
      {
        cwd: agentsDir,
        stdin: JSON.stringify({
          conversationId: convId,
          workspacePaths: [tmpDir],
          hookEventName: "PreInvocation",
          invocationNum: 0,
          lastUserInput: "Continue implementing the task",
          cwd: tmpDir,
        }),
        env: {
          ANTIGRAVITY_CONVERSATION_ID: undefined,
          TRELLIS_CONTEXT_ID: undefined,
        },
      },
    );
    const preInv0 = JSON.parse(preInv0Raw) as {
      injectSteps: { systemMessage: { systemMessage: string } }[];
    };
    expect(preInv0.injectSteps).toHaveLength(1);
    const breadcrumb = preInv0.injectSteps[0].systemMessage.systemMessage;
    expect(breadcrumb).toContain("<workflow-state>");
    expect(breadcrumb).toContain("agy-hook-task");

    // PreInvocation with proto3 default omitted invocationNum also injects
    const preInvOmittedRaw = runPython(
      path.join(agentsDir, "hooks", "inject-workflow-state.py"),
      [],
      {
        cwd: agentsDir,
        stdin: JSON.stringify({
          conversationId: convId,
          workspacePaths: [tmpDir],
          hookEventName: "PreInvocation",
          lastUserInput: "Continue",
          cwd: tmpDir,
        }),
        env: {
          ANTIGRAVITY_CONVERSATION_ID: undefined,
          TRELLIS_CONTEXT_ID: undefined,
        },
      },
    );
    expect(
      (JSON.parse(preInvOmittedRaw) as { injectSteps?: unknown[] }).injectSteps,
    ).toHaveLength(1);

    // PreInvocation with invocationNum >= 1 returns {}
    const preInv1Raw = runPython(
      path.join(agentsDir, "hooks", "inject-workflow-state.py"),
      [],
      {
        cwd: agentsDir,
        stdin: JSON.stringify({
          conversationId: convId,
          workspacePaths: [tmpDir],
          hookEventName: "PreInvocation",
          invocationNum: 1,
          lastUserInput: "Continue",
          cwd: tmpDir,
        }),
        env: {
          ANTIGRAVITY_CONVERSATION_ID: undefined,
          TRELLIS_CONTEXT_ID: undefined,
        },
      },
    );
    expect(JSON.parse(preInv1Raw)).toEqual({});

    // PreInvocation with no-trellis skip keyword in lastUserInput returns {}
    const preInvSkipRaw = runPython(
      path.join(agentsDir, "hooks", "inject-workflow-state.py"),
      [],
      {
        cwd: agentsDir,
        stdin: JSON.stringify({
          conversationId: convId,
          workspacePaths: [tmpDir],
          hookEventName: "PreInvocation",
          invocationNum: 0,
          lastUserInput: "quick chat no-trellis",
          cwd: tmpDir,
        }),
        env: {
          ANTIGRAVITY_CONVERSATION_ID: undefined,
          TRELLIS_CONTEXT_ID: undefined,
        },
      },
    );
    expect(JSON.parse(preInvSkipRaw)).toEqual({});

    // 4. PreToolUse(invoke_subagent): role decoupling
    const runPreToolUse = (
      typeName: string,
      prompt: string,
      conversationId = convId,
      toolName = "invoke_subagent",
      envOverrides: Record<string, string | undefined> = {},
    ) => {
      const raw = runPython(
        path.join(agentsDir, "hooks", "inject-subagent-context.py"),
        [],
        {
          cwd: agentsDir,
          stdin: JSON.stringify({
            conversationId,
            workspacePaths: [tmpDir],
            hookEventName: "PreToolUse",
            cwd: tmpDir,
            toolCall: {
              id: "toolu_01",
              name: toolName,
              args: {
                TypeName: typeName,
                Role: "Worker",
                Prompt: prompt,
              },
            },
          }),
          env: {
            ANTIGRAVITY_CONVERSATION_ID: undefined,
            TRELLIS_CONTEXT_ID: undefined,
            ...envOverrides,
          },
        },
      );
      return JSON.parse(raw) as Record<string, unknown>;
    };

    // 4a. Non-trellis-* workspace roles receive concise generic workspace context with explicit decision=allow
    // Works both with and without an active task, never forging trellis-implement/trellis-check,
    // and never letting an ambient TRELLIS_CONTEXT_ID override conversationId.
    for (const builtin of ["self", "research", "custom-non-trellis"]) {
      const withTaskOut = runPreToolUse(builtin, "Do general work");
      expect(withTaskOut.decision).toBe("allow");
      const withTaskPrompt = (withTaskOut.overwrite as { Prompt: string })
        .Prompt;
      expect(withTaskPrompt).toContain("<!-- trellis-hook-injected -->");
      expect(withTaskPrompt).toContain("# Trellis Workspace Context");
      expect(withTaskPrompt).toContain(`Subagent role: \`${builtin}\``);
      expect(withTaskPrompt).toContain(
        `Active task: \`.trellis/tasks/${taskDirName}\``,
      );
      expect(withTaskPrompt).toContain("Do general work");
      expect(withTaskPrompt).not.toContain("trellis-implement");
      expect(withTaskPrompt).not.toContain("trellis-check");
      expect(withTaskPrompt).not.toContain("Follow minimal sufficient design.");

      // Without an active task (even with poisoning external TRELLIS_CONTEXT_ID):
      // still injects concise generic context and never borrows another session's task
      const noTaskOut = runPreToolUse(
        builtin,
        "Do general work",
        "conv-with-no-active-task",
        "invoke_subagent",
        { TRELLIS_CONTEXT_ID: `antigravity_${convId}` },
      );
      expect(noTaskOut.decision).toBe("allow");
      const noTaskPrompt = (noTaskOut.overwrite as { Prompt: string }).Prompt;
      expect(noTaskPrompt).toContain("# Trellis Workspace Context");
      expect(noTaskPrompt).toContain(`Subagent role: \`${builtin}\``);
      expect(noTaskPrompt).not.toContain("Active task:");
      expect(noTaskPrompt).not.toContain(taskDirName);
      expect(noTaskPrompt).toContain("Do general work");

      // Idempotent guard: already-injected generic prompt passes through with decision=allow and no overwrite
      expect(runPreToolUse(builtin, withTaskPrompt)).toEqual({
        decision: "allow",
      });
    }

    // 4a-passthrough. Built-in non-workspace subagents pass through untouched (explicit decision=allow, no overwrite)
    for (const nonWorkspaceRole of ["browser", "image-generator"]) {
      expect(runPreToolUse(nonWorkspaceRole, "Open example.com")).toEqual({
        decision: "allow",
      });
      expect(
        runPreToolUse(
          nonWorkspaceRole,
          "Open example.com",
          "conv-with-no-active-task",
        ),
      ).toEqual({
        decision: "allow",
      });
    }

    // 4b. Non-invoke_subagent tool passes through untouched
    expect(
      runPreToolUse("trellis-implement", "Do work", convId, "run_command"),
    ).toEqual({ decision: "allow" });

    // 4c. trellis-research works WITHOUT an active task
    const researchOut = runPreToolUse(
      "trellis-research",
      "Inspect spec structure",
      "conv-with-no-active-task",
    );
    expect(researchOut.decision).toBe("allow");
    const researchPrompt = (researchOut.overwrite as { Prompt: string }).Prompt;
    expect(researchPrompt).toContain("# Research Agent Task");
    expect(researchPrompt).toContain(".trellis/spec/");
    expect(researchPrompt).toContain("Inspect spec structure");

    // 4d. trellis-implement / trellis-check WITHOUT active task pass through allow without overwrite
    expect(
      runPreToolUse(
        "trellis-implement",
        "Implement feature",
        "conv-with-no-active-task",
      ),
    ).toEqual({ decision: "allow" });
    expect(
      runPreToolUse(
        "trellis-check",
        "Check feature",
        "conv-with-no-active-task",
      ),
    ).toEqual({ decision: "allow" });

    // 4e. trellis-implement / trellis-check WITH active task inject context via overwrite.Prompt
    runPython(taskPy, ["start", taskDirName], {
      cwd: tmpDir,
      env: {
        ANTIGRAVITY_CONVERSATION_ID: convId,
        TRELLIS_CONTEXT_ID: undefined,
      },
    });

    const implOut = runPreToolUse("trellis-implement", "Implement the hook");
    expect(implOut.decision).toBe("allow");
    const implPrompt = (implOut.overwrite as { Prompt: string }).Prompt;
    expect(implPrompt).toContain("<!-- trellis-hook-injected -->");
    expect(implPrompt).toContain("Implement Antigravity native hook verification.");
    expect(implPrompt).toContain("Follow minimal sufficient design.");
    expect(implPrompt).toContain("Implement the hook");

    const checkOut = runPreToolUse("trellis-check", "Verify changes");
    expect(checkOut.decision).toBe("allow");
    const checkPrompt = (checkOut.overwrite as { Prompt: string }).Prompt;
    expect(checkPrompt).toContain("<!-- trellis-hook-injected -->");
    expect(checkPrompt).toContain("Follow minimal sufficient design.");
    expect(checkPrompt).toContain("Verify changes");

    // Idempotent guard: already-injected prompt passes through without overwrite
    expect(runPreToolUse("trellis-implement", implPrompt)).toEqual({
      decision: "allow",
    });
  });
});
