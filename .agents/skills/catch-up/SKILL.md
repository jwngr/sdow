---
name: catch-up
description: Check on older or paused work, modernize it if still needed or close it out if clearly obsolete, and give a concise status summary. Use when the user says catch up, catch me up, or asks to resume an old task.
---

# Catch Up

Get the user back into flow on older or paused work with minimal cognitive load, or clear it out if the work is no longer needed.

A "catch up" request authorizes closing this task's own PRs/issues on a clear **DROP**, posting a brief handoff comment if superseded by a teammate's open PR, rebasing this task's own branch with `--force-with-lease`, and stopping task-started processes. Never merge or close a teammate's PR.

## 1. Verify current state

Fetch latest `origin` and check live GitHub and the default branch:

- Was our PR already merged or closed?
- Does the problem still exist on the default branch (not fixed, removed, or obsoleted)?
- Has a teammate already shipped a fix or opened a further-along PR?
- Is the work still worth the user's attention?

Choose **DROP** only when the evidence is unambiguous. Choose **CONTINUE** when the work is still needed, when evidence is incomplete, or when dropping is a borderline call. If you cannot verify live GitHub or repository state, say so clearly and do not drop.

## 2A. DROP — close, notify, clean up

1. **Close:** Close this task's open PR(s) and obsolete issues we opened, with a one-line reason. If closing in favor of a teammate's *open* PR, leave the shared issue open for their PR to close.
2. **Notify:** If closed in favor of a teammate's open PR, leave a brief comment linking ours and asking them to let the user know if theirs won't merge.
3. **Clean up:** Stop task-started processes or temporary resources (dev servers, watchers, tunnels) strictly by recorded handle (task ID or verified PID)—never by port, process name, or pattern. Leave shared data and user-owned dirty worktree files untouched and note them.
4. **Report:** Post a brief receipt of what was closed, cleaned up, or left untouched.

## 2B. CONTINUE — modernize and summarize

1. **Modernize:**
   - Check base-branch changes since divergence for conceptual conflicts (changed APIs, invariants, or deleted/moved paths)—a clean rebase alone does not prove the implementation still fits.
   - If the goal still holds but the implementation no longer fits, stop before pushing and note the smallest credible rewrite in your summary.
   - Otherwise, rebase onto the freshly fetched base (leave dirty local edits untouched), run focused checks for the touched area, and push with `--force-with-lease` after verifying no other contributor's commits will be overwritten.
2. **Summarize** in plain language so the user can scan it in 15 seconds (skip commit play-by-play):
   - **What this is:** one sentence on the goal and why it still matters.
   - **Where it's at:** branch or PR link, what's built, rebase/rework status, and live CI/review state.
   - **What's left:** 1–3 bullets on actual blockers or remaining tasks.
   - **Next step:** one concrete action or single decision, recommendation first.
