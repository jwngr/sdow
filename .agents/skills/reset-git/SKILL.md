---
name: reset-git
description: Account for local branches and worktrees, clean up completed work, and update the primary worktree to the integration branch. Use when asked to reset Git, clean up merged branches or worktrees, or bring the primary checkout up to date.
disable-model-invocation: true
---

# Reset Git

Account for the current repository, clean up completed work, and finish with the primary worktree clean on the latest integration branch.

## Rules

- **Scope:** Current repository only. Follow repo Git/agent guidance when present, and use the owning agent app's cleanup mechanism when available.
- **Safety:** Never remove the current or primary worktree, force-remove dirty worktrees, overwrite local commits/changes, or disturb actual ongoing work.
- **Active use vs. lingering sessions:** A lingering chat or unverified agent-app reservation is never proof of active work or a blocker—do not mention it, and do not hold back a merged, clean worktree just because you cannot confirm whether an app session still points to it.
- **Ambiguity goes to Decide:** Put ambiguous PR evidence, uncommitted work, extra commits, locked/inaccessible worktrees, changed agent papercuts (if the repo has a papercut log), and deliberately saved, unusual, or unexplained local files under **Decide**—never **Clean up** or **In progress**.
- **Routine local development data:** Treat checkout-local development artifacts as disposable when evaluating a worktree for cleanup. These include `.env` and `.env.local` files, local development databases, agent runtime directories and browser profiles, Playwright CLI output and captures, dependencies, builds, and caches. Their presence alone does not move an otherwise eligible worktree to **Decide**. Protect files that appear to be deliberately saved work; put unusual or unexplained local files under **Decide**.
- **Explicit approval:** Require explicit approval before deleting, backing up, or modifying checkouts. Silence is not approval; a blank Enter counts only if the UI explicitly presents and submits it as approval. Ask for approval directly and concisely, without unnecessary explanation.

## 1. Inventory

1. Identify the primary and current worktrees, repo, integration branch (from repo conventions or remote default; ask if unclear), and upstream remote. Fetch the upstream remote and verify the integration branch.
2. Inventory every local branch and worktree (including detached, locked, missing, and inaccessible worktrees): tracked/untracked/ignored files, local commits, papercut changes, and evidence of actual use or reservation.
3. Match open, merged, and closed PRs by repository and head identity—not branch name alone. Check PR heads, relevant closing comments, local commits beyond the PR head, and squash/rebase merges.

## 2. Report

Before deleting anything, present a concise, complete accounting in this exact order using numeric counts. Keep visible text focused on decisions and put full exact lists in collapsible `<details>` sections when helpful. Account for every local branch and standalone worktree (including those without PRs).

```markdown
### 🧹 Clean up — [N branches, N worktrees]
<!-- Show total branch count and worktree count, omitting whichever is 0 (e.g., `3 branches`, `5 branches, 2 worktrees`, or `0` if empty). Merged PRs, or closed PRs clearly superseded/abandoned, with all commits accounted for, no open PR, no uncommitted work/papercuts, only routine local development data or regenerable ignored files, and no concrete evidence of an actively running process/agent. Show `None` if empty; do not imply readiness if checks are incomplete. -->
<!-- State briefly that approval includes deleting the worktrees' local development data. -->
<details>
<summary>Exact deletion list</summary>
<!-- Group under **Branches with worktrees** (branch + exact path), **Branches only** (exact branch), and **Standalone worktrees** (exact path); omit empty groups. Link relevant PRs. -->
</details>

### 🟡 Decide — [N]
<!-- Numbered list grouped in order: 🗑️ **Delete local data**, 💾 **Save or review work**, 🔍 **Resolve uncertainty**. Start each item with its branch name (or path for a standalone worktree), concrete reason, and recommended next action. Flag changed AI papercuts with 📄 (even if they are the only changes). Name specific unusual or deliberately saved local data instead of just "ignored files". Show `None` if empty. -->

### 📌 In progress and retained — [N branches, N worktrees]
<!-- Show total branch count and worktree count, omitting whichever is 0 (or `0` if empty). Exclude the integration branch and primary worktree (covered in the final section). Summarize open PRs and actual ongoing work. Account for every other retained branch (including those without PRs) with reasons, in a concise list or collapsed `<details>`. Call out each standalone worktree with its path and context. Show `None` if empty. -->

### [🟢/🟡/🔴] [Integration branch name] @ [short commit]
<!-- Always last. 🟢 = primary worktree is on this branch, clean, and at latest fetched upstream; 🟡 = needs a safe action or preservation decision; 🔴 = conflict, divergence, active work, or other blocker. For 🟢, use a single concise sentence such as `On latest origin/main.` (with the remote branch formatted as code); the heading and status already convey the commit and that the primary worktree is clean. For 🟡 or 🔴, state relevant ahead/behind counts, changes/commits, and recommended action. If changes/commits could be lost, propose a concrete backup and location (e.g., named backup branch + stash with untracked files, or safe copy of ignored files) and ask before acting. -->
```

End by asking for explicit approval of the exact **Clean up** list, noting that approval covers only those entries (not backups or **Decide** items). If there are no cleanup candidates, do not ask for approval of an empty list—proceed with authorized non-destructive work or ask about the relevant decision.

## 3. Clean up

- After approval, immediately recheck each candidate's PR state, branch tip, worktree status, ignored files, and availability. Skip changed or uncertain items and explain why.
- Remove approved worktrees first, then their branches. If squash/rebase merging blocks safe deletion, force-delete only the exact approved branch when evidence accounts for its tip. Report successes and failures.
- Handle **Decide** items separately: propose preservation or verification, get explicit approval for each resulting deletion, and recheck before acting.

## 4. Update integration branch

1. Fetch the upstream remote again. Get approval for any needed backup or separate decision before preserving or changing the primary checkout.
2. Switch to the integration branch only when safe and fast-forward to its fetched upstream when possible. If it diverged or another worktree holds it, explain the blocker and propose a safe resolution; ask before any destructive reset.
3. Verify the primary worktree is on the integration branch, clean, and at its latest fetched upstream. Report the commit, deletions, retained items, and blockers. Do not report completion if verification fails.
