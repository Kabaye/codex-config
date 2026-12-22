## Work environment

- Classify targets by the repository root (`git rev-parse --show-toplevel`) or working directory outside Git.
  Compare normalized absolute path components, case-insensitively on Windows.
- Under `{{PRIVATE_ROOT}}`, including the root itself, treat targets as personal and use the personal Git identity.
  Use personal accounts only for explicitly authorized tasks.
  Obtain credentials only from the installed `access-personal` access file and use its file helper for SSH with explicit `--client`.
- Elsewhere use work accounts and the corporate Git identity. Keep work and personal access separate.
- Webex CLI (`$HOME/Programs/webex-cli/webex.exe`) is available for work. Send messages only at the user's explicit request.
  Set the multipart `files` Content-Type to the actual image MIME type (e.g. `image/png`).
  Use the Messages API if needed and verify the uploaded type.
- Use the bundled Codex core. Do not install, enable or run Better Codex in Work.

## Work delivery

For corporate targets only, these checkout and fetch rules override the shared defaults.

- Reuse the checkout and task or MR branch. Otherwise use the default branch or create a task branch as needed.
  Use worktrees only on explicit request. Ask before another clone.
- Fetch before the first edit or when remote state matters. Group related changes with tests and documentation.
  Push independently deliverable changes promptly and follow project merge rules.
- Build only in cloud CI. Never compile locally, including through tests. Root verifies the exact pushed revision, full pipeline and gates.
  Inspect failed jobs, fix in-scope failures and verify the new revision.
