# PRD: Antigravity 平台原生适配（castbox/Trellis#73）

## 背景与问题

PR #70 已支持在 Antigravity 桌面端通过 `ANTIGRAVITY_CONVERSATION_ID` 跨命令续接会话，但当前 `AI_TOOLS.antigravity` 仍停留在旧版宿主定义（`.agent/workflows`、`.agent/skills`、`hasPythonHooks: false`、`hasHooks: false`、`agentCapable: false`），导致三类结构性错位：

1. **目录与入口过时**：现代 Antigravity Customization System 统一使用 `.agents/`（`.agents/skills/<name>/SKILL.md` 与 `.agents/hooks.json`）。旧 `.agent/workflows/` 与 `.agent/skills/` 投影与 `.agents/skills/` 重复并产生漂移。
2. **缺少原生生命周期 Hooks**：未为 Antigravity 生成 `.agents/hooks.json` 及平台无关 hook 脚本，会话启动上下文、每轮工作流状态与子 Agent 上下文均无法自动注入。
3. **Hook 与 Shell 会话键不一致**：shell 侧通过 `ANTIGRAVITY_CONVERSATION_ID` 生成 `antigravity_<id>`，而 hook 侧 `active_task._detect_platform` 无法从 Antigravity stdin `conversationId` 识别 `antigravity`，退化为 `session_<id>`，导致 hook 与 shell 无法命中同一活跃 Task。

## 需求范围

### 本仓库负责
1. **平台定义与目录收敛（`AI_TOOLS.antigravity`）**：
   - `configDir: ".agents"`，移除 `extraManagedPaths: [".agent/skills"]`，启用 `supportsAgentSkills: true`，`userActionLabel: "Skills"`，`hasPythonHooks: true`，`hasHooks: true`，`agentCapable: true`。
   - Skill 统一以中立渲染投影至 `.agents/skills/`，不再写入 `.agent/workflows/*.md` 或 `.agent/skills/`。
   - 已有仓库升级（`trellis update`）时清理 `.template-hashes.json` 中受管的旧 `.agent/workflows/` 与 `.agent/skills/` 投影，保留非受管用户文件。
2. **生命周期 Hooks 与角色解耦（`.agents/hooks.json` + `.agents/hooks/*.py`）**：
   - `.agents/hooks.json` 仅维护单一顶层命名键 `"trellis"`（聚合 `SessionStart`、`PreInvocation`、`PreToolUse`），初始化/更新/卸载均完整保留用户其他顶层键及 `"trellis.enabled"` 开关。
   - Hook 脚本位于 `.agents/hooks/`，不依赖 `.claude/` 或 `.codex/`。
   - 遵循 Antigravity camelCase protojson 协议，目标项目根路径取自 stdin `cwd` 或 `workspacePaths[0]`。
   - 三类事件职责分离且完全无状态：
     - `SessionStart`：按 `conversationId` 通过 `injectSteps` 注入会话基线上下文。
     - `PreInvocation`：`invocationNum == 0` 时通过 `injectSteps` 注入 `<workflow-state>`；`invocationNum >= 1` 返回 `{}`。
     - `PreToolUse`（`matcher: "invoke_subagent"`）：仅针对显式 Trellis 角色通过 `{"decision": "allow", "overwrite": {"Prompt": "..."}}` 注入上下文：`trellis-implement`/`trellis-check` 需活跃任务，`trellis-research` 无需活跃任务；通用内置子 Agent（`self`/`research`/`browser`/`image-generator`）及其他非 Trellis 派发原样放行（`{}`）。
   - 核对宿主是否向 `SessionStart`/`PreInvocation` 注入区分主/子会话的原生字段；若有则子会话直接返回 `{}`，否则保持无状态行为。
3. **会话身份统一（`active_task.py`）**：
   - 扩展 `_detect_platform` 与 hook 入口参数传递，使 Antigravity hook 通过 stdin `conversationId` 解析出的 `context_key` 固定为 `antigravity_<id>`，与 shell 侧 `ANTIGRAVITY_CONVERSATION_ID` 唯一一致。

### 不在本仓库范围
- 下游 `castbox/guru-trellis#971` 的锁版本与平台 descriptor 更新。
- 业务仓库私有 `.agents/hooks.json` 顶层键内容。

## 验收标准

1. **单平台独立安装**：干净仓库仅执行 `trellis init --antigravity`，生成 `.agents/skills/`、`.agents/hooks.json`（含 `"trellis"` 块）与 `.agents/hooks/*.py`，不生成 `.agent/workflows/` 或 `.agent/skills/`，不依赖 `.claude/` 或 `.codex/`。
2. **多平台共存与升级迁移**：与 `--claude`、`--codex`、`--cursor` 同装及从旧版升级时，`.agents/skills/` 字节一致无重复投影，受管旧 `.agent/` 投影被清理且保留用户文件，用户自定义 `.agents/hooks.json` 顶层键完整保留，且单装 `--codex` 等共享 `.agents/skills/` 的平台不会误检为已安装 `antigravity`。
3. **协议与角色解耦测试**：
   - `SessionStart` 与 `PreInvocation`（`invocationNum == 0` 注入、`invocationNum >= 1` 返回 `{}`）输出合法 camelCase JSON；
   - `PreToolUse(invoke_subagent)` 准确区分三类角色：`trellis-implement`/`trellis-check`（需活跃任务）、`trellis-research`（无需活跃任务）、内置通用子 Agent（原样放行）。
4. **活跃任务一致命中**：在通过 shell（`ANTIGRAVITY_CONVERSATION_ID`）绑定活跃 Task 的 Antigravity 会话中，三类 hook 均准确读取到同一 Task。
5. **真实宿主验证**：在 Antigravity 宿主中完成新会话启动、同轮多工具调用、派发 Trellis 子 Agent 与内置通用子 Agent 的端到端验证。
