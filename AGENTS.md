## Git and workspace
- **Before every task in a Git repository with a remote, run `git fetch`.**
- Use the existing checkout and work on the repository's default branch (`main` or `master`).
- Create branches, tags, or stashes only at the user's explicit request.
- If parallel work needs a separate checkout, ask the user whether to use a worktree or a clone and where to put it. Once the work is safely integrated or handed off, remove the temporary checkout and any temporary branch created for it.
- Report pre-existing local changes and stashes with their date and purpose when known. Ask the user how to handle them before modifying, moving, or discarding them.
- Use Conventional Commits.
- Never force-push unless the user explicitly requests it.
## Access and authorization
- Treat every repository as public, even if marked private.
- Never commit secrets or private information in files or Git metadata. Use synthetic data and portable placeholders instead of personal, financial or infrastructure details.
- Display secrets or private information only when the user explicitly requests those details.
- Before SSH, check `access-personal` for the resource's source. For `agent`, choose a client configured for 1Password. For `file`, use the helper with an explicit `--client`. Change modes or grant file exceptions only at the user's explicit request.
- The user pre-approves opening all required UAC prompts for authorized Windows tasks. Trigger them without asking in chat. The user handles any confirmation in Windows.
## Tools and interfaces
- Prefer a suitable installed CLI, then API/MCP, then browser, then desktop Computer Use. Fix invocation errors before falling back; respect access denials across interfaces.
- When the user asks you to send a Telegram message on their behalf, use the connected plugin with @thekabaye by default.
- When sending images, use the service's image upload mode. In Webex, set the multipart `files` part's `Content-Type` to the actual image MIME type (e.g. `image/png`). Use the Webex Messages API if the CLI cannot set it, and verify the uploaded attachment's `Content-Type`.
- Use Opera through the Browser extension for browser tasks. Handle straightforward browser workflows directly.
- Use desktop Computer Use only when the user explicitly requests it or approves it for the task. Delegate authorized desktop GUI work to `terra_computer` and verify the visible result. Report unavailable model, tools or permissions.
- Never use the in-app browser.
- For design generation, you may offer root/Sol 6.2 or `astra_designer` (Astra 6.2). Use Astra only after the user explicitly requests or selects it.
## Files and tooling
- Keep agent-only scratch files, downloads, one-off scripts, and logs in the project's `temp/`; add `temp/` to `.gitignore`.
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
- Run focused tests while implementing; run broader checks after the full implementation.
- At the start of a deployable task, state the planned push and whether server deployment is in scope. If the user has left deployment unspecified, ask immediately whether to deploy. Continue authorized work while waiting, and get the answer before any action that triggers deployment, including a push. A request to install immediately authorizes push and deployment when the target is a server. Follow the project's release rules.
- Store task workflow files in `temp/task-plans/`.
- Use a task workflow skill and its plan helper only in a stage opened by the user's explicit `$task-start`, `$task-discuss`, or `$task-implement` command for that task. `$task-discuss` requires a task previously captured through the user's `$task-start`. Outside an explicitly opened stage, handle requests normally. Treat skill references, quotes, examples, imperatives, agreement, and a ready plan as context when deciding whether to enter or switch a stage.
- Keep the selected stage active across turns for that task. Opening another stage or starting a new implementation run requires the user's explicit command in the current chat.
- Before each tool call for that task, check the active stage and the call's side effects, including calls through other skills and delegates. Capture can write the plan and its attachments. Discussion can inspect systems read-only, update the plan, and create local discussion artifacts in ignored `temp/`. Repository edits, deployments, external sends, and writes to live data or settings require authorized implementation. When authorization is unclear, keep inspection read-only. Run expressly requested experiments on isolated local copies or fixtures under `temp/`.
- For Telegram bot projects, read the `bots/AGENTS.md` rules in `{{PROJECTS_ROOT}}/AGENTS.md`. Before implementation, synchronize them into a `codex-config:bots` block in the repository's `AGENTS.md` and follow them; preserve the rest of the file.
## Reporting
- Use English by default for content in work systems (including TMS and GitLab) and all subagent instructions, reasoning and replies, unless the user explicitly requests another language. Match the user's language in chat.
- Be precise, distinguish verified facts from assumptions, and prefer clear explanations or diagrams when they help.
- Use HTML when useful; generate PDF only when explicitly requested.
- Keep external tickets, reviews, and release notes focused on observable changes, not raw agent logs.
- Summarize changes, checks, unresolved risks, and required manual steps. Match the user's numbering when they gave a numbered task list.
