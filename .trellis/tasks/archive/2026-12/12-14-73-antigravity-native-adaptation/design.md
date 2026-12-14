# Design: Antigravity 平台原生适配（castbox/Trellis#73）

## 1. 平台定义与模板投影

### `packages/cli/src/types/ai-tools.ts`
更新 `AI_TOOLS.antigravity`：
- `configDir: ".agents"`
- `supportsAgentSkills: true`
- 移除 `extraManagedPaths: [".agent/skills"]`
- `hasPythonHooks: true`
- `templateContext`: `executorAI: "Bash scripts or tool calls"`, `userActionLabel: "Skills"`, `agentCapable: true`, `hasHooks: true`, `cmdRefPrefix: "/"`, `cliFlag: "antigravity"`

### `packages/cli/src/templates/antigravity/`
新增 `hooks.json` 与 `index.ts`（使用 `createTemplateReader(import.meta.url)`）：
```json
{
  "trellis": {
    "SessionStart": [
      {
        "type": "command",
        "command": "{{PYTHON_CMD}} ./hooks/session-start.py"
      }
    ],
    "PreInvocation": [
      {
        "type": "command",
        "command": "{{PYTHON_CMD}} ./hooks/inject-workflow-state.py"
      }
    ],
    "PreToolUse": [
      {
        "matcher": "invoke_subagent",
        "hooks": [
          {
            "type": "command",
            "command": "{{PYTHON_CMD}} ./hooks/inject-subagent-context.py"
          }
        ]
      }
    ]
  }
}
```
注：Antigravity 执行 `hooks.json` 中命令时工作目录为 `hooks.json` 所在目录（`.agents/`），因此 `./hooks/<script>.py` 直接命中 `<repo>/.agents/hooks/<script>.py`，与 `.claude/`、`.codex/` 完全解耦。

### `packages/cli/src/configurators/antigravity.ts`
- `collectAntigravityTemplates()`：
  1. `collectSkillTemplates(".agents/skills", resolveAllAsSkillsNeutral(ctx), resolveBundledSkills(ctx))`（与 Codex/Gemini/Pi/Kimi/DSH 写入的 `.agents/skills/` 保持字节一致；由于 `agentCapable && hasHooks`，`trellis-start` 自动省略）。
  2. `collectSharedHooks(".agents/hooks", "antigravity")`（分发 `session-start.py`、`inject-workflow-state.py`、`inject-subagent-context.py`）。
  3. `.agents/hooks.json`（经 `resolvePlaceholders(getHooksConfig())`）。
- `mergeAntigravityHooksJson(existingContent, templateContent)`：纯函数。若 `existingContent` 是合法 JSON 对象，保留所有非 `"trellis"` 顶层键，并用模板更新 `"trellis"`；若原 `"trellis.enabled"` 为布尔值则保留该开关。若现有内容非合法 JSON 对象则返回 `null`（交由标准冲突策略处理）。
- `preserveAntigravityUserHooks(cwd, files)`：读取已有 `.agents/hooks.json`，合并用户顶层键与 `trellis.enabled` 到 `files.get(".agents/hooks.json")`，在 `configureAntigravity` 和 `update.ts` 两条路径共用，保证 init/update 一致。
- `configureAntigravity(cwd)`：先渲染模板 map，执行 `preserveAntigravityUserHooks(cwd, files)`；若已有合法 `.agents/hooks.json` 发生安全合并，以 force 模式写入该单文件（保留用户键并记录 hash），其余文件走标准 `writeTemplateMap`。

### `packages/cli/src/configurators/index.ts`
- `PLATFORM_FUNCTIONS.antigravity` 指向 `{ configure: configureAntigravity, collectTemplates: collectAntigravityTemplates }`。
- `getConfiguredPlatforms(cwd)`：
  - 排除共享 `.agents/skills/` 路径作为单平台专属证据（避免单装 `--codex`/`--gemini`/`--pi` 时因 `.agents/skills/` 存在而误检出 `antigravity`）。
  - 保留旧版 Antigravity 兼容检测：若 `.template-hashes.json` 含 `.agent/workflows/` 或 `.agent/skills/` 键，识别为 `antigravity`，便于 `trellis update` 自动升级迁移。

## 2. 升级清理与卸载保护

### `packages/cli/src/commands/update.ts`
- `collectTemplateFiles(cwd)`：当 `platforms.has("antigravity")` 时调用 `preserveAntigravityUserHooks(cwd, files)`。
- 旧版受管投影清理：当 `configuredPlatforms.includes("antigravity")` 时，从 `hashes` 中筛出以 `.agent/workflows/` 或 `.agent/skills/` 开头的受管键：
  - 纳入 `assertBackupSupportsPaths` 与 `createFullBackup`，保证失败可回滚；
  - `dryRun` 模式不修改磁盘；
  - 执行更新时仅删除这些受管键对应的磁盘文件，从 `completedHashes` 中移除，再调用 `cleanupEmptyDirs(cwd, ".agent/workflows")` 与 `cleanupEmptyDirs(cwd, ".agent/skills")` 清理空目录；
  - 未记录在 `hashes` 中的用户自定义 `.agent/` 文件绝对不触碰。

### `packages/cli/src/utils/uninstall-scrubbers.ts` & `managed-removal.ts`
- 新增纯函数 `scrubAntigravityHooksJson(content: string): ScrubResult`：仅删除顶层 `"trellis"` 键，保留所有其他顶层键；剩余键为空时 `fullyEmpty: true`。
- 在 `buildStructuredFileSpecs()` 注册 `".agents/hooks.json"`。

## 3. 共享 Hooks 协议适配与角色解耦

### 统一 Antigravity 平台检测与路径解析
- `active_task.py`（双份同步 `.trellis/scripts/` 与 `packages/cli/src/templates/trellis/scripts/`）：
  - 新增 `_is_antigravity_payload(data)`：识别 Antigravity camelCase protojson 特征字段（`workspacePaths`、`artifactDirectoryPath`、`invocationNum`、`toolCall`，或 `conversationId` 搭配 `hookEventName`/`transcriptPath`/`modelName`）。
  - 在 `_detect_platform(platform_input, platform)` 中，继显式 `platform`、显式平台字段、`cursor_version` 之后识别 Antigravity，确保 `resolve_context_key(antigravity_stdin)` 固定返回 `antigravity_<conversationId>`。
- 三个共享 Hook 脚本（`session-start.py`、`inject-workflow-state.py`、`inject-subagent-context.py`）：
  - `_detect_platform(input_data)`：优先识别 `cursor_version`、Antigravity protojson 特征字段，再检查各厂商 `*_PROJECT_DIR` 环境变量，再检查 `Path(sys.argv[0]).resolve().parts`（含 `".agents"` -> `"antigravity"`），最后回退到 `ANTIGRAVITY_CONVERSATION_ID`/`ANTIGRAVITY_AGENT`。确保在 Antigravity 终端内运行 Claude/Codex 不会被误判。
  - 项目根路径解析：Antigravity 进程 CWD 为 `.agents/`，因此按 `stdin.cwd` → `stdin.workspacePaths[0]` → `os.getcwd()` 顺序定位项目根（并向上查找 `.trellis/`）。
  - 子会话原生字段检测：若宿主在 `SessionStart`/`PreInvocation` stdin 或环境变量中提供可区分主/子会话的原生字段（如 `rootConversationId != conversationId`、`parentConversationId` 等），直接返回 `{}`；若无则保持无状态。

### 三类 Hook 协议行为
1. **`session-start.py`（`SessionStart`）**：
   - Antigravity 模式下，跳过或非 Trellis 项目时输出 `{}`；
   - 正常输出 `{"injectSteps": [{"systemMessage": {"systemMessage": context_text}}]}`。
2. **`inject-workflow-state.py`（`PreInvocation`）**：
   - Antigravity 模式下：
     - 读取 `invocationNum`（缺失时按 proto3 默认值 `0` 处理）；若 `>= 1` 直接输出 `{}` 返回 0；
     - 跳过关键词同时检查 `prompt` 与 `lastUserInput`；跳过或非 Trellis 项目时输出 `{}`；
     - 正常输出 `{"injectSteps": [{"systemMessage": {"systemMessage": breadcrumb}}]}`。
3. **`inject-subagent-context.py`（`PreToolUse`, `matcher: "invoke_subagent"`）**：
   - `_parse_hook_input` 新增 Antigravity `toolCall` 分支：
     - 解析 `toolCall.name`（仅当为 `"invoke_subagent"` 时处理）与 `toolCall.args`（`TypeName`、`Prompt`）；
   - 角色解耦：
     - `TypeName` 不在 `("trellis-implement", "trellis-check", "trellis-research")`（包括 `self`/`research`/`browser`/`image-generator` 及任意非 Trellis 角色）→ 输出 `{}` 原样放行；
     - `trellis-implement` / `trellis-check` 依赖活跃任务，无活跃任务时输出 `{}` 放行，有活跃任务时输出 `{"decision": "allow", "overwrite": {"Prompt": new_prompt}}`；
     - `trellis-research` 不要求活跃任务，按项目 Spec 目录结构生成上下文，输出 `{"decision": "allow", "overwrite": {"Prompt": new_prompt}}`；
     - 幂等防重：若 `Prompt` 已含 `<!-- trellis-hook-injected -->`，直接输出 `{}`；
     - Antigravity 模式下绝不输出 Claude 风格的 `hookSpecificOutput`，错误提示使用 `{"decision": "allow", "reason": "..."}`。

## 4. Python 辅助模块与工作流同步
- `task_store.py`：`_has_subagent_platform` 增加 `(repo_root / ".agents" / "hooks.json").is_file()` 检测。
- `cli_adapter.py`：`antigravity` 的 `config_dir_name` 更新为 `".agents"`，`detect_platform()` 优先识别 `.agents/hooks.json` 并兼容 `.agent/workflows`。
- `packages/cli/src/templates/trellis/workflow.md`：将 `Antigravity` 移至 hook-backed sub-agent 平台块。
- 保持 `.trellis/scripts/` 与 `packages/cli/src/templates/trellis/scripts/` 逐字节一致。
