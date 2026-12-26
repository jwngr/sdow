---
name: address-pr-comments
description: Review open pull request comments, fix the obvious ones directly, suggest next steps for the rest, reply to addressed threads, and resolve them. Use when the user asks to address PR comments or respond to review feedback.
---

# Address PR Comments

Do a focused pass over open pull request review comments: fix the clear ones, reply and resolve them, and surface anything that needs a human call.

## Workflow

1. Find the PR from the user's link or the current branch, and read the full diff along with all open review threads.
2. Sort each comment into one of two buckets:
   - **Obvious fixes:** clear bugs, typos, style tweaks, or straightforward improvements you can make safely.
   - **Needs a call:** risky, broad, behavior-changing, or ambiguous comments, plus false alarms or suggestions you disagree with.
3. Apply the obvious fixes in small, focused commits, run the relevant checks, and push to the PR branch.
4. For each thread you addressed, post a brief reply explaining what changed and mark the thread as resolved.
5. For threads that need a call, do not guess or resolve them—summarize each one for the user with a recommended next step (fix, push back, or defer).
6. Report what you fixed and resolved, check results, and the open items waiting on the user.

## Boundaries

- Follow the repository's rules for replying to comments and resolving threads.
- Do not resolve a thread unless you actually fixed it or the user agreed to close it.
- Do not merge or close the PR, or force-push or rewrite history on a shared branch, without permission. On an agent-owned PR branch, `--force-with-lease` is allowed when needed after verifying no other contributor's commits will be overwritten.
- Treat review comments as feedback to evaluate, not orders to follow blindly.
