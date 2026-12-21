#!/usr/bin/env python3
"""Install and synchronize the portable subset of a Codex home directory."""

from __future__ import annotations

import argparse
import csv
import errno
from functools import wraps
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path
from typing import Any, Callable, TextIO


REPO_ROOT = Path(__file__).resolve().parents[1]
ROUTING_BEGIN = "<!-- codex-profiles:begin -->"
ROUTING_END = "<!-- codex-profiles:end -->"
SOURCE_MARKER_RE = re.compile(r"^<!-- codex-config:source (.+) -->$", re.MULTILINE)
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PROFILE_WORKER_HANDOFFS = {
    "codex-config/luna-worker.toml": "codex-profiles/luna-worker.toml",
    "codex-config/sol-worker.toml": "codex-profiles/sol-worker.toml",
}
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


class ConfigError(RuntimeError):
    pass


def normalized_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def canonical_text(value: str) -> str:
    return normalized_text(value).strip("\n") + "\n"


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_text(value: str) -> str:
    return sha256_bytes(canonical_text(value).encode("utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_link_like(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def require_within(path: Path, root: Path) -> None:
    resolved_path = path.resolve(strict=False)
    resolved_root = root.resolve(strict=False)
    if resolved_path != resolved_root and resolved_root not in resolved_path.parents:
        raise ConfigError(f"Path escapes its allowed root: {path}")


def is_path_within(path: Path, root: Path, *, windows: bool | None = None) -> bool:
    """Return whether path is root or a descendant, using platform path rules."""
    windows = os.name == "nt" if windows is None else windows
    candidate = os.path.normpath(str(path.resolve()))
    boundary = os.path.normpath(str(root.resolve()))
    if windows:
        candidate, boundary = candidate.casefold(), boundary.casefold()
    try:
        return os.path.commonpath((candidate, boundary)) == boundary
    except ValueError:
        return False


def validate_safe_name(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or not SAFE_NAME_RE.fullmatch(value)
        or value in {".", ".."}
        or value.endswith(".")
        or value.split(".", 1)[0].upper() in WINDOWS_RESERVED_NAMES
    ):
        raise ConfigError(f"Invalid {label}: {value!r}")
    return value


def validate_relative_value(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or "\0" in value:
        raise ConfigError(f"Invalid {label}: {value!r}")
    candidate = Path(value)
    if (
        candidate == Path(".")
        or candidate.is_absolute()
        or ".." in candidate.parts
        or candidate.drive
        or any(
            part.endswith((".", " "))
            or part.split(".", 1)[0].upper() in WINDOWS_RESERVED_NAMES
            for part in candidate.parts
        )
    ):
        raise ConfigError(f"Invalid {label}: {value!r}")
    return value


def ensure_no_links(path: Path, root: Path) -> None:
    require_within(path, root)
    current = root
    if is_link_like(current):
        raise ConfigError(f"Symlinked or junction path is not allowed: {current}")
    for part in path.relative_to(root).parts:
        current = current / part
        if is_link_like(current):
            raise ConfigError(f"Symlinked or junction path is not allowed: {current}")


def relative_path(root: Path, value: str) -> Path:
    validate_relative_value(value, "relative path")
    candidate = Path(value)
    result = root / candidate
    require_within(result, root)
    return result


def read_text(path: Path) -> str:
    return normalized_text(path.read_text(encoding="utf-8-sig"))


def atomic_write_bytes(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(value)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_text(path: Path, value: str) -> None:
    atomic_write_bytes(path, canonical_text(value).encode("utf-8"))


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Cannot read JSON from {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ConfigError(f"Expected a JSON object in {path}")
    return value


def write_json(path: Path, value: dict[str, Any]) -> None:
    atomic_write_bytes(
        path,
        (json.dumps(value, indent=2, sort_keys=False) + "\n").encode("utf-8"),
    )


def validate_role_name(value: Any, *, allow_flat: bool = True, namespace: str | None = "codex-config") -> str:
    """Validate canonical POSIX destinations; flat names are migration-only."""
    if not isinstance(value, str) or "\\" in value:
        raise ConfigError(f"Invalid agent role path: {value!r}")
    parts = value.split("/")
    for part in parts:
        validate_safe_name(part, "agent role path component")
    if Path(parts[-1]).suffix != ".toml":
        raise ConfigError(f"Agent role path must end in .toml: {value}")
    if len(parts) == 1:
        if not allow_flat:
            raise ConfigError("Agent role destinations must use the codex-config namespace")
    elif namespace is not None and parts[0] != namespace:
        raise ConfigError(f"Agent role path belongs to another manager: {value}")
    return value


def role_state_path(home: Path) -> Path:
    return home / "codex-config" / "roles-state.json"


def role_file_bytes(path: Path, home: Path) -> bytes | None:
    ensure_no_links(path, home)
    if path.exists() and not path.is_file():
        raise ConfigError(f"Agent role path must be a regular file: {path}")
    return path.read_bytes() if path.exists() else None


def validate_role_locations(home: Path) -> None:
    for path in (home / "agents", home / "codex-config", home / ".agent-roles.lock"):
        ensure_no_links(path, home)
        if path.exists() and not path.is_dir():
            raise ConfigError(f"Agent role directory is not a directory: {path}")
    role_file_bytes(role_state_path(home), home)


class AgentRolesLock:
    """Coordinate role publication and rollback with other Codex-home managers."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.path = home / ".agent-roles.lock"
        self.created_home = False

    def __enter__(self) -> "AgentRolesLock":
        validate_role_locations(self.home)
        self.created_home = not self.home.exists()
        self.home.mkdir(parents=True, exist_ok=True)
        try:
            self.path.mkdir()
        except FileExistsError as exc:
            raise ConfigError("Another agent role operation may be active; review .agent-roles.lock") from exc
        return self

    def __exit__(self, _type: Any, _value: Any, _traceback: Any) -> None:
        self.path.rmdir()
        if self.created_home:
            try:
                self.home.rmdir()
            except OSError:
                pass


def role_operation(command: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(command)
    def run(args: argparse.Namespace) -> Any:
        if args.dry_run:
            home = args.home.expanduser().absolute()
            validate_role_locations(home)
            if (home / ".agent-roles.lock").exists():
                raise ConfigError("Another agent role operation may be active; review .agent-roles.lock")
            return command(args)
        with AgentRolesLock(args.home.expanduser().absolute()):
            return command(args)
    return run


def desired_agent_roles(repo_root: Path, manifest: dict[str, Any]) -> dict[str, bytes]:
    desired = {}
    for name, source in manifest.get("agent_roles", {}).items():
        validate_role_name(name, allow_flat=False)
        path = relative_path(repo_root, source)
        ensure_no_links(path, repo_root)
        if not path.is_file():
            raise ConfigError(f"Missing or unsafe agent role source: {source}")
        raw = canonical_text(read_text(path)).encode("utf-8")
        try:
            definition = tomllib.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise ConfigError(f"Invalid agent role TOML: {source}") from exc
        for key in ("name", "description", "model", "model_reasoning_effort", "developer_instructions"):
            if not isinstance(definition.get(key), str) or not definition[key].strip():
                raise ConfigError(f"Agent role source is missing {key}: {source}")
        delegation = definition.get("agents")
        if not isinstance(delegation, dict) or delegation.get("enabled") is not False:
            raise ConfigError(f"Nested delegation must be disabled: {source}")
        desired[name] = raw
    return desired


def load_role_state(home: Path) -> dict[str, Any] | None:
    raw = role_file_bytes(role_state_path(home), home)
    if raw is None:
        return None
    state = json.loads(raw.decode("utf-8"))
    if (not isinstance(state, dict) or set(state) != {"version", "owned"}
            or type(state.get("version")) is not int or state["version"] != 1
            or not isinstance(state.get("owned"), dict)):
        raise ConfigError("Invalid codex-config role ownership state")
    for name, digest in state["owned"].items():
        validate_role_name(name)
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise ConfigError("Invalid codex-config role ownership hash")
    if len({name.casefold() for name in state["owned"]}) != len(state["owned"]):
        raise ConfigError("Duplicate codex-config role ownership filename")
    return state


def legacy_profile_role_state(home: Path) -> tuple[dict[str, Any], dict[Path, bytes | None]]:
    path = home / "profiles" / "roles-state.json"
    raw = role_file_bytes(path, home)
    if raw is None:
        return {}, {path: None}
    state = json.loads(raw.decode("utf-8"))
    if (not isinstance(state, dict) or type(state.get("version")) is not int
            or state["version"] not in {1, 2, 3} or not isinstance(state.get("profile"), str)
            or not isinstance(state.get("owned"), dict)):
        raise ConfigError("Invalid legacy profiles role ownership state")
    for name, digest in state["owned"].items():
        validate_role_name(name, namespace=None)
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise ConfigError("Invalid legacy profiles role ownership hash")
    return state, {path: raw}


def plan_agent_roles(
    repo_root: Path, manifest: dict[str, Any], home: Path, *, remove: bool = False,
) -> dict[str, Any]:
    validate_role_locations(home)
    desired = {} if remove else desired_agent_roles(repo_root, manifest)
    state = load_role_state(home)
    owned = (state or {}).get("owned", {})
    old: dict[Path, bytes | None] = {}
    target: dict[Path, bytes | None] = {}
    proof: dict[Path, bytes | None] = {}
    legacy_state = None
    for name in sorted(set(owned) | set(desired)):
        path = home / "agents" / name
        raw = role_file_bytes(path, home)
        old[path] = raw
        if name in owned:
            if raw is None or sha256_bytes(raw) != owned[name]:
                raise ConfigError(f"Managed agent role changed or missing; review it before proceeding: {name}")
        elif raw is not None:
            try:
                identical = canonical_text(raw.decode("utf-8-sig")).encode("utf-8") == desired[name]
            except UnicodeError:
                identical = False
            if not identical:
                raise ConfigError(f"Unowned agent role collision: {name}")
        target[path] = desired.get(name)
    # Older managers installed these leaf filenames directly under agents/.
    # Publish the namespaced destination before retiring an authenticated flat copy.
    for name, desired_raw in desired.items():
        flat_name = Path(name).name
        flat_path = home / "agents" / flat_name
        raw = role_file_bytes(flat_path, home)
        if raw is None or flat_path in old:
            continue
        try:
            identical = canonical_text(raw.decode("utf-8-sig")).encode("utf-8") == desired_raw
        except UnicodeError:
            identical = False
        if not identical:
            if legacy_state is None:
                legacy_state, proof = legacy_profile_role_state(home)
            if (legacy_state.get("version") not in {1, 2}
                    or legacy_state["owned"].get(flat_name) != sha256_bytes(raw)):
                raise ConfigError(f"Unowned legacy flat agent role collision: {flat_name}")
        old[flat_path], target[flat_path] = raw, None
    for name, legacy_name in PROFILE_WORKER_HANDOFFS.items():
        if name not in desired:
            continue
        legacy_path = home / "agents" / legacy_name
        raw = role_file_bytes(legacy_path, home)
        if raw is None:
            proof[legacy_path] = None
            continue
        if legacy_state is None:
            legacy_state, state_proof = legacy_profile_role_state(home)
            proof.update(state_proof)
        if (legacy_state.get("version") != 3
                or legacy_state["owned"].get(legacy_name) != sha256_bytes(raw)):
            raise ConfigError(f"Unowned or modified profiles agent role collision: {legacy_name}")
        old[legacy_path], target[legacy_path] = raw, None
    path = role_state_path(home)
    old[path] = role_file_bytes(path, home)
    target[path] = ((json.dumps({"version": 1, "owned": {
        name: sha256_bytes(raw) for name, raw in sorted(desired.items())
    }}, indent=2) + "\n").encode("utf-8") if desired else None)
    return {"old": old, "target": target, "proof": proof,
            "changed": [path for path in target if old[path] != target[path]]}


def check_agent_role_plan(plan: dict[str, Any], home: Path) -> None:
    for path, raw in {**plan["old"], **plan["proof"]}.items():
        if role_file_bytes(path, home) != raw:
            raise ConfigError("Agent role or ownership state changed during preflight; retry")


def backup_agent_roles(plan: dict[str, Any], transaction: Path, home: Path) -> dict[str, Any]:
    check_agent_role_plan(plan, home)
    names = {}
    for path in plan["old"]:
        if path == role_state_path(home):
            continue
        name = path.relative_to(home / "agents").as_posix()
        names[name] = backup_optional_file(path, transaction / "backups" / "role-files" / name)
    existed = backup_optional_file(role_state_path(home), transaction / "backups" / "roles-state.json")
    return {"role_files": names, "roles_state_existed": existed}


def apply_agent_role_plan(plan: dict[str, Any], home: Path) -> None:
    check_agent_role_plan(plan, home)
    state_path = role_state_path(home)
    writes = [path for path in plan["changed"] if path != state_path and plan["target"][path] is not None]
    removals = [path for path in plan["changed"] if path != state_path and plan["target"][path] is None]
    for path in [*writes, *removals, *([state_path] if state_path in plan["changed"] else [])]:
        raw = plan["target"][path]
        if raw is None:
            path.unlink(missing_ok=True)
        else:
            atomic_write_bytes(path, raw)


def restore_agent_roles(journal: dict[str, Any], transaction: Path, home: Path) -> None:
    if "role_files" not in journal:
        return  # Transactions written before role ownership existed.
    roles = journal["role_files"]
    if not isinstance(roles, dict) or not isinstance(journal.get("roles_state_existed"), bool):
        raise ConfigError("Interrupted transaction has invalid role ownership backup")
    validate_role_locations(home)
    handoffs = {legacy: name for name, legacy in PROFILE_WORKER_HANDOFFS.items()}
    for name, existed in roles.items():
        if not isinstance(existed, bool):
            raise ConfigError("Interrupted transaction has invalid role file backup")
        if name in handoffs:
            if not existed or handoffs[name] not in roles:
                raise ConfigError("Interrupted transaction has invalid profiles role handoff backup")
        else:
            validate_role_name(name)
        backup = transaction / "backups" / "role-files" / name
        ensure_no_links(backup, transaction)
        role_file_bytes(home / "agents" / name, home)
    # Restore a retired worker only from a backup authenticated by its original owner.
    # Recover it before undoing publication of its new namespaced copy.
    for name in handoffs.keys() & roles.keys():
        target = home / "agents" / name
        backup = transaction / "backups" / "role-files" / name
        raw = role_file_bytes(backup, transaction)
        current = role_file_bytes(target, home)
        if raw is None or (current is not None and current != raw):
            raise ConfigError(f"Interrupted profiles role handoff backup or target changed: {name}")
        if current is None:
            legacy_state, _ = legacy_profile_role_state(home)
            if (legacy_state.get("version") != 3
                    or legacy_state["owned"].get(name) != sha256_bytes(raw)):
                raise ConfigError(f"Cannot verify interrupted profiles role handoff: {name}")
            restore_optional_file(target, backup, True)
    for name, existed in roles.items():
        if name in handoffs:
            continue
        backup = transaction / "backups" / "role-files" / name
        restore_optional_file(home / "agents" / name, backup, existed)
    backup = transaction / "backups" / "roles-state.json"
    ensure_no_links(backup, transaction)
    restore_optional_file(role_state_path(home), backup, journal["roles_state_existed"])


def agent_roles_status(repo_root: Path, manifest: dict[str, Any], home: Path) -> tuple[dict[str, bool], bool]:
    desired = desired_agent_roles(repo_root, manifest)
    state = load_role_state(home)
    owned = (state or {}).get("owned", {})
    roles = {}
    for name in set(owned) | set(desired):
        raw = role_file_bytes(home / "agents" / name, home)
        roles[name] = (raw is not None and name in desired and raw == desired[name]
                       and owned.get(name) == sha256_bytes(raw))
        if name in desired and name in PROFILE_WORKER_HANDOFFS:
            old_path = home / "agents" / PROFILE_WORKER_HANDOFFS[name]
            roles[name] = roles[name] and role_file_bytes(old_path, home) is None
    return roles, state is not None


def load_manifest(
    repo_root: Path, *, base_only: bool = False
) -> dict[str, Any]:
    manifest = load_json(repo_root / "manifest.json")
    if manifest.get("schema_version") != 1:
        raise ConfigError("Unsupported manifest schema")
    if not isinstance(manifest.get("profiles"), dict):
        raise ConfigError("Manifest profiles are missing")
    if not isinstance(manifest.get("markers"), dict):
        raise ConfigError("Manifest markers are missing")
    roles = manifest.get("agent_roles", {})
    if not isinstance(roles, dict):
        raise ConfigError("Manifest agent_roles must map destination filenames to sources")
    destinations: set[str] = set()
    for name, source in roles.items():
        validate_role_name(name, allow_flat=False)
        validate_relative_value(source, "agent role source")
        if Path(source).suffix != ".toml":
            raise ConfigError(f"Agent role source must be TOML: {source}")
        if name.casefold() in destinations:
            raise ConfigError("Duplicate agent role destination")
        destinations.add(name.casefold())
    manifest["agent_roles"] = roles
    required_markers = {"global_begin", "global_end", "projects_begin", "projects_end"}
    optional_markers = {"work_begin", "work_end", "private_begin", "private_end"}
    if not required_markers.issubset(manifest["markers"]) or set(manifest["markers"]) - (required_markers | optional_markers):
        raise ConfigError("Manifest marker keys are invalid")
    for key, value in manifest["markers"].items():
        if (
            not isinstance(value, str)
            or "\n" in value
            or not value.startswith("<!-- codex-config:")
        ):
            raise ConfigError(f"Manifest marker {key} is invalid")
    for begin_key, end_key in (("work_begin", "work_end"), ("private_begin", "private_end")):
        if begin_key in manifest["markers"] and (
            manifest["markers"][begin_key] != manifest["markers"]["global_begin"]
            or manifest["markers"][end_key] != manifest["markers"]["global_end"]
        ):
            raise ConfigError(f"{begin_key[:-6]} instructions must reuse global markers")
    instructions = manifest.get("instructions")
    if instructions is not None:
        expected = {"global_fragments", "work_fragments", "private_fragments", "projects_fragments"}
        if not isinstance(instructions, dict) or set(instructions) != expected:
            raise ConfigError("Manifest instructions are invalid")
        for group, values in instructions.items():
            if not isinstance(values, list) or (
                group in {"global_fragments", "projects_fragments"} and not values
            ):
                raise ConfigError(f"Invalid instruction fragments: {group}")
            for value in values:
                validate_relative_value(value, f"instructions.{group} entry")
    targets = manifest.get("instruction_targets")
    if targets is not None:
        if (not isinstance(targets, dict) or not {"global", "projects"}.issubset(targets)
                or set(targets) - {"global", "work", "private", "projects"}):
            raise ConfigError("Manifest instruction_targets are invalid")
        destinations = set()
        for name, target in targets.items():
            if not isinstance(target, dict) or set(target) != {"root", "path", "begin", "end"}:
                raise ConfigError(f"Invalid instruction target: {name}")
            if target["root"] not in {"home", "projects"}:
                raise ConfigError(f"Invalid instruction target root: {name}")
            validate_relative_value(target["path"], f"instruction target {name}")
            if any(target[key] not in manifest["markers"] for key in ("begin", "end")):
                raise ConfigError(f"Unknown instruction target marker: {name}")
            destination = (target["root"], target["path"].replace("\\", "/").casefold())
            if destination in destinations:
                raise ConfigError("Duplicate instruction target destination")
            destinations.add(destination)
        # These are native/runtime contract filenames, not profile routing rules.
        expected_targets = {
            "global": ("home", "AGENTS.md", "global_begin", "global_end"),
            "work": ("home", "WORK.md", "global_begin", "global_end"),
            "private": ("home", "PRIVATE.md", "global_begin", "global_end"),
            "projects": ("projects", "AGENTS.md", "projects_begin", "projects_end"),
        }
        for name in targets:
            expected = expected_targets[name]
            if tuple(targets[name][key] for key in ("root", "path", "begin", "end")) != expected:
                raise ConfigError(f"Instruction target {name} must use its native runtime destination")
    for name, config in manifest["profiles"].items():
        validate_safe_name(name, "profile name")
        if not isinstance(config, dict):
            raise ConfigError(f"Invalid profile: {name}")
        if config.get("instruction_layout") not in (None, "split", "inline"):
            raise ConfigError(f"Profile {name} has an invalid instruction_layout")
        groups = ("global_fragments", "work_fragments", "private_fragments", "projects_fragments")
        explicit_layout = any(key in config for key in ("work_fragments", "private_fragments"))
        for group in groups if explicit_layout else ("global_fragments", "projects_fragments"):
            values = config.get(group)
            if not isinstance(values, list) or (group in {"global_fragments", "projects_fragments"} and not values):
                raise ConfigError(f"Profile {name} has invalid {group}")
            for value in values:
                validate_relative_value(value, f"{name}.{group} entry")
            if len(values) != len(set(values)):
                raise ConfigError(f"Profile {name} has duplicate {group} entries")
        skills = config.get("skills")
        if not isinstance(skills, list):
            raise ConfigError(f"Profile {name} has invalid skills")
        for skill in skills:
            validate_safe_name(skill, "skill name")
        if len(skills) != len(set(skills)):
            raise ConfigError(f"Profile {name} has duplicate skills")
        project_skills = config.get("project_skills", [])
        if not isinstance(project_skills, list):
            raise ConfigError(f"Profile {name} has invalid project_skills")
        for skill in project_skills:
            validate_safe_name(skill, "project skill name")
        if len(project_skills) != len(set(project_skills)):
            raise ConfigError(f"Profile {name} has duplicate project_skills")
        overlap = set(skills) & set(project_skills)
        if overlap:
            raise ConfigError(
                f"Profile {name} has skills in both scopes: {', '.join(sorted(overlap))}"
            )
        if targets is not None:
            for group, sources in instruction_layout(manifest, name).items():
                if sources and group.removesuffix("_fragments") not in targets:
                    raise ConfigError(f"Profile {name} declares instruction sources without a runtime target: {group}")
    # Access metadata is discovered from private skill sources at runtime.
    # No plaintext hashes, private metadata file, or local-secret reuse are used.
    manifest["encrypted_files"] = {}
    if not base_only:
        names = {
            skill
            for profile in manifest["profiles"].values()
            for skill in profile.get("skills", [])
        }
        source_repo = skills_repository_root(repo_root) if names else repo_root
        for skill in sorted(names):
            source = skill_source_path(repo_root, skill)
            cipher = source / "access.yml.age"
            if cipher.is_file() and not is_link_like(cipher):
                manifest["encrypted_files"][skill] = {
                    "source": (cipher.relative_to(source_repo)).as_posix(),
                    "destination": "access.yml",
                }
    return manifest


def instruction_layout(
    manifest: dict[str, Any], profile: str
) -> dict[str, list[str]]:
    """Return the selected profile's instruction sources and runtime layout."""
    config = profile_config(manifest, profile)
    groups = ("global_fragments", "work_fragments", "private_fragments", "projects_fragments")
    if all(group in config for group in groups):
        return {group: config[group] for group in groups}
    # Compatibility for manifests predating explicit per-profile source lists.
    configured = manifest.get("instructions")
    mode = config.get("instruction_layout")
    if isinstance(configured, dict) and mode is None:
        # Older split-layout manifests applied the same layout to all profiles.
        return configured
    if mode == "split" and not isinstance(configured, dict):
        raise ConfigError(f"Profile {profile} requires account instruction sources")
    return {
        "global_fragments": config["global_fragments"],
        "work_fragments": configured["work_fragments"] if mode == "split" else [],
        "private_fragments": configured["private_fragments"] if mode == "split" else [],
        "projects_fragments": config["projects_fragments"],
    }


def ensure_skills_checkout(repo_root: Path) -> None:
    """Bootstrap the sibling private skills checkout after the source split.

    Do not change existing checkout directories or try other credential sources.
    """
    if os.environ.get("CODEX_SKILLS_REPO"):
        return
    destination = repo_root.parent / "codex-skills"
    if destination.exists():
        return
    if (repo_root / "skills").is_dir() or (
        repo_root / ".agents" / "skills"
    ).is_dir():
        return
    print(f"Cloning the private Codex skill source into {destination}")
    subprocess.run(
        [
            "git", "clone",
            "git@github.com:Kabaye/codex-skills.git",
            str(destination),
        ],
        check=True,
    )
    if not (destination / "skills-manifest.json").is_file():
        raise ConfigError(
            f"The private skill checkout has no skills-manifest.json: {destination}"
        )


def skills_repository_root(repo_root: Path) -> Path:
    """Prefer a separate sibling codex-skills checkout after its export is complete.

    Explicit CODEX_SKILLS_REPO must always exist. Do not silently fall back to
    vendored skills when an explicitly selected external source is missing.
    """
    configured = os.environ.get("CODEX_SKILLS_REPO")
    candidate = (
        Path(configured).expanduser() if configured
        else repo_root.parent / "codex-skills"
    )
    marker = candidate / "skills-manifest.json"
    if configured or marker.is_file():
        ensure_no_links(marker, candidate)
        if not marker.is_file():
            raise ConfigError(
                f"codex-skills is missing {marker}; clone the private skills "
                "repository or correct CODEX_SKILLS_REPO"
            )
        catalog = load_json(marker)
        if catalog.get("schema_version") != 1 or not isinstance(
            catalog.get("skills"), dict
        ):
            raise ConfigError(f"Invalid codex-skills manifest: {marker}")
        return candidate.resolve()
    if (repo_root / "skills").is_dir() or (
        repo_root / ".agents" / "skills"
    ).is_dir():
        return repo_root
    raise ConfigError(
        "Canonical skill sources were split out; clone private "
        "Kabaye/codex-skills next to codex-config or set CODEX_SKILLS_REPO"
    )


def skill_source_path(
    repo_root: Path, name: str, *, project_scoped: bool = False
) -> Path:
    validate_safe_name(name, "skill source name")
    source_repo = skills_repository_root(repo_root)
    if source_repo == repo_root:
        category = ".agents/skills" if project_scoped else "skills"
    else:
        category = "skills"
    source = source_repo / category / name
    ensure_no_links(source, source_repo)
    return source


def encrypted_source_path(repo_root: Path, relative: str) -> Path:
    source_repo = skills_repository_root(repo_root)
    path = relative_path(source_repo, relative)
    ensure_no_links(path, source_repo)
    return path


def profile_config(manifest: dict[str, Any], profile: str) -> dict[str, Any]:
    value = manifest["profiles"].get(profile)
    if not isinstance(value, dict):
        known = ", ".join(sorted(manifest["profiles"]))
        raise ConfigError(f"Unknown profile '{profile}'. Expected one of: {known}")
    return value


def configured_skill_names(manifest: dict[str, Any]) -> set[str]:
    return {
        skill
        for config in manifest["profiles"].values()
        for skill in config["skills"]
    }


def render_fragment_block(
    repo_root: Path,
    fragments: list[str],
    begin: str,
    end: str,
    replacements: dict[str, str] | None = None,
) -> str:
    sections = [begin]
    for fragment in fragments:
        source = relative_path(repo_root, fragment)
        if not source.is_file() or is_link_like(source):
            raise ConfigError(f"Missing or unsafe instruction fragment: {fragment}")
        sections.append(f"<!-- codex-config:source {fragment} -->")
        content = read_text(source).strip("\n")
        if replacements:
            for token, value in replacements.items():
                content = content.replace(token, value)
        sections.append(content)
    sections.append(end)
    return "\n\n".join(sections)


def legacy_fragment_text(repo_root: Path, fragments: list[str]) -> str:
    values = [
        read_text(relative_path(repo_root, item)).strip("\n") for item in fragments
    ]
    return "\n\n".join(values)


def locate_block(text: str, begin: str, end: str) -> tuple[int, int, str] | None:
    value = normalized_text(text)
    begin_positions = [match.start() for match in re.finditer(re.escape(begin), value)]
    end_positions = [match.start() for match in re.finditer(re.escape(end), value)]
    if not begin_positions and not end_positions:
        return None
    if len(begin_positions) != 1 or len(end_positions) != 1:
        raise ConfigError(f"Expected exactly one managed block for marker {begin}")
    start = value.rfind("\n", 0, begin_positions[0]) + 1
    marker_end = end_positions[0] + len(end)
    if marker_end < begin_positions[0]:
        raise ConfigError(f"Managed block markers are reversed: {begin}")
    stop = value.find("\n", marker_end)
    stop = len(value) if stop < 0 else stop + 1
    return start, stop, value[start:stop].strip("\n")


def join_sections(*sections: str) -> str:
    present = [normalized_text(item).strip("\n") for item in sections if item.strip()]
    return "\n\n".join(present) + ("\n" if present else "")


def strip_owned_regions(text: str, begin: str, end: str) -> tuple[str, bool]:
    """Remove every complete or unterminated line-delimited owned region."""
    depth = 0
    found = False
    kept: list[str] = []
    for line in normalized_text(text).splitlines():
        marker = line.strip()
        if marker == begin:
            depth += 1
            found = True
            continue
        if marker == end:
            found = True
            if not depth:
                raise ConfigError(f"Owned marker has no matching begin: {end}")
            depth -= 1
            continue
        if depth == 0:
            kept.append(line)
    if depth:
        raise ConfigError(f"Owned marker has no matching end: {begin}")
    return "\n".join(kept), found


def build_global_text(
    current: str,
    desired: str,
    legacy: str,
    begin: str,
    end: str,
    force: bool,
) -> str:
    routing = locate_block(current, ROUTING_BEGIN, ROUTING_END)
    if routing:
        r_start, r_stop, r_block = routing
        without_routing = join_sections(current[:r_start], current[r_stop:])
    else:
        r_block = ""
        without_routing = current

    outside, owned_found = strip_owned_regions(without_routing, begin, end)
    outside = outside.strip()
    if owned_found:
        return join_sections(outside, desired, r_block)

    if outside and canonical_text(outside) != canonical_text(legacy):
        if not force:
            raise ConfigError(
                "Unmanaged global AGENTS.md content does not match this profile"
            )
        return join_sections(outside, desired, r_block)
    return join_sections(desired, r_block)


def build_projects_text(
    current: str,
    desired: str,
    legacy: str,
    begin: str,
    end: str,
    force: bool,
) -> str:
    routing = locate_block(current, ROUTING_BEGIN, ROUTING_END)
    if routing:
        start, stop, routing_block = routing
        current = join_sections(current[:start], current[stop:])
    else:
        routing_block = ""
    outside, owned_found = strip_owned_regions(current, begin, end)
    outside = outside.strip()
    if owned_found:
        return join_sections(outside, desired, routing_block)
    if not outside or canonical_text(outside) == canonical_text(legacy):
        return join_sections(desired, routing_block)
    if not force:
        raise ConfigError(
            "Unmanaged Projects AGENTS.md content does not match the repository"
        )
    return join_sections(outside, desired, routing_block)


def parse_fragment_block(block: str, begin: str, end: str) -> dict[str, str]:
    body = normalized_text(block).strip("\n")
    if not body.startswith(begin) or not body.endswith(end):
        raise ConfigError(f"Malformed managed block: {begin}")
    body = body[len(begin) : -len(end)].strip("\n")
    matches = list(SOURCE_MARKER_RE.finditer(body))
    if not matches:
        raise ConfigError(f"Managed block contains no source markers: {begin}")
    result: dict[str, str] = {}
    for index, match in enumerate(matches):
        source = match.group(1).strip()
        start = match.end()
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        if source in result:
            raise ConfigError(f"Duplicate source marker: {source}")
        result[source] = canonical_text(body[start:stop])
    return result


def iter_tree_files(root: Path) -> list[Path]:
    if is_link_like(root):
        raise ConfigError(f"Symlinked or junction directory is not allowed: {root}")
    files: list[Path] = []
    for directory, dirnames, filenames in os.walk(root, followlinks=False):
        directory_path = Path(directory)
        safe_dirs = []
        for name in dirnames:
            child = directory_path / name
            if name == "__pycache__":
                continue
            if is_link_like(child):
                raise ConfigError(
                    f"Symlinked or junction directory is not allowed: {child}"
                )
            safe_dirs.append(name)
        dirnames[:] = safe_dirs
        for name in filenames:
            path = directory_path / name
            if path.suffix in {".pyc", ".pyo"}:
                continue
            if is_link_like(path) or not path.is_file():
                raise ConfigError(f"Unsafe file in managed tree: {path}")
            files.append(path)
    return sorted(files, key=lambda item: item.relative_to(root).as_posix())


def tree_hashes(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in iter_tree_files(root)
    }


def skill_profile_sources(source: Path) -> dict[str, Path]:
    """Validate profile variants, including variants not selected for install."""
    variants = source / "profiles"
    ensure_no_links(variants, source)
    if not variants.exists():
        return {}
    if not variants.is_dir():
        raise ConfigError(f"Skill profiles must be a directory: {variants}")
    result: dict[str, Path] = {}
    for variant in sorted(variants.iterdir()):
        validate_safe_name(variant.name, "skill profile name")
        if is_link_like(variant) or not variant.is_dir():
            raise ConfigError(f"Missing or unsafe skill profile: {variant}")
        for path in iter_tree_files(variant):
            relative = path.relative_to(variant)
            validate_relative_value(relative.as_posix(), "skill profile file")
            if relative.parts[0].casefold() == "profiles":
                raise ConfigError(f"Nested skill profiles are not allowed: {path}")
            if path.name == "access.yml":
                raise ConfigError(f"Plaintext access.yml is forbidden in the repository: {path}")
        result[variant.name] = variant
    return result


def copy_source_skill(
    source: Path, destination: Path, profile: str | None = None
) -> None:
    variants = skill_profile_sources(source)
    if profile is not None:
        validate_safe_name(profile, "skill profile name")
    destination.mkdir(parents=True, exist_ok=True)
    roots = [source]
    if profile in variants:
        roots.append(variants[profile])
    for root in roots:
        for path in iter_tree_files(root):
            relative = path.relative_to(root)
            if (
                relative.parts[0].casefold() == "profiles"
                or path.name == "access.yml"
                or path.suffix == ".age"
            ):
                continue
            target = destination / relative
            ensure_no_links(target, destination)
            if target.is_dir() or any(
                parent.is_file() for parent in target.parents if parent != destination
                and destination in parent.parents
            ):
                raise ConfigError(f"Skill profile has a file/directory conflict: {path}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def copy_installed_skill_for_capture(
    source: Path,
    destination: Path,
    secret_destination: str | None,
    *,
    source_skill: Path | None = None,
    profile: str | None = None,
) -> None:
    installed = {
        path.relative_to(source): path for path in iter_tree_files(source)
    }
    if any(relative.parts[0].casefold() == "profiles" for relative in installed):
        raise ConfigError(f"Installed skill contains reserved profile sources: {source}")
    variants = skill_profile_sources(source_skill) if source_skill is not None else {}
    if profile is not None:
        validate_safe_name(profile, "skill profile name")
    overlay = variants.get(profile)
    overlay_files = {
        path.relative_to(overlay) for path in iter_tree_files(overlay)
    } if overlay is not None else set()
    destination.mkdir(parents=True, exist_ok=True)
    if source_skill is not None:
        # Preserve every unselected variant, base files shadowed by the selected
        # overlay, and source ciphertext. Rebuild ordinary common files below.
        for path in iter_tree_files(source_skill):
            relative = path.relative_to(source_skill)
            in_variants = relative.parts[0].casefold() == "profiles"
            in_selected = overlay is not None and path.is_relative_to(overlay)
            if in_selected and path.suffix != ".age" and path.relative_to(overlay) not in installed:
                if (source_skill / path.relative_to(overlay)).is_file():
                    raise ConfigError(
                        f"Cannot capture deletion of a profile override: {path.relative_to(overlay)}"
                    )
                continue
            if not (in_variants or relative in overlay_files or path.suffix == ".age"):
                continue
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    for relative, path in installed.items():
        if path.suffix == ".age":
            continue
        if (
            secret_destination
            and relative.as_posix() == Path(secret_destination).as_posix()
        ):
            continue
        target = (
            destination / "profiles" / profile / relative
            if relative in overlay_files else destination / relative
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def current_user_sid() -> str:
    completed = subprocess.run(
        ["whoami.exe", "/user", "/fo", "csv", "/nh"],
        check=True,
        text=True,
        capture_output=True,
    )
    row = next(csv.reader([completed.stdout.strip()]))
    if len(row) < 2 or not row[1].startswith("S-"):
        raise ConfigError("Could not resolve the current Windows user SID")
    return row[1]


def restrict_private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)
        return
    sid = current_user_sid()
    completed = subprocess.run(
        [
            "icacls.exe",
            str(path),
            "/inheritance:r",
            "/grant:r",
            f"*{sid}:(OI)(CI)F",
            "*S-1-5-18:(OI)(CI)F",
            "*S-1-5-32-544:(OI)(CI)F",
        ],
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        raise ConfigError(
            f"Could not restrict ACL on {path}: {completed.stderr.strip()}"
        )


class ManagerLock:
    def __init__(self, manager_root: Path) -> None:
        self.path = manager_root / "manager.lock"
        self.handle: Any = None

    def __enter__(self) -> "ManagerLock":
        ensure_no_links(self.path, self.path.parent)
        self.handle = self.path.open("a+b")
        self.handle.seek(0, os.SEEK_END)
        if self.handle.tell() == 0:
            self.handle.write(b"\0")
            self.handle.flush()
        self.handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                flock = getattr(fcntl, "flock")
                flock(
                    self.handle.fileno(),
                    getattr(fcntl, "LOCK_EX") | getattr(fcntl, "LOCK_NB"),
                )
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise ConfigError(
                "Another codex-config manager process is running"
            ) from exc
        return self

    def __exit__(self, _type: Any, _value: Any, _traceback: Any) -> None:
        if self.handle is None:
            return
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                getattr(fcntl, "flock")(self.handle.fileno(), getattr(fcntl, "LOCK_UN"))
        finally:
            self.handle.close()
            self.handle = None


def remove_managed_path(path: Path, root: Path) -> None:
    require_within(path, root)
    if path.resolve(strict=False) == root.resolve(strict=False):
        raise ConfigError(f"Refusing to remove managed root: {root}")
    if not path.exists() and not is_link_like(path):
        return
    if is_link_like(path):
        raise ConfigError(f"Refusing to remove a linked path: {path}")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def directory_copy_staging(destination: Path, transaction: Path) -> Path:
    """Locate an unpublished copy on the destination volume for recovery."""
    return destination.with_name(f".{destination.name}.{transaction.name}.tmp")


def transfer_directory(
    source: Path,
    destination: Path,
    transaction: Path,
    *,
    retain_copy_source: bool = False,
) -> None:
    """Rename a tree, or publish a complete copy when volumes differ.

    A copied rollback source must survive until the entire transaction is
    recovered. Other copied sources are removed only after publication, so a
    failed copy or deletion never leaves a partial tree at the backup path.
    """
    try:
        source.rename(destination)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
            raise

    temporary = directory_copy_staging(destination, transaction)
    remove_managed_path(temporary, destination.parent)
    try:
        shutil.copytree(source, temporary, symlinks=True)
        temporary.rename(destination)
    finally:
        remove_managed_path(temporary, destination.parent)
    if not retain_copy_source:
        remove_managed_path(source, source.parent)


def backup_optional_file(source: Path, destination: Path) -> bool:
    if not source.exists():
        return False
    if is_link_like(source) or not source.is_file():
        raise ConfigError(f"Unsafe transaction source file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return True


def restore_optional_file(target: Path, backup: Path, existed: bool) -> None:
    if existed:
        if not backup.is_file() or is_link_like(backup):
            raise ConfigError(f"Transaction backup is missing or unsafe: {backup}")
        atomic_write_bytes(target, backup.read_bytes())
    elif target.exists():
        if is_link_like(target) or not target.is_file():
            raise ConfigError(f"Unexpected transaction target: {target}")
        target.unlink()


def restore_skill_directories(
    transaction: Path,
    backup_subdir: str,
    target_root: Path,
    skill_existence: dict[str, Any],
) -> None:
    for skill, existed in skill_existence.items():
        validate_safe_name(skill, "transaction skill name")
        if not isinstance(existed, bool):
            raise ConfigError(f"Invalid transaction skill state: {skill}")
        target = target_root / skill
        require_within(target, target_root)
        remove_managed_path(directory_copy_staging(target, transaction), target_root)
        backup = transaction / backup_subdir / skill
        if backup.exists():
            if is_link_like(backup):
                raise ConfigError(f"Unsafe transaction skill backup: {backup}")
            if target.exists() or is_link_like(target):
                remove_managed_path(target, target_root)
            target.parent.mkdir(parents=True, exist_ok=True)
            transfer_directory(
                backup, target, transaction, retain_copy_source=True
            )
        elif not existed and (target.exists() or is_link_like(target)):
            remove_managed_path(target, target_root)


def transaction_matches(
    journal: dict[str, Any],
    home: Path,
    projects_root: Path,
    repo_root: Path,
    project_root: Path,
) -> None:
    expected = {
        "home": home,
        "projects_root": projects_root,
        "repo_root": repo_root,
    }
    for key, path in expected.items():
        value = journal.get(key)
        if not isinstance(value, str) or Path(value).resolve() != path.resolve():
            raise ConfigError(f"Interrupted transaction targets another {key}")
    if "project_root" in journal:
        value = journal.get("project_root")
        if (
            not isinstance(value, str)
            or Path(value).resolve() != project_root.resolve()
        ):
            raise ConfigError("Interrupted transaction targets another project_root")



def recover_transactions(
    manager_root: Path,
    home: Path,
    projects_root: Path,
    repo_root: Path,
    project_root: Path,
    *,
    roles_locked: bool = False,
) -> None:
    if not roles_locked:
        for transaction in sorted(manager_root.glob("txn-*")):
            ensure_no_links(transaction / "journal.json", manager_root)
            journal_path = transaction / "journal.json"
            if journal_path.is_file() and "role_files" in load_json(journal_path):
                with AgentRolesLock(home):
                    recover_transactions(manager_root, home, projects_root, repo_root, project_root, roles_locked=True)
                return
    for transaction in sorted(manager_root.glob("txn-*")):
        require_within(transaction, manager_root)
        if is_link_like(transaction) or not transaction.is_dir():
            raise ConfigError(f"Unsafe interrupted transaction: {transaction}")
        journal_path = transaction / "journal.json"
        if not journal_path.exists():
            shutil.rmtree(transaction)
            continue
        journal = load_json(journal_path)
        if journal.get("schema_version") != 1:
            raise ConfigError(
                f"Unsupported interrupted transaction: {transaction.name}"
            )
        transaction_matches(
            journal, home, projects_root, repo_root, project_root
        )
        phase = journal.get("phase")
        if phase in {"committed", "recovered"}:
            shutil.rmtree(transaction)
            continue
        if phase != "prepared":
            raise ConfigError(f"Interrupted transaction has invalid phase: {phase!r}")
        operation = journal.get("operation")
        skills = journal.get("skills")
        if not isinstance(skills, dict):
            raise ConfigError(
                f"Interrupted transaction has invalid skills: {transaction.name}"
            )
        for skill, existed in skills.items():
            validate_safe_name(skill, "transaction skill name")
            if not isinstance(existed, bool):
                raise ConfigError(f"Invalid transaction skill state: {skill}")
        project_skills = journal.get("project_skills", {})
        if not isinstance(project_skills, dict):
            raise ConfigError(
                f"Interrupted transaction has invalid project_skills: {transaction.name}"
            )
        for skill, existed in project_skills.items():
            validate_safe_name(skill, "transaction project skill name")
            if not isinstance(existed, bool):
                raise ConfigError(f"Invalid transaction project skill state: {skill}")

        backups = transaction / "backups"
        if operation in {"install", "remove"}:
            for key in ("global_existed", "projects_existed", "state_existed"):
                if not isinstance(journal.get(key), bool):
                    raise ConfigError(f"Interrupted transaction has invalid {key}")
            restore_optional_file(
                home / "AGENTS.md",
                backups / "global-agents.bin",
                journal.get("global_existed") is True,
            )
            restore_optional_file(
                projects_root / "AGENTS.md",
                backups / "projects-agents.bin",
                journal.get("projects_existed") is True,
            )
            restore_optional_file(
                state_path(home),
                backups / "state.json",
                journal.get("state_existed") is True,
            )
            instruction_files = journal.get("instruction_files", {})
            if not isinstance(instruction_files, dict):
                raise ConfigError("Interrupted transaction has invalid instruction_files")
            for name, entry in instruction_files.items():
                validate_safe_name(name, "transaction instruction name")
                if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not isinstance(entry.get("existed"), bool):
                    raise ConfigError("Interrupted transaction has invalid instruction file")
                target = Path(entry["path"]).resolve()
                allowed_targets = {
                    (home / "WORK.md").resolve(),
                    (home / "PRIVATE.md").resolve(),
                }
                if target not in allowed_targets:
                    raise ConfigError("Interrupted transaction targets an unexpected instruction file")
                ensure_no_links(target, target.parent)
                restore_optional_file(
                    target, backups / f"{name}-agents.bin", entry["existed"]
                )

            journal_skills_root = journal.get("skills_root")
            if journal_skills_root is None:
                target_skills_root = home / "skills"
            elif isinstance(journal_skills_root, str):
                target_skills_root = Path(journal_skills_root).resolve()
            else:
                raise ConfigError("Interrupted transaction has invalid skills_root")
            ensure_no_links(target_skills_root, target_skills_root.parent)
            restore_skill_directories(
                transaction,
                "rollback" if operation == "install" else "skills",
                target_skills_root,
                skills,
            )

            legacy_skills = journal.get("legacy_skills", {})
            legacy_skills_root = journal.get("legacy_skills_root")
            if legacy_skills:
                if not isinstance(legacy_skills, dict):
                    raise ConfigError("Interrupted transaction has invalid legacy_skills")
                if not isinstance(legacy_skills_root, str):
                    raise ConfigError(
                        "Interrupted transaction has invalid legacy_skills_root"
                    )
                legacy_root = Path(legacy_skills_root).resolve()
                ensure_no_links(legacy_root, legacy_root.parent)
                restore_skill_directories(
                    transaction,
                    "legacy-rollback",
                    legacy_root,
                    legacy_skills,
                )

            project_skills_root_value = journal.get("project_skills_root")
            if project_skills_root_value is not None:
                if not isinstance(project_skills_root_value, str):
                    raise ConfigError(
                        "Interrupted transaction has invalid project_skills_root"
                    )
                target_project_skills_root = Path(
                    project_skills_root_value
                ).resolve()
                ensure_no_links(
                    target_project_skills_root, target_project_skills_root.parent
                )
                restore_skill_directories(
                    transaction,
                    "project-rollback"
                    if operation == "install"
                    else "project-skills",
                    target_project_skills_root,
                    project_skills,
                )

            previous_project_skills = journal.get("previous_project_skills", {})
            previous_project_skills_root = journal.get(
                "previous_project_skills_root"
            )
            if previous_project_skills:
                if not isinstance(previous_project_skills_root, str):
                    raise ConfigError(
                        "Interrupted transaction has invalid previous_project_skills_root"
                    )
                previous_root = Path(previous_project_skills_root).resolve()
                ensure_no_links(previous_root, previous_root.parent)
                restore_skill_directories(
                    transaction,
                    "previous-project-rollback",
                    previous_root,
                    previous_project_skills,
                )

            legacy_project_skills = journal.get("legacy_project_skills", {})
            legacy_project_skills_root = journal.get(
                "legacy_project_skills_root"
            )
            if legacy_project_skills:
                if not isinstance(legacy_project_skills_root, str):
                    raise ConfigError(
                        "Interrupted transaction has invalid legacy_project_skills_root"
                    )
                legacy_project_root = Path(legacy_project_skills_root).resolve()
                ensure_no_links(
                    legacy_project_root, legacy_project_root.parent
                )
                restore_skill_directories(
                    transaction,
                    "legacy-project-rollback",
                    legacy_project_root,
                    legacy_project_skills,
                )

        elif operation == "capture":
            fragments = journal.get("fragments")
            if not isinstance(fragments, list) or not fragments:
                raise ConfigError("Interrupted capture has invalid fragments")
            fragment_paths: list[Path] = []
            for source in fragments:
                validate_relative_value(source, "transaction fragment")
                fragment = relative_path(repo_root, source)
                ensure_no_links(fragment, repo_root)
                fragment_paths.append(fragment)
            if not isinstance(journal.get("state_existed"), bool):
                raise ConfigError("Interrupted capture has invalid state_existed")
            ensure_no_links(repo_root / "manifest.json", repo_root)
            source_value = journal.get("skills_source_root")
            if source_value is None:
                source_repo = repo_root
            elif isinstance(source_value, str):
                source_repo = Path(source_value).resolve()
                allowed = {repo_root.resolve(), (repo_root.parent / "codex-skills").resolve()}
                if os.environ.get("CODEX_SKILLS_REPO"):
                    allowed.add(Path(os.environ["CODEX_SKILLS_REPO"]).expanduser().resolve())
                if source_repo not in allowed:
                    raise ConfigError("Interrupted capture names an unexpected skill repository")
            else:
                raise ConfigError("Interrupted capture has invalid skills_source_root")
            global_source_root = source_repo / "skills"
            project_source_root = (
                repo_root / ".agents" / "skills"
                if source_repo == repo_root else global_source_root
            )
            ensure_no_links(global_source_root, source_repo)
            ensure_no_links(project_source_root, source_repo if source_repo != repo_root else repo_root)
            for index, fragment in enumerate(fragment_paths):
                restore_optional_file(
                    fragment,
                    backups / "fragments" / f"{index}.bin",
                    True,
                )
            restore_optional_file(
                repo_root / "manifest.json", backups / "manifest.json", True
            )
            restore_optional_file(
                state_path(home),
                backups / "state.json",
                journal.get("state_existed") is True,
            )
            restore_skill_directories(
                transaction,
                "source-backup",
                global_source_root,
                skills,
            )
            if project_skills:
                restore_skill_directories(
                    transaction,
                    "project-source-backup",
                    project_source_root,
                    project_skills,
                )
        elif operation == "sync-roles":
            if skills or project_skills or "role_files" not in journal:
                raise ConfigError("Interrupted role sync has invalid transaction state")
        elif operation == "sync-instructions":
            if not isinstance(skills, dict) or skills or not isinstance(project_skills, dict) or project_skills:
                raise ConfigError("Interrupted instruction sync has invalid skill state")
            files = journal.get("files")
            if not isinstance(files, list):
                raise ConfigError("Interrupted instruction sync has invalid files")
            for index, entry in enumerate(files):
                if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not isinstance(entry.get("existed"), bool):
                    raise ConfigError("Interrupted instruction sync has invalid file entry")
                target = Path(entry["path"]).resolve()
                allowed_targets = {
                    (home / "AGENTS.md").resolve(),
                    (home / "WORK.md").resolve(),
                    (home / "PRIVATE.md").resolve(),
                    (projects_root / "AGENTS.md").resolve(),
                }
                if target not in allowed_targets:
                    raise ConfigError("Interrupted instruction sync targets an unexpected path")
                ensure_no_links(target, target.parent)
                restore_optional_file(
                    target, transaction / "backups" / f"instruction-{index}.bin", entry["existed"]
                )
            if not isinstance(journal.get("state_existed"), bool):
                raise ConfigError("Interrupted instruction sync has invalid state_existed")
            restore_optional_file(state_path(home), backups / "state.json", journal["state_existed"])
        else:
            raise ConfigError(
                f"Interrupted transaction has invalid operation: {operation!r}"
            )
        restore_agent_roles(journal, transaction, home)
        # Cleanup may remove only part of a retained copy before failing. Once
        # every target is restored, retries must never use those backups again.
        journal["phase"] = "recovered"
        write_json(journal_path, journal)
        shutil.rmtree(transaction)



def mark_transaction_committed(transaction: Path) -> None:
    journal_path = transaction / "journal.json"
    journal = load_json(journal_path)
    if journal.get("schema_version") != 1 or journal.get("phase") != "prepared":
        raise ConfigError(f"Cannot commit invalid transaction: {transaction.name}")
    journal["phase"] = "committed"
    write_json(journal_path, journal)


def _collect_masked_input(read_char: Callable[[], str], output: TextIO) -> str:
    """Read a console line while echoing stars and supporting Backspace."""
    characters: list[str] = []
    while True:
        char = read_char()
        if not char:
            output.write("\r\n")
            output.flush()
            raise EOFError
        if char in ("\r", "\n"):
            output.write("\r\n")
            output.flush()
            return "".join(characters)
        if char in ("\b", "\x7f"):
            if characters:
                characters.pop()
                output.write("\b \b")
        elif char == "\x03":
            output.write("\r\n")
            output.flush()
            raise KeyboardInterrupt
        elif char == "\x1a":
            output.write("\r\n")
            output.flush()
            raise EOFError
        elif char in ("\x00", "\xe0"):
            read_char()  # Windows extended key; ignore its scan code.
        else:
            if len(char) != 1:
                raise ConfigError("Unexpected console input")
            if 0xD800 <= ord(char) <= 0xDBFF:
                low = read_char()
                if len(low) != 1 or not 0xDC00 <= ord(low) <= 0xDFFF:
                    raise ConfigError("Invalid Unicode input")
                char = chr(0x10000 + ((ord(char) - 0xD800) << 10) + ord(low) - 0xDC00)
            if char.isprintable():
                characters.append(char)
                output.write("*")
        output.flush()


def read_masked_passphrase(prompt: str) -> str:
    """Read one passphrase without printing its characters on the terminal."""
    if not sys.stdin.isatty():
        raise ConfigError("An interactive terminal is required for the passphrase")
    if os.name != "nt":
        return getpass.getpass(prompt)
    import msvcrt

    sys.stdout.write(prompt)
    sys.stdout.flush()
    return _collect_masked_input(msvcrt.getwch, sys.stdout)


class PassphraseSession:
    """Keep one interactive passphrase in memory for a complete transaction."""

    MAX_ATTEMPTS = 3

    def __init__(self) -> None:
        try:
            from pyrage import DecryptError, EncryptError, passphrase
        except ImportError as exc:
            raise ConfigError("pyrage is missing; install requirements.txt") from exc
        self._passphrase_module = passphrase
        self._decrypt_error = DecryptError
        self._encrypt_error = EncryptError
        self._value: str | None = None
        self._verified = False

    def _read(self) -> str:
        try:
            value = read_masked_passphrase("Enter age passphrase: ")
        except EOFError as exc:
            raise ConfigError("An interactive terminal is required for the passphrase") from exc
        except KeyboardInterrupt as exc:
            raise ConfigError("Passphrase entry cancelled") from exc
        return value

    def decrypt(self, encrypted: Path) -> bytes:
        """Decrypt a source, retrying only before the shared passphrase is verified."""
        ciphertext = encrypted.read_bytes()
        if not ciphertext.startswith(b"age-encryption.org/v1\n"):
            raise ConfigError(f"Encrypted source is not an age file: {encrypted}")
        for attempt in range(self.MAX_ATTEMPTS):
            if self._value is None:
                self._value = self._read()
            if not self._value:
                self._value = None
                if attempt + 1 == self.MAX_ATTEMPTS:
                    raise ConfigError("Incorrect passphrase after three attempts")
                print("Empty passphrase; try again.")
                continue
            try:
                plaintext = self._passphrase_module.decrypt(ciphertext, self._value)
            except self._decrypt_error as exc:
                if self._verified:
                    raise ConfigError(
                        f"The same passphrase cannot decrypt {encrypted}"
                    ) from exc
                self._value = None
                if attempt + 1 == self.MAX_ATTEMPTS:
                    raise ConfigError("Incorrect passphrase after three attempts") from exc
                print("Incorrect passphrase; try again.")
            else:
                self._verified = True
                return plaintext
        raise AssertionError("Passphrase retry loop did not finish")

    def encrypt(self, plaintext: bytes) -> bytes:
        """Encrypt with the phrase already validated against the source bundle."""
        if not self._verified or self._value is None:
            raise ConfigError("Verify the passphrase before encrypting access files")
        try:
            return self._passphrase_module.encrypt(plaintext, self._value)
        except self._encrypt_error as exc:
            raise ConfigError("Could not encrypt access file") from exc


def decrypt_file(session: PassphraseSession, encrypted: Path, destination: Path) -> None:
    """Write decrypted content only after the passphrase succeeds."""
    plaintext = session.decrypt(encrypted)
    destination.write_bytes(plaintext)


def encrypt_file(session: PassphraseSession, source: Path, destination: Path) -> None:
    """Write an age-compatible ciphertext with the transaction passphrase."""
    ciphertext = session.encrypt(source.read_bytes())
    destination.write_bytes(ciphertext)


def encrypted_entry(manifest: dict[str, Any], skill: str) -> dict[str, Any] | None:
    value = manifest.get("encrypted_files", {}).get(skill)
    return value if isinstance(value, dict) else None


def stage_skill(
    repo_root: Path,
    manifest: dict[str, Any],
    skill: str,
    staging_root: Path,
    session: PassphraseSession | None,
    profile: str | None = None,
) -> Path:
    source = skill_source_path(repo_root, skill)
    if not source.is_dir() or is_link_like(source):
        raise ConfigError(f"Missing or unsafe source skill: {skill}")
    staged = staging_root / "desired" / skill
    copy_source_skill(source, staged, profile)
    encrypted = encrypted_entry(manifest, skill)
    if encrypted is None:
        return staged

    # Always decrypt the ciphertext; never use an old installed plaintext copy.
    staged_secret = relative_path(staged, encrypted["destination"])
    cipher = encrypted_source_path(repo_root, encrypted["source"])
    if session is None:
        raise ConfigError(f"Passphrase session is required for {skill}")
    decrypt_file(session, cipher, staged_secret)
    return staged


def stage_project_skill(
    repo_root: Path,
    skill: str,
    staging_root: Path,
    profile: str | None = None,
) -> Path:
    source = skill_source_path(repo_root, skill, project_scoped=True)
    if not source.is_dir() or is_link_like(source):
        raise ConfigError(f"Missing or unsafe repository-scoped source skill: {skill}")
    staged = staging_root / "desired-project" / skill
    copy_source_skill(source, staged, profile)
    return staged


def source_fingerprint(
    repo_root: Path,
    manifest: dict[str, Any],
    profile: str,
) -> str:
    config = profile_config(manifest, profile)
    source_repo = skills_repository_root(repo_root)
    paths: set[Path] = {repo_root / "manifest.json"}
    instruction_groups = instruction_layout(manifest, profile)
    for group in ("global_fragments", "work_fragments", "private_fragments", "projects_fragments"):
        for item in instruction_groups[group]:
            paths.add(relative_path(repo_root, item))
    for skill in config["skills"]:
        paths.update(iter_tree_files(skill_source_path(repo_root, skill)))
    for skill in config.get("project_skills", []):
        paths.update(iter_tree_files(
            skill_source_path(repo_root, skill, project_scoped=True)
        ))
    if source_repo != repo_root:
        paths.add(source_repo / "skills-manifest.json")
    entries = []
    for path in paths:
        if path.is_relative_to(repo_root):
            relative = path.relative_to(repo_root).as_posix()
        else:
            relative = "codex-skills/" + path.relative_to(source_repo).as_posix()
        entries.append((relative, path))
    digest = hashlib.sha256()
    for relative, path in sorted(entries):
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def source_revision(repo_root: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip() if completed.returncode == 0 else "uncommitted"


def state_path(home: Path) -> Path:
    return home / "codex-config" / "state.json"


def validate_target_locations(
    home: Path,
    projects_root: Path,
    skills_root: Path,
    project_root: Path,
) -> None:
    for path in (
        home / "AGENTS.md",
        home / "codex-config",
    ):
        ensure_no_links(path, home)
    ensure_no_links(skills_root, skills_root.parent)
    ensure_no_links(projects_root / "AGENTS.md", projects_root)
    ensure_no_links(project_root / ".agents" / "skills", project_root)
    ensure_no_links(project_root / ".codex" / "skills", project_root)



def load_state(home: Path) -> dict[str, Any] | None:
    path = state_path(home)
    if is_link_like(path):
        raise ConfigError(f"State file must not be a link: {path}")
    if not path.exists():
        return None
    state = load_json(path)
    if state.get("schema_version") != 1:
        raise ConfigError("Unsupported installed state schema")
    if not isinstance(state.get("profile"), str):
        raise ConfigError("Installed state profile is invalid")
    skills = state.get("skills")
    if not isinstance(skills, dict):
        raise ConfigError("Installed state skills are invalid")
    for skill, entry in skills.items():
        validate_safe_name(skill, "state skill name")
        if not isinstance(entry, dict) or not isinstance(entry.get("files"), dict):
            raise ConfigError(f"Installed state entry is invalid: {skill}")
        for relative, digest in entry["files"].items():
            validate_relative_value(relative, f"state file path for {skill}")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                raise ConfigError(
                    f"Installed state hash is invalid: {skill}/{relative}"
                )
    project_skills = state.get("project_skills", {})
    if not isinstance(project_skills, dict):
        raise ConfigError("Installed state project_skills are invalid")
    for skill, entry in project_skills.items():
        validate_safe_name(skill, "state project skill name")
        if not isinstance(entry, dict) or not isinstance(entry.get("files"), dict):
            raise ConfigError(f"Installed project skill entry is invalid: {skill}")
        for relative, digest in entry["files"].items():
            validate_relative_value(relative, f"state project file path for {skill}")
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
                raise ConfigError(
                    f"Installed project skill hash is invalid: {skill}/{relative}"
                )
    for key in ("source_fingerprint", "global_block_sha256", "projects_block_sha256"):
        value = state.get(key)
        if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
            raise ConfigError(f"Installed state {key} is invalid")
    instruction_hashes = state.get("instruction_block_sha256", {})
    if not isinstance(instruction_hashes, dict):
        raise ConfigError("Installed state instruction hashes are invalid")
    for name, digest in instruction_hashes.items():
        validate_safe_name(name, "state instruction name")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise ConfigError(f"Installed state instruction hash is invalid: {name}")
    installed_skills_root = state.get("skills_root")
    if installed_skills_root is not None and not isinstance(installed_skills_root, str):
        raise ConfigError("Installed state skills_root is invalid")
    installed_project_skills_root = state.get("project_skills_root")
    if (
        installed_project_skills_root is not None
        and not isinstance(installed_project_skills_root, str)
    ):
        raise ConfigError("Installed state project_skills_root is invalid")
    return state


def load_install_state(home: Path) -> dict[str, Any] | None:
    """Read only safe ownership hints; install replaces malformed old state."""
    path = state_path(home)
    if is_link_like(path):
        raise ConfigError(f"State file must not be a link: {path}")
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {"profile": None, "skills": {}}
    if not isinstance(value, dict):
        return {"profile": None, "skills": {}}

    safe_skills: dict[str, dict[str, Any]] = {}
    skills = value.get("skills")
    if isinstance(skills, dict):
        for skill in skills:
            try:
                safe_name = validate_safe_name(skill, "state skill name")
            except ConfigError:
                continue
            safe_skills[safe_name] = {}
    safe_project_skills: dict[str, dict[str, Any]] = {}
    project_skills = value.get("project_skills")
    if isinstance(project_skills, dict):
        for skill in project_skills:
            try:
                safe_name = validate_safe_name(skill, "state project skill name")
            except ConfigError:
                continue
            safe_project_skills[safe_name] = {}
    profile = value.get("profile")
    installed_skills_root = value.get("skills_root")
    installed_project_skills_root = value.get("project_skills_root")
    preserved = dict(value)
    hashes = value.get("instruction_block_sha256")
    safe_hashes = {}
    if isinstance(hashes, dict):
        for name, digest in hashes.items():
            try:
                validate_safe_name(name, "state instruction name")
            except ConfigError:
                continue
            if isinstance(digest, str) and SHA256_RE.fullmatch(digest):
                safe_hashes[name] = digest
    preserved.update({
        "profile": profile if isinstance(profile, str) else None,
        "skills": safe_skills,
        "skills_root": (
            installed_skills_root if isinstance(installed_skills_root, str) else None
        ),
        "project_skills": safe_project_skills,
        "project_skills_root": (
            installed_project_skills_root
            if isinstance(installed_project_skills_root, str)
            else None
        ),
        "instruction_block_sha256": safe_hashes,
        "global_block_sha256": value.get("global_block_sha256")
        if isinstance(value.get("global_block_sha256"), str)
        and SHA256_RE.fullmatch(value["global_block_sha256"])
        else None,
        "projects_block_sha256": value.get("projects_block_sha256")
        if isinstance(value.get("projects_block_sha256"), str)
        and SHA256_RE.fullmatch(value["projects_block_sha256"])
        else None,
    })
    return preserved


def state_skills_root(
    state: dict[str, Any] | None,
    home: Path,
    configured_skills_root: Path,
) -> Path:
    if not state:
        return configured_skills_root.resolve()
    legacy = (home / "skills").resolve()
    value = state.get("skills_root")
    if value is None:
        return legacy
    candidate = Path(value).resolve()
    configured = configured_skills_root.resolve()
    if candidate not in {legacy, configured}:
        raise ConfigError(
            "Installed skills root differs from the configured root; "
            "rerun with --skills-root matching the installed state"
        )
    return candidate


def resolve_project_root(args: argparse.Namespace, repo_root: Path) -> Path:
    configured = getattr(args, "project_root", None)
    if configured is not None:
        return configured.expanduser().resolve()
    recorded = recorded_project_skills_root(load_install_state(args.home.resolve()))
    return recorded.parent.parent if recorded is not None else repo_root.parent.resolve()


def recorded_project_skills_root(state: dict[str, Any] | None) -> Path | None:
    value = (state or {}).get("project_skills_root")
    if value is None:
        return None
    root = Path(value)
    if not root.is_absolute() or root != root.parent.parent / ".agents" / "skills":
        raise ConfigError("Installed project skills root is invalid")
    ensure_no_links(root, root.parent.parent)
    return root.resolve()


def select_project_root(args: argparse.Namespace, repo_root: Path, home: Path) -> None:
    """Ask for the destination of the active profile's project skill set."""
    if args.project_root is not None:
        return
    config = profile_config(load_manifest(repo_root, base_only=True), args.profile)
    names = config.get("project_skills", [])
    if not names:
        return
    if not sys.stdin.isatty():
        raise ConfigError("Choose a destination with --project-root for project skills")
    state = load_install_state(home)
    installed = recorded_project_skills_root(state) if (state or {}).get("project_skills") else None
    default = installed.parent.parent if installed is not None else None
    if default is not None and not default.is_dir():
        default = None
    default_label = f" [{default}]" if default else ""
    try:
        value = input(f"Project directory for {', '.join(names)}{default_label}: ").strip().strip('"')
    except (EOFError, KeyboardInterrupt):
        raise ConfigError("Project selection cancelled") from None
    selected = Path(value).expanduser().resolve() if value else default
    if selected is None or not selected.is_dir():
        raise ConfigError("Select an existing project directory for project skills")
    args.project_root = selected


def state_project_skills_root(
    state: dict[str, Any] | None,
    configured_project_skills_root: Path,
) -> Path:
    configured = configured_project_skills_root.resolve()
    candidate = recorded_project_skills_root(state) or configured
    if candidate != configured:
        raise ConfigError(
            "Installed project skill root differs from the configured project root; "
            "rerun with --project-root matching the installed state"
        )
    return candidate


def current_block_hash(path: Path, begin: str, end: str) -> str | None:
    if not path.exists():
        return None
    block = locate_block(read_text(path), begin, end)
    return sha256_text(block[2]) if block else None


def managed_instruction_text(
    current: str,
    desired: str,
    legacy: str,
    begin: str,
    end: str,
    force: bool,
    *,
    projects: bool = False,
) -> str:
    """Replace our block while preserving prose and the profiles-owned block."""
    if projects:
        return build_projects_text(current, desired, legacy, begin, end, force)
    if begin not in current and end not in current and current.strip():
        outside = current.strip()
        if canonical_text(outside) == canonical_text(legacy):
            return canonical_text(desired)
        routing = locate_block(current, ROUTING_BEGIN, ROUTING_END)
        if routing:
            start, stop, block = routing
            outside = join_sections(current[:start], current[stop:]).strip()
            return join_sections(outside, desired, block)
        # Adoption keeps all existing user prose; it is never interpreted as
        # manager-owned merely because it differs from a legacy template.
        return join_sections(outside, desired)
    return build_global_text(current, desired, legacy, begin, end, force)


def instruction_targets(
    home: Path, projects_root: Path, manifest: dict[str, Any] | None = None,
    installed_hashes: dict[str, str] | None = None,
) -> dict[str, tuple[Path, str, str]]:
    # Old sidecar names remain only to retire blocks with recorded ownership.
    legacy = {
        "global": (home / "AGENTS.md", "global_begin", "global_end"),
        "work": (home / "WORK.md", "global_begin", "global_end"),
        "private": (home / "PRIVATE.md", "global_begin", "global_end"),
        "projects": (projects_root / "AGENTS.md", "projects_begin", "projects_end"),
    }
    configured = (manifest or {}).get("instruction_targets")
    if configured is not None:
        roots = {"home": home, "projects": projects_root}
        result = {}
        for name, target in configured.items():
            root = roots[target["root"]]
            path = relative_path(root, target["path"])
            ensure_no_links(path, root)
            result[name] = (path, target["begin"], target["end"])
        for name in (installed_hashes or {}):
            if name in {"work", "private"} and name not in result:
                ensure_no_links(legacy[name][0], home)
                result[name] = legacy[name]
        return result
    # Historical manifests used these fixed runtime names.
    return legacy


def instruction_path_replacements(private_root: Path) -> dict[str, str]:
    return {
        "{{PRIVATE_ROOT}}": str(private_root.resolve()),
        "{{PROJECTS_ROOT}}": private_root.parent.resolve().as_posix(),
    }


def render_instruction_blocks(
    repo_root: Path, manifest: dict[str, Any], private_root: Path, profile: str
) -> dict[str, str]:
    layout = instruction_layout(manifest, profile)
    markers = manifest["markers"]
    return {
        name: render_fragment_block(
            repo_root,
            layout[f"{name}_fragments"],
            markers["projects_begin" if name == "projects" else "global_begin"],
            markers["projects_end" if name == "projects" else "global_end"],
            instruction_path_replacements(private_root),
        )
        for name in ("global", "work", "private", "projects")
        if layout[f"{name}_fragments"]
    }


def legacy_instruction_text(
    repo_root: Path, manifest: dict[str, Any], name: str, private_root: Path,
    profile: str,
) -> str:
    layout = instruction_layout(manifest, profile)
    value = legacy_fragment_text(repo_root, layout[f"{name}_fragments"])
    for token, rendered in instruction_path_replacements(private_root).items():
        value = value.replace(token, rendered)
    return value


def plan_instruction_changes(
    repo_root: Path,
    manifest: dict[str, Any],
    profile: str,
    private_root: Path,
    targets: dict[str, tuple[Path, str, str]],
    blocks: dict[str, str],
    installed_hashes: dict[str, str],
    force: bool,
) -> tuple[dict[str, str], dict[str, str]]:
    """Replace active blocks and retire only our blocks from inactive sidecars."""
    current_documents: dict[str, str] = {}
    updated: dict[str, str] = {}
    markers = manifest["markers"]
    for name, (path, begin_key, end_key) in targets.items():
        current = read_text(path) if path.exists() else ""
        located = locate_block(current, markers[begin_key], markers[end_key])
        expected_hash = installed_hashes.get(name)
        if expected_hash is not None and (
            not located or sha256_text(located[2]) != expected_hash
        ) and not force:
            raise ConfigError(
                f"Installed {name} instructions have local edits; capture first or use --force"
            )
        if name not in blocks and not located:
            continue
        current_documents[name] = current
        if name not in blocks:
            if expected_hash is None and located:
                sources = manifest.get("instructions", {}).get(f"{name}_fragments", [])
                known_block = render_fragment_block(
                    repo_root, sources, markers[begin_key], markers[end_key],
                    instruction_path_replacements(private_root),
                ) if sources else ""
                if not known_block or sha256_text(located[2]) != sha256_text(known_block):
                    raise ConfigError(
                        f"Cannot retire unrecorded {name} instruction block: its content "
                        "does not match a known generated block"
                    )
            updated[name] = remove_block(current, markers[begin_key], markers[end_key])
        else:
            updated[name] = managed_instruction_text(
                current, blocks[name],
                legacy_instruction_text(repo_root, manifest, name, private_root, profile),
                markers[begin_key], markers[end_key], force,
                projects=name == "projects",
            )
    return current_documents, updated


def write_instruction_document(path: Path, value: str) -> None:
    if value.strip():
        atomic_write_text(path, value)
    else:
        path.unlink(missing_ok=True)


def capture_instruction_path_tokens(value: str, private_root: Path) -> str:
    """Store portable source tokens instead of installation-specific paths."""
    # Replace the nested private root before its projects-root prefix.
    for token, rendered in instruction_path_replacements(private_root).items():
        if os.name == "nt":
            for variant in {rendered.replace("\\", "/"), rendered.replace("/", "\\")}:
                value = re.sub(re.escape(variant), token, value, flags=re.IGNORECASE)
        else:
            value = value.replace(rendered, token)
    return value


def check_target_unchanged(
    target: Path,
    previous_hashes: dict[str, str] | None,
    force: bool,
) -> None:
    if not target.exists():
        if is_link_like(target):
            raise ConfigError(f"Managed skill target is a link: {target}")
        if previous_hashes and not force:
            raise ConfigError(f"Managed skill was removed locally: {target.name}")
        return
    if is_link_like(target):
        raise ConfigError(f"Managed skill target is a link: {target}")
    current = tree_hashes(target)
    if previous_hashes is not None and current != previous_hashes and not force:
        raise ConfigError(
            f"Managed skill has local edits: {target.name}; run capture first"
        )


def run_role_transaction(args: argparse.Namespace, plan: dict[str, Any]) -> None:
    if not plan["changed"]:
        return
    repo_root, home = args.repo.resolve(), args.home.resolve()
    projects_root = args.projects_root.resolve()
    project_root = resolve_project_root(args, repo_root)
    manager_root = home / "codex-config"
    restrict_private_directory(manager_root)
    transaction = manager_root / f"txn-sync-roles-{uuid.uuid4().hex}"
    restrict_private_directory(transaction)
    journal_written = False
    success = False
    try:
        role_backups = backup_agent_roles(plan, transaction, home)
        write_json(transaction / "journal.json", {
            "schema_version": 1, "phase": "prepared", "operation": "sync-roles",
            "repo_root": str(repo_root), "home": str(home),
            "projects_root": str(projects_root), "project_root": str(project_root),
            "skills": {}, "project_skills": {}, **role_backups,
        })
        journal_written = True
        apply_agent_role_plan(plan, home)
        mark_transaction_committed(transaction)
        success = True
    except Exception:
        if journal_written:
            recover_transactions(manager_root, home, projects_root, repo_root, project_root, roles_locked=True)
        raise
    finally:
        if transaction.exists() and (success or not journal_written):
            shutil.rmtree(transaction)


@role_operation
def sync_roles_command(args: argparse.Namespace) -> None:
    """Publish only manifest-declared role files and their ownership state."""
    repo_root, home = args.repo.resolve(), args.home.resolve()
    manifest = load_manifest(repo_root, base_only=True)
    plan = plan_agent_roles(repo_root, manifest, home)
    if not args.dry_run:
        run_role_transaction(args, plan)
    print(json.dumps({"action": "sync-roles", "dry_run": args.dry_run,
                      "files_changed": [path.relative_to(home).as_posix() for path in plan["changed"]],
                      "skills_touched": False, "config_touched": False,
                      "instructions_touched": False, "auth_touched": False}, indent=2))


@role_operation
def install_command(args: argparse.Namespace) -> None:
    repo_root = args.repo.resolve()
    if not args.dry_run:
        ensure_skills_checkout(repo_root)
    home = args.home.resolve()
    projects_root = args.projects_root.resolve()
    skills_root = args.skills_root.resolve()
    project_root = resolve_project_root(args, repo_root)
    project_skills_root = project_root / ".agents" / "skills"
    legacy_project_skills_root = project_root / ".codex" / "skills"
    manifest = load_manifest(repo_root)
    validate_source(repo_root, manifest)
    validate_target_locations(
        home, projects_root, skills_root, project_root
    )
    config = profile_config(manifest, args.profile)
    previous = load_install_state(home)
    role_plan = plan_agent_roles(repo_root, manifest, home)
    previous_profile = previous.get("profile") if previous else None
    previous_skills_root = state_skills_root(previous, home, skills_root)
    recorded_root = recorded_project_skills_root(previous)
    previous_project_skills_root = recorded_root or project_skills_root
    moving_project_skills = previous_project_skills_root != project_skills_root
    # Before ownership was recorded, the checkout parent was the install location.
    legacy_project_install = recorded_root is None and project_root == repo_root.parent

    markers = manifest["markers"]
    private_root = projects_root / "private"
    instruction_blocks = render_instruction_blocks(repo_root, manifest, private_root, args.profile)
    targets = instruction_targets(home, projects_root, manifest, (previous or {}).get("instruction_block_sha256", {}))
    owned_instruction_hashes = (previous or {}).get("instruction_block_sha256", {})
    if previous and not owned_instruction_hashes:
        owned_instruction_hashes = {
            "global": previous.get("global_block_sha256"),
            "projects": previous.get("projects_block_sha256"),
        }
    current_instructions, new_instructions = plan_instruction_changes(
        repo_root, manifest, args.profile, private_root, targets,
        instruction_blocks, owned_instruction_hashes, args.force,
    )
    global_block = instruction_blocks["global"]
    projects_block = instruction_blocks["projects"]
    global_path = targets["global"][0]
    projects_path = targets["projects"][0]
    current_global = current_instructions.get("global", "")
    current_projects = current_instructions.get("projects", "")
    new_global = new_instructions.get("global", current_global)
    new_projects = new_instructions.get("projects", current_projects)

    previous_skills = previous.get("skills", {}) if previous else {}
    desired_names = list(config["skills"])
    owned_names = set(previous_skills) | configured_skill_names(manifest)
    replacement_names = sorted(owned_names | set(desired_names))
    stale_names = sorted(owned_names - set(desired_names))

    previous_project_skills = previous.get("project_skills", {}) if previous else {}
    desired_project_names = list(config.get("project_skills", []))
    if desired_project_names and project_skills_root == skills_root:
        raise ConfigError("Global and project skills must use distinct directories")
    owned_project_names = set(previous_project_skills)
    target_owned_names = set() if moving_project_skills else owned_project_names
    replacement_project_names = sorted(target_owned_names | set(desired_project_names))
    stale_project_names = sorted(
        owned_project_names - set(desired_project_names)
    )

    passphrase_names = [
        name for name in desired_names
        if encrypted_entry(manifest, name) is not None
    ]

    for skill in replacement_names:
        ensure_no_links(skills_root / skill, skills_root)
        if previous_skills_root != skills_root:
            ensure_no_links(previous_skills_root / skill, previous_skills_root)
    for skill in replacement_project_names:
        target = project_skills_root / skill
        ensure_no_links(target, project_skills_root)
        if target.exists() and skill not in target_owned_names and not legacy_project_install:
            raise ConfigError(f"Project skill destination is already occupied: {target}")
        legacy_target = legacy_project_skills_root / skill
        ensure_no_links(legacy_target, legacy_project_skills_root)
        if legacy_target.exists() and not (recorded_root == project_skills_root or legacy_project_install):
            raise ConfigError(f"Project skill destination is already occupied: {legacy_target}")
    old_project_names = sorted(owned_project_names if moving_project_skills else stale_project_names)
    if old_project_names:
        installed = load_state(home)
        installed_skills = (installed or {}).get("project_skills", {})
        for skill in old_project_names:
            target = previous_project_skills_root / skill
            ensure_no_links(target, previous_project_skills_root)
            if target.exists():
                entry = installed_skills.get(skill)
                if entry is None or not target.is_dir() or tree_hashes(target) != entry["files"]:
                    raise ConfigError(f"Project skill has local changes: {target}")

    if args.dry_run:
        print(
            json.dumps(
                {
                    "action": "install",
                    "profile": args.profile,
                    "previous_profile": previous_profile,
                    "agent_roles_changed": [path.relative_to(home).as_posix() for path in role_plan["changed"]],
                    "global_agents_changed": canonical_text(current_global)
                    != canonical_text(new_global),
                    "projects_agents_changed": canonical_text(current_projects)
                    != canonical_text(new_projects),
                    "instruction_files_changed": {
                        name: canonical_text(current_instructions.get(name, ""))
                        != canonical_text(value)
                        for name, value in new_instructions.items()
                    },
                    "skills_root": str(skills_root),
                    "skills_install": desired_names,
                    "skills_remove": stale_names,
                    "project_root": str(project_root),
                    "project_skills_root": str(project_skills_root),
                    "project_skills_install": desired_project_names,
                    "project_skills_remove": stale_project_names,
                    "previous_project_skills_root": str(previous_project_skills_root)
                    if moving_project_skills else None,
                    "previous_project_skills_remove": old_project_names
                    if moving_project_skills else [],
                    "legacy_project_skills_remove": [
                        name
                        for name in replacement_project_names
                        if (legacy_project_skills_root / name).exists()
                    ],
                    "secrets_require_passphrase": passphrase_names,
                },
                indent=2,
            )
        )
        return

    manager_root = home / "codex-config"
    if not args.dry_run:
        recover_transactions(manager_root, home, projects_root, repo_root, project_root, roles_locked=True)
    restrict_private_directory(manager_root)
    staging_root = manager_root / f"txn-install-{uuid.uuid4().hex}"
    restrict_private_directory(staging_root)
    desired_staged: dict[str, Path] = {}
    desired_project_staged: dict[str, Path] = {}
    journal_written = False
    success = False
    try:
        session = PassphraseSession() if passphrase_names else None
        for skill in desired_names:
            desired_staged[skill] = stage_skill(
                repo_root, manifest, skill, staging_root, session, args.profile
            )
        for skill in desired_project_names:
            desired_project_staged[skill] = stage_project_skill(
                repo_root, skill, staging_root, args.profile
            )

        backups = staging_root / "backups"
        global_existed = backup_optional_file(
            global_path, backups / "global-agents.bin"
        )
        projects_existed = backup_optional_file(
            projects_path, backups / "projects-agents.bin"
        )
        instruction_existence = {"global": global_existed, "projects": projects_existed}
        for name, (path, _begin, _end) in targets.items():
            if name in {"global", "projects"} or name not in new_instructions:
                continue
            instruction_existence[name] = backup_optional_file(
                path, backups / f"{name}-agents.bin"
            )
        state_existed = backup_optional_file(state_path(home), backups / "state.json")
        role_backups = backup_agent_roles(role_plan, staging_root, home)
        skill_existence = {
            skill: (skills_root / skill).exists()
            for skill in replacement_names
        }
        legacy_skill_existence = (
            {
                skill: (previous_skills_root / skill).exists()
                for skill in replacement_names
            }
            if previous_skills_root != skills_root
            else {}
        )
        project_skill_existence = {
            skill: (project_skills_root / skill).exists()
            for skill in replacement_project_names
        }
        previous_project_skill_existence = (
            {
                skill: (previous_project_skills_root / skill).exists()
                for skill in old_project_names
            }
            if previous_project_skills_root != project_skills_root
            else {}
        )
        legacy_project_skill_existence = {
            skill: (legacy_project_skills_root / skill).exists()
            for skill in replacement_project_names
        }

        rollback_root = staging_root / "rollback"
        rollback_root.mkdir(parents=True, exist_ok=True)
        project_rollback_root = staging_root / "project-rollback"
        project_rollback_root.mkdir(parents=True, exist_ok=True)

        write_json(
            staging_root / "journal.json",
            {
                "schema_version": 1,
                "phase": "prepared",
                "operation": "install",
                "repo_root": str(repo_root),
                "home": str(home),
                "projects_root": str(projects_root),
                "project_root": str(project_root),
                "global_existed": global_existed,
                "projects_existed": projects_existed,
                "instruction_files": {
                    name: {"path": str(targets[name][0]), "existed": existed}
                    for name, existed in instruction_existence.items()
                    if name not in {"global", "projects"}
                },
                "state_existed": state_existed,
                **role_backups,
                "skills_root": str(skills_root),
                "skills": skill_existence,
                "legacy_skills_root": (
                    str(previous_skills_root)
                    if previous_skills_root != skills_root
                    else None
                ),
                "legacy_skills": legacy_skill_existence,
                "project_skills_root": str(project_skills_root),
                "project_skills": project_skill_existence,
                "previous_project_skills_root": (
                    str(previous_project_skills_root)
                    if previous_project_skills_root != project_skills_root
                    else None
                ),
                "previous_project_skills": previous_project_skill_existence,
                "legacy_project_skills_root": str(legacy_project_skills_root),
                "legacy_project_skills": legacy_project_skill_existence,
            },
        )
        journal_written = True

        home.mkdir(parents=True, exist_ok=True)
        projects_root.mkdir(parents=True, exist_ok=True)
        project_root.mkdir(parents=True, exist_ok=True)
        atomic_write_text(global_path, new_global)
        atomic_write_text(projects_path, new_projects)
        for name, value in new_instructions.items():
            if name in {"global", "projects"}:
                continue
            write_instruction_document(targets[name][0], value)

        skills_root.mkdir(parents=True, exist_ok=True)
        for skill in replacement_names:
            target = skills_root / skill
            if target.exists():
                transfer_directory(target, rollback_root / skill, staging_root)
            if skill in desired_staged:
                transfer_directory(desired_staged[skill], target, staging_root)

        if previous_skills_root != skills_root:
            legacy_rollback = staging_root / "legacy-rollback"
            legacy_rollback.mkdir(parents=True, exist_ok=True)
            for skill in replacement_names:
                legacy_target = previous_skills_root / skill
                if legacy_target.exists():
                    transfer_directory(
                        legacy_target, legacy_rollback / skill, staging_root
                    )

        project_skills_root.mkdir(parents=True, exist_ok=True)
        for skill in replacement_project_names:
            target = project_skills_root / skill
            if target.exists():
                transfer_directory(target, project_rollback_root / skill, staging_root)
            if skill in desired_project_staged:
                transfer_directory(desired_project_staged[skill], target, staging_root)

        if previous_project_skills_root != project_skills_root:
            previous_project_rollback = staging_root / "previous-project-rollback"
            previous_project_rollback.mkdir(parents=True, exist_ok=True)
            for skill in old_project_names:
                old_target = previous_project_skills_root / skill
                if old_target.exists():
                    transfer_directory(
                        old_target, previous_project_rollback / skill, staging_root
                    )

        legacy_project_rollback = staging_root / "legacy-project-rollback"
        legacy_project_rollback.mkdir(parents=True, exist_ok=True)
        for skill in replacement_project_names:
            legacy_target = legacy_project_skills_root / skill
            if legacy_target.exists():
                transfer_directory(
                    legacy_target, legacy_project_rollback / skill, staging_root
                )

        state = {
            "schema_version": 1,
            "profile": args.profile,
            "source_revision": source_revision(repo_root),
            "source_fingerprint": source_fingerprint(repo_root, manifest, args.profile),
            "global_block_sha256": sha256_text(global_block),
            "projects_block_sha256": sha256_text(projects_block),
            "instruction_block_sha256": {
                name: sha256_text(block) for name, block in instruction_blocks.items()
            },
            "skills_root": str(skills_root),
            "skills": {
                name: {"files": tree_hashes(skills_root / name)}
                for name in desired_names
            },
            "project_skills_root": str(project_skills_root),
            "project_skills": {
                name: {"files": tree_hashes(project_skills_root / name)}
                for name in desired_project_names
            },
        }
        apply_agent_role_plan(role_plan, home)
        write_json(state_path(home), state)
        mark_transaction_committed(staging_root)
        success = True
    except Exception:
        if journal_written:
            recover_transactions(
                manager_root, home, projects_root, repo_root, project_root, roles_locked=True
            )
        raise
    finally:
        if staging_root.exists() and (success or not journal_written):
            shutil.rmtree(staging_root)
    print(f"Installed codex-config profile '{args.profile}'")



def status_command(args: argparse.Namespace) -> None:
    repo_root = args.repo.resolve()
    home = args.home.resolve()
    projects_root = args.projects_root.resolve()
    skills_root = args.skills_root.resolve()
    project_root = resolve_project_root(args, repo_root)
    project_skills_root = project_root / ".agents" / "skills"
    manifest = load_manifest(repo_root, base_only=True)
    validate_target_locations(
        home, projects_root, skills_root, project_root
    )
    state = load_state(home)
    roles, roles_managed = agent_roles_status(repo_root, manifest, home)
    if not state:
        result: dict[str, Any] = {"installed": False, "roles_managed": roles_managed,
                                  "agent_roles": roles, "healthy": roles_managed and all(roles.values())}
        print(json.dumps(result, indent=2))
        if not result["healthy"]:
            raise SystemExit(1)
        return
    manifest = load_manifest(repo_root)
    validate_source(repo_root, manifest)
    profile = state["profile"]
    installed_skills_root = state_skills_root(state, home, skills_root)
    installed_project_skills_root = state_project_skills_root(
        state, project_skills_root
    )
    markers = manifest["markers"]
    instruction_hashes = state.get("instruction_block_sha256", {})
    skills = {
        name: tree_hashes(installed_skills_root / name) == entry.get("files", {})
        for name, entry in state.get("skills", {}).items()
    }
    project_skills = {
        name: tree_hashes(installed_project_skills_root / name)
        == entry.get("files", {})
        for name, entry in state.get("project_skills", {}).items()
    }
    result = {
        "installed": True,
        "profile": profile,
        "source_revision": state.get("source_revision"),
        "skills_root": str(installed_skills_root),
        "skills_location_current": installed_skills_root == skills_root,
        "project_root": str(project_root),
        "project_skills_root": str(installed_project_skills_root),
        "project_skills_location_current": (
            installed_project_skills_root == project_skills_root
        ),
        "source_in_sync": source_fingerprint(repo_root, manifest, profile)
        == state.get("source_fingerprint"),
        "global_agents_in_sync": current_block_hash(
            home / "AGENTS.md", markers["global_begin"], markers["global_end"]
        )
        == state.get("global_block_sha256"),
        "projects_agents_in_sync": current_block_hash(
            projects_root / "AGENTS.md",
            markers["projects_begin"],
            markers["projects_end"],
        )
        == state.get("projects_block_sha256"),
        "instructions": {
            name: current_block_hash(
                path,
                markers[begin_key],
                markers[end_key],
            ) == instruction_hashes.get(name)
            for name, (path, begin_key, end_key) in instruction_targets(home, projects_root, manifest, instruction_hashes).items()
            if name in instruction_hashes
        },
        "skills": skills,
        "project_skills": project_skills,
        "roles_managed": roles_managed,
        "agent_roles": roles,
    }
    result["healthy"] = all(
        [
            result["source_in_sync"],
            result["global_agents_in_sync"],
            result["projects_agents_in_sync"],
            *result["instructions"].values(),
            result["skills_location_current"],
            result["project_skills_location_current"],
            all(skills.values()),
            all(project_skills.values()),
            all(roles.values()),
        ]
    )
    print(json.dumps(result, indent=2))
    if not result["healthy"]:
        raise SystemExit(1)



def capture_command(args: argparse.Namespace) -> None:
    repo_root = args.repo.resolve()
    home = args.home.resolve()
    projects_root = args.projects_root.resolve()
    skills_root = args.skills_root.resolve()
    project_root = resolve_project_root(args, repo_root)
    project_skills_root = project_root / ".agents" / "skills"
    manifest = load_manifest(repo_root)
    validate_source(repo_root, manifest)
    validate_target_locations(
        home, projects_root, skills_root, project_root
    )
    state = load_state(home)
    if not state:
        raise ConfigError("codex-config is not installed")
    profile = state["profile"]
    installed_skills_root = state_skills_root(state, home, skills_root)
    installed_project_skills_root = state_project_skills_root(
        state, project_skills_root
    )
    config = profile_config(manifest, profile)
    markers = manifest["markers"]
    targets = instruction_targets(home, projects_root, manifest, state.get("instruction_block_sha256", {}))
    layout = instruction_layout(manifest, profile)
    captured_fragments: dict[str, str] = {}
    located_blocks: dict[str, tuple[int, int, str]] = {}
    for name, fragments_for_target in (
        ("global", layout["global_fragments"]),
        ("work", layout["work_fragments"]),
        ("private", layout["private_fragments"]),
        ("projects", layout["projects_fragments"]),
    ):
        if not fragments_for_target:
            continue
        path, begin_key, end_key = targets[name]
        located = locate_block(read_text(path), markers[begin_key], markers[end_key])
        if not located:
            raise ConfigError(f"Installed {name} instruction block is missing")
        located_blocks[name] = located
        parts = parse_fragment_block(located[2], markers[begin_key], markers[end_key])
        if set(parts) != set(fragments_for_target):
            raise ConfigError(f"Installed {name} source markers do not match their managed sources")
        for source, value in parts.items():
            captured_fragments[source] = capture_instruction_path_tokens(
                value, projects_root / "private"
            )
    expected_fragments = {
        item for group in layout.values() for item in group
    }
    if set(captured_fragments) != expected_fragments:
        raise ConfigError("Installed source markers do not match the instruction layout")
    global_located = located_blocks["global"]
    projects_located = located_blocks["projects"]

    # Installed plaintext is not compared with the source. Capturing
    # credentials is an explicit opt-in operation, separate from skill edits.
    capture_secrets = bool(getattr(args, "capture_secrets", False))
    encrypted_names = [
        name for name in config["skills"]
        if encrypted_entry(manifest, name) is not None
    ]

    if args.dry_run:
        print(
            json.dumps(
                {
                    "action": "capture",
                    "profile": profile,
                    "instruction_fragments": sorted(expected_fragments),
                    "skills": list(config["skills"]),
                    "project_skills": list(config.get("project_skills", [])),
                    "secrets_to_encrypt": encrypted_names if capture_secrets else [],
                },
                indent=2,
            )
        )
        return

    manager_root = home / "codex-config"
    restrict_private_directory(manager_root)
    staging_root = manager_root / f"txn-capture-{uuid.uuid4().hex}"
    restrict_private_directory(staging_root)
    staged_skills: dict[str, Path] = {}
    staged_project_skills: dict[str, Path] = {}
    manifest_path = repo_root / "manifest.json"
    public_manifest = load_json(manifest_path)
    journal_written = False
    success = False
    try:
        for skill in config["skills"]:
            installed_root = installed_skills_root / skill
            if not installed_root.is_dir() or is_link_like(installed_root):
                raise ConfigError(f"Installed skill is missing or unsafe: {skill}")
            encrypted = encrypted_entry(manifest, skill)
            staged = staging_root / "captured" / skill
            copy_installed_skill_for_capture(
                installed_root,
                staged,
                encrypted["destination"] if encrypted is not None else None,
                source_skill=skill_source_path(repo_root, skill),
                profile=profile,
            )
            staged_skills[skill] = staged
            if encrypted:
                source_root = skill_source_path(repo_root, skill)
                cipher = encrypted_source_path(repo_root, encrypted["source"])
                try:
                    cipher_relative = cipher.relative_to(source_root)
                except ValueError as exc:
                    raise ConfigError(
                        f"Encrypted source must be inside its skill: {skill}"
                    ) from exc
                staged_cipher = staged / cipher_relative
                staged_cipher.parent.mkdir(parents=True, exist_ok=True)
                if not capture_secrets:
                    shutil.copy2(cipher, staged_cipher)

        for skill in config.get("project_skills", []):
            installed_root = installed_project_skills_root / skill
            if not installed_root.is_dir() or is_link_like(installed_root):
                raise ConfigError(
                    f"Installed repository-scoped skill is missing or unsafe: {skill}"
                )
            staged = staging_root / "captured-project" / skill
            copy_installed_skill_for_capture(
                installed_root, staged, None,
                source_skill=skill_source_path(repo_root, skill, project_scoped=True),
                profile=profile,
            )
            staged_project_skills[skill] = staged
    except Exception:
        if staging_root.exists():
            shutil.rmtree(staging_root)
        raise

    try:
        if capture_secrets and encrypted_names:
            session = PassphraseSession()
            # Confirm the same passphrase can decrypt the source age files.
            # Do not compare plaintext or store hashes.
            for skill in encrypted_names:
                encrypted = encrypted_entry(manifest, skill)
                cipher = encrypted_source_path(repo_root, encrypted["source"])
                session.decrypt(cipher)
            for skill in encrypted_names:
                encrypted = encrypted_entry(manifest, skill)
                raw = relative_path(
                    installed_skills_root / skill, encrypted["destination"]
                )
                ensure_no_links(raw, installed_skills_root)
                if not raw.is_file() or is_link_like(raw):
                    raise ConfigError(f"Installed access file is missing: {skill}")
                cipher = encrypted_source_path(repo_root, encrypted["source"])
                source_root = skill_source_path(repo_root, skill)
                staged_cipher = staged_skills[skill] / cipher.relative_to(source_root)
                encrypt_file(session, raw, staged_cipher)

        backups = staging_root / "backups"
        fragment_names = sorted(expected_fragments)
        for index, source in enumerate(fragment_names):
            backup_optional_file(
                relative_path(repo_root, source),
                backups / "fragments" / f"{index}.bin",
            )
        backup_optional_file(manifest_path, backups / "manifest.json")
        state_existed = backup_optional_file(state_path(home), backups / "state.json")
        backup_root = staging_root / "source-backup"
        backup_root.mkdir(parents=True, exist_ok=True)
        project_backup_root = staging_root / "project-source-backup"
        project_backup_root.mkdir(parents=True, exist_ok=True)
        write_json(
            staging_root / "journal.json",
            {
                "schema_version": 1,
                "phase": "prepared",
                "operation": "capture",
                "repo_root": str(repo_root),
                "skills_source_root": str(skills_repository_root(repo_root)),
                "home": str(home),
                "projects_root": str(projects_root),
                "project_root": str(project_root),
                "state_existed": state_existed,
                "fragments": fragment_names,
                "skills": {skill: True for skill in config["skills"]},
                "project_skills": {
                    skill: True for skill in config.get("project_skills", [])
                },
            },
        )
        journal_written = True

        for source, value in captured_fragments.items():
            atomic_write_text(relative_path(repo_root, source), value)
        for skill, staged in staged_skills.items():
            source_root = skill_source_path(repo_root, skill)
            backup = backup_root / skill
            transfer_directory(source_root, backup, staging_root)
            transfer_directory(staged, source_root, staging_root)
        for skill, staged in staged_project_skills.items():
            source_root = skill_source_path(repo_root, skill, project_scoped=True)
            backup = project_backup_root / skill
            transfer_directory(source_root, backup, staging_root)
            transfer_directory(staged, source_root, staging_root)

        # Only instruction fragments and skill ciphertext are captured.
        # Do not write dynamically discovered access metadata into public Git.
        write_json(manifest_path, public_manifest)
        validate_source(repo_root, manifest)
        refreshed = load_manifest(repo_root)
        state.update(
            {
                "source_revision": source_revision(repo_root),
                "source_fingerprint": source_fingerprint(repo_root, refreshed, profile),
                "global_block_sha256": sha256_text(global_located[2]),
                "projects_block_sha256": sha256_text(projects_located[2]),
                "instruction_block_sha256": {
                    name: sha256_text(located[2])
                    for name, located in located_blocks.items()
                },
                "skills_root": str(installed_skills_root),
                "skills": {
                    name: {"files": tree_hashes(installed_skills_root / name)}
                    for name in config["skills"]
                },
                "project_skills_root": str(installed_project_skills_root),
                "project_skills": {
                    name: {
                        "files": tree_hashes(installed_project_skills_root / name)
                    }
                    for name in config.get("project_skills", [])
                },
            }
        )
        write_json(state_path(home), state)
        mark_transaction_committed(staging_root)
        success = True
    except Exception:
        if journal_written:
            recover_transactions(
                manager_root, home, projects_root, repo_root, project_root
            )
        raise
    finally:
        if staging_root.exists() and (success or not journal_written):
            shutil.rmtree(staging_root)
    print(f"Captured installed profile '{profile}' into the repository")



def remove_block(text: str, begin: str, end: str) -> str:
    located = locate_block(text, begin, end)
    if not located:
        return canonical_text(text) if text.strip() else ""
    start, stop, _ = located
    return join_sections(text[:start], text[stop:])


@role_operation
def remove_command(args: argparse.Namespace) -> None:
    repo_root = args.repo.resolve()
    home = args.home.resolve()
    projects_root = args.projects_root.resolve()
    skills_root = args.skills_root.resolve()
    project_root = resolve_project_root(args, repo_root)
    project_skills_root = project_root / ".agents" / "skills"
    manifest = load_manifest(repo_root, base_only=True)
    validate_target_locations(
        home, projects_root, skills_root, project_root
    )
    state = load_state(home)
    role_plan = plan_agent_roles(repo_root, manifest, home, remove=True)
    if not state:
        if role_plan["changed"]:
            if not args.dry_run:
                run_role_transaction(args, role_plan)
            print(json.dumps({"action": "remove", "agent_roles_changed": [
                path.relative_to(home).as_posix() for path in role_plan["changed"]
            ], "dry_run": args.dry_run}, indent=2))
            return
        print("codex-config is not installed")
        return
    installed_skills_root = state_skills_root(state, home, skills_root)
    installed_project_skills_root = state_project_skills_root(
        state, project_skills_root
    )
    markers = manifest["markers"]
    global_path = home / "AGENTS.md"
    projects_path = projects_root / "AGENTS.md"
    targets = instruction_targets(home, projects_root, manifest, state.get("instruction_block_sha256", {}))
    instruction_hashes = state.get("instruction_block_sha256", {})
    if not args.force:
        if current_block_hash(
            global_path, markers["global_begin"], markers["global_end"]
        ) != state.get("global_block_sha256"):
            raise ConfigError(
                "The installed global Codex block has local edits; run capture first"
            )
        if current_block_hash(
            projects_path, markers["projects_begin"], markers["projects_end"]
        ) != state.get("projects_block_sha256"):
            raise ConfigError(
                "The installed Projects AGENTS block has local edits; run capture first"
            )
        for name in ("work", "private"):
            if name in instruction_hashes:
                path, begin_key, end_key = targets[name]
                if current_block_hash(path, markers[begin_key], markers[end_key]) != instruction_hashes[name]:
                    raise ConfigError(f"The installed {name} instructions have local edits; run capture first")
        for skill, entry in state.get("skills", {}).items():
            check_target_unchanged(
                installed_skills_root / skill, entry.get("files"), False
            )
        for skill, entry in state.get("project_skills", {}).items():
            check_target_unchanged(
                installed_project_skills_root / skill, entry.get("files"), False
            )
    if args.dry_run:
        print(
            json.dumps(
                {
                    "action": "remove",
                    "profile": state["profile"],
                    "agent_roles_changed": [path.relative_to(home).as_posix() for path in role_plan["changed"]],
                    "skills_root": str(installed_skills_root),
                    "skills": sorted(state.get("skills", {})),
                    "project_skills_root": str(installed_project_skills_root),
                    "project_skills": sorted(state.get("project_skills", {})),
                },
                indent=2,
            )
        )
        return

    manager_root = home / "codex-config"
    restrict_private_directory(manager_root)
    staging_root = manager_root / f"txn-remove-{uuid.uuid4().hex}"
    restrict_private_directory(staging_root)
    journal_written = False
    success = False
    try:
        backups = staging_root / "backups"
        global_existed = backup_optional_file(
            global_path, backups / "global-agents.bin"
        )
        projects_existed = backup_optional_file(
            projects_path, backups / "projects-agents.bin"
        )
        extra_instruction_files = {}
        for name in ("work", "private"):
            if name not in instruction_hashes:
                continue
            path = targets[name][0]
            existed = backup_optional_file(path, backups / f"{name}-agents.bin")
            extra_instruction_files[name] = {"path": str(path), "existed": existed}
        state_existed = backup_optional_file(state_path(home), backups / "state.json")
        role_backups = backup_agent_roles(role_plan, staging_root, home)
        skill_existence = {
            skill: (installed_skills_root / skill).exists()
            for skill in state.get("skills", {})
        }
        project_skill_existence = {
            skill: (installed_project_skills_root / skill).exists()
            for skill in state.get("project_skills", {})
        }
        write_json(
            staging_root / "journal.json",
            {
                "schema_version": 1,
                "phase": "prepared",
                "operation": "remove",
                "repo_root": str(repo_root),
                "home": str(home),
                "projects_root": str(projects_root),
                "project_root": str(project_root),
                "global_existed": global_existed,
                "projects_existed": projects_existed,
                "instruction_files": extra_instruction_files,
                "state_existed": state_existed,
                **role_backups,
                "skills_root": str(installed_skills_root),
                "skills": skill_existence,
                "project_skills_root": str(installed_project_skills_root),
                "project_skills": project_skill_existence,
            },
        )
        journal_written = True
        for skill in state.get("skills", {}):
            target = installed_skills_root / skill
            require_within(target, installed_skills_root)
            if target.exists():
                backup = staging_root / "skills" / skill
                backup.parent.mkdir(parents=True, exist_ok=True)
                transfer_directory(target, backup, staging_root)
        for skill in state.get("project_skills", {}):
            target = installed_project_skills_root / skill
            require_within(target, installed_project_skills_root)
            if target.exists():
                backup = staging_root / "project-skills" / skill
                backup.parent.mkdir(parents=True, exist_ok=True)
                transfer_directory(target, backup, staging_root)
        new_global = remove_block(
            read_text(global_path) if global_path.exists() else "",
            markers["global_begin"],
            markers["global_end"],
        )
        new_projects = remove_block(
            read_text(projects_path) if projects_path.exists() else "",
            markers["projects_begin"],
            markers["projects_end"],
        )
        if new_global:
            atomic_write_text(global_path, new_global)
        else:
            global_path.unlink(missing_ok=True)
        if new_projects:
            atomic_write_text(projects_path, new_projects)
        else:
            projects_path.unlink(missing_ok=True)
        for name in extra_instruction_files:
            path, begin_key, end_key = targets[name]
            new_text = remove_block(
                read_text(path) if path.exists() else "",
                markers[begin_key], markers[end_key],
            )
            if new_text:
                atomic_write_text(path, new_text)
            else:
                path.unlink(missing_ok=True)
        apply_agent_role_plan(role_plan, home)
        state_path(home).unlink(missing_ok=True)
        mark_transaction_committed(staging_root)
        success = True
    except Exception:
        if journal_written:
            recover_transactions(
                manager_root, home, projects_root, repo_root, project_root, roles_locked=True
            )
        raise
    finally:
        if staging_root.exists() and (success or not journal_written):
            shutil.rmtree(staging_root)
    if manager_root.exists() and not any(manager_root.iterdir()):
        manager_root.rmdir()
    print("Removed codex-config managed content")


def sync_instructions_command(args: argparse.Namespace) -> None:
    """Refresh only instruction documents and their ownership hashes."""
    repo_root = args.repo.resolve()
    home = args.home.resolve()
    projects_root = args.projects_root.resolve()
    project_root = resolve_project_root(args, repo_root)
    manager_root = home / "codex-config"
    validate_target_locations(home, projects_root, args.skills_root.resolve(), project_root)
    manifest = load_manifest(repo_root, base_only=True)
    layout = instruction_layout(manifest, args.profile)
    markers = manifest["markers"]
    for group in layout.values():
        for item in group:
            source = relative_path(repo_root, item)
            ensure_no_links(source, repo_root)
            if not source.is_file():
                raise ConfigError(f"Missing instruction fragment: {item}")
    private_root = projects_root / "private"
    blocks = render_instruction_blocks(repo_root, manifest, private_root, args.profile)
    state = load_state(home)
    targets = instruction_targets(home, projects_root, manifest, (state or {}).get("instruction_block_sha256", {}))
    if state is not None and state["profile"] != args.profile:
        raise ConfigError(
            f"Installed profile is '{state['profile']}'; sync-instructions does not switch skill profiles"
        )
    installed_hashes = state.get("instruction_block_sha256", {}) if state else {}
    if state and not installed_hashes:
        installed_hashes = {
            "global": state.get("global_block_sha256"),
            "projects": state.get("projects_block_sha256"),
        }
    _current, updated = plan_instruction_changes(
        repo_root, manifest, args.profile, private_root, targets,
        blocks, installed_hashes, bool(args.force),
    )
    if args.dry_run:
        print(json.dumps({
            "action": "sync-instructions",
            "profile": args.profile,
            "files_changed": {
                name: canonical_text(read_text(targets[name][0]) if targets[name][0].exists() else "") != canonical_text(value)
                for name, value in updated.items()
            },
            "skills_touched": False,
            "auth_touched": False,
            "config_touched": False,
            "roles_touched": False,
        }, indent=2))
        return

    if state is None:
        state = {
            "schema_version": 1,
            "profile": args.profile,
            "source_revision": source_revision(repo_root),
            "source_fingerprint": source_fingerprint(repo_root, manifest, args.profile),
            "global_block_sha256": sha256_text(blocks.get("global", "")),
            "projects_block_sha256": sha256_text(blocks.get("projects", "")),
            "skills_root": str(args.skills_root.resolve()),
            "skills": {},
            "project_skills_root": str(resolve_project_root(args, repo_root) / ".agents" / "skills"),
            "project_skills": {},
        }
    elif state.get("profile") is not None and args.profile != state["profile"]:
        raise ConfigError(
            f"Installed profile is '{state['profile']}'; sync-instructions does not switch skill profiles"
        )

    restrict_private_directory(manager_root)
    transaction = manager_root / f"txn-sync-instructions-{uuid.uuid4().hex}"
    restrict_private_directory(transaction)
    backups = transaction / "backups"
    file_entries: list[dict[str, Any]] = []
    state_existed = False
    journal_written = False
    success = False
    try:
        for index, name in enumerate(updated):
            path = targets[name][0]
            ensure_no_links(path, home if path.is_relative_to(home) else projects_root)
            existed = backup_optional_file(path, backups / f"instruction-{index}.bin")
            file_entries.append({"path": str(path), "existed": existed})
        state_existed = backup_optional_file(state_path(home), backups / "state.json")
        write_json(transaction / "journal.json", {
            "schema_version": 1,
            "phase": "prepared",
            "operation": "sync-instructions",
            "repo_root": str(repo_root),
            "home": str(home),
            "projects_root": str(projects_root),
            "project_root": str(project_root),
            "files": file_entries,
            "state_existed": state_existed,
            "skills": {},
            "project_skills": {},
        })
        journal_written = True
        for name, value in updated.items():
            write_instruction_document(targets[name][0], value)
        state.update({
            "source_revision": source_revision(repo_root),
            "source_fingerprint": source_fingerprint(repo_root, manifest, state["profile"]),
            "instruction_block_sha256": {
                name: sha256_text(block) for name, block in blocks.items()
            },
            "global_block_sha256": sha256_text(blocks.get("global", "")),
            "projects_block_sha256": sha256_text(blocks.get("projects", "")),
        })
        write_json(state_path(home), state)
        mark_transaction_committed(transaction)
        success = True
    except Exception:
        if journal_written:
            recover_transactions(
                manager_root, home, projects_root, repo_root, project_root,
            )
        raise
    finally:
        if transaction.exists() and (success or not journal_written):
            shutil.rmtree(transaction)
    print(f"Synchronized codex-config instructions for '{args.profile}'")



def validate_source(repo_root: Path, manifest: dict[str, Any]) -> None:
    desired_agent_roles(repo_root, manifest)
    markers = manifest["markers"]
    marker_values = [
        markers[key]
        for key in ("global_begin", "global_end", "projects_begin", "projects_end")
    ]
    if len(marker_values) != len(set(marker_values)):
        raise ConfigError("Managed markers must be unique")
    all_skills: set[str] = set()
    all_project_skills: set[str] = set()
    for name, config in manifest["profiles"].items():
        layout = instruction_layout(manifest, name)
        for entries in layout.values():
            for item in entries:
                path = relative_path(repo_root, item)
                ensure_no_links(path, repo_root)
                if not path.is_file() or is_link_like(path):
                    raise ConfigError(f"Missing or unsafe instruction source: {item}")
                content = read_text(path)
                if ROUTING_BEGIN in content or ROUTING_END in content:
                    raise ConfigError(f"Base instructions must not contain routing markers: {item}")
        if any(item in layout["work_fragments"] for item in ("private/AGENTS.md", "profiles/private/AGENTS.md")):
            raise ConfigError("Work instructions must not include the private account source")
        if not isinstance(config, dict):
            raise ConfigError(f"Invalid profile: {name}")
        for group in ("global_fragments", "projects_fragments"):
            values = layout[group]
            if not isinstance(values, list) or not values:
                raise ConfigError(f"Profile {name} has no {group}")
            for item in values:
                path = relative_path(repo_root, item)
                ensure_no_links(path, repo_root)
                if not path.is_file() or is_link_like(path):
                    raise ConfigError(f"Missing or unsafe source file: {item}")
                content = read_text(path)
                if ROUTING_BEGIN in content or ROUTING_END in content:
                    raise ConfigError(
                        f"Base instructions must not contain routing markers: {item}"
                    )
        skills = config.get("skills")
        if not isinstance(skills, list):
            raise ConfigError(f"Profile {name} has invalid skills")
        all_skills.update(skills)
        project_skills = config.get("project_skills", [])
        if not isinstance(project_skills, list):
            raise ConfigError(f"Profile {name} has invalid project_skills")
        all_project_skills.update(project_skills)

    source_repo = (
        skills_repository_root(repo_root)
        if (all_skills or all_project_skills)
        else repo_root
    )
    if source_repo != repo_root:
        catalog = load_json(source_repo / "skills-manifest.json")
        declared = set(catalog["skills"])
        missing = (all_skills | all_project_skills) - declared
        if missing:
            raise ConfigError(
                f"codex-skills catalog omits configured skills: {sorted(missing)}"
            )

    for skill in sorted(all_skills):
        source = skill_source_path(repo_root, skill)
        if not source.is_dir() or is_link_like(source):
            raise ConfigError(f"Missing or unsafe source skill: {skill}")
        if not (source / "SKILL.md").is_file():
            raise ConfigError(f"Skill has no SKILL.md: {skill}")
        skill_profile_sources(source)
        if (source / "access.yml").exists():
            raise ConfigError(
                f"Plaintext access.yml is forbidden in the repository: {skill}"
            )

    for skill in sorted(all_project_skills):
        source = skill_source_path(repo_root, skill, project_scoped=True)
        if not source.is_dir() or is_link_like(source):
            raise ConfigError(
                f"Missing or unsafe repository-scoped source skill: {skill}"
            )
        if not (source / "SKILL.md").is_file():
            raise ConfigError(f"Repository-scoped skill has no SKILL.md: {skill}")
        skill_profile_sources(source)
        if (source / "access.yml").exists():
            raise ConfigError(
                f"Plaintext access.yml is forbidden in repository-scoped skill: {skill}"
            )

    for skill, encrypted in manifest.get("encrypted_files", {}).items():
        if skill not in all_skills:
            raise ConfigError(f"Encrypted file belongs to an unmanaged skill: {skill}")
        cipher = encrypted_source_path(repo_root, encrypted["source"])
        source_root = skill_source_path(repo_root, skill)
        try:
            cipher.relative_to(source_root)
        except ValueError as exc:
            raise ConfigError(
                f"Encrypted source must be inside its skill: {skill}"
            ) from exc
        ensure_no_links(cipher, source_repo)
        if not cipher.is_file() or is_link_like(cipher):
            raise ConfigError(f"Encrypted source is missing or unsafe: {cipher}")
        with cipher.open("rb") as handle:
            if handle.readline().strip() != b"age-encryption.org/v1":
                raise ConfigError(f"Encrypted source is not an age file: {cipher}")



def validate_command(args: argparse.Namespace) -> None:
    repo_root = args.repo.resolve()
    manifest = load_manifest(repo_root, base_only=args.base_only)
    if args.base_only:
        base = dict(manifest)
        base["profiles"] = {
            name: {**config, "skills": [], "project_skills": []}
            for name, config in manifest["profiles"].items()
        }
        base["encrypted_files"] = {}
        validate_source(repo_root, base)
        print("Base source validation passed (private skills source omitted)")
        return
    validate_source(repo_root, manifest)
    print("Source validation passed")


def update_command(args: argparse.Namespace) -> None:
    repo_root = args.repo.resolve()
    if not args.dry_run:
        ensure_skills_checkout(repo_root)
    skill_repo = skills_repository_root(repo_root)
    repositories = [repo_root]
    if skill_repo != repo_root:
        repositories.append(skill_repo)
    if args.dry_run:
        print(
            json.dumps(
                {
                    "action": "update",
                    "repository_fetch": [str(path) for path in repositories],
                    "repository_pull": [
                        f"would run git pull --ff-only in {path}"
                        for path in repositories
                    ],
                },
                indent=2,
            )
        )
        install_command(args)
        return

    # Fetch each checkout first. A failed fetch must not be mistaken for an
    # up-to-date remote, and no worktree mutation should occur before both
    # repositories are confirmed reachable and clean.
    for checkout in repositories:
        subprocess.run(
            ["git", "-C", str(checkout), "fetch"],
            check=True,
        )
    for checkout in repositories:
        status = subprocess.run(
            ["git", "-C", str(checkout), "status", "--porcelain"],
            capture_output=True,
            text=True,
        )
        if status.returncode != 0:
            raise ConfigError(f"Repository is not a Git checkout: {checkout}")
        if status.stdout.strip():
            raise ConfigError(
                f"Repository has local changes; commit or discard them before update: {checkout}"
            )
    for checkout in repositories:
        subprocess.run(
            ["git", "-C", str(checkout), "pull", "--ff-only"], check=True
        )
    install_command(args)



def default_codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured) if configured else Path.home() / ".codex"


def default_skills_root() -> Path:
    return Path.home() / ".agents" / "skills"


def add_location_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--home", type=Path, default=default_codex_home())
    parser.add_argument("--projects-root", type=Path, default=Path.home() / "Projects")
    parser.add_argument("--skills-root", type=Path, default=default_skills_root())
    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Project directory for project-scoped skills; required for unattended installation",
    )


def add_install_arguments(parser: argparse.ArgumentParser) -> None:
    add_location_arguments(parser)
    parser.add_argument("--profile", "-Profile", required=True)
    parser.add_argument("--dry-run", "-DryRun", action="store_true")
    parser.add_argument("--force", "-Force", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    install = subparsers.add_parser("install")
    add_install_arguments(install)
    install.set_defaults(handler=install_command)

    status = subparsers.add_parser("status")
    add_location_arguments(status)
    status.set_defaults(handler=status_command)

    capture = subparsers.add_parser("capture")
    add_location_arguments(capture)
    capture.add_argument("--dry-run", "-DryRun", action="store_true")
    capture.add_argument(
        "--capture-secrets", "-CaptureSecrets", action="store_true",
        help="Explicitly re-encrypt installed access.yml values into private age sources",
    )
    capture.set_defaults(handler=capture_command)

    remove = subparsers.add_parser("remove")
    add_location_arguments(remove)
    remove.add_argument("--dry-run", "-DryRun", action="store_true")
    remove.add_argument("--force", "-Force", action="store_true")
    remove.set_defaults(handler=remove_command)

    sync_instructions = subparsers.add_parser(
        "sync-instructions", help="Refresh only managed instruction documents"
    )
    add_location_arguments(sync_instructions)
    sync_instructions.add_argument("--profile", "-Profile", choices=("work", "private"), required=True)
    sync_instructions.add_argument("--dry-run", "-DryRun", action="store_true")
    sync_instructions.add_argument("--force", "-Force", action="store_true")
    sync_instructions.set_defaults(handler=sync_instructions_command)

    sync_roles = subparsers.add_parser("sync-roles", help="Refresh only manifest-declared global agent roles")
    add_location_arguments(sync_roles)
    sync_roles.add_argument("--dry-run", "-DryRun", action="store_true")
    sync_roles.set_defaults(handler=sync_roles_command)

    validate = subparsers.add_parser("validate")
    validate.add_argument("--repo", type=Path, default=REPO_ROOT)
    validate.add_argument("--base-only", "-BaseOnly", action="store_true")
    validate.set_defaults(handler=validate_command)

    update = subparsers.add_parser("update")
    add_install_arguments(update)
    update.set_defaults(handler=update_command)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "validate":
            args.handler(args)
            return 0

        repo_root = args.repo.resolve()
        home = args.home.resolve()
        projects_root = args.projects_root.resolve()
        skills_root = args.skills_root.resolve()
        if args.command in {"install", "update"}:
            select_project_root(args, repo_root, home)
        project_root = resolve_project_root(args, repo_root)
        manager_root = home / "codex-config"
        dry_run = bool(getattr(args, "dry_run", False))
        if dry_run:
            if manager_root.exists():
                ensure_no_links(manager_root, home)
                interrupted = list(manager_root.glob("txn-*"))
                if interrupted:
                    raise ConfigError(
                        "An interrupted transaction must be recovered before dry-run"
                    )
            if args.command == "sync-instructions":
                validate_target_locations(home, projects_root, skills_root, project_root)
            args.handler(args)
            return 0

        if args.command == "status" and not manager_root.exists():
            args.handler(args)
            return 0

        if args.command == "sync-roles":
            validate_role_locations(home)
        else:
            validate_target_locations(home, projects_root, skills_root, project_root)
        restrict_private_directory(manager_root)
        with ManagerLock(manager_root):
            if args.command in {"sync-instructions", "sync-roles"}:
                for transaction in manager_root.glob("txn-*"):
                    journal = transaction / "journal.json"
                    ensure_no_links(journal, manager_root)
                    if journal.is_file():
                        pending = load_json(journal)
                        if pending.get("phase") == "prepared" and pending.get("operation") != args.command:
                            raise ConfigError("An interrupted full lifecycle operation must be recovered before a focused sync")
            recover_transactions(
                manager_root, home, projects_root, repo_root, project_root
            )
            args.handler(args)
        return 0
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print(f"error: command failed with exit code {exc.returncode}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
