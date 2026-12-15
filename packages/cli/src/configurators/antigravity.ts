import fs from "node:fs";
import path from "node:path";
import { AI_TOOLS } from "../types/ai-tools.js";
import { getHooksConfig } from "../templates/antigravity/index.js";
import { assertProjectPath } from "../utils/path-boundary.js";
import {
  ensureDir,
  getWriteMode,
  setWriteMode,
  writeFile,
} from "../utils/file-writer.js";
import {
  collectSharedHooks,
  collectSkillTemplates,
  renderTemplateMap,
  resolveAllAsSkillsNeutral,
  resolveBundledSkills,
  resolvePlaceholders,
  writeTemplateMap,
} from "./shared.js";

export const ANTIGRAVITY_HOOKS_PATH = ".agents/hooks.json";

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/**
 * Merge Trellis's top-level `"trellis"` hook block into an existing
 * `.agents/hooks.json` without modifying any other user-defined top-level keys.
 * Also preserves a user's `"enabled": true|false` toggle on `"trellis"`.
 *
 * Returns `null` when `existingContent` is not a valid JSON object so callers
 * can fall back to standard conflict handling without clobbering malformed files.
 */
export function mergeAntigravityHooksJson(
  existingContent: string,
  templateContent: string,
): string | null {
  let existingParsed: unknown;
  let templateParsed: unknown;
  try {
    existingParsed = JSON.parse(existingContent);
    templateParsed = JSON.parse(templateContent);
  } catch {
    return null;
  }

  if (!isPlainObject(existingParsed) || !isPlainObject(templateParsed)) {
    return null;
  }
  const freshTrellis = templateParsed.trellis;
  if (!isPlainObject(freshTrellis)) {
    return null;
  }

  const merged: Record<string, unknown> = { ...existingParsed };
  const existingTrellis = existingParsed.trellis;
  if (
    isPlainObject(existingTrellis) &&
    typeof existingTrellis.enabled === "boolean"
  ) {
    merged.trellis = {
      enabled: existingTrellis.enabled,
      ...freshTrellis,
    };
  } else {
    merged.trellis = { ...freshTrellis };
  }

  return `${JSON.stringify(merged, null, 2)}\n`;
}

/**
 * Merge any user-defined top-level keys (and `trellis.enabled`) from an
 * on-disk `.agents/hooks.json` into `files` in place. Shared by
 * `configureAntigravity` and `update.ts` so init and update agree on bytes.
 *
 * Returns true when an existing valid JSON file was merged into `files`.
 */
export function preserveAntigravityUserHooks(
  cwd: string,
  files: Map<string, string>,
): boolean {
  const templateContent = files.get(ANTIGRAVITY_HOOKS_PATH);
  if (templateContent === undefined) {
    return false;
  }

  const hooksAbsPath = path.join(cwd, ...ANTIGRAVITY_HOOKS_PATH.split("/"));
  assertProjectPath(hooksAbsPath, cwd);

  let existingContent = "";
  try {
    existingContent = fs.readFileSync(hooksAbsPath, "utf-8");
  } catch {
    return false;
  }

  const merged = mergeAntigravityHooksJson(existingContent, templateContent);
  if (merged === null) {
    return false;
  }

  files.set(ANTIGRAVITY_HOOKS_PATH, merged);
  return true;
}

/**
 * The Antigravity file set — written at init and diffed by `trellis update`.
 * - .agents/skills/ — shared skills from common source, rendered neutrally so
 *   writes are byte-identical to Codex, Gemini CLI, Pi, Kimi, and DSH.
 * - .agents/hooks/ — platform-independent shared lifecycle hook scripts.
 * - .agents/hooks.json — single top-level `"trellis"` hook block.
 */
export function collectAntigravityTemplates(): Map<string, string> {
  const files = new Map<string, string>();
  const ctx = AI_TOOLS.antigravity.templateContext;

  for (const [filePath, content] of collectSkillTemplates(
    ".agents/skills",
    resolveAllAsSkillsNeutral(ctx),
    resolveBundledSkills(ctx),
  )) {
    files.set(filePath, content);
  }
  for (const [filePath, content] of collectSharedHooks(
    ".agents/hooks",
    "antigravity",
  )) {
    files.set(filePath, content);
  }
  files.set(ANTIGRAVITY_HOOKS_PATH, resolvePlaceholders(getHooksConfig()));

  return files;
}

/**
 * Configure Antigravity by writing `collectAntigravityTemplates`, preserving
 * any pre-existing user top-level hook blocks in `.agents/hooks.json`.
 */
export async function configureAntigravity(cwd: string): Promise<void> {
  const files = renderTemplateMap(collectAntigravityTemplates());
  const mergedExistingHooks = preserveAntigravityUserHooks(cwd, files);

  if (mergedExistingHooks) {
    const mergedHooksContent = files.get(ANTIGRAVITY_HOOKS_PATH);
    if (mergedHooksContent !== undefined) {
      const hooksAbsPath = path.join(cwd, ...ANTIGRAVITY_HOOKS_PATH.split("/"));
      ensureDir(path.dirname(hooksAbsPath));
      const previousMode = getWriteMode();
      try {
        setWriteMode("force");
        await writeFile(hooksAbsPath, mergedHooksContent);
      } finally {
        setWriteMode(previousMode);
      }
      files.delete(ANTIGRAVITY_HOOKS_PATH);
    }
  }

  await writeTemplateMap(cwd, files);
}
