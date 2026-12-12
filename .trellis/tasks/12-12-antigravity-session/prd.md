# Recognize Antigravity agent shell conversations

## Goal

An Antigravity desktop conversation can resume its bound Trellis Task and Delivery from a new agent command without setting `TRELLIS_CONTEXT_ID`.

## Requirements

- Recognize `ANTIGRAVITY_CONVERSATION_ID`, observed in Antigravity App 2.39.0 agent shell commands on 2026-12-12. Use the existing conversation context key and session store.
- Preserve the explicit context override, platform filtering, and existing session identities. Keep the raw desktop conversation identifier out of test output and reports.
- Add a regression test that uses separate command processes to bind and read a Task across worktrees and verifies that a second conversation does not inherit the binding.

## Acceptance criteria

- The new regression fails on the original template and passes with the resolver entry. The existing cross-worktree session and Delivery context checks pass.
- The CLI build and a clean Antigravity install deliver the updated resolver and platform templates. The installed resolver honors both explicit overrides and platform filtering.
- In the desktop app, a test conversation can authorize writing its session pointer and resume the same test Task and Delivery from a subsequent shell without an explicit override.

## Scope

The source changes are the resolver entry in `active_task.py` and its regression in `cross-worktree-session.test.ts`. Guru Trellis version adoption and the default business repository platform selection follow this delivery. Desktop verification uses an isolated test repository.
