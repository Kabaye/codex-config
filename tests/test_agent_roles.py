"""Global role ownership and the profiles-to-config handoff in isolated homes."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "manage.py"
SPEC = importlib.util.spec_from_file_location("codex_config_manage_roles", SCRIPT)
assert SPEC and SPEC.loader
manage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manage)


class AgentRoleTests(unittest.TestCase):
    def setUp(self):
        output = mock.patch("builtins.print")
        output.start()
        self.addCleanup(output.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo, self.home = root / "repo", root / "home"
        self.repo.mkdir()
        (self.repo / "skills").mkdir()
        (self.repo / "bots").mkdir()
        (self.repo / "agents").mkdir()
        (self.repo / "AGENTS.md").write_text("Shared policy fixture.\n", encoding="utf-8")
        (self.repo / "bots" / "AGENTS.md").write_text("Project policy fixture.\n", encoding="utf-8")
        for profile in ("work", "private"):
            (self.repo / profile).mkdir()
            (self.repo / profile / "AGENTS.md").write_text(f"{profile} policy fixture.\n", encoding="utf-8")
        self.role_name = "codex-config/fixture-gui.toml"
        self.source = self.repo / "agents" / "fixture-source.toml"
        self.source.write_text(self.definition(), encoding="utf-8")
        self.manifest = {
            "schema_version": 1,
            "agent_roles": {self.role_name: "agents/fixture-source.toml"},
            "markers": {
                "global_begin": "<!-- codex-config:begin -->", "global_end": "<!-- codex-config:end -->",
                "projects_begin": "<!-- codex-config:projects:begin -->", "projects_end": "<!-- codex-config:projects:end -->",
            },
            "profiles": {profile: {
                "global_fragments": ["AGENTS.md", f"{profile}/AGENTS.md"],
                "projects_fragments": ["bots/AGENTS.md"], "work_fragments": [], "private_fragments": [],
                "skills": [], "project_skills": [],
            } for profile in ("work", "private")},
        }
        self.write_manifest()
        self.args = argparse.Namespace(
            repo=self.repo, home=self.home, projects_root=root / "projects", skills_root=root / "skills",
            project_root=root / "project", profile="private", dry_run=False, force=False,
        )

    def definition(self, model="fixture-model"):
        return ('name = "fixture_gui"\ndescription = "Fixture role"\n'
                f'model = "{model}"\nmodel_reasoning_effort = "high"\n'
                'developer_instructions = "Bounded fixture task"\n[agents]\nenabled = false\n')

    def write_manifest(self):
        (self.repo / "manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def snapshot(self):
        return {path.relative_to(self.home).as_posix(): path.read_bytes()
                for path in self.home.rglob("*") if path.is_file()}

    def role_path(self):
        return self.home / "agents" / self.role_name

    def expected_role_bytes(self):
        return self.source.read_bytes().replace(b"\r\n", b"\n")

    def legacy_role_path(self):
        return self.home / "agents" / Path(self.role_name).name

    def state(self):
        return json.loads(manage.role_state_path(self.home).read_text(encoding="utf-8"))

    def seed_legacy(self, raw=None):
        raw = self.definition("older-fixture-model").encode() if raw is None else raw
        self.legacy_role_path().parent.mkdir(parents=True, exist_ok=True)
        self.legacy_role_path().write_bytes(raw)
        path = self.home / "profiles" / "roles-state.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"version": 2, "profile": "private", "mode": "team",
                                   "owned": {self.legacy_role_path().name: manage.sha256_bytes(raw)}}), encoding="utf-8")
        return path

    def declare_worker(self, worker):
        name = f"{worker}-worker.toml"
        source = self.repo / "agents" / name
        source.write_text(self.definition().replace("fixture_gui", f"{worker}_worker"), encoding="utf-8")
        self.manifest["agent_roles"][f"codex-config/{name}"] = f"agents/{name}"
        self.write_manifest()
        return self.home / "agents" / "codex-config" / name

    def seed_profile_workers(self, *workers):
        owned = {}
        old_roles = {}
        for worker in workers:
            target = self.declare_worker(worker)
            old = self.home / "agents" / "codex-profiles" / target.name
            old.parent.mkdir(parents=True, exist_ok=True)
            raw = self.definition("older-fixture-model").replace("fixture_gui", f"{worker}_worker").encode()
            old.write_bytes(raw)
            owned[f"codex-profiles/{old.name}"] = manage.sha256_bytes(raw)
            old_roles[target] = old
        state = self.home / "profiles" / "roles-state.json"
        manage.write_json(state, {"version": 3, "profile": "private", "mode": "team", "owned": owned})
        return state, old_roles

    def test_published_roles_and_delegation_rules_are_shared(self):
        root = SCRIPT.parents[1]
        manifest = manage.load_manifest(root, base_only=True)
        desired = manage.desired_agent_roles(root, manifest)
        self.assertEqual(set(desired), {
            "codex-config/sol-worker.toml", "codex-config/luna-worker.toml",
            "codex-config/terra-computer.toml", "codex-config/astra-designer.toml",
        })
        rules = (root / "common/AGENTS.md").read_text(encoding="utf-8")
        for profile in ("work", "private"):
            self.assertEqual(manifest["profiles"][profile]["global_fragments"], ["common/AGENTS.md", f"profiles/{profile}/AGENTS.md"])
        for name, raw in desired.items():
            role = tomllib.loads(raw.decode("utf-8"))
            self.assertEqual(role["name"], Path(name).stem.replace("-", "_"))
            self.assertIs(role["agents"]["enabled"], False)
            self.assertIn(role["name"], rules)
        native = rules.split("### Native Codex only", 1)[1].split("\n## ", 1)[0]
        self.assertIn("at most three concurrent native subagents per session", native)
        self.assertIn("Exclude root and external CLI jobs", native)
        self.assertNotIn("three delegated jobs total", rules)
        for rule in ("Prefer one active worker", "fork_turns",
                     "Use the user-selected root model and effort", "Independent review only"):
            self.assertEqual(rules.count(rule), 1)
        self.assertNotIn("work-quotas.json", rules)
        self.assertNotIn("## Team mode", rules)

    def test_roles_must_disable_nested_delegation(self):
        self.source.write_text(self.definition().replace("enabled = false", "enabled = true"), encoding="utf-8")
        with self.assertRaisesRegex(manage.ConfigError, "Nested delegation"):
            manage.sync_roles_command(self.args)
        self.assertEqual(self.snapshot(), {})

    def test_sync_roles_installs_source_data_and_independent_ownership_without_skills_or_secrets(self):
        (self.repo / "skills").rmdir()
        with mock.patch.object(manage, "ensure_skills_checkout", side_effect=AssertionError("no skill checkout")), \
                mock.patch.object(manage, "skills_repository_root", side_effect=AssertionError("no skill source")), \
                mock.patch.object(manage, "PassphraseSession", side_effect=AssertionError("no decryption")):
            manage.sync_roles_command(self.args)
            manage.sync_roles_command(self.args)
        raw = self.role_path().read_bytes()
        self.assertEqual(raw, self.expected_role_bytes())
        self.assertEqual(self.state(), {"version": 1, "owned": {self.role_name: manage.sha256_bytes(raw)}})
        self.assertEqual(set(self.snapshot()), {f"agents/{self.role_name}", "codex-config/roles-state.json"})
        self.assertFalse((self.home / ".agent-roles.lock").exists())
        with mock.patch("builtins.print") as output:
            manage.status_command(self.args)
        self.assertTrue(json.loads(output.call_args.args[0])["healthy"])
        self.source.write_text(self.definition("updated-fixture-model"), encoding="utf-8")
        manage.sync_roles_command(self.args)
        self.assertIn(b'updated-fixture-model', self.role_path().read_bytes())

    def test_sync_multiple_specialists_preserves_root_and_foreign_roles(self):
        second_name = "codex-config/fixture-designer.toml"
        second_source = self.repo / "agents" / "fixture-designer.toml"
        second_source.write_text(self.definition().replace("fixture_gui", "fixture_designer"), encoding="utf-8")
        self.manifest["agent_roles"][second_name] = "agents/fixture-designer.toml"
        self.write_manifest()
        self.home.mkdir()
        config = self.home / "config.toml"
        config.write_text('model = "fixture-selected-root"\n', encoding="utf-8")
        foreign = self.home / "agents" / "codex-profiles" / "fixture-worker.toml"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("foreign worker fixture\n", encoding="utf-8")
        before = {path: path.read_bytes() for path in (config, foreign)}
        manage.sync_roles_command(self.args)
        expected = {
            self.role_name: manage.sha256_bytes(self.expected_role_bytes()),
            second_name: manage.sha256_bytes(second_source.read_bytes().replace(b"\r\n", b"\n")),
        }
        self.assertEqual(self.state()["owned"], expected)
        for name, digest in expected.items():
            self.assertEqual(manage.sha256_bytes((self.home / "agents" / name).read_bytes()), digest)
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_full_install_both_profiles_and_remove_manage_roles_preserving_other_owners(self):
        self.role_path().parent.mkdir(parents=True)
        other = self.home / "agents" / "codex-profiles" / "native-worker.toml"
        other.parent.mkdir()
        other.write_text("native fixture\n", encoding="utf-8")
        for profile in ("work", "private"):
            self.args.profile = profile
            manage.install_command(self.args)
            self.assertEqual(self.role_path().read_bytes(), self.expected_role_bytes())
            with mock.patch("builtins.print") as output:
                manage.status_command(self.args)
            report = json.loads(output.call_args.args[0])
            self.assertEqual(report["agent_roles"], {self.role_name: True})
            self.assertTrue(report["healthy"])
        manage.remove_command(self.args)
        self.assertFalse(self.role_path().exists())
        self.assertFalse(manage.role_state_path(self.home).exists())
        self.assertEqual(other.read_text(encoding="utf-8"), "native fixture\n")

    def test_role_only_remove_uses_ownership_and_preserves_unrelated_files(self):
        manage.sync_roles_command(self.args)
        (self.home / "config.toml").write_text("config fixture\n", encoding="utf-8")
        manage.remove_command(self.args)
        self.assertFalse(self.role_path().exists())
        self.assertFalse(manage.role_state_path(self.home).exists())
        self.assertEqual((self.home / "config.toml").read_text(), "config fixture\n")

    def test_retired_manifest_role_is_removed_and_old_manifests_default_to_no_roles(self):
        manage.sync_roles_command(self.args)
        self.manifest.pop("agent_roles")
        self.write_manifest()
        self.assertEqual(manage.load_manifest(self.repo, base_only=True)["agent_roles"], {})
        manage.sync_roles_command(self.args)
        self.assertFalse(self.role_path().exists())
        self.assertFalse(manage.role_state_path(self.home).exists())

    def test_sync_roles_cli_never_loads_private_sources_or_decrypts(self):
        arguments = ["manage.py", "sync-roles", "--repo", str(self.repo), "--home", str(self.home),
                     "--projects-root", str(self.args.projects_root), "--project-root", str(self.args.project_root),
                     "--skills-root", str(self.args.skills_root)]
        with mock.patch.object(manage.sys, "argv", arguments), \
                mock.patch.object(manage, "skills_repository_root", side_effect=AssertionError("no private sources")), \
                mock.patch.object(manage, "PassphraseSession", side_effect=AssertionError("no decryption")):
            self.assertEqual(manage.main(), 0)
        self.assertEqual(self.role_path().read_bytes(), self.expected_role_bytes())
        self.assertFalse((self.home / "AGENTS.md").exists())
        self.assertFalse(manage.state_path(self.home).exists())

    @unittest.skipUnless(shutil.which("pwsh"), "PowerShell 7 wrapper check")
    def test_powershell_wrapper_forwards_role_only_dry_run(self):
        result = subprocess.run([
            "pwsh", "-NoProfile", "-File", str(SCRIPT.parents[1] / "manage.ps1"), "sync-roles",
            "--repo", str(self.repo), "--home", str(self.home), "--dry-run",
        ], capture_output=True, text=True, check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report["action"], "sync-roles")
        self.assertFalse(report["skills_touched"])
        self.assertFalse(self.home.exists())

    def test_identical_canonical_file_is_adopted_and_written_with_lf(self):
        self.role_path().parent.mkdir(parents=True)
        self.role_path().write_bytes(self.expected_role_bytes().replace(b"\n", b"\r\n"))
        manage.sync_roles_command(self.args)
        raw = self.role_path().read_bytes()
        self.assertNotIn(b"\r", raw)
        self.assertEqual(self.state()["owned"][self.role_name], manage.sha256_bytes(raw))

    def test_exact_legacy_profiles_hash_authorizes_handoff_without_changing_profiles_state(self):
        legacy = self.seed_legacy()
        before = legacy.read_bytes()
        manage.sync_roles_command(self.args)
        self.assertEqual(self.role_path().read_bytes(), self.expected_role_bytes())
        self.assertFalse(self.legacy_role_path().exists())
        self.assertEqual(legacy.read_bytes(), before)
        self.assertEqual(self.state()["owned"][self.role_name], manage.sha256_file(self.role_path()))

    def test_canonical_flat_copy_moves_to_namespace_before_old_file_is_removed(self):
        self.legacy_role_path().parent.mkdir(parents=True)
        self.legacy_role_path().write_bytes(self.expected_role_bytes().replace(b"\n", b"\r\n"))
        real_write = manage.atomic_write_bytes

        def check_publication_order(path, raw):
            if path == self.role_path():
                self.assertTrue(self.legacy_role_path().exists())
            real_write(path, raw)

        with mock.patch.object(manage, "atomic_write_bytes", side_effect=check_publication_order):
            manage.sync_roles_command(self.args)
        self.assertFalse(self.legacy_role_path().exists())
        self.assertEqual(self.role_path().read_bytes(), self.expected_role_bytes())
        self.assertEqual(set(self.state()["owned"]), {self.role_name})

    def test_old_config_flat_ownership_migrates_to_nested_owner_state(self):
        old = self.definition("older-config-model").encode()
        self.legacy_role_path().parent.mkdir(parents=True)
        self.legacy_role_path().write_bytes(old)
        manage.write_json(manage.role_state_path(self.home), {
            "version": 1, "owned": {self.legacy_role_path().name: manage.sha256_bytes(old)},
        })
        manage.sync_roles_command(self.args)
        self.assertFalse(self.legacy_role_path().exists())
        self.assertEqual(self.role_path().read_bytes(), self.expected_role_bytes())
        self.assertEqual(set(self.state()["owned"]), {self.role_name})

    def test_namespace_migration_failure_restores_flat_role_and_state(self):
        legacy = self.seed_legacy()
        before = self.snapshot()
        real_write = manage.atomic_write_bytes
        failed = False

        def fail_state_once(path, raw):
            nonlocal failed
            if path == manage.role_state_path(self.home) and not failed:
                failed = True
                raise OSError("simulated namespace publication failure")
            real_write(path, raw)

        with mock.patch.object(manage, "atomic_write_bytes", side_effect=fail_state_once):
            with self.assertRaisesRegex(OSError, "namespace publication failure"):
                manage.sync_roles_command(self.args)
        self.assertFalse(self.role_path().exists())
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(legacy.exists())

    def test_normal_role_sync_ignores_profiles_namespace_and_state(self):
        manage.sync_roles_command(self.args)
        foreign = self.home / "agents" / "codex-profiles" / "native-fixture.toml"
        foreign.parent.mkdir()
        foreign.write_text("foreign role fixture\n", encoding="utf-8")
        foreign_state = self.home / "profiles" / "roles-state.json"
        foreign_state.parent.mkdir()
        foreign_state.write_text("foreign state fixture\n", encoding="utf-8")
        self.source.write_text(self.definition("updated-fixture-model"), encoding="utf-8")
        manage.sync_roles_command(self.args)
        self.assertEqual(foreign.read_text(), "foreign role fixture\n")
        self.assertEqual(foreign_state.read_text(), "foreign state fixture\n")

    def test_namespaced_workers_transfer_only_declared_owned_roles_and_are_idempotent(self):
        state, old_roles = self.seed_profile_workers("luna", "sol")
        foreign = self.home / "agents" / "codex-profiles" / "custom.toml"
        foreign.write_bytes(b"foreign role fixture\n")
        legacy_state = state.read_bytes()
        before = self.snapshot()
        self.args.dry_run = True
        manage.sync_roles_command(self.args)
        self.assertEqual(self.snapshot(), before)
        self.args.dry_run = False
        real_write = manage.atomic_write_bytes

        def verify_publication_order(path, raw):
            if path in old_roles:
                self.assertTrue(old_roles[path].exists())
            real_write(path, raw)

        with mock.patch.object(manage, "atomic_write_bytes", side_effect=verify_publication_order):
            manage.sync_roles_command(self.args)
        for target, old in old_roles.items():
            self.assertFalse(old.exists())
            expected = (self.repo / "agents" / target.name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(target.read_bytes(), expected)
            self.assertEqual(self.state()["owned"][f"codex-config/{target.name}"], manage.sha256_file(target))
        self.assertEqual(state.read_bytes(), legacy_state)
        self.assertEqual(foreign.read_bytes(), b"foreign role fixture\n")
        after = self.snapshot()
        manage.sync_roles_command(self.args)
        self.assertEqual(self.snapshot(), after)
        manage.remove_command(self.args)
        self.assertEqual(state.read_bytes(), legacy_state)
        self.assertTrue(foreign.exists())

    def test_profile_namespace_protection_applies_only_to_two_exact_worker_names(self):
        state, old = self.seed_profile_workers("luna", "sol", "other")
        del self.manifest["agent_roles"]["codex-config/luna-worker.toml"]
        self.write_manifest()
        manage.sync_roles_command(self.args)
        remaining = {path.name for path in old.values() if path.exists()}
        self.assertEqual(remaining, {"luna-worker.toml", "other-worker.toml"})
        self.assertTrue(state.exists())

    def test_namespaced_worker_requires_version_three_prefixed_ownership_and_exact_hash(self):
        state, old_roles = self.seed_profile_workers("sol")
        target, old = next(iter(old_roles.items()))
        # Even a byte-identical unowned copy in another manager's directory is protected.
        raw = (self.repo / "agents" / target.name).read_bytes()
        old.write_bytes(raw)
        prefixed = f"codex-profiles/{old.name}"
        digest = manage.sha256_bytes(raw)
        original_state = {"version": 3, "profile": "private", "mode": "team"}
        self.args.force = True
        for invalid_state in (None, {**original_state, "owned": {}},
                              {**original_state, "owned": {prefixed: "0" * 64}},
                              {**original_state, "version": 2, "owned": {prefixed: digest}},
                              {**original_state, "owned": {old.name: digest}}):
            with self.subTest(state=invalid_state):
                state.unlink(missing_ok=True)
                if invalid_state is not None:
                    manage.write_json(state, invalid_state)
                before = self.snapshot()
                with self.assertRaisesRegex(manage.ConfigError, "Unowned or modified profiles agent role collision"):
                    manage.sync_roles_command(self.args)
                self.assertEqual(self.snapshot(), before)

    def test_namespaced_worker_preflight_rechecks_ownership_and_legacy_absence(self):
        state, old_roles = self.seed_profile_workers("luna")
        target, old = next(iter(old_roles.items()))
        manifest = manage.load_manifest(self.repo, base_only=True)
        with manage.AgentRolesLock(self.home):
            plan = manage.plan_agent_roles(self.repo, manifest, self.home)
            state.write_bytes(state.read_bytes() + b"\n")
            with self.assertRaisesRegex(manage.ConfigError, "changed during preflight"):
                manage.apply_agent_role_plan(plan, self.home)
            raw = old.read_bytes()
            old.unlink()
            plan = manage.plan_agent_roles(self.repo, manifest, self.home)
            old.write_bytes(raw)
            with self.assertRaisesRegex(manage.ConfigError, "changed during preflight"):
                manage.apply_agent_role_plan(plan, self.home)
        self.assertFalse(target.exists())

    def test_namespaced_worker_role_sync_rolls_back_after_old_role_removed(self):
        _, old_roles = self.seed_profile_workers("luna", "sol")
        before = self.snapshot()
        real_write = manage.atomic_write_bytes

        def fail_role_state(path, raw):
            if path == manage.role_state_path(self.home):
                for target, old in old_roles.items():
                    self.assertTrue(target.exists())
                    self.assertFalse(old.exists())
                raise OSError("simulated role state write failure")
            real_write(path, raw)

        with mock.patch.object(manage, "atomic_write_bytes", side_effect=fail_role_state):
            with self.assertRaisesRegex(OSError, "role state write failure"):
                manage.sync_roles_command(self.args)
        self.assertEqual(self.snapshot(), before)

    def test_namespaced_worker_migration_participates_in_full_install_rollback(self):
        state, old_roles = self.seed_profile_workers("sol")
        before = self.snapshot()
        target, old = next(iter(old_roles.items()))
        real_write = manage.write_json

        def fail_main_state(path, value):
            if path == manage.state_path(self.home):
                self.assertFalse(old.exists())
                self.assertTrue(target.exists())
                raise OSError("simulated full state write failure")
            real_write(path, value)

        with mock.patch.object(manage, "write_json", side_effect=fail_main_state):
            with self.assertRaisesRegex(OSError, "full state write failure"):
                manage.install_command(self.args)
        self.assertEqual(self.snapshot(), before)
        manage.install_command(self.args)
        self.assertFalse(old.exists())
        self.assertTrue(target.exists())
        self.assertEqual(state.read_bytes(), before["profiles/roles-state.json"])

    def test_interrupted_worker_handoff_recovers_from_journal_with_profiles_state_untouched(self):
        state, old_roles = self.seed_profile_workers("luna", "sol")
        before = self.snapshot()
        manifest = manage.load_manifest(self.repo, base_only=True)
        manager_root = self.home / "codex-config"
        transaction = manager_root / "txn-sync-roles-worker-fixture"
        transaction.mkdir(parents=True)
        with manage.AgentRolesLock(self.home):
            plan = manage.plan_agent_roles(self.repo, manifest, self.home)
            backups = manage.backup_agent_roles(plan, transaction, self.home)
            manage.write_json(transaction / "journal.json", {
                "schema_version": 1, "phase": "prepared", "operation": "sync-roles",
                "repo_root": str(self.repo), "home": str(self.home),
                "projects_root": str(self.args.projects_root), "project_root": str(self.args.project_root),
                "skills": {}, "project_skills": {}, **backups,
            })
            manage.apply_agent_role_plan(plan, self.home)
        self.assertTrue(all(not old.exists() for old in old_roles.values()))
        manage.recover_transactions(manager_root, self.home, self.args.projects_root, self.repo, self.args.project_root)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(state.read_bytes(), before["profiles/roles-state.json"])

    def test_worker_handoff_cannot_restore_an_unverified_or_foreign_profile_file(self):
        state, old_roles = self.seed_profile_workers("sol")
        target, old = next(iter(old_roles.items()))
        manifest = manage.load_manifest(self.repo, base_only=True)
        transaction = self.home / "codex-config" / "txn-sync-roles-worker-fixture"
        with manage.AgentRolesLock(self.home):
            plan = manage.plan_agent_roles(self.repo, manifest, self.home)
            backups = manage.backup_agent_roles(plan, transaction, self.home)
            manage.apply_agent_role_plan(plan, self.home)
            malicious = {**backups, "role_files": {**backups["role_files"], "codex-profiles/foreign.toml": False}}
            with self.assertRaisesRegex(manage.ConfigError, "belongs to another manager"):
                manage.restore_agent_roles(malicious, transaction, self.home)
            state.unlink()
            with self.assertRaisesRegex(manage.ConfigError, "Cannot verify interrupted profiles role handoff"):
                manage.restore_agent_roles(backups, transaction, self.home)
        self.assertTrue(target.exists())
        self.assertFalse(old.exists())

    def test_status_flags_a_remaining_profile_copy(self):
        target = self.declare_worker("sol")
        manage.sync_roles_command(self.args)
        self.assertTrue(target.exists())
        old = self.home / "agents" / "codex-profiles" / target.name
        old.parent.mkdir()
        old.write_bytes(b"foreign fixture copy")
        with mock.patch("builtins.print") as output:
            with self.assertRaises(SystemExit) as failure:
                manage.status_command(self.args)
        self.assertEqual(failure.exception.code, 1)
        report = json.loads(output.call_args.args[0])
        self.assertFalse(report["agent_roles"][f"codex-config/{target.name}"])
        self.assertFalse(report["healthy"])

    def test_unowned_and_modified_legacy_files_are_refused_without_writes(self):
        legacy = self.seed_legacy()
        self.legacy_role_path().write_bytes(self.legacy_role_path().read_bytes() + b"# user edit\n")
        before = self.snapshot()
        with self.assertRaisesRegex(manage.ConfigError, "Unowned legacy flat agent role collision"):
            manage.sync_roles_command(self.args)
        self.assertEqual(self.snapshot(), before)
        legacy.unlink()
        before = self.snapshot()
        with self.assertRaisesRegex(manage.ConfigError, "Unowned legacy flat agent role collision"):
            manage.sync_roles_command(self.args)
        self.assertEqual(self.snapshot(), before)

    def test_modified_config_owned_role_refuses_sync_install_and_remove_even_with_force(self):
        manage.install_command(self.args)
        self.role_path().write_bytes(self.role_path().read_bytes() + b"# user edit\n")
        before = self.snapshot()
        self.args.force = True
        for command in (manage.sync_roles_command, manage.install_command, manage.remove_command):
            with self.subTest(command=command.__name__), self.assertRaisesRegex(manage.ConfigError, "role changed or missing"):
                command(self.args)
            self.assertEqual(self.snapshot(), before)

    def test_legacy_adoption_proof_is_rechecked_before_publication(self):
        legacy = self.seed_legacy()
        manifest = manage.load_manifest(self.repo, base_only=True)
        with manage.AgentRolesLock(self.home):
            plan = manage.plan_agent_roles(self.repo, manifest, self.home)
            legacy.write_text(legacy.read_text() + "\n", encoding="utf-8")
            with self.assertRaisesRegex(manage.ConfigError, "changed during preflight"):
                manage.apply_agent_role_plan(plan, self.home)
        self.assertFalse(manage.role_state_path(self.home).exists())

    def test_role_sync_write_failure_restores_role_and_ownership_state(self):
        manage.sync_roles_command(self.args)
        before = self.snapshot()
        self.source.write_text(self.definition("updated-fixture-model"), encoding="utf-8")
        real_write = manage.atomic_write_bytes
        failed = False

        def fail_state_once(path, raw):
            nonlocal failed
            if path == manage.role_state_path(self.home) and not failed:
                failed = True
                raise OSError("simulated role state write failure")
            real_write(path, raw)

        with mock.patch.object(manage, "atomic_write_bytes", side_effect=fail_state_once):
            with self.assertRaisesRegex(OSError, "role state write failure"):
                manage.sync_roles_command(self.args)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(list((self.home / "codex-config").glob("txn-*")))
        self.assertFalse((self.home / ".agent-roles.lock").exists())

    def test_full_install_failure_after_role_write_restores_all_managed_files(self):
        manage.install_command(self.args)
        before = self.snapshot()
        self.source.write_text(self.definition("updated-fixture-model"), encoding="utf-8")
        self.args.profile = "work"
        real_write = manage.write_json

        def fail_main_state(path, value):
            if path == manage.state_path(self.home):
                raise OSError("simulated full state write failure")
            real_write(path, value)

        with mock.patch.object(manage, "write_json", side_effect=fail_main_state):
            with self.assertRaisesRegex(OSError, "full state write failure"):
                manage.install_command(self.args)
        self.assertEqual(self.snapshot(), before)

    def test_full_remove_failure_restores_role_and_base_ownership(self):
        manage.install_command(self.args)
        before = self.snapshot()
        with mock.patch.object(manage, "mark_transaction_committed", side_effect=OSError("simulated commit failure")):
            with self.assertRaisesRegex(OSError, "commit failure"):
                manage.remove_command(self.args)
        self.assertEqual(self.snapshot(), before)

    def test_interrupted_role_transaction_recovers_under_shared_lock(self):
        manage.sync_roles_command(self.args)
        before = self.snapshot()
        self.source.write_text(self.definition("updated-fixture-model"), encoding="utf-8")
        manifest = manage.load_manifest(self.repo, base_only=True)
        manager_root = self.home / "codex-config"
        transaction = manager_root / "txn-sync-roles-fixture"
        transaction.mkdir()
        with manage.AgentRolesLock(self.home):
            plan = manage.plan_agent_roles(self.repo, manifest, self.home)
            backups = manage.backup_agent_roles(plan, transaction, self.home)
            manage.write_json(transaction / "journal.json", {
                "schema_version": 1, "phase": "prepared", "operation": "sync-roles",
                "repo_root": str(self.repo), "home": str(self.home),
                "projects_root": str(self.args.projects_root), "project_root": str(self.args.project_root),
                "skills": {}, "project_skills": {}, **backups,
            })
            manage.apply_agent_role_plan(plan, self.home)
        manage.recover_transactions(manager_root, self.home, self.args.projects_root, self.repo, self.args.project_root)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.home / ".agent-roles.lock").exists())

    def test_instruction_sync_does_not_check_or_modify_owned_roles(self):
        manage.install_command(self.args)
        self.role_path().write_text("user-edited role fixture\n", encoding="utf-8")
        (self.home / "config.toml").write_text("selected model fixture\n", encoding="utf-8")
        before = self.snapshot()
        (self.repo / "AGENTS.md").write_text("Updated shared policy fixture.\n", encoding="utf-8")
        with mock.patch.object(manage, "PassphraseSession", side_effect=AssertionError("no decryption")):
            manage.sync_instructions_command(self.args)
        after = self.snapshot()
        for name, raw in before.items():
            if name not in {"AGENTS.md", "codex-config/state.json"}:
                self.assertEqual(after[name], raw)

    def test_shared_role_lock_refuses_mutation_and_dry_run_is_read_only(self):
        dry = argparse.Namespace(**{**vars(self.args), "dry_run": True})
        manage.sync_roles_command(dry)
        self.assertFalse(self.home.exists())
        self.home.mkdir()
        (self.home / ".agent-roles.lock").mkdir()
        for args in (self.args, dry):
            with self.assertRaisesRegex(manage.ConfigError, "Another agent role operation"):
                manage.sync_roles_command(args)
        self.assertEqual(self.snapshot(), {})

    def test_manifest_rejects_unsafe_role_destinations_and_sources(self):
        for mapping in ({"../escape.toml": "agents/fixture-source.toml"},
                        {"CON.toml": "agents/fixture-source.toml"},
                        {"codex-profiles/foreign.toml": "agents/fixture-source.toml"},
                        {"codex-config/../escape.toml": "agents/fixture-source.toml"},
                        {"codex-config\\escape.toml": "agents/fixture-source.toml"},
                        {self.role_name: "../outside.toml"}):
            with self.subTest(mapping=mapping):
                self.manifest["agent_roles"] = mapping
                self.write_manifest()
                with self.assertRaises(manage.ConfigError):
                    manage.load_manifest(self.repo, base_only=True)

    @unittest.skipUnless(os.name == "nt", "Windows junction test")
    def test_linked_role_directory_is_refused_without_touching_target(self):
        import _winapi
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / self.role_name).parent.mkdir(parents=True)
        (outside / self.role_name).write_text("outside fixture\n", encoding="utf-8")
        self.home.mkdir()
        _winapi.CreateJunction(str(outside), str(self.home / "agents"))
        with self.assertRaisesRegex(manage.ConfigError, "Symlinked or junction|escapes its allowed root"):
            manage.sync_roles_command(self.args)
        self.assertEqual((outside / self.role_name).read_text(), "outside fixture\n")

    @unittest.skipUnless(os.name == "nt", "Windows junction test")
    def test_linked_legacy_profile_namespace_is_refused_without_touching_target(self):
        import _winapi
        target = self.declare_worker("sol")
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        old = outside / target.name
        raw = b"outside worker fixture\n"
        old.write_bytes(raw)
        agents = self.home / "agents"
        agents.mkdir(parents=True)
        _winapi.CreateJunction(str(outside), str(agents / "codex-profiles"))
        with self.assertRaisesRegex(manage.ConfigError, "Symlinked or junction|escapes its allowed root"):
            manage.sync_roles_command(self.args)
        self.assertEqual(old.read_bytes(), raw)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
