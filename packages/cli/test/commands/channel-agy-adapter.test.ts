import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";

import {
  buildAgyArgs,
  createAgyCtx,
  encodeAgyInterruptMessage,
  encodeAgyUserMessage,
  parseAgyLine,
} from "../../src/commands/channel/adapters/agy.js";
import {
  getAdapter,
  isProvider,
  listProviders,
} from "../../src/commands/channel/adapters/index.js";
import { loadAgent } from "../../src/commands/channel/agent-loader.js";

describe("Agy channel adapter buildAgyArgs", () => {
  it("builds persistent stream-json args without -p", () => {
    const args = buildAgyArgs({});
    expect(args).toEqual([
      "--input-format",
      "stream-json",
      "--output-format",
      "stream-json",
      "--dangerously-skip-permissions",
    ]);
    expect(args).not.toContain("-p");
    expect(args).not.toContain("--print");
  });

  it("includes --model and --conversation when specified", () => {
    const args = buildAgyArgs({
      model: "gemini-4-neon-high",
      resumeSessionId: "conv-123",
    });
    expect(args).toContain("--model");
    expect(args[args.indexOf("--model") + 1]).toBe("gemini-4-neon-high");
    expect(args).toContain("--conversation");
    expect(args[args.indexOf("--conversation") + 1]).toBe("conv-123");
  });
});

describe("Agy channel adapter outbound encoding", () => {
  it("prepends systemPrompt once on the first fresh user turn", () => {
    const ctx = createAgyCtx();
    ctx.systemPrompt = "[PROTOCOL]\nRole instructions";

    const first = JSON.parse(encodeAgyUserMessage("Do task 1", ctx)) as {
      event: string;
      message: { content: string };
    };
    expect(first).toEqual({
      event: "user",
      message: {
        content: "[PROTOCOL]\nRole instructions\n\n---\n\nDo task 1",
      },
    });
    expect(ctx.systemPromptSent).toBe(true);

    const second = JSON.parse(encodeAgyUserMessage("Do task 2", ctx)) as {
      event: string;
      message: { content: string };
    };
    expect(second).toEqual({
      event: "user",
      message: { content: "Do task 2" },
    });
  });

  it("sends plain user content when systemPrompt is absent or already sent", () => {
    const ctx = createAgyCtx();
    const msg = JSON.parse(encodeAgyUserMessage("Hello", ctx)) as {
      event: string;
      message: { content: string };
    };
    expect(msg).toEqual({ event: "user", message: { content: "Hello" } });
  });

  it("encodes interrupt as a user event rather than control_request", () => {
    const ctx = createAgyCtx();
    ctx.systemPromptSent = true;
    const raw = encodeAgyInterruptMessage("Redirect now", ctx);
    const parsed = JSON.parse(raw) as {
      event: string;
      message: { content: string };
    };
    expect(parsed.event).toBe("user");
    expect(parsed.message.content).toBe("Redirect now");
    expect(raw).not.toContain("control_request");
  });
});

describe("Agy channel adapter parseAgyLine", () => {
  it("ignores blank lines and reports invalid JSON as error", () => {
    const ctx = createAgyCtx();
    expect(parseAgyLine("   ", ctx)).toEqual({ events: [] });

    const invalid = parseAgyLine("not json at all", ctx);
    expect(invalid.events).toHaveLength(1);
    expect(invalid.events[0]?.kind).toBe("error");
    expect(invalid.events[0]?.payload?.raw_excerpt).toBe("not json at all");
  });

  it("persists conversation_id from init event", () => {
    const ctx = createAgyCtx();
    const res = parseAgyLine(
      JSON.stringify({
        event: "init",
        conversation_id: "c72bc93b-019b-4c9b-b2f8-361ee8e5f8c5",
        init: { model: "gemini-4-neon-high", cwd: "/tmp" },
      }),
      ctx,
    );
    expect(res).toEqual({
      events: [],
      side: { persistSessionId: "c72bc93b-019b-4c9b-b2f8-361ee8e5f8c5" },
    });
    expect(ctx.conversationId).toBe("c72bc93b-019b-4c9b-b2f8-361ee8e5f8c5");
  });

  it("maps tool and MCP step_update events to progress", () => {
    const ctx = createAgyCtx();
    const shellRes = parseAgyLine(
      JSON.stringify({
        event: "step_update",
        step_update: {
          step_index: 2,
          state: "DONE",
          step_type: "tool",
          tool_name: "run_command",
          tool_info: {
            name: "run_command",
            parameters: { CommandLine: "echo hi" },
          },
        },
      }),
      ctx,
    );
    expect(shellRes.events).toEqual([
      {
        kind: "progress",
        payload: {
          detail: {
            tool: "run_command",
            input_summary: '{"CommandLine":"echo hi"}',
            state: "DONE",
          },
        },
      },
    ]);

    const mcpRes = parseAgyLine(
      JSON.stringify({
        event: "step_update",
        step_update: {
          step_index: 3,
          state: "ACTIVE",
          step_type: "tool",
          tool_name: "call_mcp_tool",
          tool_info: {
            name: "call_mcp_tool",
            parameters: { ServerName: "gitnexus", ToolName: "impact" },
          },
        },
      }),
      ctx,
    );
    expect(mcpRes.events[0]?.payload?.detail).toMatchObject({
      kind: "mcp",
      server: "gitnexus",
      tool_name: "impact",
      state: "ACTIVE",
    });
  });

  it("maps agent_response text_delta to output progress and ignores user_input/checkpoint", () => {
    const ctx = createAgyCtx();
    expect(
      parseAgyLine(
        JSON.stringify({
          event: "step_update",
          step_update: { step_index: 0, state: "DONE", step_type: "user_input" },
        }),
        ctx,
      ),
    ).toEqual({ events: [] });

    expect(
      parseAgyLine(
        JSON.stringify({
          event: "step_update",
          step_update: { step_index: 4, state: "DONE", step_type: "checkpoint" },
        }),
        ctx,
      ),
    ).toEqual({ events: [] });

    const delta = parseAgyLine(
      JSON.stringify({
        event: "step_update",
        step_update: {
          step_index: 1,
          state: "ACTIVE",
          step_type: "agent_response",
          text_delta: "OK",
        },
      }),
      ctx,
    );
    expect(delta).toEqual({
      events: [
        {
          kind: "progress",
          payload: {
            detail: {
              kind: "output",
              text_delta: "OK",
              stream_id: "1",
            },
          },
        },
      ],
    });
  });

  it("emits message then done on SUCCESS result", () => {
    const ctx = createAgyCtx();
    ctx.conversationId = "conv-1";
    const res = parseAgyLine(
      JSON.stringify({
        event: "result",
        result: {
          conversation_id: "conv-1",
          status: "SUCCESS",
          response: "TRELLIS_AGY_OK\n",
          duration_seconds: 5.87,
          num_turns: 1,
          usage: { input_tokens: 100, output_tokens: 5, total_tokens: 105 },
        },
      }),
      ctx,
    );
    expect(res).toEqual({
      events: [
        { kind: "message", payload: { text: "TRELLIS_AGY_OK\n" } },
        {
          kind: "done",
          payload: {
            duration_ms: 5870,
            num_turns: 1,
            usage: { input_tokens: 100, output_tokens: 5, total_tokens: 105 },
          },
        },
      ],
    });
  });

  it("treats print_timeout and ERROR results as error even when status is SUCCESS", () => {
    const ctx = createAgyCtx();
    const timeoutRes = parseAgyLine(
      JSON.stringify({
        event: "result",
        result: {
          conversation_id: "conv-2",
          status: "SUCCESS",
          response: "",
          duration_seconds: 30,
          num_turns: 1,
          finished_reason: "print_timeout",
        },
      }),
      ctx,
    );
    expect(timeoutRes.events).toEqual([
      {
        kind: "error",
        payload: {
          message: "agy ended with status=SUCCESS finished_reason=print_timeout",
          duration_ms: 30000,
          status: "SUCCESS",
          finished_reason: "print_timeout",
        },
      },
    ]);
    expect(timeoutRes.side).toEqual({ persistSessionId: "conv-2" });

    const errRes = parseAgyLine(
      JSON.stringify({
        event: "result",
        result: {
          conversation_id: "conv-2",
          status: "ERROR",
          response: "",
          error: "invalid model selection",
          duration_seconds: 0,
          num_turns: 0,
        },
      }),
      ctx,
    );
    expect(errRes.events).toEqual([
      {
        kind: "error",
        payload: {
          message: "invalid model selection",
          duration_ms: 0,
          status: "ERROR",
        },
      },
    ]);
  });
});

describe("Agy provider registration and agent-loader integration", () => {
  it("registers agy in provider registry and skips systemPrompt on resume handshake", async () => {
    expect(isProvider("agy")).toBe(true);
    expect(listProviders()).toContain("agy");

    const adapter = getAdapter("agy");
    expect(adapter.provider).toBe("agy");

    const freshCtx = adapter.createCtx();
    expect(adapter.isReady(freshCtx)).toBe(false);
    await adapter.handshake?.({
      child: {} as never,
      ctx: freshCtx,
      view: { systemPrompt: "Role A", cwd: "/tmp" },
    });
    expect(adapter.isReady(freshCtx)).toBe(true);
    const firstOut = JSON.parse(adapter.encodeUserMessage("Hi", freshCtx)) as {
      message: { content: string };
    };
    expect(firstOut.message.content).toBe("Role A\n\n---\n\nHi");

    const resumedCtx = adapter.createCtx();
    await adapter.handshake?.({
      child: {} as never,
      ctx: resumedCtx,
      view: { systemPrompt: "Role A", resume: "conv-old", cwd: "/tmp" },
    });
    const resumedOut = JSON.parse(
      adapter.encodeUserMessage("Continue", resumedCtx),
    ) as { message: { content: string } };
    expect(resumedOut.message.content).toBe("Continue");
  });

  it("accepts provider: agy in .trellis/agents/<name>.md frontmatter", () => {
    const tmp = fs.realpathSync(
      fs.mkdtempSync(path.join(os.tmpdir(), "trellis-agy-agent-")),
    );
    try {
      const agentsDir = path.join(tmp, ".trellis", "agents");
      fs.mkdirSync(agentsDir, { recursive: true });
      fs.writeFileSync(
        path.join(agentsDir, "reviewer.md"),
        "---\nname: reviewer\nprovider: agy\nmodel: gemini-4-neon-high\n---\n\nReview changes.",
      );
      const agent = loadAgent("reviewer", tmp);
      expect(agent.provider).toBe("agy");
      expect(agent.model).toBe("gemini-4-neon-high");
      expect(agent.systemPrompt).toBe("Review changes.");
    } finally {
      fs.rmSync(tmp, { recursive: true, force: true });
    }
  });
});
