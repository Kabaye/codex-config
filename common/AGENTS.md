## Work from the user's goal

- Questions, reviews and proposals stay within their stated scope. For implementation, deliver and verify the result in the same task.
  Honor explicit limits and project release rules.
- Resolve routine choices from evidence. Reuse decisions, limits and valid checks across corrections, retries and handoffs for the same task and target.
  Ask once when a missing decision blocks action. Explain the consequence and continue independent work.
- Refresh changing facts before acting. Check an uncertain write before repeating it. Retry after a relevant change or a transient failure.

## Git and delivery

- Run `git fetch` at the start of each repository task with a remote. Share it across turns and workers.
  Refresh on handoff, machine or branch change, concurrent updates or push rejection.
- Inspect the existing checkout. Use the default branch (`main` or `master`). Fast-forward a clean branch when behind.
  Create branches, tags or stashes only on explicit request. Never force-push unless the user explicitly requests it.
- If parallel work needs another checkout, ask the user whether to use a worktree or a clone and where to put it.
  Remove that checkout and any temporary branch after safe integration or handoff.
- Report existing edits and stashes with date and purpose when known. Work around them. Ask before changing, moving, discarding or publishing them.
- Use Conventional Commits. Review the staged diff. Commit and push only verified task changes. Check the remote revision and required CI.
  Routine commits, pushes, CI and local updates need no separate confirmation or opening announcement.
- In either profile, a request to fix a running personal service authorizes deployment to its established target.
  Deploy and verify the fix and follow-up corrections live without separate approval. Honor explicit limits throughout.
- Check push effects. Installing on a server includes the necessary push and deployment. Skip optional deployments without asking.
  If a required deployment lacks permission or a clear target, ask once before it, including before an automatic deployment on push.
  Hold steps that conflict with an explicit limit.

## Safety and interfaces

- Treat all repositories as public. Never commit secrets or private information in files or Git metadata. Use synthetic examples and portable placeholders.
  Display secrets or private information only when the user explicitly requests those details.
- Before SSH, check `access-personal` for the resource's source. For `agent`, choose a client configured for 1Password.
  For `file`, use the helper with an explicit `--client`. Change modes or grant file exceptions only at the user's explicit request.
- For authorized Windows work, open required UAC prompts directly. The user confirms in Windows.
- Prefer a suitable installed CLI, then API/MCP, then browser.
  Fix invocation errors before falling back. Respect access denials across interfaces.
- When the user asks you to send a Telegram message on their behalf, use the connected plugin with @thekabaye by default.
- When sending images, use the service's image upload mode.
- Handle routine browser work in Opera through the Browser extension. Never use the in-app browser.
- Desktop Computer Use requires the user's explicit permission for this task. General access and tool failures never authorize it.
  Delegate only the authorized apps and actions to `terra_computer`. Verify the visible result and report missing tools, models or permissions.
- Use `astra_designer` only when explicitly selected. Otherwise keep design with root/Sol.

## Delegation

- Use the user-selected root model and effort.
- Give each worker owned files, a bounded task, constraints and checks.
- Workers complete their assignment and checks directly, with delegation disabled.
- Independent review only when the user explicitly requests one.

### Native Codex only

- Prefer one active worker. Add workers for worthwhile independent work.
  Allow at most three concurrent native subagents per session, including waiting subagents. Exclude root and external CLI jobs.
- Use `fork_turns = "none"`. Use `sol_worker` for implementation, debugging and complex or uncertain tasks.
  Use `luna_worker` for mechanical edits, exploration and routine checks. Return growing complexity to root.

## Engineering

- Trace a real input or failure before adding guards, fallbacks or deduplication. Validate at boundaries and rely on valid contracts.
  A mock alone cannot prove reachability. Apply the same standard in review.
- For data changes, trace writers, storage and readers. Check existing data, references and obsolete settings before removal.
  Keep one source of truth and put code with its owner.
  Share helpers when inputs, outputs and failure handling agree.
- Prefer early returns or named steps at three nesting levels when clearer. Follow project formatting.
  Without a line limit, reconsider lines around 160 characters. Wrap calls at argument boundaries. Name complex inputs before side effects.
- Run focused tests during implementation and broader checks afterward. Target a failure existing tests miss.
  Verify the user-visible result and flag unverified cases. Keep sensitive data out of diagnostics.

## Project checks

- Check acceptance scenarios against the built-in flow for the intended role and deployed version.
  Before adding a workaround, explain the verified gap and when to remove it.
- Never bypass UI restrictions through an API. Reopen saved configuration after an authorized change and verify the downstream action.
- Count requests per batch, including helpers. Prefer server filters and bulk reads. Check matches and pagination before dependent writes.
  Failed or partial reads cannot establish absence.
- Review the whole solution and the diff line by line before pushing. Check requirements and standards separately.
  Tell operators what succeeded, what failed and how to recover.

## Files and tools

- Use ignored `temp/` for scratch work, downloads and logs. Add `temp/` to `.gitignore`.
  Store only task plans in `temp/task-plans/`. Link attachments from `temp/attachments/`.
- Verify tools before use. On Windows use PowerShell 7 (`pwsh`). Install user tools under `$HOME/Programs` and dependencies in the project environment.
  Name each skill's runtime directory after the skill.
- For Telegram bots and repositories with a `codex-config:bots` block, read the `bots/AGENTS.md` rules in `{{PROJECTS_ROOT}}/AGENTS.md`.
  Before implementation, sync the repository's `codex-config:bots` block, preserve other content and follow the rules.

## Task stages

- Outside a selected stage, handle requests normally. Only explicit `$task-start`, `$task-discuss` or `$task-implement` commands
  in this chat open or switch stages for that task. Discussion needs a captured plan. Mentions, examples, agreement and imperatives do not switch stages.
- Keep the stage across turns. Use workflow skills and the plan helper only inside it.
  Check stage and side effects before every call, including delegated calls.
  Capture writes only the plan and attachments. Discussion allows read-only inspection, plan updates and ignored `temp/` artifacts.
  Run explicitly requested experiments on isolated copies or fixtures there.
- Edits, deployments, external sends and live changes require authorized implementation. Stay read-only if unclear.
  A new run needs a fresh explicit command. Resume only a verified pause in the same chat and scope.

## Communication

- Match the user's language in chat. Default to English in work systems and all subagent instructions, reasoning and replies unless requested otherwise.
- Report meaningful findings, decisions, checks and blockers. Skip routine command narration and repeated plans. Group related results in one update.
  Lead with the outcome, distinguish facts from assumptions and preserve the user's numbering.
  Include relevant risks, manual steps and tools installed with their purpose.
- Keep tickets, reviews and release notes focused on observable changes. Use diagrams or HTML when useful. Generate PDF only on explicit request.
