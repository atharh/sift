"""sift's settings: defaults, overridden by a JSON file.

The file is $SIFT_CONFIG, or ~/.config/sift/config.json. Paths may use ~.
"""

import copy
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VALID_BACKENDS = ("claude", "codex", "gemini", "anthropic", "openai")

DEFAULTS: dict[str, Any] = {
    # false stops every run before it reads anything.
    "enabled": True,
    "projects_dir": "~/.claude/projects",
    # Antigravity app data directories searched for brain/*/.system_generated/logs/transcript.jsonl.
    "antigravity_dirs": ["~/.gemini/antigravity-cli", "~/.gemini/antigravity"],
    # OpenAI Codex CLI session directories searched for rollout JSONL files.
    "codex_dirs": ["~/.codex/sessions"],
    # Grok Build / Grok CLI session directories searched for JSON/JSONL session files.
    "grok_dirs": ["~/.grok/sessions"],
    "state_dir": "~/.local/state/sift",
    # Analysis LLM backend: "claude" (claude -p), "codex" (codex exec), "gemini" (gemini -p),
    # "anthropic" (Messages API via ANTHROPIC_API_KEY), or "openai" (Chat Completions API via OPENAI_API_KEY).
    "backend": "claude",
    # Optional base URL override for "anthropic" or "openai" backends (e.g. OpenRouter, Ollama, vLLM).
    "llm_base_url": "",
    # Model aliases or names per stage. "default" leaves the choice to the active backend.
    "models": {
        "extract": "sonnet",
        "match": "default",
        "merge": "sonnet",
        "review": "opus",
    },
    # Effort for the merge calls (`claude -p --effort`). "" leaves the choice to Claude Code.
    "merge_effort": "medium",
    # Directories searched for SKILL.md files, so a workflow a skill
    # already covers is not proposed again. Skills of the plugins enabled in
    # ~/.claude/settings.json are always searched as well.
    "skill_dirs": ["~/.claude/skills"],
    # The file in state_dir that holds skill candidates. sift owns it and creates it.
    "candidates_file": "skill-candidates.md",
    # The person's standing rules, given to the review of each skill candidate so
    # it can decline a workflow those rules already prescribe. null gives none.
    "review_rules": "~/.claude/CLAUDE.md",
    # A workflow becomes a skill candidate once it has been seen in this many sessions.
    "min_sessions": 2,
    # Optional lower session threshold for workflows seen across at least `min_repos` repos
    # (e.g. min_sessions=5, min_sessions_multi_repo=3, min_repos=2). null uses min_sessions.
    "min_sessions_multi_repo": None,
    "min_repos": 2,
    # Optional rolling window (days) for counting workflow sessions. null counts all time.
    "workflow_days": None,
    # A capability met by two or more methods in two or more repos is a skill
    # candidate, counting only methods used within this many days of its newest use.
    "divergence_days": 30,
    # A candidate the review declined shows under its own section this many days,
    # so the person can tick it to bring it back.
    "declined_days": 14,
    # Installed skills with no recorded invocation in this many days are listed as unused.
    "unused_days": 30,
    # Default archive consumers run by `sift run` when `--consumer` is not passed.
    "consumers": ["skills"],
    # When true and <state_dir>/transcripts is a git repo, pull before archiving/consuming
    # and commit+push new or changed transcripts after archiving.
    "archive_sync": False,
    "parallel": 4,
    # Transcripts changed more recently than this are still being written.
    "quiet_minutes": 15,
    # Only sessions started this way are read. Programs that call Claude
    # through the SDK ("sdk-py", "sdk-cli") leave transcripts too, and their
    # repeated tasks are not the person's workflows.
    "entrypoints": ["cli", "claude-desktop"],
    # false makes every run count only, as if run with --no-write.
    "write": True,
}


@dataclass
class Settings:
    enabled: bool
    projects_dir: Path
    state_dir: Path
    models: dict[str, str]
    skill_dirs: list[Path]
    candidates_file: str
    min_sessions: int
    parallel: int
    quiet_minutes: int
    entrypoints: list[str]
    write: bool = True
    merge_effort: str = "medium"
    min_sessions_multi_repo: int | None = None
    min_repos: int = 2
    workflow_days: int | None = None
    divergence_days: int = 30
    declined_days: int = 14
    unused_days: int = 30
    consumers: list[str] = field(default_factory=lambda: ["skills"])
    review_rules: Path | None = None
    antigravity_dirs: list[Path] = field(default_factory=list)
    codex_dirs: list[Path] = field(default_factory=list)
    grok_dirs: list[Path] = field(default_factory=list)
    archive_sync: bool = False
    backend: str = "claude"
    llm_base_url: str = ""


def config_file() -> Path:
    return Path(os.environ.get("SIFT_CONFIG") or "~/.config/sift/config.json").expanduser()


def optional_path(value: str | None) -> Path | None:
    return Path(value).expanduser() if value else None


def load(file: Path | None = None) -> Settings:
    file = file or config_file()
    raw = copy.deepcopy(DEFAULTS)
    if file.exists():
        user = json.loads(file.read_text(encoding="utf-8"))
        raw["models"] = {**raw["models"], **user.pop("models", {})}
        unknown = set(user) - set(DEFAULTS)
        if unknown:
            raise ValueError(f"unknown settings in {file}: {', '.join(sorted(unknown))}")
        raw.update(user)
    backend = str(raw["backend"])
    if backend not in VALID_BACKENDS:
        raise ValueError(
            f"unknown backend {backend!r} in {file}; expected one of {', '.join(VALID_BACKENDS)}"
        )
    return Settings(
        enabled=bool(raw["enabled"]),
        projects_dir=Path(raw["projects_dir"]).expanduser(),
        state_dir=Path(raw["state_dir"]).expanduser(),
        models=raw["models"],
        skill_dirs=[Path(d).expanduser() for d in raw["skill_dirs"]],
        candidates_file=raw["candidates_file"],
        min_sessions=int(raw["min_sessions"]),
        parallel=int(raw["parallel"]),
        quiet_minutes=int(raw["quiet_minutes"]),
        entrypoints=list(raw["entrypoints"]),
        write=bool(raw["write"]),
        merge_effort=raw["merge_effort"],
        min_sessions_multi_repo=(
            int(raw["min_sessions_multi_repo"]) if raw["min_sessions_multi_repo"] is not None else None
        ),
        min_repos=int(raw["min_repos"]),
        workflow_days=int(raw["workflow_days"]) if raw["workflow_days"] is not None else None,
        divergence_days=int(raw["divergence_days"]),
        declined_days=int(raw["declined_days"]),
        unused_days=int(raw["unused_days"]),
        consumers=list(raw["consumers"]),
        review_rules=optional_path(raw["review_rules"]),
        antigravity_dirs=[Path(d).expanduser() for d in raw["antigravity_dirs"]],
        codex_dirs=[Path(d).expanduser() for d in raw["codex_dirs"]],
        grok_dirs=[Path(d).expanduser() for d in raw["grok_dirs"]],
        archive_sync=bool(raw["archive_sync"]),
        backend=str(raw["backend"]),
        llm_base_url=str(raw["llm_base_url"]),
    )
