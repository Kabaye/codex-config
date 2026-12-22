# Codex Config

Manages common instructions, account policy, native agent roles and skills for Work and Private.
[codex-profiles](https://github.com/Kabaye/codex-profiles) manages the root model, delegation settings and environment-specific routing.
The private `codex-skills` repository supplies skill implementations and encrypted access bundles.

## Instruction sources

| Install profile | Global `$CODEX_HOME/AGENTS.md` | Inline account scope |
| --- | --- | --- |
| `work` | `common/AGENTS.md` + `profiles/work/AGENTS.md` | Personal policy under `<projects-root>/private`; work policy elsewhere |
| `private` | `common/AGENTS.md` + `profiles/private/AGENTS.md` | Personal policy |

`manifest.json` lists every profile's instruction sources in concatenation order, their runtime destinations and selected skills. Its global `agent_roles` mapping lists role destinations relative to `$CODEX_HOME/agents/` and their source TOMLs. Current profiles are declared entirely in the manifest; the Python manager reads and applies them. It retains compatibility with older manifests.

For manual installation, open `profiles.private` or `profiles.work` in the manifest, concatenate each `*_fragments` list in order and place the result at the corresponding `instruction_targets` destination. Replace `{{PROJECTS_ROOT}}` with the projects directory and `{{PRIVATE_ROOT}}` with its `private` subdirectory. Keep other content in the destination files. Use the declared begin/end markers around this manager's block if you will later manage it with the script. Source comments are bookkeeping and add no rules.

Both installations carry their complete account policy in the global `AGENTS.md`. Work applies the inline personal-account, Git-identity and SSH access-file rules under `<projects-root>/private`, using normalized path components; it applies the work rules elsewhere. The Work installation's personal policy remains independent of the separate Private installation.

The root [AGENTS.md](AGENTS.md) governs maintenance of this repository only.
Both profiles use the same delegation, browser and language rules from [common/AGENTS.md](common/AGENTS.md). The `codex-profiles` block scopes native
delegation to the appropriate route and defines corporate routing on Work. Sync preserves other managed blocks and user text.

The installer publishes [bots/AGENTS.md](bots/AGENTS.md) to `<projects-root>/AGENTS.md`.
When these rules change, update every repository's existing `codex-config:bots` block in the same task.
The installer itself only writes its configured targets.

`CODEX_PROJECT_STYLE.md` is the retained optional reference for Codex project colors, icons, and workspace ordering. It is consulted when styling projects; installation does not apply it automatically.

## Delivery defaults

The shared instructions cover both profiles. Explicit limits and project release requirements take precedence.
Decisions apply to corrections and retries within the same task and target.

| Request or situation | Expected action |
| --- | --- |
| Investigate, review or propose changes | Return findings within the requested scope. |
| Implement a repository change | Verify, commit, push and check the remote revision and required CI. Skip optional deployment. |
| Update a tool already installed in Private | Apply the relevant local update and check the installed result. |
| Fix a running personal service in Work or Private | Deploy the fix and follow-up corrections to the established target and verify live without separate approval. Preserve explicit limits. |
| A push would deploy to an unclear target or needs permission | Complete independent work and ask once about that deployment before pushing. |
| The user explicitly rules out deployment | Hold any push that would deploy and report the constraint. |
| Deploy an authorized Telegram bot update | Verify the release without asking about an announcement by default. |

For changes visible to users of a shared component, prepare an announcement only on explicit request.
Agree on the final Russian text before deployment unless the user waives that review. Sending always requires explicit authorization
and a verified release. Retain suppression for covered follow-up fixes.

Corporate builds run in cloud CI. The Work profile keeps branch selection, build restrictions and final pipeline verification in its Work delivery section.

## Global agent roles

Both profiles use the four files declared by `agent_roles`. Their model, effort and instructions live in `agents/*.toml`.
All four disable nested delegation.

| Role | Assignment |
| --- | --- |
| `sol_worker` | Implementation, debugging and complex tasks |
| `luna_worker` | Mechanical edits, exploration and routine checks |
| `terra_computer` | Authorized desktop interaction |
| `astra_designer` | Design generation only when explicitly selected |

`sync-roles` updates `$CODEX_HOME/agents/codex-config/` and its hashes in `$CODEX_HOME/codex-config/roles-state.json`.
It needs no skills checkout or passphrase. Full install and remove use the same ownership checks and rollback.
For a manual install, copy the declared TOMLs to their mapped destinations as UTF-8 with LF line endings.

When upgrading, run `./manage.ps1 sync-roles` before updating [codex-profiles](https://github.com/Kabaye/codex-profiles).
The manager publishes each new role before removing a verified old copy. Sol and Luna under `agents/codex-profiles/`
require the original ownership record and matching file hashes. Older flat copies require identical contents or verified ownership.
The profile installer then retires its obsolete role record. Both managers coordinate through `$CODEX_HOME/.agent-roles.lock`.

Resolve edited roles and ownership conflicts at the source. `--force` cannot override role checks. `capture` excludes roles.

## Skill installation and access

`manifest.json` selects global and project-scoped skills per profile. Global skills go to `~/.agents/skills/<name>`; project-scoped skills go to `<project-root>/.agents/skills/<name>`. Skill sources are in the sibling private `codex-skills/skills/<name>` checkout. `profiles/<profile>/` overlays inside a skill source customize only the selected installation.

Work uses the Codex core bundled with the app. Better Codex is available only in the Private skill set, with custom core selection handled separately from profile installation.

The `access-personal` skill has shared scripts with profile-dependent access rules. Work uses saved SSH credentials. Private supports an SSH client configured for 1Password (`agent`) and the file helper (`file`). The file helper requires an explicit `--client` and accepts custom client arguments after `--`. A user-authorized file exception is scoped to one chat/resource for 60 minutes. Host keys must be preverified. SSH config, endpoints, keys, credentials and runtime mode state **never belong in Git**. Encrypted `access.yml.age` sources are decrypted only on an authorized machine; `capture` does not re-encrypt them unless explicitly requested.

## Install and update

Requires **PowerShell 7**, **Python 3.11+**, Git, and the private `codex-skills` checkout alongside this repository (or an explicit `CODEX_SKILLS_REPO`). `manage.ps1` provisions its pinned Python dependency only when necessary.

```powershell
./manage.ps1 install -Profile work -DryRun
./manage.ps1 install -Profile work
./manage.ps1 status

# Refresh sources and reinstall, with clean Git checkouts
./manage.ps1 update -Profile work

# Refresh only managed instructions, preserving skills/auth/model/roles
./manage.ps1 sync-instructions -Profile work

# Refresh only global agent roles, without private skills or passphrase access
./manage.ps1 sync-roles -DryRun
./manage.ps1 sync-roles

# Capture local managed edits back to their source files
./manage.ps1 capture -DryRun
./manage.ps1 capture

# Remove only manager-owned content
./manage.ps1 remove -DryRun
./manage.ps1 remove
```

Use `-Profile private` for the personal installation. `install` and `update` ask which project directory should receive the selected profile's project skills. Enter accepts the displayed previous destination when one exists. Pass `--project-root <path>` to select the destination from a script or skip the prompt. `--projects-root` is separate and defaults to `$HOME/Projects`.

Selecting a different project installs the skill set there and removes the previous managed copies after checking their recorded hashes. Resolve existing same-name skills in the destination and local edits in the old locations before moving. Other project skills stay in place. `status`, `capture`, and `remove` use the recorded destination. `update` only fast-forwards clean repositories.

Installation updates `codex-config`-owned blocks, selected skills and declared agent roles. Instruction sync updates only instruction blocks and their hashes; it does not inspect or modify installed roles, model configuration or skills. Unrelated user content and `codex-profiles` markers remain intact. Edited owned blocks are refused unless explicitly reconciled (`capture` or reviewed `--force`). Manager transactions have rollback and state under `$CODEX_HOME/codex-config/`; do not manually delete this installed state.

## Verification

```powershell
./manage.ps1 validate -BaseOnly
./manage.ps1 validate
.venv/Scripts/python.exe -m unittest discover -s tests -v
```

The full validation and tests need access to the private skills checkout. Do not commit secrets, `access.yml`, machine-specific settings, real endpoints or private operational data. Never force-push automatically.
