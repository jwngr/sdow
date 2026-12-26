---
name: full-send
description: Take a requested change through implementation, verification, review, a pull request, and merge once all required checks and approvals pass. Use when the user explicitly says full send or authorizes merging at the end.
---

# Full Send

Run `full-stop`, follow the PR through CI and review, and merge it once everything required is green.

## Workflow

1. Run `full-stop` to build, verify, review, and open a ready-for-review pull request.
2. Use `babysit-pr` to follow CI and review feedback. Fix valid issues and re-check until the PR is clean.
3. Before merging, double-check that the PR still matches the intended change, all required checks pass, and no important review comments are left unresolved.
4. Merge using the repository's preferred merge method (invoking `full-send` authorizes merging once all required checks and approvals pass).
5. Confirm the merge succeeded and report the PR link, check results, and any follow-up needed.

## Boundaries

- "Full send" means finish the workflow—it never means skipping project rules, ignoring failing checks, or merging over unresolved review feedback.
- Do not merge if the project requires a human approval that hasn't been given yet.
- If missing permissions, credentials, or an open decision block a safe merge, stop and say exactly what's needed.
- Keep unrelated work untouched and follow the repository's branch and PR rules.
