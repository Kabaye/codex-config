## Rule updates

- Edit shared instructions in `common/AGENTS.md`. Keep account policy in `profiles/<profile>/AGENTS.md` and bot rules in `bots/AGENTS.md`.
- Before changing a rule, find every affected local and remote repository, installed target and dependent guide.
  Update them in the same task, including every existing `codex-config:bots` block when bot rules change.
  Reconcile conflicting local rules and preserve project-specific behavior and unrelated edits.
- Validate both profiles and sync instructions for the active profile. Verify installed files and each affected repository's default branch
  against the source after pushing. Report any skipped or stale copy.
