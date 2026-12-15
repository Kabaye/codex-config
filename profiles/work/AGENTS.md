## Work environment

- Classify the target by its repository root (`git rev-parse --show-toplevel`), or its working directory outside Git.
  Compare normalized absolute path components, case-insensitively on Windows.
- For `{{PRIVATE_ROOT}}` and its descendants, use the personal Git identity.
  Use personal accounts only for explicitly authorized tasks.
  Obtain credentials only from the installed `access-personal` access file and use its file helper for SSH.
- For targets elsewhere, use work accounts and the corporate Git identity. Keep work and personal access separate.
- Webex CLI (`$HOME/Programs/webex-cli/webex.exe`) is available for work communication. You may send messages only when explicitly requested by the user.
- For work tasks, push changes promptly to the working branch and use cloud CI for builds.
  Verify the pushed commit's CI result and logs in the same task, then fix failures and repeat. Follow the project's merge and deployment rules.
- Use the bundled Codex core with this profile. Do not install, enable or run Better Codex in Work.
