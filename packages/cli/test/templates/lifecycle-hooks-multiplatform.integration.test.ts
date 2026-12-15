import { execFileSync, execSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { init } from "../../src/commands/init.js";
import { uninstall } from "../../src/commands/uninstall.js";
import { update } from "../../src/commands/update.js";
import { ANTIGRAVITY_HOOKS_PATH } from "../../src/configurators/antigravity.js";
import { getPythonCommandForPlatform } from "../../src/configurators/shared.js";
import { VERSION } from "../../src/constants/version.js";
import {
  computeHash,
  loadHashes,
  saveHashes,
} from "../../src/utils/template-hash.js";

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
    ANTIGRAVITY_CONVERSATION_ID: undefined,
    ANTIGRAVITY_AGENT: undefined,
    CLAUDE_PROJECT_DIR: undefined,
    CODEX_THREAD_ID: undefined,
    TRELLIS_CONTEXT_ID: undefined,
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

function setupTaskInRepo(
  repoRoot: string,
  sessionKey: string,
  slug: string,
): string {
  const taskPy = path.join(repoRoot, ".trellis", "scripts", "task.py");
  runPython(
    taskPy,
    [
      "create",
      "Lifecycle Hook Task",
      "--description",
      "Verify multi-platform hooks",
      "--slug",
      slug,
    ],
    {
      cwd: repoRoot,
      env: { TRELLIS_CONTEXT_ID: sessionKey },
    },
  );
  const tasksDir = path.join(repoRoot, ".trellis", "tasks");
  const taskDirName = fs
    .readdirSync(tasksDir)
    .find((entry) => entry.endsWith(`-${slug}`));
  if (!taskDirName) {
    throw new Error(`Expected task directory ending with -${slug}`);
  }
  const taskAbsDir = path.join(tasksDir, taskDirName);
  fs.writeFileSync(
    path.join(taskAbsDir, "prd.md"),
    "# PRD\nTOKEN_MULTIPLATFORM_PRD\n",
  );
  fs.writeFileSync(
    path.join(taskAbsDir, "implement.jsonl"),
    `${JSON.stringify({ file: ".trellis/spec/guides/index.md", reason: "guide" })}\n`,
  );
  fs.writeFileSync(
    path.join(taskAbsDir, "check.jsonl"),
    `${JSON.stringify({ file: ".trellis/spec/guides/index.md", reason: "guide" })}\n`,
  );
  fs.mkdirSync(path.join(repoRoot, ".trellis", "spec", "guides"), {
    recursive: true,
  });
  fs.writeFileSync(
    path.join(repoRoot, ".trellis", "spec", "guides", "index.md"),
    "# Guides\nTOKEN_MULTIPLATFORM_GUIDE\n",
  );
  runPython(taskPy, ["start", taskDirName], {
    cwd: repoRoot,
    env: { TRELLIS_CONTEXT_ID: sessionKey },
  });
  return taskDirName;
}

describe("Issue #75: multi-platform lifecycle hooks and generic subagent injection", () => {
  let tmpDir: string;
  let originalCwd: string;

  beforeEach(async () => {
    originalCwd = process.cwd();
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "trellis-issue75-"));
    process.chdir(tmpDir);
    initGitRepo(tmpDir);
    await init({
      yes: true,
      antigravity: true,
      claude: true,
      codex: true,
      cursor: true,
      workflow: "native",
    });
  });

  afterEach(() => {
    process.chdir(originalCwd);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("fires Codex SessionStart on startup and resume with same session_id and resolves subdirectory cwd", () => {
    const sessionId = "codex-sess-75";
    const taskDirName = setupTaskInRepo(tmpDir, `codex_${sessionId}`, "codex-ss");
    const hookPath = path.join(tmpDir, ".codex", "hooks", "session-start.py");
    const subDir = path.join(tmpDir, "packages", "sub");
    fs.mkdirSync(subDir, { recursive: true });

    for (const [source, cwd] of [
      ["startup", tmpDir],
      ["resume", subDir],
    ] as const) {
      const raw = runPython(hookPath, [], {
        cwd,
        stdin: JSON.stringify({
          hook_event_name: "SessionStart",
          source,
          session_id: sessionId,
          cwd,
        }),
      });
      const parsed = JSON.parse(raw) as {
        hookSpecificOutput?: {
          hookEventName?: string;
          additionalContext?: string;
        };
      };
      expect(parsed.hookSpecificOutput?.hookEventName).toBe("SessionStart");
      const ctx = parsed.hookSpecificOutput?.additionalContext ?? "";
      expect(ctx).toContain("Trellis compact SessionStart context");
      expect(ctx).toContain("<trellis-workflow>");
      expect(ctx).toContain(taskDirName);
    }
  });

  it("fires Claude SessionStart on startup and resume with same session_id", () => {
    const sessionId = "claude-sess-75";
    const taskDirName = setupTaskInRepo(tmpDir, `claude_${sessionId}`, "claude-ss");
    const hookPath = path.join(tmpDir, ".claude", "hooks", "session-start.py");

    for (const source of ["startup", "resume"] as const) {
      const raw = runPython(hookPath, [], {
        cwd: tmpDir,
        stdin: JSON.stringify({
          hook_event_name: "SessionStart",
          source,
          session_id: sessionId,
          cwd: tmpDir,
        }),
        env: { CLAUDE_PROJECT_DIR: tmpDir },
      });
      const parsed = JSON.parse(raw) as {
        hookSpecificOutput?: {
          hookEventName?: string;
          additionalContext?: string;
        };
      };
      expect(parsed.hookSpecificOutput?.hookEventName).toBe("SessionStart");
      const ctx = parsed.hookSpecificOutput?.additionalContext ?? "";
      expect(ctx).toContain("Trellis compact SessionStart context");
      expect(ctx).toContain("<trellis-workflow>");
      expect(ctx).toContain(taskDirName);
    }
  });

  it("injects concise generic context for Claude Explore/general-purpose/unnamed Agent calls while preserving trellis-* roles", () => {
    const sessionId = "claude-sub-75";
    const taskDirName = setupTaskInRepo(tmpDir, `claude_${sessionId}`, "claude-sub");
    const otherSessionId = "claude-other-75";
    const otherTaskDirName = setupTaskInRepo(
      tmpDir,
      `claude_${otherSessionId}`,
      "claude-other",
    );
    const hookPath = path.join(
      tmpDir,
      ".claude",
      "hooks",
      "inject-subagent-context.py",
    );

    const runClaudePreToolUse = (
      toolName: "Agent" | "Task",
      toolInput: Record<string, unknown>,
      sid = sessionId,
      envOverrides: Record<string, string | undefined> = {},
    ): Record<string, unknown> => {
      const raw = runPython(hookPath, [], {
        cwd: tmpDir,
        stdin: JSON.stringify({
          hook_event_name: "PreToolUse",
          tool_name: toolName,
          tool_input: toolInput,
          session_id: sid,
          cwd: tmpDir,
        }),
        env: { CLAUDE_PROJECT_DIR: tmpDir, ...envOverrides },
      });
      return raw.trim() ? (JSON.parse(raw) as Record<string, unknown>) : {};
    };

    // 1. Explore without active task (even with ambient poisoning TRELLIS_CONTEXT_ID):
    // gets concise generic context, never borrows another session's task, never forged as trellis-*
    const exploreNoTask = runClaudePreToolUse(
      "Agent",
      { subagent_type: "Explore", prompt: "Inspect repo hooks" },
      "claude-unbound-session",
      { TRELLIS_CONTEXT_ID: `claude_${sessionId}` },
    );
    const exploreNoTaskPrompt = (
      exploreNoTask.hookSpecificOutput as {
        updatedInput?: { prompt?: string };
      }
    )?.updatedInput?.prompt;
    expect(exploreNoTaskPrompt).toContain("<!-- trellis-hook-injected -->");
    expect(exploreNoTaskPrompt).toContain("# Trellis Workspace Context");
    expect(exploreNoTaskPrompt).toContain("Subagent role: `Explore`");
    expect(exploreNoTaskPrompt).toContain("Inspect repo hooks");
    expect(exploreNoTaskPrompt).not.toContain("Active task:");
    expect(exploreNoTaskPrompt).not.toContain(taskDirName);
    expect(exploreNoTaskPrompt).not.toContain("trellis-implement");
    expect(exploreNoTaskPrompt).not.toContain("trellis-check");
    expect(exploreNoTaskPrompt).not.toContain("TOKEN_MULTIPLATFORM_GUIDE");

    // 2. general-purpose with active task + poisoning TRELLIS_CONTEXT_ID from another session:
    // resolves session_id's own task, never leaks otherSessionId's task, does NOT inline implement.jsonl
    const gpWithTask = runClaudePreToolUse(
      "Agent",
      {
        subagent_type: "general-purpose",
        prompt: "Summarize module boundaries",
      },
      sessionId,
      { TRELLIS_CONTEXT_ID: `claude_${otherSessionId}` },
    );
    const gpPrompt = (
      gpWithTask.hookSpecificOutput as {
        updatedInput?: { prompt?: string };
      }
    )?.updatedInput?.prompt;
    expect(gpPrompt).toContain("Subagent role: `general-purpose`");
    expect(gpPrompt).toContain(`Active task: \`.trellis/tasks/${taskDirName}\``);
    expect(gpPrompt).not.toContain(otherTaskDirName);
    expect(gpPrompt).toContain("Summarize module boundaries");
    expect(gpPrompt).not.toContain("TOKEN_MULTIPLATFORM_GUIDE");
    expect(gpPrompt).not.toContain("trellis-implement");

    // 3. Omitted subagent_type on Agent tool defaults to general-purpose
    const unnamedAgent = runClaudePreToolUse(
      "Agent",
      { prompt: "Find hook configs" },
      "claude-unbound-session",
    );
    const unnamedPrompt = (
      unnamedAgent.hookSpecificOutput as {
        updatedInput?: { prompt?: string };
      }
    )?.updatedInput?.prompt;
    expect(unnamedPrompt).toContain("Subagent role: `general-purpose`");
    expect(unnamedPrompt).toContain("Find hook configs");

    // 4. Idempotency: already-injected prompt passes through silently
    expect(
      runClaudePreToolUse("Agent", {
        subagent_type: "Explore",
        prompt: exploreNoTaskPrompt,
      }),
    ).toEqual({});

    // 5. Known trellis-implement keeps full task/spec context regression
    const implOut = runClaudePreToolUse("Task", {
      subagent_type: "trellis-implement",
      prompt: "Implement feature",
    });
    const implPrompt = (
      implOut.hookSpecificOutput as {
        updatedInput?: { prompt?: string };
      }
    )?.updatedInput?.prompt;
    expect(implPrompt).toContain("# Implement Agent Task");
    expect(implPrompt).toContain("TOKEN_MULTIPLATFORM_GUIDE");
    expect(implPrompt).toContain("TOKEN_MULTIPLATFORM_PRD");
    expect(implPrompt).toContain("Implement feature");
  });

  it("keeps Antigravity PreToolUse explicit decision=allow on every exit path and leaves Cursor generic subagents untouched", () => {
    const agyHookPath = path.join(
      tmpDir,
      ".agents",
      "hooks",
      "inject-subagent-context.py",
    );
    const agentsDir = path.join(tmpDir, ".agents");

    // Malformed JSON stdin on Antigravity still explicitly returns decision=allow even with ambient CLAUDE_PROJECT_DIR
    const malformedRaw = runPython(agyHookPath, [], {
      cwd: agentsDir,
      stdin: "{not-json",
      env: { CLAUDE_PROJECT_DIR: tmpDir },
    });
    expect(JSON.parse(malformedRaw)).toEqual({ decision: "allow" });

    // Claude Agent tool with explicit null prompt does not crash and injects generic context
    const claudeNullPromptRaw = runPython(
      path.join(tmpDir, ".claude", "hooks", "inject-subagent-context.py"),
      [],
      {
        cwd: tmpDir,
        stdin: JSON.stringify({
          hook_event_name: "PreToolUse",
          tool_name: "Agent",
          tool_input: { subagent_type: "Explore", prompt: null },
          session_id: "claude-null-prompt",
          cwd: tmpDir,
        }),
        env: { CLAUDE_PROJECT_DIR: tmpDir },
      },
    );
    const claudeNullParsed = JSON.parse(claudeNullPromptRaw) as {
      hookSpecificOutput?: { updatedInput?: { prompt?: string } };
    };
    expect(claudeNullParsed.hookSpecificOutput?.updatedInput?.prompt).toContain(
      "# Trellis Workspace Context",
    );

    // Antigravity generic subagent session isolation & non-workspace built-in passthrough
    const agyConvA = "agy-conv-a";
    const agyConvB = "agy-conv-b";
    const agyTaskA = setupTaskInRepo(tmpDir, `antigravity_${agyConvA}`, "agy-a");
    const agyTaskB = setupTaskInRepo(tmpDir, `antigravity_${agyConvB}`, "agy-b");

    const runAgySubagent = (
      typeName: string,
      conversationId: string,
      envOverrides: Record<string, string | undefined> = {},
    ): Record<string, unknown> => {
      const raw = runPython(agyHookPath, [], {
        cwd: agentsDir,
        stdin: JSON.stringify({
          conversationId,
          workspacePaths: [tmpDir],
          hookEventName: "PreToolUse",
          cwd: tmpDir,
          toolCall: {
            id: "t-sub",
            name: "invoke_subagent",
            args: { TypeName: typeName, Prompt: "Subagent task" },
          },
        }),
        env: envOverrides,
      });
      return JSON.parse(raw) as Record<string, unknown>;
    };

    // browser and image-generator pass through with decision=allow and no Prompt overwrite
    for (const passthroughRole of ["browser", "image-generator"]) {
      expect(runAgySubagent(passthroughRole, agyConvA)).toEqual({
        decision: "allow",
      });
      expect(runAgySubagent(passthroughRole, "agy-unbound")).toEqual({
        decision: "allow",
      });
    }

    // self and research still inject generic context and ignore external TRELLIS_CONTEXT_ID
    for (const workspaceRole of ["self", "research"]) {
      const boundIsolated = runAgySubagent(workspaceRole, agyConvA, {
        TRELLIS_CONTEXT_ID: `antigravity_${agyConvB}`,
      });
      expect(boundIsolated.decision).toBe("allow");
      const boundPrompt = (boundIsolated.overwrite as { Prompt: string })
        .Prompt;
      expect(boundPrompt).toContain("# Trellis Workspace Context");
      expect(boundPrompt).toContain(`Subagent role: \`${workspaceRole}\``);
      expect(boundPrompt).toContain(`Active task: \`.trellis/tasks/${agyTaskA}\``);
      expect(boundPrompt).not.toContain(agyTaskB);

      const unboundIsolated = runAgySubagent(workspaceRole, "agy-unbound", {
        TRELLIS_CONTEXT_ID: `antigravity_${agyConvA}`,
      });
      expect(unboundIsolated.decision).toBe("allow");
      const unboundPrompt = (unboundIsolated.overwrite as { Prompt: string })
        .Prompt;
      expect(unboundPrompt).toContain("# Trellis Workspace Context");
      expect(unboundPrompt).toContain(`Subagent role: \`${workspaceRole}\``);
      expect(unboundPrompt).not.toContain("Active task:");
      expect(unboundPrompt).not.toContain(agyTaskA);
    }

    // TRELLIS_HOOKS=0 on Antigravity still explicitly returns decision=allow
    const disabledRaw = runPython(agyHookPath, [], {
      cwd: agentsDir,
      stdin: JSON.stringify({
        conversationId: "conv-disabled",
        workspacePaths: [tmpDir],
        hookEventName: "PreToolUse",
        toolCall: {
          id: "t1",
          name: "invoke_subagent",
          args: { TypeName: "self", Prompt: "Work" },
        },
      }),
      env: { TRELLIS_HOOKS: "0" },
    });
    expect(JSON.parse(disabledRaw)).toEqual({ decision: "allow" });

    // Cursor generic subagent stays completely silent (no behavior change)
    const cursorHookPath = path.join(
      tmpDir,
      ".cursor",
      "hooks",
      "inject-subagent-context.py",
    );
    const cursorOut = runPython(cursorHookPath, [], {
      cwd: tmpDir,
      stdin: JSON.stringify({
        cursor_version: "3.2.11",
        hook_event_name: "preToolUse",
        tool_name: "Subagent",
        tool_input: {
          subagent_type: "generalPurpose",
          prompt: "Inspect repo",
        },
        conversation_id: "cursor-conv-1",
        cwd: tmpDir,
      }),
    });
    expect(cursorOut.trim()).toBe("");
  });
});

describe("Issue #75: init / update / uninstall user-hook preservation across Antigravity, Claude, Codex, Cursor", () => {
  let tmpDir: string;
  let originalCwd: string;

  beforeEach(() => {
    originalCwd = process.cwd();
    tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "trellis-hooks-lifecycle-"));
    process.chdir(tmpDir);
  });

  afterEach(() => {
    process.chdir(originalCwd);
    fs.rmSync(tmpDir, { recursive: true, force: true });
  });

  it("auto-updates unmodified Codex/Claude hook configs via update and updates .template-hashes.json", async () => {
    await init({
      yes: true,
      antigravity: true,
      claude: true,
      codex: true,
      cursor: true,
    });

    // Simulate pre-#75 unmodified .codex/hooks.json and .claude/settings.json
    const codexHooksPath = path.join(tmpDir, ".codex", "hooks.json");
    const oldCodexHooks = `${JSON.stringify(
      {
        hooks: {
          UserPromptSubmit: [
            {
              hooks: [
                {
                  type: "command",
                  command: "python3 -X utf8 .codex/hooks/inject-workflow-state.py",
                  timeout: 15,
                },
              ],
            },
          ],
          SubagentStart: [
            {
              matcher: "^(?:trellis-implement|trellis-check|trellis-research)$",
              hooks: [
                {
                  type: "command",
                  command: "python3 -X utf8 .codex/hooks/inject-subagent-context.py",
                  timeout: 15,
                },
              ],
            },
          ],
        },
      },
      null,
      2,
    )}\n`;
    fs.writeFileSync(codexHooksPath, oldCodexHooks);

    const claudeSettingsPath = path.join(tmpDir, ".claude", "settings.json");
    const claudeSettings = JSON.parse(
      fs.readFileSync(claudeSettingsPath, "utf-8"),
    ) as {
      hooks: { SessionStart: { matcher: string }[] };
    };
    claudeSettings.hooks.SessionStart = claudeSettings.hooks.SessionStart.filter(
      (entry) => entry.matcher !== "resume",
    );
    const oldClaudeSettings = `${JSON.stringify(claudeSettings, null, 2)}\n`;
    fs.writeFileSync(claudeSettingsPath, oldClaudeSettings);

    const hashes = loadHashes(tmpDir);
    hashes[".codex/hooks.json"] = computeHash(oldCodexHooks);
    hashes[".claude/settings.json"] = computeHash(oldClaudeSettings);
    saveHashes(tmpDir, hashes);
    fs.writeFileSync(path.join(tmpDir, ".trellis", ".version"), VERSION);

    await update({ skipAll: true });

    const updatedCodex = JSON.parse(
      fs.readFileSync(codexHooksPath, "utf-8"),
    ) as {
      hooks: {
        SessionStart?: { matcher?: string; hooks: { command: string }[] }[];
        SubagentStart?: { matcher?: string; hooks: { command: string }[] }[];
      };
    };
    expect(updatedCodex.hooks.SessionStart).toHaveLength(1);
    expect(updatedCodex.hooks.SessionStart?.[0]?.hooks[0]?.command).toContain(
      ".codex/hooks/session-start.py",
    );
    expect(updatedCodex.hooks.SubagentStart?.[0]?.matcher).toBeUndefined();

    const updatedClaude = JSON.parse(
      fs.readFileSync(claudeSettingsPath, "utf-8"),
    ) as {
      hooks: { SessionStart: { matcher: string }[] };
    };
    expect(updatedClaude.hooks.SessionStart.map((e) => e.matcher)).toContain(
      "resume",
    );

    const hashesAfter = loadHashes(tmpDir);
    expect(hashesAfter[".codex/hooks.json"]).toBe(
      computeHash(fs.readFileSync(codexHooksPath, "utf-8")),
    );
    expect(hashesAfter[".claude/settings.json"]).toBe(
      computeHash(fs.readFileSync(claudeSettingsPath, "utf-8")),
    );
  });

  it("preserves user custom hooks across Antigravity, Claude, Codex, and Cursor on update and uninstall", async () => {
    await init({
      yes: true,
      antigravity: true,
      claude: true,
      codex: true,
      cursor: true,
    });

    // 1. Add user custom hooks to all 4 platform hook configs
    const agyPath = path.join(tmpDir, ANTIGRAVITY_HOOKS_PATH);
    const agyJson = JSON.parse(fs.readFileSync(agyPath, "utf-8")) as Record<
      string,
      Record<string, unknown>
    >;
    agyJson["user-audit"] = {
      Stop: [{ type: "command", command: "./scripts/user-stop.sh" }],
    };
    agyJson.trellis = { enabled: false, ...agyJson.trellis };
    fs.writeFileSync(agyPath, `${JSON.stringify(agyJson, null, 2)}\n`);

    const claudePath = path.join(tmpDir, ".claude", "settings.json");
    const claudeJson = JSON.parse(fs.readFileSync(claudePath, "utf-8")) as {
      model?: string;
      hooks: Record<string, { matcher?: string; hooks: { type: string; command: string }[] }[]>;
    };
    claudeJson.model = "claude-sonnet-4";
    claudeJson.hooks.SessionStart.push({
      matcher: "resume",
      hooks: [{ type: "command", command: "./scripts/my-claude-resume.sh" }],
    });
    fs.writeFileSync(claudePath, `${JSON.stringify(claudeJson, null, 2)}\n`);

    const codexPath = path.join(tmpDir, ".codex", "hooks.json");
    const codexJson = JSON.parse(fs.readFileSync(codexPath, "utf-8")) as {
      hooks: Record<string, { matcher?: string; hooks: { type: string; command: string }[] }[]>;
    };
    codexJson.hooks.SessionStart.push({
      hooks: [{ type: "command", command: "./scripts/my-codex-start.sh" }],
    });
    fs.writeFileSync(codexPath, `${JSON.stringify(codexJson, null, 2)}\n`);

    const cursorPath = path.join(tmpDir, ".cursor", "hooks.json");
    const cursorJson = JSON.parse(fs.readFileSync(cursorPath, "utf-8")) as {
      version: number;
      hooks: Record<string, { command: string; matcher?: string }[]>;
    };
    cursorJson.hooks.sessionStart.push({
      command: "./scripts/my-cursor-start.sh",
    });
    fs.writeFileSync(cursorPath, `${JSON.stringify(cursorJson, null, 2)}\n`);

    // 2. update --skip-all preserves user edits across all 4 platforms
    await update({ skipAll: true });

    const agyAfterUpdate = JSON.parse(
      fs.readFileSync(agyPath, "utf-8"),
    ) as Record<string, Record<string, unknown>>;
    expect(agyAfterUpdate["user-audit"]).toEqual(agyJson["user-audit"]);
    expect(agyAfterUpdate.trellis.enabled).toBe(false);

    expect(fs.readFileSync(claudePath, "utf-8")).toContain(
      "./scripts/my-claude-resume.sh",
    );
    expect(fs.readFileSync(codexPath, "utf-8")).toContain(
      "./scripts/my-codex-start.sh",
    );
    expect(fs.readFileSync(cursorPath, "utf-8")).toContain(
      "./scripts/my-cursor-start.sh",
    );

    // 3. uninstall --yes strips all Trellis hooks and preserves every user custom hook
    await uninstall({ yes: true });

    const agyAfterUninstall = JSON.parse(
      fs.readFileSync(agyPath, "utf-8"),
    ) as Record<string, unknown>;
    expect(agyAfterUninstall.trellis).toBeUndefined();
    expect(agyAfterUninstall["user-audit"]).toEqual(agyJson["user-audit"]);

    const claudeAfterUninstall = JSON.parse(
      fs.readFileSync(claudePath, "utf-8"),
    ) as {
      model?: string;
      hooks?: { SessionStart?: { hooks: { command: string }[] }[] };
    };
    expect(claudeAfterUninstall.model).toBe("claude-sonnet-4");
    expect(claudeAfterUninstall.hooks?.SessionStart).toHaveLength(1);
    expect(
      claudeAfterUninstall.hooks?.SessionStart?.[0]?.hooks[0]?.command,
    ).toBe("./scripts/my-claude-resume.sh");
    expect(fs.readFileSync(claudePath, "utf-8")).not.toContain(
      ".claude/hooks/session-start.py",
    );

    const codexAfterUninstall = JSON.parse(
      fs.readFileSync(codexPath, "utf-8"),
    ) as {
      hooks?: {
        SessionStart?: { hooks: { command: string }[] }[];
        UserPromptSubmit?: unknown;
        SubagentStart?: unknown;
      };
    };
    expect(codexAfterUninstall.hooks?.UserPromptSubmit).toBeUndefined();
    expect(codexAfterUninstall.hooks?.SubagentStart).toBeUndefined();
    expect(codexAfterUninstall.hooks?.SessionStart).toHaveLength(1);
    expect(
      codexAfterUninstall.hooks?.SessionStart?.[0]?.hooks[0]?.command,
    ).toBe("./scripts/my-codex-start.sh");
    expect(fs.readFileSync(codexPath, "utf-8")).not.toContain(
      ".codex/hooks/session-start.py",
    );

    const cursorAfterUninstall = JSON.parse(
      fs.readFileSync(cursorPath, "utf-8"),
    ) as {
      version?: number;
      hooks?: {
        sessionStart?: { command: string }[];
        preToolUse?: unknown;
        beforeShellExecution?: unknown;
      };
    };
    expect(cursorAfterUninstall.hooks?.preToolUse).toBeUndefined();
    expect(cursorAfterUninstall.hooks?.beforeShellExecution).toBeUndefined();
    expect(cursorAfterUninstall.hooks?.sessionStart).toEqual([
      { command: "./scripts/my-cursor-start.sh" },
    ]);
  });

  it("clean init -> uninstall with no user hooks leaves no dangling Trellis hook files", async () => {
    await init({
      yes: true,
      antigravity: true,
      claude: true,
      codex: true,
      cursor: true,
    });
    await uninstall({ yes: true });

    expect(fs.existsSync(path.join(tmpDir, ANTIGRAVITY_HOOKS_PATH))).toBe(
      false,
    );
    expect(fs.existsSync(path.join(tmpDir, ".codex", "hooks.json"))).toBe(
      false,
    );
    expect(
      fs.existsSync(path.join(tmpDir, ".codex", "hooks", "session-start.py")),
    ).toBe(false);
    // Claude settings.json retains non-hook env/enabledPlugins keys, with hooks removed
    if (fs.existsSync(path.join(tmpDir, ".claude", "settings.json"))) {
      const claudeRemaining = JSON.parse(
        fs.readFileSync(path.join(tmpDir, ".claude", "settings.json"), "utf-8"),
      ) as Record<string, unknown>;
      expect(claudeRemaining.hooks).toBeUndefined();
    }
    // Cursor hooks.json retains version:1 with hooks removed
    if (fs.existsSync(path.join(tmpDir, ".cursor", "hooks.json"))) {
      const cursorRemaining = JSON.parse(
        fs.readFileSync(path.join(tmpDir, ".cursor", "hooks.json"), "utf-8"),
      ) as Record<string, unknown>;
      expect(cursorRemaining.hooks).toBeUndefined();
    }
  });
});
