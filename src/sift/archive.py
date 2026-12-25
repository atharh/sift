"""Keep a compact, frontmatter-validated copy of every agent session transcript.

Each copy is compact Markdown with validated YAML frontmatter, one file per
session named `<date>_<repo>_<agent>_<session>.md`, so both agents (`rg`) and
sift consumers can read the archive directly without touching raw agent logs.
No model call is made.
"""

import os
from pathlib import Path

from . import readers, transcript
from .config import Settings
from .git import git
from .readers.base import sanitize_session_id
from .transcript import SCHEMA_VERSION, TranscriptHeader


def archive_dir(settings: Settings) -> Path:
    return settings.state_dir / "transcripts"


def copies(settings: Settings) -> dict[str, Path]:
    """Each archived copy, by its session id."""
    folder = archive_dir(settings)
    if not folder.exists():
        return {}
    return {p.stem.rsplit("_", 1)[-1]: p for p in folder.glob("*.md")}


def file_name(header: TranscriptHeader) -> str:
    safe_session = sanitize_session_id(header.session)
    return f"{header.started[:10] or 'undated'}_{header.repo}_{header.agent}_{safe_session}.md"


def sync_pull(folder: Path) -> str | None:
    """Pull remote transcripts if `folder` is a git repository. None on success, else error."""
    if not (folder / ".git").exists():
        return None
    proc = git(folder, "pull", "--rebase", "--autostash", "-q")
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:200]
        return f"archive pull failed: {detail or 'git pull exited non-zero'}"
    return None


def sync_push(folder: Path, message: str) -> str | None:
    """Commit any changed/new `*.md` transcripts and push if ahead of upstream."""
    if not (folder / ".git").exists():
        return None
    # Stage only archived Markdown files (and removals of renamed old copies).
    git(folder, "add", "-u", "--", "*.md")
    md_files = [p.name for p in folder.glob("*.md")]
    if md_files:
        git(folder, "add", "--", "*.md")
    if git(folder, "diff", "--cached", "--quiet").returncode != 0:
        commit = git(folder, "commit", "-q", "-m", message)
        if commit.returncode != 0:
            detail = (commit.stderr or commit.stdout).strip()[:200]
            return f"archive commit failed: {detail or 'git commit exited non-zero'}"
    ahead = git(folder, "rev-list", "--count", "@{u}..HEAD")
    if ahead.returncode == 0 and ahead.stdout.strip() not in ("", "0"):
        push = git(folder, "push", "-q")
        if push.returncode != 0:
            detail = (push.stderr or push.stdout).strip()[:200]
            return f"archive push failed: {detail or 'git push exited non-zero'}"
    return None


def archive(settings: Settings, warnings: list[str] | None = None) -> int:
    """Copy each new or changed transcript from all registered agent readers into the archive.

    Returns how many files were written. Each copy takes its source transcript's
    modification time, so an unchanged transcript is recognised without reading it.
    When `settings.archive_sync` is true and the archive folder is a git repo,
    pulls before scanning and commits/pushes afterwards.
    """
    folder = archive_dir(settings)
    folder.mkdir(parents=True, exist_ok=True)
    if settings.archive_sync:
        err = sync_pull(folder)
        if err and warnings is not None:
            warnings.append(err)
    existing = copies(settings)
    machine = transcript.machine_name()
    written = 0
    for reader in readers.READERS:
        for raw in reader(settings, existing):
            session_id = sanitize_session_id(raw.session)
            repo, repo_id = transcript.repo_identity(raw.directory, machine=machine)
            header = TranscriptHeader(
                schema_version=SCHEMA_VERSION,
                session=session_id,
                agent=raw.agent,
                machine=machine,
                started=raw.started,
                repo=repo,
                repo_id=repo_id,
                directory=raw.directory,
            )
            rendered = transcript.render(header, raw.body)
            target = folder / file_name(header)
            copy = existing.get(session_id)
            if copy and copy == target and target.read_text(encoding="utf-8") == rendered:
                continue
            if copy and copy != target:
                copy.unlink()
            target.write_text(rendered, encoding="utf-8")
            os.utime(target, ns=(raw.mtime_ns, raw.mtime_ns))
            existing[session_id] = target
            written += 1
    if settings.archive_sync:
        noun = "transcript" if written == 1 else "transcripts"
        err = sync_push(folder, f"Archive {written} {noun} from {machine}")
        if err and warnings is not None:
            warnings.append(err)
    return written
