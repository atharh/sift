"""Idempotent one-command setup for a primary or satellite sift machine."""

import json
import subprocess
from pathlib import Path
from typing import Any

from . import archive, config, schedule

ROLES = ("archive", "primary")


def parse_time(value: str) -> tuple[int, int]:
    parts = value.split(":")
    if len(parts) != 2:
        raise ValueError(f"invalid time {value!r}: expected HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid time {value!r}: hour must be 00-23 and minute 00-59")
    return hour, minute


def write_config(
    path: Path,
    *,
    role: str,
    transcripts_repo: str | None = None,
    state_dir: str | None = None,
    backend: str | None = None,
) -> config.Settings:
    """Create or merge `path`, keeping existing user settings, and validate with `config.load`."""
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if state_dir is not None:
        data["state_dir"] = state_dir
    if transcripts_repo or role == "archive":
        data["archive_sync"] = True
    if backend is not None:
        data["backend"] = backend

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    # Validate before replacing the live config file.
    settings = config.load(tmp)
    tmp.replace(path)
    return settings


def clone_transcripts(repo_url: str, target: Path) -> str:
    """Clone `repo_url` into `target` unless it is already a git checkout."""
    if (target / ".git").exists():
        return f"transcripts repo already present at {target}"
    if target.exists() and any(target.iterdir()):
        raise RuntimeError(
            f"cannot clone into non-empty directory {target}; move it aside or initialize git in place"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["git", "clone", "-q", repo_url, str(target)], capture_output=True, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:300]
        raise RuntimeError(f"git clone failed: {detail or 'non-zero exit'}")
    return f"cloned {repo_url} into {target}"


def setup(
    *,
    role: str,
    transcripts_repo: str | None = None,
    state_dir: str | None = None,
    backend: str | None = None,
    at: str = "03:00",
    every: str | None = None,
    archive_every: str | None = None,
    install_schedule: bool = True,
    verify: bool = True,
    config_path: Path | None = None,
) -> list[str]:
    """Configure this machine for sift, optionally clone transcripts, schedule, and verify."""
    if role not in ROLES:
        raise ValueError(f"unknown role {role!r}: expected one of {', '.join(ROLES)}")
    hour, minute = parse_time(at)
    every_minutes = schedule.parse_interval(every) if every is not None else None
    archive_every_minutes = schedule.parse_interval(archive_every) if archive_every is not None else None
    cfg_path = config_path or config.config_file()

    steps: list[str] = []
    settings = write_config(
        cfg_path,
        role=role,
        transcripts_repo=transcripts_repo,
        state_dir=state_dir,
        backend=backend,
    )
    steps.append(f"wrote config: {cfg_path}")

    if transcripts_repo:
        steps.append(clone_transcripts(transcripts_repo, archive.archive_dir(settings)))

    if install_schedule:
        subcommand = "archive" if role == "archive" else "run"
        log = settings.state_dir / "sift.log"
        installed = schedule.install(
            hour,
            minute,
            log,
            subcommand=subcommand,
            backend=settings.backend,
            every_minutes=every_minutes,
        )
        cadence = (
            f"every {schedule.format_interval(every_minutes)}"
            if every_minutes is not None
            else f"daily at {at}"
        )
        steps.append(f"scheduled `sift {subcommand}` via {installed}, {cadence}, logging to {log}")
        if role == "primary" and archive_every_minutes is not None:
            archive_installed = schedule.install(
                hour,
                minute,
                log,
                subcommand="archive",
                backend=None,
                every_minutes=archive_every_minutes,
            )
            steps.append(
                f"scheduled `sift archive` via {archive_installed}, "
                f"every {schedule.format_interval(archive_every_minutes)}, logging to {log}"
            )

    if verify:
        warnings: list[str] = []
        count = archive.archive(settings, warnings=warnings)
        steps.append(f"verified archive: {count} transcripts archived to {archive.archive_dir(settings)}")
        for warning in warnings:
            steps.append(f"warning: {warning}")

    return steps
