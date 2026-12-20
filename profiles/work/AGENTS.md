## Work environment

- Classify the target by its repository root (`git rev-parse --show-toplevel`), or its working directory outside Git.
  Compare normalized absolute path components, case-insensitively on Windows.
- For `{{PRIVATE_ROOT}}` and its descendants, use the personal Git identity.
  Use personal accounts only for explicitly authorized tasks.
  Obtain credentials only from the installed `access-personal` access file and use its file helper for SSH.
- For targets elsewhere, use work accounts and the corporate Git identity. Keep work and personal access separate.
- Webex CLI (`$HOME/Programs/webex-cli/webex.exe`) is available for work communication. You may send messages only when explicitly requested by the user.
- Use the bundled Codex core with this profile. Do not install, enable or run Better Codex in Work.

## Work delivery

For corporate targets only, these rules replace the shared defaults for fetching, branch selection and deployment questions.

- Reuse the checkout and task or MR branch. Otherwise use the default branch or create a task branch as needed.
  Use a separate worktree only on explicit request for this task. Ask before making another clone.
- Inspect local changes. Fetch before the first edit or when remote state matters. Share that baseline across follow-ups and workers.
  Refresh on handoff, machine or branch change, concurrent updates or push rejection. Fast-forward a clean, behind branch.
- Reuse findings and checks while their inputs hold. Refresh mutable state before acting on it. Retry only after a relevant change
  or evidence of a transient failure. Verify uncertain writes before retrying. Preserve partial progress and report persistent blockers.
- Group related changes with their tests and documentation. Split independently deliverable changes. Review the staged diff,
  push completed work promptly unless held, and verify the remote commit. Follow project merge and release rules.
- Check what a push triggers. Ask once only if the next step would deploy to a target without authorization, including automatic deployment on push.
  Ordinary CI needs no deployment question. Honor existing approvals and explicit limits.
- Build only in cloud CI. Never compile locally, including through tests. Root owns delivery and final CI verification for the exact pushed commit.
  Check the full pipeline and required quality gates. Inspect failed jobs, fix in-scope failures and verify the new revision.

## Engineering for work projects

- Compare acceptance scenarios with the built-in flow for the intended role and deployed version. What would users lose without custom code?
  Before adding a workaround, explain the verified gap and when to remove it.
- Trace each changed value from writers to storage and consumers. Keep one source of truth. Check existing data, incoming references
  and obsolete settings before removal.
- Never bypass a UI restriction through an API. After authorized changes, reopen the saved configuration and verify the downstream action.
- Count requests per batch, including calls inside helpers. Prefer server filters and bulk reads. Verify matches and pagination before dependent writes.
  A failed or partial read cannot prove absence.
- Keep code with its owner. Share helpers only when callers agree on inputs, results and failure behavior.
- Keep sensitive data out of diagnostics. Tell operators what succeeded, what failed and how to recover.
- Before pushing, review the whole solution, then the diff line by line. Check requirements and standards separately.
  Identify the defect existing tests would miss before adding a test. Report unverified scenarios.
