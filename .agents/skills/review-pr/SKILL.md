---
name: review-pr
description: Review a code change for bugs, project standards, spec fit, and merge risk. Use when asked to review a branch, pull request, commit range, or work in progress.
---

# Review PR

Review the diff between the chosen base and the current change. If the base isn't obvious, ask which branch, commit, or PR target to compare against.

## Workflow

1. Lock in the comparison point, then read the full diff and enough surrounding code to understand how it fits.
2. Check the original request, spec, and project instructions. If there is no spec, say so and judge the behavior from the context you have.
3. Look for real problems: bugs, missed edge cases, data loss, security or permission gaps, breaking changes, and missing tests.
4. Check project standards and whether the change stays within its intended scope. Skip nitpicks that required linters or formatters already catch, unless the underlying behavior is still a concern.
5. Weigh merge risk: what could break, how easy it is to revert, whether it needs a migration or careful rollout, and which parts deserve a closer look.
6. Lead with actionable findings, ordered from most to least severe. For each one, include the file and location, what could go wrong, and why. Keep open questions and lower-confidence notes in a separate section.
7. If you find no issues, say so plainly and note what you reviewed and any limits on what you could check.

## Boundaries

- Read-only by default: do not edit code unless the user asks you to fix what you found.
- Skip hypothetical complaints. Explain the concrete scenario that makes each issue matter.
- Use independent sub-reviewers only when they are available and genuinely helpful; a solid review doesn't require parallel agents.
- A clean code review is not proof that CI or runtime checks pass.
