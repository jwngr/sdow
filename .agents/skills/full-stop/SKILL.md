---
name: full-stop
description: Take a requested change through implementation, verification, review, and a ready-for-review pull request, then stop before merging. Use when the user says full stop, asks to finish a change, or wants it taken all the way to a PR.
---

# Full Stop

Take the requested change all the way to a ready-for-review pull request, then stop. Do not merge it.

## Workflow

1. **Clarify the goal.** Understand what the change should do and how to tell it works, using the conversation and project docs. Ask only about missing decisions that would meaningfully change the result.
2. **Read the room.** Check the project's instructions, current branch and git status, relevant code, and existing checks. Keep any unrelated local changes untouched.
3. **Plan to fit the task.** For bigger or trickier changes, settle the design and tradeoffs before writing a lot of code—only pause to ask the user if an important product or design decision is genuinely open. For straightforward work, just get moving.
4. **Build in small steps.** Follow local conventions and use the project's usual testing and debugging workflow.
5. **Verify.** Run the checks the project expects and any tests that cover your change. Fix failures you caused; report unrelated failures clearly.
6. **Review.** Use `review-pr` to inspect your full diff against the goal and project standards. Fix valid issues and re-run the relevant checks.
7. **Write the PR.** Use `write-pr` to draft a clear title and reviewer-friendly description.
8. **Open and stop.** Open or update a ready-for-review pull request (unless the user or project asks for a draft). Share the PR link, check results, review status, any remaining risks, and the next step. Do not merge.

## Boundaries

- Follow the repository's rules for branch names, checks, and PR format.
- Keep moving through reversible local work without pausing for minor choices.
- Pause and ask before doing anything that needs permission you don't have, or when an important product or design decision is still open.
- Don't call the work done if required checks or goals aren't met—say what's blocking you and what needs to happen next.
- Keep unrelated changes out of the PR.
