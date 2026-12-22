"""Lifecycle checks for mixed-owner instruction files."""

import argparse
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "manage.py"
SPEC = importlib.util.spec_from_file_location("codex_config_manage_instructions", SCRIPT)
assert SPEC and SPEC.loader
manage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manage)


class InstructionLayoutTests(unittest.TestCase):
    def _fixture(self, root: Path):
        root = root.resolve()
        repo = root / "repo"
        home = root / "home"
        projects = root / "projects"
        skills = root / "global-skills"
        repo.mkdir()
        (repo / "work").mkdir()
        (repo / "private").mkdir()
        (repo / "bots").mkdir()
        (repo / "AGENTS.md").write_text("shared rule\n", encoding="utf-8")
        (repo / "work" / "AGENTS.md").write_text(
            "Select PRIVATE.md below {{PRIVATE_ROOT}}; otherwise WORK.md.\n", encoding="utf-8"
        )
        (repo / "work" / "WORK.md").write_text("work account rule\n", encoding="utf-8")
        (repo / "work" / "PRIVATE.md").write_text("personal account rule\n", encoding="utf-8")
        (repo / "private" / "AGENTS.md").write_text("personal account rule\n", encoding="utf-8")
        (repo / "bots" / "AGENTS.md").write_text("bot rule\n", encoding="utf-8")
        skill = repo / "skills" / "example"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("skill\n", encoding="utf-8")
        manifest = {
            "schema_version": 1,
            "markers": {
                "global_begin": "<!-- codex-config:begin -->",
                "global_end": "<!-- codex-config:end -->",
                "projects_begin": "<!-- codex-config:projects:begin -->",
                "projects_end": "<!-- codex-config:projects:end -->",
                "work_begin": "<!-- codex-config:begin -->",
                "work_end": "<!-- codex-config:end -->",
                "private_begin": "<!-- codex-config:begin -->",
                "private_end": "<!-- codex-config:end -->",
            },
            "instructions": {
                "global_fragments": ["AGENTS.md"],
                "work_fragments": ["work/WORK.md"],
                "private_fragments": ["work/PRIVATE.md"],
                "projects_fragments": ["bots/AGENTS.md"],
            },
            "profiles": {
                "work": {"instruction_layout": "split", "global_fragments": ["AGENTS.md", "work/AGENTS.md"], "projects_fragments": ["bots/AGENTS.md"], "skills": ["example"]},
                "private": {"instruction_layout": "inline", "global_fragments": ["AGENTS.md", "private/AGENTS.md"], "projects_fragments": ["bots/AGENTS.md"], "skills": ["example"]},
            },
        }
        (repo / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        return argparse.Namespace(
            repo=repo, home=home, projects_root=projects, skills_root=skills,
            project_root=repo, profile="work", dry_run=False, force=False,
        )

    def test_install_capture_remove_preserves_foreign_blocks_and_user_prose(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            profile_block = "<!-- codex-profiles:begin -->\nprofile owner\n<!-- codex-profiles:end -->"
            args.home.mkdir()
            (args.home / "AGENTS.md").write_text("user home prose\n\n" + profile_block + "\n", encoding="utf-8")
            args.projects_root.mkdir()

            manage.install_command(args)
            projects_doc = args.projects_root / "AGENTS.md"
            projects_doc.write_text("user project prose\n\n" + projects_doc.read_text(encoding="utf-8"), encoding="utf-8")
            work_doc = (args.home / "WORK.md").read_text(encoding="utf-8")
            private_doc = (args.home / "PRIVATE.md").read_text(encoding="utf-8")
            self.assertIn("work account rule", work_doc)
            self.assertIn("personal account rule", private_doc)
            self.assertEqual(work_doc.count("<!-- codex-config:begin -->"), 1)
            self.assertEqual(private_doc.count("<!-- codex-config:begin -->"), 1)
            self.assertIn("shared rule", (args.home / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertIn(profile_block, (args.home / "AGENTS.md").read_text(encoding="utf-8"))

            # Changes owned only by codex-profiles do not invalidate our state.
            (args.home / "AGENTS.md").write_text(
                (args.home / "AGENTS.md").read_text(encoding="utf-8").replace("profile owner", "updated profile owner"),
                encoding="utf-8",
            )
            status_args = argparse.Namespace(**vars(args))
            with mock.patch("builtins.print") as output:
                manage.status_command(status_args)
            result = json.loads(output.call_args.args[0])
            self.assertTrue(result["instructions"]["work"])
            self.assertTrue(result["healthy"])

            manage.capture_command(argparse.Namespace(**vars(args), capture_secrets=False))
            self.assertNotIn(str(args.home), (args.repo / "work" / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertEqual("work account rule\n", (args.repo / "work" / "WORK.md").read_text(encoding="utf-8"))
            remove_args = argparse.Namespace(**vars(args))
            remove_args.dry_run = False
            manage.remove_command(remove_args)
            self.assertFalse((args.home / "WORK.md").exists())
            self.assertFalse((args.home / "PRIVATE.md").exists())
            self.assertIn("user home prose", (args.home / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertIn("updated profile owner", (args.home / "AGENTS.md").read_text(encoding="utf-8"))

    def test_sync_instructions_does_not_touch_skills_or_configuration(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            manage.install_command(args)
            skill_before = (args.skills_root / "example" / "SKILL.md").read_bytes()
            config = args.home / "config.toml"
            config.write_text("model = 'untouched'\n", encoding="utf-8")
            auth = args.home / "auth.json"
            auth.write_text("auth marker\n", encoding="utf-8")
            state_path = args.home / "codex-config" / "state.json"
            state_before = json.loads(state_path.read_text(encoding="utf-8"))
            (args.repo / "AGENTS.md").write_text("new shared rule\n", encoding="utf-8")

            sync_args = argparse.Namespace(**vars(args))
            sync_args.force = False
            manage.sync_instructions_command(sync_args)

            self.assertIn("new shared rule", (args.home / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertEqual(skill_before, (args.skills_root / "example" / "SKILL.md").read_bytes())
            self.assertEqual("model = 'untouched'\n", config.read_text(encoding="utf-8"))
            self.assertEqual("auth marker\n", auth.read_text(encoding="utf-8"))
            state_after = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state_before["skills"], state_after["skills"])

    def test_explicit_manifest_sources_override_legacy_layout_and_apply_in_order(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            path = args.repo / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            profile = manifest["profiles"]["work"]
            profile.update({
                "instruction_layout": "inline",  # Legacy flag cannot override explicit source lists.
                "global_fragments": ["work/AGENTS.md", "AGENTS.md"],
                "work_fragments": [],
                "private_fragments": [],
            })
            path.write_text(json.dumps(manifest), encoding="utf-8")
            manage.install_command(args)
            text = (args.home / "AGENTS.md").read_text(encoding="utf-8")
            self.assertLess(text.index("Select PRIVATE.md"), text.index("shared rule"))
            self.assertFalse((args.home / "WORK.md").exists())
            self.assertFalse((args.home / "PRIVATE.md").exists())

    def test_current_manifest_matches_manual_instruction_assembly(self):
        repo = SCRIPT.parents[1]
        manifest = manage.load_manifest(repo, base_only=True)
        self.assertNotIn("instructions", manifest)
        private_root = Path(self._testMethodName) / "private"
        for profile, definition in manifest["profiles"].items():
            with self.subTest(profile=profile):
                self.assertNotIn("instruction_layout", definition)
                rendered = manage.render_instruction_blocks(repo, manifest, private_root, profile)
                targets = manage.instruction_targets(Path("codex-home"), private_root.parent, manifest)
                for name, text in rendered.items():
                    declared = definition[f"{name}_fragments"]
                    manual = "\n".join((repo / source).read_text(encoding="utf-8") for source in declared)
                    for token, value in manage.instruction_path_replacements(private_root).items():
                        manual = manual.replace(token, value)
                    actual = manage.SOURCE_MARKER_RE.sub("", text)
                    for marker in manifest["markers"].values():
                        actual = actual.replace(marker, "")
                    self.assertEqual(actual.split(), manual.split())
                    target = manifest["instruction_targets"][name]
                    self.assertEqual(targets[name][0].name, target["path"])

    def test_delivery_rules_in_each_installed_profile(self):
        repo = SCRIPT.parents[1]
        manifest = manage.load_manifest(repo, base_only=True)
        private_root = Path("projects") / "private"
        for profile in ("private", "work"):
            with self.subTest(profile=profile):
                blocks = manage.render_instruction_blocks(repo, manifest, private_root, profile)
                rules = " ".join(blocks["global"].split())
                self.assertNotIn("ask immediately whether to deploy", rules)
                self.assertNotIn("state the planned push", rules)
                self.assertIn("no separate confirmation or opening announcement", rules)
                self.assertIn("Skip optional deployments without asking", rules)
                self.assertIn("before an automatic deployment on push", rules)
                self.assertIn("Honor explicit limits and project release rules", rules)
                self.assertEqual("existing local installation" in rules, profile == "private")
                self.assertEqual(rules.count("running personal service"), 1)
                self.assertIn("a request to fix a running personal service authorizes deployment to its established target", rules)
                self.assertIn("Deploy and verify the fix and follow-up corrections live without separate approval", rules)
                self.assertIn("If a required deployment lacks permission or a clear target, ask once", rules)
                self.assertEqual("treat targets as personal" in rules, profile == "work")
                self.assertEqual("Build only in cloud CI" in rules, profile == "work")
                self.assertIn("Resume only a verified pause in the same chat and scope", rules)
                self.assertIn("Desktop Computer Use requires the user's explicit permission for this task", rules)
                self.assertNotIn("then desktop Computer Use", rules)
                self.assertIn("only the authorized apps and actions to `terra_computer`", rules)
                self.assertIn("use the service's image upload mode", rules)
                self.assertEqual("Webex" in rules, profile == "work")
                self.assertEqual("multipart `files`" in rules, profile == "work")
                for check in ("Check acceptance scenarios", "Never bypass UI restrictions through an API",
                              "Count requests per batch", "Review the whole solution and the diff line by line"):
                    self.assertEqual(rules.count(check), 1)
                self.assertEqual(rules.count("trace writers, storage and readers"), 1)

                bot_rules = " ".join(blocks["projects"].split())
                self.assertIn("without asking about or sending an announcement by default", bot_rules)
                self.assertIn("Only prepare an announcement when the user requests one", bot_rules)
                self.assertNotIn("or a project rule requires", bot_rules)
                self.assertIn("Send only with explicit user authorization", bot_rules)
                self.assertIn("After verification, send", bot_rules)
                self.assertNotIn("authorized component broadcaster", rules)

    def _inline_work_sources(self, args):
        path = args.repo / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest.pop("instructions")
        manifest["instruction_targets"] = {
            "global": {"root": "home", "path": "AGENTS.md", "begin": "global_begin", "end": "global_end"},
            "projects": {"root": "projects", "path": "AGENTS.md", "begin": "projects_begin", "end": "projects_end"},
        }
        for definition in manifest["profiles"].values():
            definition.pop("instruction_layout", None)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        (args.repo / "work" / "AGENTS.md").write_text(
            "Below {{PRIVATE_ROOT}}, use the personal account and Git identity; elsewhere use corporate accounts.\n",
            encoding="utf-8",
        )
        (args.repo / "work" / "WORK.md").unlink()
        (args.repo / "work" / "PRIVATE.md").unlink()

    def test_work_split_migrates_to_inline_policy_preserving_sidecar_user_and_foreign_content(self):
        for command in (manage.install_command, manage.sync_instructions_command):
            with self.subTest(command=command.__name__), tempfile.TemporaryDirectory() as raw:
                args = self._fixture(Path(raw))
                manage.install_command(args)
                foreign = "<!-- codex-profiles:begin -->\nforeign policy fixture\n<!-- codex-profiles:end -->"
                expected = {}
                for name in ("WORK.md", "PRIVATE.md"):
                    path = args.home / name
                    prefix, suffix = f"user prefix for {name}", f"user suffix for {name}"
                    path.write_text(f"{prefix}\n\n" + path.read_text() + f"\n{foreign}\n\n{suffix}\n", encoding="utf-8")
                    expected[name] = f"{prefix}\n\n{foreign}\n\n{suffix}\n"
                self._inline_work_sources(args)
                command(args)
                for name, text in expected.items():
                    self.assertEqual((args.home / name).read_text(encoding="utf-8"), text)
                global_text = (args.home / "AGENTS.md").read_text(encoding="utf-8")
                self.assertIn(str(args.projects_root / "private"), global_text)
                self.assertIn("personal account and Git identity", global_text)
                self.assertNotIn("Select PRIVATE.md", global_text)
                self.assertEqual(set(manage.load_state(args.home)["instruction_block_sha256"]), {"global", "projects"})
                before = {p: p.read_bytes() for p in args.home.rglob("*") if p.is_file()}
                manage.sync_instructions_command(args)
                self.assertEqual(before, {p: p.read_bytes() for p in args.home.rglob("*") if p.is_file()})

    def test_fresh_inline_work_never_reads_or_modifies_unowned_sidecars(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            self._inline_work_sources(args)
            args.home.mkdir()
            sidecars = {}
            for name in ("WORK.md", "PRIVATE.md"):
                path = args.home / name
                path.write_text(f"unowned fixture for {name}\n", encoding="utf-8")
                sidecars[path] = path.read_bytes()
            original_read = manage.read_text

            def read_without_sidecars(path):
                if path in sidecars:
                    raise AssertionError("Inline policy must not read unowned sidecars")
                return original_read(path)

            with mock.patch.object(manage, "read_text", side_effect=read_without_sidecars):
                manage.install_command(args)
                manage.sync_instructions_command(args)
                manage.status_command(args)
                manage.capture_command(argparse.Namespace(**vars(args), capture_secrets=False))
                manage.remove_command(args)
            for path, value in sidecars.items():
                self.assertEqual(path.read_bytes(), value)

    def test_work_inline_migration_refuses_modified_owned_sidecar_without_changes(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            manage.install_command(args)
            path = args.home / "WORK.md"
            path.write_text(path.read_text().replace("work account rule", "edited account rule"), encoding="utf-8")
            self._inline_work_sources(args)
            before = {p: p.read_bytes() for p in args.home.rglob("*") if p.is_file()}
            with self.assertRaisesRegex(manage.ConfigError, "local edits"):
                manage.sync_instructions_command(args)
            self.assertEqual(before, {p: p.read_bytes() for p in args.home.rglob("*") if p.is_file()})

    def test_manifest_rejects_unsafe_or_incomplete_instruction_assembly(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            path = args.repo / "manifest.json"
            original = json.loads(path.read_text(encoding="utf-8"))
            manifest = json.loads(json.dumps(original))
            manifest["profiles"]["work"]["work_fragments"] = ["../outside.md"]
            manifest["profiles"]["work"]["private_fragments"] = []
            path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(manage.ConfigError):
                manage.install_command(args)
            self.assertFalse(args.home.exists())

    def test_sync_dry_run_rejects_local_owned_block_edit_but_allows_profile_edit(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            args.home.mkdir()
            profile_block = "<!-- codex-profiles:begin -->\nprofile owner\n<!-- codex-profiles:end -->"
            (args.home / "AGENTS.md").write_text(profile_block + "\n", encoding="utf-8")
            args.projects_root.mkdir()
            project_profile = "<!-- codex-profiles:begin -->\nproject profile\n<!-- codex-profiles:end -->"
            (args.projects_root / "AGENTS.md").write_text(project_profile + "\n", encoding="utf-8")
            manage.install_command(args)
            agents = args.home / "AGENTS.md"
            agents.write_text(agents.read_text(encoding="utf-8").replace("shared rule", "locally changed"), encoding="utf-8")
            dry = argparse.Namespace(**{**vars(args), "dry_run": True, "force": False})
            with self.assertRaises(manage.ConfigError):
                manage.sync_instructions_command(dry)

            agents.write_text(agents.read_text(encoding="utf-8").replace("locally changed", "shared rule"), encoding="utf-8")
            agents.write_text(agents.read_text(encoding="utf-8").replace("profile owner", "edited profile owner"), encoding="utf-8")
            projects_doc = args.projects_root / "AGENTS.md"
            projects_doc.write_text(projects_doc.read_text(encoding="utf-8").replace("project profile", "edited project profile"), encoding="utf-8")
            with mock.patch("builtins.print") as output:
                manage.sync_instructions_command(dry)
            self.assertIn("edited profile owner", agents.read_text(encoding="utf-8"))
            self.assertIn("edited project profile", projects_doc.read_text(encoding="utf-8"))
            self.assertIn("skills_touched", output.call_args.args[0])

    def test_fresh_private_install_capture_status_remove_uses_only_inline_policy(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            args.profile = "private"
            manage.install_command(args)
            agents = (args.home / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("shared rule", agents)
            self.assertIn("personal account rule", agents)
            self.assertNotIn("work account rule", agents)
            self.assertNotIn("Select PRIVATE.md", agents)
            self.assertFalse((args.home / "WORK.md").exists())
            self.assertFalse((args.home / "PRIVATE.md").exists())
            state = manage.load_state(args.home)
            self.assertEqual({"global", "projects"}, set(state["instruction_block_sha256"]))
            with mock.patch("builtins.print") as output:
                manage.status_command(args)
            self.assertTrue(json.loads(output.call_args.args[0])["healthy"])
            (args.home / "AGENTS.md").write_text(
                agents.replace("personal account rule", "updated personal account rule"), encoding="utf-8"
            )
            manage.capture_command(argparse.Namespace(**vars(args), capture_secrets=False))
            self.assertEqual("shared rule\n", (args.repo / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertEqual("updated personal account rule\n", (args.repo / "private" / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertNotIn("personal", (args.repo / "work" / "AGENTS.md").read_text(encoding="utf-8"))
            manage.remove_command(args)
            self.assertFalse((args.home / "AGENTS.md").exists())

    def _install_legacy_split_private(self, args):
        path = args.repo / "manifest.json"
        current_manifest = json.loads(path.read_text(encoding="utf-8"))
        legacy = json.loads(json.dumps(current_manifest))
        for config in legacy["profiles"].values():
            config.pop("instruction_layout")
        (args.repo / "AGENTS.md").write_text(
            "shared rule\n\nSelect PRIVATE.md below {{PRIVATE_ROOT}}; otherwise WORK.md.\n", encoding="utf-8"
        )
        path.write_text(json.dumps(legacy), encoding="utf-8")
        args.profile = "private"
        manage.install_command(args)
        (args.repo / "AGENTS.md").write_text("shared rule\n", encoding="utf-8")
        path.write_text(json.dumps(current_manifest), encoding="utf-8")

    def test_private_split_migration_preserves_other_manager_and_user_content(self):
        for command in (manage.install_command, manage.sync_instructions_command):
            with self.subTest(command=command.__name__), tempfile.TemporaryDirectory() as raw:
                args = self._fixture(Path(raw))
                self._install_legacy_split_private(args)
                foreign = "<!-- codex-profiles:begin -->\nother manager policy\n<!-- codex-profiles:end -->"
                work = args.home / "WORK.md"
                work.write_text("user policy\n\n" + work.read_text(encoding="utf-8") + "\n" + foreign + "\n", encoding="utf-8")
                global_path = args.home / "AGENTS.md"
                global_path.write_text(global_path.read_text(encoding="utf-8") + "\n" + foreign + "\n", encoding="utf-8")
                before = {path: path.read_bytes() for path in args.home.rglob("*") if path.is_file()}
                with mock.patch("builtins.print") as output:
                    command(argparse.Namespace(**{**vars(args), "dry_run": True}))
                result = json.loads(output.call_args.args[0])
                changed = result.get("files_changed", result.get("instruction_files_changed"))
                self.assertTrue(changed["work"])
                self.assertTrue(changed["private"])
                self.assertEqual(before, {path: path.read_bytes() for path in args.home.rglob("*") if path.is_file()})
                command(args)
                self.assertEqual("user policy\n\n" + foreign + "\n", work.read_text(encoding="utf-8"))
                self.assertFalse((args.home / "PRIVATE.md").exists())
                agents = global_path.read_text(encoding="utf-8")
                self.assertIn("personal account rule", agents)
                self.assertNotIn("Select PRIVATE.md", agents)
                self.assertIn(foreign, agents)
                self.assertLess(agents.index("<!-- codex-config:begin -->"), agents.index("<!-- codex-profiles:begin -->"))
                self.assertEqual({"global", "projects"}, set(manage.load_state(args.home)["instruction_block_sha256"]))
                manage.capture_command(argparse.Namespace(**vars(args), capture_secrets=False))
                self.assertEqual("shared rule\n", (args.repo / "AGENTS.md").read_text(encoding="utf-8"))
                self.assertEqual("personal account rule\n", (args.repo / "private" / "AGENTS.md").read_text(encoding="utf-8"))
                manage.remove_command(args)
                self.assertEqual("user policy\n\n" + foreign + "\n", work.read_text(encoding="utf-8"))
                self.assertEqual(foreign + "\n", global_path.read_text(encoding="utf-8"))

    def test_sync_rolls_back_instruction_files_and_state_after_write_failure(self):
        with tempfile.TemporaryDirectory() as raw:
            args = self._fixture(Path(raw))
            manage.install_command(args)
            agents = args.home / "AGENTS.md"
            before_agents = agents.read_bytes()
            state_path = args.home / "codex-config" / "state.json"
            before_state = state_path.read_bytes()
            (args.repo / "AGENTS.md").write_text("changed shared rule\n", encoding="utf-8")
            original_write = manage.atomic_write_text
            calls = 0

            def fail_second(path, value):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("simulated transaction failure")
                original_write(path, value)

            with mock.patch.object(manage, "atomic_write_text", side_effect=fail_second):
                with self.assertRaises(OSError):
                    manage.sync_instructions_command(argparse.Namespace(**vars(args)))
            self.assertEqual(before_agents, agents.read_bytes())
            self.assertEqual(before_state, state_path.read_bytes())


if __name__ == "__main__":
    unittest.main()
