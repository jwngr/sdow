---
name: write-pr
description: Write or refine a pull request title and description that clearly explain why the change exists, what it does, how it was verified, and what reviewers should watch for. Use when opening or updating a PR.
---

# Write PR

Write for the reviewer. Make it easy to see why this change exists, what it does, and where to focus attention.

## Workflow

1. Check the repository's PR template and contribution guidelines, and follow their structure.
2. Read the diff and pull the motivation from the request, issue, or spec. Don't guess or invent context.
3. Write a title in the form `[Category] Describe the outcome`, using sentence case. Choose the area or subject of the work, not its change type. Starting points include `[Agents]`, `[Docs]`, `[CI]`, and `[Deps]`; for app features, use a descriptive name such as `[Search]`. Choose another concise category when it fits better. Keep established acronyms and product names capitalized.
4. Draft the shortest description that answers a reviewer's main questions:
   - **Why:** the problem or goal behind the change.
   - **What changed:** a few outcome-focused bullets grouped by theme.
   - **Verification:** the checks you actually ran and their results (omit only if no checks apply or the repo's template leaves it out).
   - **Risk / reviewer focus:** likely regressions, blast radius, reversibility, or rollout notes.
5. Call out breaking changes or rollout steps when they apply. Drop empty sections that add no value if the repo allows it.
6. Double-check that the title and body match the actual diff, and be upfront about anything you aren't sure about.

## Style

- Lead with the problem or impact, not "This PR adds…".
- Use backticks for code references in titles and descriptions, including file paths, commands, identifiers, and configuration keys. Do not format ordinary product names as code.
- Use plain, specific language. Aim for roughly 120–220 words for a normal PR.
- Group changes by behavior, not by commit history or file list.
- Don't paste raw test logs, and never claim a check ran if it didn't.
- If important context is missing, ask for it or note the gap clearly.
