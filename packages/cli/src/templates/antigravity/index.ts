/**
 * Antigravity templates
 *
 * Directory structure:
 *   antigravity/
 *   └── hooks.json   # Lifecycle hooks configuration (.agents/hooks.json)
 */

import { createTemplateReader } from "../template-utils.js";

const { getConfig } = createTemplateReader(import.meta.url);

export const getHooksConfig = (): string => getConfig("hooks.json");
