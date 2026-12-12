"""Find the skills a person has, so sift does not propose a skill that exists."""

import json
import os
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .config import Settings

DESCRIPTION_CHARS = 500
FRONTMATTER = re.compile(r"---[ \t]*\r?\n(.*?)\r?\n---", re.S)
BLOCK_SCALAR = re.compile(r"^[|>][+-]?\d*[ \t]*")
CLAUDE_SKILL = re.compile(r"^T: Skill:\s*(\S+)")
READ_SKILL_MD = re.compile(r"^T: (?:Read|read_file):.*?/([^/\s]+)/SKILL\.md\b")


def frontmatter(path: Path) -> dict[str, str]:
    """The name and description from a SKILL.md's YAML frontmatter."""
    with path.open(encoding="utf-8", errors="replace") as f:
        text = f.read(4000)
    match = FRONTMATTER.match(text)
    if not match:
        return {}
    fields = {}
    for key in ("name", "description"):
        # A value runs until the next top-level key, which covers folded
        # (>, >-) and literal (|, |-) multi-line values.
        found = re.search(rf"^{key}:\s*(.*?)(?=^[\w-]+:|\Z)", match.group(1), re.S | re.M)
        if found:
            value = BLOCK_SCALAR.sub("", found.group(1).strip())
            fields[key] = " ".join(value.split()).strip("'\"")
    return fields


def checkout_dir(marketplace: dict[str, Any], plugin: str) -> Path | None:
    """The live checkout a plugin from a local-directory marketplace loads from, if it is one."""
    if marketplace.get("source", {}).get("source") != "directory" or not marketplace.get("installLocation"):
        return None
    root = Path(marketplace["installLocation"])
    manifest = root / ".claude-plugin" / "marketplace.json"
    if not manifest.exists():
        return None
    for entry in json.loads(manifest.read_text(encoding="utf-8")).get("plugins", []):
        if entry.get("name") == plugin and isinstance(entry.get("source"), str):
            found = (root / entry["source"]).resolve()
            return found if found.is_dir() else None
    return None


def enabled_plugin_dirs(claude_home: Path, project_dirs: Iterable[Path] = ()) -> list[Path]:
    """Directories of the plugins enabled in user or project Claude Code settings."""
    return [directory for _, directory in enabled_plugins(claude_home, project_dirs=project_dirs)]


def _read_enabled_map(settings_path: Path) -> dict[str, Any]:
    if not settings_path.is_file():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    enabled = data.get("enabledPlugins")
    return enabled if isinstance(enabled, dict) else {}


def enabled_plugins(claude_home: Path, project_dirs: Iterable[Path] = ()) -> list[tuple[str, Path]]:
    """(name, directory) of each plugin enabled in user or project Claude Code settings.

    Checks `~/.claude/settings.json` plus each project directory's
    `.claude/settings.json` and `.claude/settings.local.json`.
    The plugin cache also holds disabled plugins and old versions, whose
    skills Claude never loads, so the cache itself is not searched. A plugin
    from a local-directory marketplace loads from its checkout, not from the
    cache copy made when it was installed, which goes stale on the next edit.
    """
    installed_file = claude_home / "plugins" / "installed_plugins.json"
    if not installed_file.exists():
        return []
    settings_files = [claude_home / "settings.json"]
    for project in project_dirs:
        settings_files.append(project / ".claude" / "settings.json")
        settings_files.append(project / ".claude" / "settings.local.json")

    enabled_names: list[str] = []
    seen_plugins: set[str] = set()
    for settings_path in settings_files:
        for plugin, on in _read_enabled_map(settings_path).items():
            if on and plugin not in seen_plugins:
                seen_plugins.add(plugin)
                enabled_names.append(plugin)

    if not enabled_names:
        return []
    installs = json.loads(installed_file.read_text(encoding="utf-8")).get("plugins", {})
    marketplaces_file = claude_home / "plugins" / "known_marketplaces.json"
    marketplaces = (
        json.loads(marketplaces_file.read_text(encoding="utf-8")) if marketplaces_file.exists() else {}
    )
    found: list[tuple[str, Path]] = []
    seen_targets: set[tuple[str, Path]] = set()
    for plugin in enabled_names:
        entries = installs.get(plugin) or []
        if entries:
            name, _, marketplace = plugin.partition("@")
            checkout = checkout_dir(marketplaces.get(marketplace, {}), name)
            latest = max(entries, key=lambda e: e.get("lastUpdated", ""))
            target = checkout or Path(latest["installPath"])
            key = (name, target)
            if key not in seen_targets:
                seen_targets.add(key)
                found.append(key)
    return found


def skill_files(directory: Path) -> Iterator[Path]:
    """Every SKILL.md under directory, through symlinked folders, skipping hidden ones such as `.trash`."""
    seen: set[str] = set()
    for root, folders, files in os.walk(directory, followlinks=True):
        real = os.path.realpath(root)
        if real in seen:
            folders.clear()
            continue
        seen.add(real)
        folders[:] = [f for f in folders if not f.startswith(".")]
        if "SKILL.md" in files:
            yield Path(root) / "SKILL.md"


def used_in_body(body: str) -> set[str]:
    """Skill names invoked in one compact transcript body (`T: Skill:` or `SKILL.md` reads)."""
    found: set[str] = set()
    for line in body.splitlines():
        match = CLAUDE_SKILL.match(line)
        if match:
            raw = match.group(1).strip().rstrip(",;)")
            if raw:
                found.add(raw)
                if ":" in raw:
                    found.add(raw.rsplit(":", 1)[-1])
            continue
        read_match = READ_SKILL_MD.match(line)
        if read_match:
            found.add(read_match.group(1))
    return found


def existing_project_dirs(settings: Settings, extra_dirs: Iterable[str | Path] = ()) -> list[Path]:
    """Unique existing repo directories from `extra_dirs`."""
    _ = settings
    dirs: list[Path] = []
    seen: set[Path] = set()
    for raw in extra_dirs:
        if not raw:
            continue
        path = Path(raw)
        if path not in seen and path.is_dir():
            seen.add(path)
            dirs.append(path)
    return dirs


def all_skill_dirs(settings: Settings, project_dirs: Iterable[Path] = ()) -> list[Path]:
    """Configured `skill_dirs` plus directories of plugins enabled globally or in `project_dirs`."""
    claude_home = settings.projects_dir.parent
    return settings.skill_dirs + enabled_plugin_dirs(claude_home, project_dirs=project_dirs)


def skill_paths(directories: list[Path]) -> dict[str, Path]:
    """Map each installed skill name to its newest `SKILL.md` path."""
    newest: dict[str, tuple[float, Path]] = {}
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in skill_files(directory):
            fields = frontmatter(path)
            name = fields.get("name")
            if not name:
                continue
            mtime = path.stat().st_mtime
            if name not in newest or mtime > newest[name][0]:
                newest[name] = (mtime, path)
    return {name: path for name, (_, path) in sorted(newest.items())}


def installed(directories: list[Path]) -> list[dict[str, str]]:
    """[{name, description}], one per skill name; the newest SKILL.md wins."""
    newest: dict[str, tuple[float, str]] = {}
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in skill_files(directory):
            fields = frontmatter(path)
            name = fields.get("name")
            if not name:
                continue
            mtime = path.stat().st_mtime
            if name not in newest or mtime > newest[name][0]:
                newest[name] = (mtime, fields.get("description", "")[:DESCRIPTION_CHARS])
    return [{"name": n, "description": d} for n, (_, d) in sorted(newest.items())]
