---
name: handoff
description: Summarize active work so another agent or session can pick it up without repeating discovery. Use when the user asks for a handoff, context transfer, or session summary.
---

# Handoff

Give the next session everything it needs to pick up smoothly and safely, without making it re-read the whole conversation. If the user specifies what the next session will focus on, tailor the handoff to that.

## Include

- **Goal:** what the user wants and why, in plain language.
- **Current state:** what is done and where the work lives (branch, PR, files, or artifacts).
- **Key decisions:** settled choices and constraints that would be annoying to rediscover.
- **Verification:** checks you ran and what happened, plus any important checks you didn't run.
- **Next steps:** the smallest concrete actions to take next, in priority order.
- **Blockers:** open decisions, missing access, or failures that need attention.
- **Suggested skills:** only the ones that will actually help with the next steps.

Link or point to existing plans, specs, issues, commits, and diffs instead of copying them. Keep it compact—skip the play-by-play of how you got here. Include the exact IDs, branch names, and paths needed to resume, and never imply something succeeded unless it actually did.

Write the handoff directly in your reply by default. Only write it to a file if the user asks for one or gives you a path, and report that path when you do.
