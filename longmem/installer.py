"""Installer, uninstaller, and client adapter configurations for LongMem."""
from __future__ import annotations

import json
import shlex
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from longmem.blocks import (
    has_managed_block,
    remove_managed_block,
    upsert_managed_block,
)
from longmem.constants import (
    AGY_GROUPED_HOOK_EVENTS,
    AGY_HOOK_EVENTS,
    CLAUDE_HOOK_EVENTS,
    CODEX_HOOK_EVENTS,
    INSTRUCTIONS_BLOCK,
    PACKAGE_VERSION,
    SUPPORTED_CLIENTS,
)
from longmem.io import atomic_write_text, file_size, read_text, remove_path


class ConfigurationError(ValueError):
    """Raised when configuration cannot be parsed or updated safely."""


def detect_clients(base_dir: Path | None = None) -> list[str]:
    """Detect available clients on system or in base_dir."""
    detected: list[str] = []
    base = base_dir or Path.home()

    # Check claude
    if shutil.which("claude") or (base / ".claude").is_dir():
        detected.append("claude-code")

    # Check codex
    if shutil.which("codex") or (base / ".codex").is_dir():
        detected.append("codex")

    # Check agy
    if (
        shutil.which("agy")
        or (base / ".gemini" / "config").is_dir()
        or (base / ".gemini" / "antigravity-cli").is_dir()
    ):
        detected.append("agy")

    return detected if detected else list(SUPPORTED_CLIENTS)


def normalize_clients(clients: list[str] | tuple[str, ...]) -> list[str]:
    """Validate and normalize client names."""
    if not isinstance(clients, (list, tuple)):
        raise TypeError("clients must be a list of supported client names")

    normalized: list[str] = []
    for raw in clients:
        c = raw.strip().lower()
        if c not in SUPPORTED_CLIENTS:
            supported = ", ".join(SUPPORTED_CLIENTS)
            raise ValueError(f"unsupported client {raw!r}; choose from {supported}")
        if c not in normalized:
            normalized.append(c)

    if not normalized:
        raise ValueError("at least one client is required")
    return normalized


def read_json_file(path: Path) -> dict[str, Any]:
    """Read a JSON object from file."""
    if not path.exists():
        return {}
    content = read_text(path)
    if content is None or not content.strip():
        return {}
    try:
        data = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"configuration {path} is not valid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ConfigurationError(f"configuration {path} must contain a JSON object")
    return data


def write_json_file(path: Path, data: dict[str, Any]) -> None:
    """Write data as formatted JSON atomically."""
    atomic_write_text(path, json.dumps(data, indent=2) + "\n")


def is_longmem_handler(handler: Any, client: str) -> bool:
    """Check whether a hook handler is managed by longmem."""
    if not isinstance(handler, dict) or handler.get("type") != "command":
        return False

    command = str(handler.get("command") or "")
    args = handler.get("args")
    args_str = " ".join(str(a) for a in args) if isinstance(args, list) else ""
    full_cmd = f"{command} {args_str}".replace("\\", "/")

    return ("longmem/runtime.py" in full_cmd or ".longmem/runtime.py" in full_cmd) and (
        f"--hook {client}" in full_cmd or f"--longmem-hook {client}" in full_cmd or client in full_cmd
    )


def is_longmem_hook_group(group: Any, client: str) -> bool:
    """Check whether a hook group contains a longmem handler."""
    if not isinstance(group, dict):
        return False
    hooks = group.get("hooks")
    if not isinstance(hooks, list):
        return False
    return any(is_longmem_handler(h, client) for h in hooks)


def _install_client_hooks(
    config_path: Path,
    events: tuple[str, ...],
    client: str,
    handler_factory: Any,
) -> None:
    """Safely install hooks into a client configuration file without touching others."""
    config = read_json_file(config_path)
    hooks = config.get("hooks")
    if hooks is None or not isinstance(hooks, dict):
        hooks = {}
        config["hooks"] = hooks

    for event in events:
        raw_groups = hooks.get(event)
        groups = list(raw_groups) if isinstance(raw_groups, list) else []
        # Keep non-longmem groups
        filtered = [g for g in groups if not is_longmem_hook_group(g, client)]
        filtered.append({"hooks": [handler_factory(event)]})
        hooks[event] = filtered

    write_json_file(config_path, config)


def _uninstall_client_hooks(
    config_path: Path,
    events: tuple[str, ...],
    client: str,
) -> None:
    """Safely remove only longmem hooks from a client configuration file."""
    if not config_path.exists():
        return
    config = read_json_file(config_path)
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        return

    for event in events:
        raw_groups = hooks.get(event)
        if not isinstance(raw_groups, list):
            continue
        filtered = [g for g in raw_groups if not is_longmem_hook_group(g, client)]
        if filtered:
            hooks[event] = filtered
        else:
            hooks.pop(event, None)

    if not hooks:
        config.pop("hooks", None)

    if not config:
        remove_path(config_path)
    else:
        write_json_file(config_path, config)


def update_managed_file(path: Path, block: str) -> None:
    """Update or add a managed block in a markdown or text file."""
    current = read_text(path)
    updated = upsert_managed_block(current, block)
    atomic_write_text(path, updated)


def remove_managed_file_block(path: Path) -> None:
    """Remove a managed block from a file. If file becomes empty, delete it."""
    if not path.exists():
        return
    current = read_text(path)
    updated = remove_managed_block(current)
    if updated is None:
        return
    if not updated.strip():
        remove_path(path)
    else:
        atomic_write_text(path, updated)


def _template_path(name: str) -> Path:
    """Get the path to a template file."""
    return Path(__file__).resolve().parent / "templates" / name


def _copy_skill_templates(dest_dir: Path) -> None:
    """Copy skill markdown and openai metadata into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_template_path("SKILL.md"), dest_dir / "SKILL.md")
    agents_dir = dest_dir / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(_template_path("agents/openai.yaml"), agents_dir / "openai.yaml")


# --- Claude Code adapter ---

def install_claude_hooks(base_dir: Path, runtime_path: str) -> None:
    """Install Claude Code lifecycle hooks."""
    config_path = base_dir / ".claude" / "settings.json"

    def make_handler(event_name: str) -> dict[str, Any]:
        return {
            "type": "command",
            "command": "python3",
            "args": [runtime_path, "--hook", "claude-code"],
            "timeout": 3,
        }

    _install_client_hooks(config_path, CLAUDE_HOOK_EVENTS, "claude-code", make_handler)


def uninstall_claude_hooks(base_dir: Path) -> None:
    """Uninstall Claude Code hooks."""
    config_path = base_dir / ".claude" / "settings.json"
    _uninstall_client_hooks(config_path, CLAUDE_HOOK_EVENTS, "claude-code")


# --- Codex adapter ---

def install_codex_hooks(base_dir: Path, runtime_path: str) -> None:
    """Install Codex lifecycle hooks."""
    config_path = base_dir / ".codex" / "hooks.json"

    def make_handler(event_name: str) -> dict[str, Any]:
        cmd_unix = f"python3 {shlex.quote(runtime_path)} --hook codex"
        win_runtime = runtime_path.replace("/", "\\")
        cmd_win = f'python "{win_runtime}" --hook codex'
        return {
            "type": "command",
            "command": cmd_unix,
            "commandWindows": cmd_win,
            "timeout": 3,
        }

    _install_client_hooks(config_path, CODEX_HOOK_EVENTS, "codex", make_handler)


def uninstall_codex_hooks(base_dir: Path) -> None:
    """Uninstall Codex hooks."""
    config_path = base_dir / ".codex" / "hooks.json"
    _uninstall_client_hooks(config_path, CODEX_HOOK_EVENTS, "codex")


# --- Antigravity CLI (agy) adapter ---

def agy_hooks_path(base_dir: Path, *, is_global: bool = False) -> Path:
    """Return the hooks.json path for Antigravity CLI."""
    if is_global:
        return base_dir / ".gemini" / "config" / "hooks.json"
    return base_dir / ".agents" / "hooks.json"


def _has_agy_event_handler(entry: Mapping[str, Any], event: str) -> bool:
    """Check whether an agy hook entry contains a LongMem handler for event."""
    handlers = entry.get(event)
    if not isinstance(handlers, list):
        return False
    if event in AGY_GROUPED_HOOK_EVENTS:
        return any(is_longmem_hook_group(g, "agy") for g in handlers)
    return any(is_longmem_handler(h, "agy") for h in handlers)


def is_longmem_agy_entry(entry: Any) -> bool:
    """Check whether a named agy hook entry belongs to LongMem."""
    if not isinstance(entry, dict):
        return False
    return any(_has_agy_event_handler(entry, ev) for ev in AGY_HOOK_EVENTS)


def is_agy_hooks_installed(config_path: Path) -> bool:
    """Check whether all LongMem agy hooks are installed in hooks.json."""
    if not config_path.exists():
        return False
    config = read_json_file(config_path)
    entry = config.get("longmem")
    if not isinstance(entry, dict):
        return False
    return all(_has_agy_event_handler(entry, ev) for ev in AGY_HOOK_EVENTS)


def install_agy_hooks(base_dir: Path, runtime_path: str, *, is_global: bool = False) -> None:
    """Install Antigravity CLI lifecycle hooks."""
    config_path = agy_hooks_path(base_dir, is_global=is_global)
    config = read_json_file(config_path)
    handler = {
        "type": "command",
        "command": f"python3 {shlex.quote(runtime_path)} --hook agy",
        "timeout": 3,
    }
    entry: dict[str, Any] = {}
    for event in AGY_HOOK_EVENTS:
        if event in AGY_GROUPED_HOOK_EVENTS:
            entry[event] = [{"matcher": "*", "hooks": [dict(handler)]}]
        else:
            entry[event] = [dict(handler)]

    config["longmem"] = entry
    write_json_file(config_path, config)


def uninstall_agy_hooks(base_dir: Path, *, is_global: bool = False) -> None:
    """Uninstall Antigravity CLI hooks without disturbing other named hooks."""
    config_path = agy_hooks_path(base_dir, is_global=is_global)
    if not config_path.exists():
        return
    config = read_json_file(config_path)
    if not is_longmem_agy_entry(config.get("longmem")):
        return
    config.pop("longmem", None)
    if not config:
        remove_path(config_path)
    else:
        write_json_file(config_path, config)


# --- Global Init / Status / Uninstall ---

def init_global(
    clients: list[str] | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """Initialize LongMem globally for all repositories."""
    user_home = (home or Path.home()).resolve()
    target_clients = normalize_clients(clients if clients is not None else detect_clients(user_home))

    # 1. Install global runtime script
    runtime_dest = user_home / ".longmem" / "runtime.py"
    runtime_dest.parent.mkdir(parents=True, exist_ok=True)
    src_runtime = Path(__file__).resolve().parent / "runtime.py"
    shutil.copy2(src_runtime, runtime_dest)
    runtime_dest.chmod(0o755)

    # 2. Install global skills
    agents_skill_dir = user_home / ".agents" / "skills" / "longmem"
    _copy_skill_templates(agents_skill_dir)

    claude_skill_dir = user_home / ".claude" / "skills" / "longmem"
    _copy_skill_templates(claude_skill_dir)

    codex_skill_dir = user_home / ".codex" / "skills" / "longmem"
    _copy_skill_templates(codex_skill_dir)

    agy_skill_dir = user_home / ".gemini" / "config" / "skills" / "longmem"
    _copy_skill_templates(agy_skill_dir)

    # 3. Client hooks & instructions
    installed_clients: list[str] = []

    if "claude-code" in target_clients:
        install_claude_hooks(user_home, str(runtime_dest))
        update_managed_file(user_home / ".claude" / "CLAUDE.md", INSTRUCTIONS_BLOCK)
        installed_clients.append("claude-code")
    else:
        uninstall_claude_hooks(user_home)
        remove_managed_file_block(user_home / ".claude" / "CLAUDE.md")

    if "codex" in target_clients:
        install_codex_hooks(user_home, str(runtime_dest))
        update_managed_file(user_home / ".codex" / "AGENTS.md", INSTRUCTIONS_BLOCK)
        if (user_home / ".agents").is_dir() or (user_home / ".agents" / "AGENTS.md").exists():
            update_managed_file(user_home / ".agents" / "AGENTS.md", INSTRUCTIONS_BLOCK)
        installed_clients.append("codex")
    else:
        uninstall_codex_hooks(user_home)
        remove_managed_file_block(user_home / ".codex" / "AGENTS.md")
        remove_managed_file_block(user_home / ".agents" / "AGENTS.md")

    if "agy" in target_clients:
        install_agy_hooks(user_home, str(runtime_dest), is_global=True)
        update_managed_file(user_home / ".gemini" / "GEMINI.md", INSTRUCTIONS_BLOCK)
        installed_clients.append("agy")
    else:
        uninstall_agy_hooks(user_home, is_global=True)
        remove_managed_file_block(user_home / ".gemini" / "GEMINI.md")

    # 4. Manifest
    manifest = {
        "version": PACKAGE_VERSION,
        "scope": "global",
        "clients": installed_clients,
        "runtime": str(runtime_dest),
        "skills": [
            str(agents_skill_dir / "SKILL.md"),
            str(claude_skill_dir / "SKILL.md"),
            str(codex_skill_dir / "SKILL.md"),
            str(agy_skill_dir / "SKILL.md"),
        ],
    }
    write_json_file(user_home / ".longmem" / "install.json", manifest)
    return manifest


def uninstall_global(home: Path | None = None, purge: bool = False) -> None:
    """Uninstall LongMem globally."""
    user_home = (home or Path.home()).resolve()

    uninstall_claude_hooks(user_home)
    remove_managed_file_block(user_home / ".claude" / "CLAUDE.md")

    uninstall_codex_hooks(user_home)
    remove_managed_file_block(user_home / ".codex" / "AGENTS.md")
    remove_managed_file_block(user_home / ".agents" / "AGENTS.md")

    uninstall_agy_hooks(user_home, is_global=True)
    remove_managed_file_block(user_home / ".gemini" / "GEMINI.md")

    for skill_dir in (
        user_home / ".agents" / "skills" / "longmem",
        user_home / ".claude" / "skills" / "longmem",
        user_home / ".codex" / "skills" / "longmem",
        user_home / ".gemini" / "config" / "skills" / "longmem",
    ):
        if skill_dir.exists():
            shutil.rmtree(skill_dir, ignore_errors=True)

    (user_home / ".longmem" / "runtime.py").unlink(missing_ok=True)
    (user_home / ".longmem" / "install.json").unlink(missing_ok=True)

    if purge:
        shutil.rmtree(user_home / ".longmem", ignore_errors=True)


deinit_global = uninstall_global


def check_global_status(home: Path | None = None) -> dict[str, Any]:
    """Check global LongMem status."""
    user_home = (home or Path.home()).resolve()
    manifest_path = user_home / ".longmem" / "install.json"
    runtime_path = user_home / ".longmem" / "runtime.py"

    has_manifest = manifest_path.exists()
    runtime_exists = runtime_path.exists()
    agents_skill_exists = (user_home / ".agents" / "skills" / "longmem" / "SKILL.md").exists()
    claude_skill_exists = (user_home / ".claude" / "skills" / "longmem" / "SKILL.md").exists()
    agy_skill_exists = (user_home / ".gemini" / "config" / "skills" / "longmem" / "SKILL.md").exists()

    claude_settings = read_json_file(user_home / ".claude" / "settings.json")
    claude_hooks = claude_settings.get("hooks", {})
    claude_installed = all(
        isinstance(claude_hooks.get(ev), list)
        and any(is_longmem_hook_group(g, "claude-code") for g in claude_hooks[ev])
        for ev in CLAUDE_HOOK_EVENTS
    )

    codex_config = read_json_file(user_home / ".codex" / "hooks.json")
    codex_hooks = codex_config.get("hooks", {})
    codex_installed = all(
        isinstance(codex_hooks.get(ev), list)
        and any(is_longmem_hook_group(g, "codex") for g in codex_hooks[ev])
        for ev in CODEX_HOOK_EVENTS
    )

    agy_installed = is_agy_hooks_installed(agy_hooks_path(user_home, is_global=True))

    installed = runtime_exists and (claude_installed or codex_installed or agy_installed)

    return {
        "installed": installed,
        "has_manifest": has_manifest,
        "runtime_exists": runtime_exists,
        "runtime_path": str(runtime_path),
        "skills": {
            "agents": agents_skill_exists,
            "claude": claude_skill_exists,
            "agy": agy_skill_exists,
        },
        "claude_code": {
            "installed": claude_installed,
            "has_claude_md": has_managed_block(read_text(user_home / ".claude" / "CLAUDE.md")),
        },
        "codex": {
            "installed": codex_installed,
            "has_agents_md": has_managed_block(read_text(user_home / ".codex" / "AGENTS.md")),
        },
        "agy": {
            "installed": agy_installed,
            "has_gemini_md": has_managed_block(read_text(user_home / ".gemini" / "GEMINI.md")),
        },
    }


# --- Project-Local Init / Status / Uninstall ---

def init_project(
    root: Path,
    clients: list[str] | None = None,
) -> dict[str, Any]:
    """Initialize LongMem in a specific project."""
    project_root = root.resolve()
    target_clients = normalize_clients(clients if clients is not None else detect_clients(project_root))

    # 1. Initialize .longmem folder and .gitignore
    longmem_dir = project_root / ".longmem"
    longmem_dir.mkdir(parents=True, exist_ok=True)
    gitignore = longmem_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*\n", encoding="utf-8")
    log_file = longmem_dir / "log.jsonl"
    if not log_file.exists():
        log_file.touch()

    # 2. Runtime script
    runtime_dest = longmem_dir / "runtime.py"
    src_runtime = Path(__file__).resolve().parent / "runtime.py"
    shutil.copy2(src_runtime, runtime_dest)
    runtime_dest.chmod(0o755)

    # 3. Project skills
    skill_dir = project_root / ".agents" / "skills" / "longmem"
    _copy_skill_templates(skill_dir)

    # 4. Client hooks & instructions
    installed_clients: list[str] = []

    if "claude-code" in target_clients:
        install_claude_hooks(project_root, "${CLAUDE_PROJECT_DIR}/.longmem/runtime.py")
        update_managed_file(project_root / "CLAUDE.md", INSTRUCTIONS_BLOCK)
        installed_clients.append("claude-code")

    if "codex" in target_clients:
        install_codex_hooks(
            project_root,
            '$(git rev-parse --show-toplevel 2>/dev/null || pwd)/.longmem/runtime.py',
        )
        update_managed_file(project_root / "AGENTS.md", INSTRUCTIONS_BLOCK)
        installed_clients.append("codex")

    if "agy" in target_clients:
        install_agy_hooks(project_root, "../.longmem/runtime.py", is_global=False)
        update_managed_file(project_root / "GEMINI.md", INSTRUCTIONS_BLOCK)
        installed_clients.append("agy")

    # 5. Manifest
    manifest = {
        "version": PACKAGE_VERSION,
        "scope": "project",
        "clients": installed_clients,
        "runtime": ".longmem/runtime.py",
        "log": ".longmem/log.jsonl",
        "skill": ".agents/skills/longmem/SKILL.md",
    }
    write_json_file(longmem_dir / "install.json", manifest)
    return manifest


def uninstall_project(root: Path, purge: bool = False) -> None:
    """Uninstall LongMem from a project."""
    project_root = root.resolve()

    uninstall_claude_hooks(project_root)
    remove_managed_file_block(project_root / "CLAUDE.md")

    uninstall_codex_hooks(project_root)
    remove_managed_file_block(project_root / "AGENTS.md")

    uninstall_agy_hooks(project_root, is_global=False)
    remove_managed_file_block(project_root / "GEMINI.md")

    skill_dir = project_root / ".agents" / "skills" / "longmem"
    if skill_dir.exists():
        shutil.rmtree(skill_dir, ignore_errors=True)

    longmem_dir = project_root / ".longmem"
    (longmem_dir / "runtime.py").unlink(missing_ok=True)
    (longmem_dir / "install.json").unlink(missing_ok=True)

    if purge:
        shutil.rmtree(longmem_dir, ignore_errors=True)


deinit_project = uninstall_project


def check_project_status(root: Path) -> dict[str, Any]:
    """Check status of LongMem in a project."""
    project_root = root.resolve()
    longmem_dir = project_root / ".longmem"
    manifest_path = longmem_dir / "install.json"
    runtime_path = longmem_dir / "runtime.py"
    log_path = longmem_dir / "log.jsonl"
    gitignore_path = longmem_dir / ".gitignore"
    skill_path = project_root / ".agents" / "skills" / "longmem" / "SKILL.md"

    has_manifest = manifest_path.exists()
    runtime_exists = runtime_path.exists()
    log_exists = log_path.exists()
    gitignore_exists = gitignore_path.exists()
    skill_exists = skill_path.exists()

    claude_settings = read_json_file(project_root / ".claude" / "settings.json")
    claude_hooks = claude_settings.get("hooks", {})
    claude_installed = all(
        isinstance(claude_hooks.get(ev), list)
        and any(is_longmem_hook_group(g, "claude-code") for g in claude_hooks[ev])
        for ev in CLAUDE_HOOK_EVENTS
    )

    codex_config = read_json_file(project_root / ".codex" / "hooks.json")
    codex_hooks = codex_config.get("hooks", {})
    codex_installed = all(
        isinstance(codex_hooks.get(ev), list)
        and any(is_longmem_hook_group(g, "codex") for g in codex_hooks[ev])
        for ev in CODEX_HOOK_EVENTS
    )

    agy_installed = is_agy_hooks_installed(agy_hooks_path(project_root, is_global=False))

    global_status = check_global_status()

    installed = has_manifest and runtime_exists and (claude_installed or codex_installed or agy_installed)

    return {
        "project": str(project_root),
        "installed": installed,
        "global_active": global_status["installed"],
        "runtime_exists": runtime_exists,
        "log_exists": log_exists,
        "log_bytes": file_size(log_path),
        "gitignore_exists": gitignore_exists,
        "skill_exists": skill_exists,
        "claude_code": {
            "installed": claude_installed,
            "has_claude_md": has_managed_block(read_text(project_root / "CLAUDE.md")),
        },
        "codex": {
            "installed": codex_installed,
            "has_agents_md": has_managed_block(read_text(project_root / "AGENTS.md")),
        },
        "agy": {
            "installed": agy_installed,
            "has_gemini_md": has_managed_block(read_text(project_root / "GEMINI.md")),
        },
    }
