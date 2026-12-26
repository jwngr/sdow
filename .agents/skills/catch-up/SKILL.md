---
name: catch-up
description: Check on older or paused work and give the user a clear current status and recommended next step. Use when the user says catch up, catch me up, or asks to resume an old task.
---

# Catch Up

Figure out where older work stands, whether it still matters, and what to do next.

## Workflow

1. Find the relevant branch, PR, issue, plan, handoff, and recent context. Check git status before touching anything.
2. Verify the current facts: is it already merged or closed, does the underlying need still exist, has the base branch moved on, or has someone else already solved it?
3. Recommend one path: **CONTINUE**, **REWORK**, or **DROP**. When the evidence is incomplete or it's a close call, lean toward continuing rather than dropping.
4. Summarize clearly in plain language:
   - **What this is:** one sentence on the goal and why it matters.
   - **Where it stands:** branch or PR, what's done, and current CI and review status.
   - **What's left:** up to three real blockers or remaining tasks.
   - **Recommendation:** one concrete next step.
5. If the user asks you to pick it back up, continue with the recommended work while keeping any existing local changes intact.

## Boundaries

- Catching up does not give permission to close PRs or issues, post comments, force-push, merge, or delete branches. Ask first or follow explicit project rules.
- Don't clean up branches or other resources unless you're sure they belong to this task.
- If you can't check live GitHub or repository state, say clearly that the status is unverified.
