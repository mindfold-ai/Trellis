import type { AdapterEvent, AdapterSideEffect, ParseResult } from "./types.js";

/**
 * Antigravity CLI (`agy`) `--input-format stream-json --output-format stream-json` adapter.
 *
 * Wire shape (verified against official `agy` headless docs and local probes):
 *   - Outbound (stdin):  `{"event":"user","message":{"content":"..."}}`
 *     (`control_request` terminates `agy` with exit 2, so interrupts reuse `user`.)
 *   - Inbound (stdout):
 *     - event="init"         → persist conversation_id as session_id
 *     - event="step_update"  → tool → progress, agent_response(text_delta) → progress(output)
 *                              user_input / checkpoint → skip
 *     - event="result"       → SUCCESS (non-timeout) → message(response) + done
 *                              ERROR / print_timeout / non-SUCCESS → error
 *
 * `agy` has no `--append-system-prompt` CLI flag; `handshake` stores the assembled
 * `systemPrompt` in `AgyCtx`, and the first user turn of a fresh session prepends it
 * via stdin (avoiding OS argv length limits).
 */

export interface AgyCtx {
  ready: boolean;
  systemPrompt?: string;
  systemPromptSent: boolean;
  conversationId?: string;
}

export function createAgyCtx(): AgyCtx {
  return {
    ready: false,
    systemPromptSent: false,
  };
}

interface AgyToolInfo {
  name?: string;
  parameters?: unknown;
  output?: unknown;
  error?: { type?: string; message?: string };
}

interface AgyStepUpdate {
  conversation_id?: string;
  step_index?: number;
  state?: string;
  step_type?: string;
  tool_name?: string;
  text_delta?: string;
  duration_seconds?: number;
  usage?: Record<string, unknown>;
  tool_info?: AgyToolInfo;
}

interface AgyResultPayload {
  conversation_id?: string;
  status?: string;
  response?: string;
  error?: string;
  duration_seconds?: number;
  num_turns?: number;
  usage?: Record<string, unknown>;
  finished_reason?: string;
}

interface AgyRawMsg {
  event?: string;
  conversation_id?: string;
  init?: Record<string, unknown>;
  step_update?: AgyStepUpdate;
  result?: AgyResultPayload;
}

function summarizeInput(input: unknown, max = 120): string {
  if (input === null || input === undefined) return "";
  let s: string;
  try {
    s = typeof input === "string" ? input : JSON.stringify(input);
  } catch {
    s = String(input);
  }
  return s.length > max ? s.slice(0, max) + "…" : s;
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

/**
 * Parse one line of `agy --output-format stream-json` stdout.
 */
export function parseAgyLine(line: string, ctx: AgyCtx): ParseResult {
  const trimmed = line.trim();
  if (!trimmed) return { events: [] };

  let msg: AgyRawMsg;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (!isRecord(parsed)) {
      return {
        events: [
          {
            kind: "error",
            payload: {
              message: "Failed to parse agy stdout line",
              raw_excerpt: trimmed.slice(0, 200),
            },
          },
        ],
      };
    }
    msg = parsed as AgyRawMsg;
  } catch {
    return {
      events: [
        {
          kind: "error",
          payload: {
            message: "Failed to parse agy stdout line",
            raw_excerpt: trimmed.slice(0, 200),
          },
        },
      ],
    };
  }

  switch (msg.event) {
    case "init":
      return handleInit(msg, ctx);
    case "step_update":
      return handleStepUpdate(msg.step_update);
    case "result":
      return handleResult(msg.result, ctx);
    default:
      return { events: [] };
  }
}

function handleInit(msg: AgyRawMsg, ctx: AgyCtx): ParseResult {
  if (
    typeof msg.conversation_id === "string" &&
    msg.conversation_id.length > 0
  ) {
    ctx.conversationId = msg.conversation_id;
    return {
      events: [],
      side: { persistSessionId: msg.conversation_id },
    };
  }
  return { events: [] };
}

function handleStepUpdate(step: AgyStepUpdate | undefined): ParseResult {
  if (!step) return { events: [] };

  if (step.step_type === "tool") {
    const name = step.tool_name ?? step.tool_info?.name ?? "";
    const params = step.tool_info?.parameters;
    const detail: Record<string, unknown> = {
      tool: name,
      input_summary: summarizeInput(params),
    };
    if (step.state) {
      detail.state = step.state;
    }
    if (name === "call_mcp_tool" && isRecord(params)) {
      detail.kind = "mcp";
      if (typeof params.ServerName === "string") {
        detail.server = params.ServerName;
      }
      if (typeof params.ToolName === "string") {
        detail.tool_name = params.ToolName;
      }
    }
    return { events: [{ kind: "progress", payload: { detail } }] };
  }

  if (
    step.step_type === "agent_response" &&
    typeof step.text_delta === "string" &&
    step.text_delta.length > 0
  ) {
    const detail: Record<string, unknown> = {
      kind: "output",
      text_delta: step.text_delta,
    };
    if (typeof step.step_index === "number") {
      detail.stream_id = String(step.step_index);
    }
    return { events: [{ kind: "progress", payload: { detail } }] };
  }

  return { events: [] };
}

function handleResult(
  result: AgyResultPayload | undefined,
  ctx: AgyCtx,
): ParseResult {
  if (!result) {
    return {
      events: [
        {
          kind: "error",
          payload: { message: "agy result event missing result payload" },
        },
      ],
    };
  }

  let side: AdapterSideEffect | undefined;
  if (
    typeof result.conversation_id === "string" &&
    result.conversation_id.length > 0 &&
    ctx.conversationId !== result.conversation_id
  ) {
    ctx.conversationId = result.conversation_id;
    side = { persistSessionId: result.conversation_id };
  }

  const durationMs =
    typeof result.duration_seconds === "number"
      ? Math.round(result.duration_seconds * 1000)
      : undefined;

  const isFailed =
    result.status !== "SUCCESS" ||
    Boolean(result.error) ||
    result.finished_reason === "print_timeout" ||
    result.finished_reason === "error";

  if (isFailed) {
    const trimmedError = result.error?.trim();
    const message =
      trimmedError && trimmedError.length > 0
        ? trimmedError
        : `agy ended with status=${result.status ?? "unknown"}${
            result.finished_reason
              ? ` finished_reason=${result.finished_reason}`
              : ""
          }`;
    const payload: Record<string, unknown> = { message };
    if (durationMs !== undefined) payload.duration_ms = durationMs;
    if (result.status !== undefined) payload.status = result.status;
    if (result.finished_reason !== undefined) {
      payload.finished_reason = result.finished_reason;
    }
    return {
      events: [{ kind: "error", payload }],
      ...(side ? { side } : {}),
    };
  }

  const events: AdapterEvent[] = [];
  if (typeof result.response === "string" && result.response.length > 0) {
    events.push({ kind: "message", payload: { text: result.response } });
  }

  const donePayload: Record<string, unknown> = {};
  if (durationMs !== undefined) donePayload.duration_ms = durationMs;
  if (typeof result.num_turns === "number") {
    donePayload.num_turns = result.num_turns;
  }
  if (result.usage !== undefined) donePayload.usage = result.usage;

  events.push({ kind: "done", payload: donePayload });
  return {
    events,
    ...(side ? { side } : {}),
  };
}

/**
 * Encode a channel user message into an `agy` stream-json stdin line.
 * On the first turn of a fresh session, prepends the channel system prompt.
 */
export function encodeAgyUserMessage(text: string, ctx: AgyCtx): string {
  let content = text;
  if (!ctx.systemPromptSent && ctx.systemPrompt) {
    content = `${ctx.systemPrompt}\n\n---\n\n${text}`;
    ctx.systemPromptSent = true;
  }
  return (
    JSON.stringify({
      event: "user",
      message: { content },
    }) + "\n"
  );
}

/**
 * `agy` rejects `control_request` over stream-json stdin (exits with code 2).
 * Forward the replacement instruction as a standard `user` event instead.
 */
export function encodeAgyInterruptMessage(text: string, ctx: AgyCtx): string {
  return encodeAgyUserMessage(text, ctx);
}

/**
 * Build CLI args for persistent `agy` stream-json mode (without `-p`).
 */
export function buildAgyArgs(opts: {
  model?: string;
  resumeSessionId?: string;
}): string[] {
  const args = [
    "--input-format",
    "stream-json",
    "--output-format",
    "stream-json",
    "--dangerously-skip-permissions",
  ];
  if (opts.resumeSessionId) {
    args.push("--conversation", opts.resumeSessionId);
  }
  if (opts.model) {
    args.push("--model", opts.model);
  }
  return args;
}
