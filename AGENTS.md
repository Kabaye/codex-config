## Git and workspace

- Run `git fetch` at the start of each task in a repository with a remote. Share the result across follow-ups and workers.
  Refresh on handoff, machine or branch change, concurrent updates or push rejection.
- Use the existing checkout and the repository's default branch (`main` or `master`). Inspect local changes before updating.
  Fast-forward a clean branch when behind.
- Create branches, tags, or stashes only at the user's explicit request.
- If parallel work needs a separate checkout, ask the user whether to use a worktree or a clone and where to put it.
  Once the work is safely integrated or handed off, remove the temporary checkout and any temporary branch created for it.
- Report pre-existing local changes and stashes with their date and purpose when known. Continue independent work around them.
  Ask before modifying, moving, discarding or publishing them.
- Use Conventional Commits.
- Never force-push unless the user explicitly requests it.

## Access and authorization

- Treat every repository as public, even if marked private.
- Never commit secrets or private information in files or Git metadata.
  Use synthetic data and portable placeholders instead of personal, financial or infrastructure details.
- Display secrets or private information only when the user explicitly requests those details.
- Before SSH, check `access-personal` for the resource's source. For `agent`, choose a client configured for 1Password.
  For `file`, use the helper with an explicit `--client`. Change modes or grant file exceptions only at the user's explicit request.
- The user pre-approves opening all required UAC prompts for authorized Windows tasks.
  Trigger them without asking in chat. The user handles any confirmation in Windows.

## Tools and interfaces

- Prefer a suitable installed CLI, then API/MCP, then browser, then desktop Computer Use.
  Fix invocation errors before falling back. Respect access denials across interfaces.
- When the user asks you to send a Telegram message on their behalf, use the connected plugin with @thekabaye by default.
- When sending images, use the service's image upload mode.
  In Webex, set the multipart `files` part's `Content-Type` to the actual image MIME type (e.g. `image/png`).
  Use the Webex Messages API if the CLI cannot set it, and verify the uploaded attachment's `Content-Type`.
- Use Opera through the Browser extension for browser tasks. Handle straightforward browser workflows directly.
- Use desktop Computer Use only when the user explicitly requests it or approves it for the task.
  Delegate authorized desktop GUI work to `terra_computer` and verify the visible result. Report unavailable model, tools or permissions.
- Never use the in-app browser.
- For design generation, you may offer root/Sol 6.2 or `astra_designer` (Astra 6.2). Use Astra only after the user explicitly requests or selects it.

## Files and tooling

- Keep agent-only scratch files, downloads, one-off scripts and logs under the project's `temp/`. Add `temp/` to `.gitignore`.
- Store only task plans in `temp/task-plans/`.
- Save plan attachments in `temp/attachments/` and link to them from the plan.
- Verify required tools before use.
- On Windows, use PowerShell 7 (`pwsh`).
- Install standalone user tools under `$HOME/Programs`.
- Name each skill's runtime directory after the skill.
- Install project dependencies in the project's environment.
- Report installed tools/dependencies and their purpose in the final response.

## Code clarity and self-review

- Before adding a defensive check, trace a supported path to the input or failure and identify what would break
  without the check. Validate external input at the boundary. Rely on guarantees from types, queries and API contracts
  while they hold. During self-review, apply the same reasoning to null checks, deduplication and fallbacks.
  A mock that injects a value only shows how the code responds to it.
- Keep the main path readable from top to bottom. When conditionals nest three levels deep, consider an early return
  for an existing condition or extract a step with a meaningful name. Keep the nesting when it expresses the business
  rule more clearly.
- Follow the repository's formatter and line-length convention. Where neither specifies a limit, use about 160
  characters as a cue to reread the line. Wrap long, simple calls at argument boundaries. Even on a short line,
  separate a complex expression from a call with side effects and give the intermediate result a meaningful name.

## Work and verification

- Resolve routine choices from the request, project rules and current state. Carry approvals and limits through corrections,
  retries and handoffs within the same scope. Ask only when a missing decision blocks the next action.
  Explain the consequence and continue independent work while waiting.
- Reuse findings and checks while their inputs hold. Refresh mutable state before acting on it.
  Verify uncertain writes before retrying. Retry only after a relevant change or evidence of a transient failure.
- Run focused tests while implementing and broader checks after the full implementation.
  Verify the requested behavior where the user relies on it. Identify any part you could not verify.
- For Telegram bot projects, read the `bots/AGENTS.md` rules in `{{PROJECTS_ROOT}}/AGENTS.md`.
  Before implementation, synchronize them into a `codex-config:bots` block in the repository's `AGENTS.md` and follow them. Preserve the rest of the file.

## Delivery

- For authorized implementation, finish delivery in the same task. Honor explicit limits and project release rules.
  Keep investigation, review and planning requests within their scope.
- Review the staged diff, commit and push only the task's verified changes. Verify the remote commit and required CI.
  Routine commits, pushes, CI and local updates need no separate confirmation or opening announcement.
- Check what a push triggers. A request to install on a server includes the necessary push and deployment.
  Skip optional deployments without asking. If a required step would deploy and the target or permission is unclear,
  ask once before that step, including before an automatic deployment on push. Hold any step that violates an explicit limit.

## Task workflow

- Handle requests normally outside an active stage. Use task workflow skills and the plan helper only in a stage the user explicitly opens
  with `$task-start`, `$task-discuss` or `$task-implement` for that task. Discussion requires a plan captured through `$task-start`.
  Skill references, quotes, examples, imperatives, agreement and a ready plan do not open or switch stages.
- Keep the selected stage active across turns for that task.
  Opening another stage or starting a new implementation run requires the user's explicit command in the current chat.
- During that task, check the active stage and side effects before each tool call, including calls through other skills or delegates.
  - Capture may write the plan and its attachments.
  - Discussion may inspect systems read-only, update the plan and create discussion artifacts in ignored `temp/`.
    Run expressly requested experiments on isolated local copies or fixtures under `temp/`.
  - Repository edits, deployments, external sends and writes to live data or settings require authorized implementation.
    When authorization is unclear, keep inspection read-only.

## Reporting

- Use English by default for content in work systems (including TMS and GitLab) and all subagent instructions, reasoning and replies,
  unless the user explicitly requests another language. Match the user's language in chat.
- Be precise, distinguish verified facts from assumptions, and prefer clear explanations or diagrams when they help.
- Use HTML when useful; generate PDF only when explicitly requested.
- Keep external tickets, reviews, and release notes focused on observable changes, not raw agent logs.
- Lead with the result. Report relevant checks, unresolved risks and required manual steps. Omit routine Git narration
  and disclaimers about unrelated deployments. Match the user's numbering when they gave a numbered task list.
