# Implementation Plan: Antigravity 平台原生适配（castbox/Trellis#73）

## 执行步骤

1. **平台定义与模板**：
   - 更新 `packages/cli/src/types/ai-tools.ts` 中 `AI_TOOLS.antigravity`。
   - 新增 `packages/cli/src/templates/antigravity/hooks.json` 与 `packages/cli/src/templates/antigravity/index.ts`。
   - 更新 `packages/cli/src/templates/shared-hooks/index.ts`，将 `antigravity` 加入 `SharedHookPlatform` 与 `SHARED_HOOKS_BY_PLATFORM`。
2. **Configurator、平台检测与更新/卸载**：
   - 更新 `packages/cli/src/configurators/antigravity.ts`（`collectAntigravityTemplates`、`mergeAntigravityHooksJson`、`preserveAntigravityUserHooks`、`configureAntigravity`）。
   - 更新 `packages/cli/src/configurators/index.ts`（注册 `configureAntigravity`；修复 `getConfiguredPlatforms` 排除 `.agents/skills/` 共享路径并兼容旧 `.agent/` 升级检测）。
   - 更新 `packages/cli/src/commands/update.ts`（接入 `preserveAntigravityUserHooks` 与旧 `.agent/workflows/`、`.agent/skills/` 受管投影清理）。
   - 更新 `packages/cli/src/utils/uninstall-scrubbers.ts` 与 `packages/cli/src/utils/managed-removal.ts`（新增 `scrubAntigravityHooksJson` 并注册 `.agents/hooks.json`）。
3. **Python 运行时与共享 Hooks**：
   - 更新 `.trellis/scripts/common/active_task.py`、`task_store.py`、`cli_adapter.py`，并同步至 `packages/cli/src/templates/trellis/scripts/common/`（保证 `diff -rq` 零差异）。
   - 更新 `packages/cli/src/templates/shared-hooks/session-start.py`、`inject-workflow-state.py`、`inject-subagent-context.py`。
   - 更新 `packages/cli/src/templates/trellis/workflow.md`（及 `.trellis/workflow.md` 同步检查）。
4. **单元测试、集成测试与回归测试**：
   - 更新受影响的既有测试（`platforms.test.ts`、`init.integration.test.ts`、`configurators/index.test.ts`、`regression.part-05.ts`、`shared-hooks.test.ts`）。
   - 新增 Antigravity 专项测试：
     - 单平台独立安装、多平台共存（claude/codex/cursor/antigravity）、升级迁移清理旧 `.agent/` 且保留用户文件与 `.agents/hooks.json` 自定义顶层键、uninstall 清理 `"trellis"` 键；
     - `SessionStart`、`PreInvocation`（`invocationNum == 0` / `>= 1` / 缺失）、`PreToolUse(invoke_subagent)` 三类角色解耦、`active_task.py` 会话身份一致命中。
5. **质量验证**：
   - `diff -rq .trellis/scripts packages/cli/src/templates/trellis/scripts -x __pycache__`
   - `pnpm lint && pnpm typecheck && pnpm build && pnpm test`
6. **真实 Antigravity 宿主端到端验证**：
   - 验证宿主 `SessionStart`/`PreInvocation`/`PreToolUse` 真实输入与输出、主/子会话字段检查、同轮多工具调用、Trellis 子 Agent 与内置通用子 Agent 派发。
7. **Spec 更新、提交、PR 与归档**：
   - 更新 `.trellis/spec/cli/backend/platform-integration.md` 等相关 spec；
   - 提交、推送、创建 PR 并关联 Issue #73；归档任务。
