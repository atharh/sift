import os
import time
from dataclasses import replace
from pathlib import Path

from sift import archive
from sift.config import Settings
from sift.transcript import parse

from conftest import HEAD, git, user, write_transcript


def transcript(settings: Settings, name: str, text: str, age: float = 3600, **head: str) -> Path:
    path = write_transcript(
        settings.projects_dir / "proj" / f"{name}.jsonl", [{**user(text), **head}], cwd="/home/me/demo-app"
    )
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def test_copies_each_session_once_and_again_when_it_changes(settings: Settings) -> None:
    path = transcript(settings, "s1", "renew the insurance")
    assert archive.archive(settings) == 1
    copy = archive.archive_dir(settings) / f"{HEAD['timestamp'][:10]}_demo-app_claude-code_s1.md"
    header, body = parse(copy.read_text())
    assert header.schema_version == 1
    assert header.session == "s1"
    assert header.agent == "claude-code"
    assert header.repo == "demo-app"
    assert header.directory == "/home/me/demo-app"
    assert "U: renew the insurance" in body
    assert copy.stat().st_mtime_ns == path.stat().st_mtime_ns
    assert archive.archive(settings) == 0

    transcript(settings, "s1", "renewed it", age=60)
    assert archive.archive(settings) == 1
    assert "U: renewed it" in copy.read_text()
    assert len(list(archive.archive_dir(settings).iterdir())) == 1


def test_skips_rewriting_when_compacted_content_is_unchanged(settings: Settings) -> None:
    path = transcript(settings, "s1", "renew the insurance", age=3600)
    assert archive.archive(settings) == 1
    copy = archive.archive_dir(settings) / f"{HEAD['timestamp'][:10]}_demo-app_claude-code_s1.md"
    original_mtime_ns = copy.stat().st_mtime_ns

    # Append a non-compacted system record so the raw mtime changes but compacted text does not.
    write_transcript(
        path,
        [user("renew the insurance"), {"type": "system", "subtype": "away_summary", "content": "idle"}],
        cwd="/home/me/demo-app",
    )
    bumped = time.time() - 1800
    os.utime(path, (bumped, bumped))
    assert archive.archive(settings) == 0
    assert copy.stat().st_mtime_ns == original_mtime_ns

    # A real new user turn changes compacted content and updates the archive.
    write_transcript(path, [user("renew the insurance"), user("done")], cwd="/home/me/demo-app")
    newer = time.time() - 600
    os.utime(path, (newer, newer))
    assert archive.archive(settings) == 1
    assert copy.stat().st_mtime_ns == path.stat().st_mtime_ns
    assert "U: done" in copy.read_text(encoding="utf-8")


def test_keeps_copies_after_the_transcript_is_deleted(settings: Settings) -> None:
    path = transcript(settings, "s1", "renew the insurance")
    archive.archive(settings)
    path.unlink()
    assert archive.archive(settings) == 0
    assert [p.name for p in archive.archive_dir(settings).iterdir()] == [
        "2026-09-27_demo-app_claude-code_s1.md"
    ]


def test_a_renamed_copy_replaces_the_old_one(settings: Settings) -> None:
    transcript(settings, "s1", "first")
    archive.archive(settings)
    old = next(archive.archive_dir(settings).iterdir())
    old.rename(old.with_name("undated_unknown_s1.md"))
    transcript(settings, "s1", "second", age=60)
    archive.archive(settings)
    assert [p.name for p in archive.archive_dir(settings).iterdir()] == [old.name]


def test_skips_running_program_and_empty_sessions(settings: Settings) -> None:
    transcript(settings, "running", "still typing", age=0)
    transcript(settings, "sdk", "a program", entrypoint="sdk-py")
    write_transcript(settings.projects_dir / "proj" / "empty.jsonl", [{"type": "summary"}])
    os.utime(settings.projects_dir / "proj" / "empty.jsonl", (1, 1))
    assert archive.archive(replace(settings, quiet_minutes=15)) == 0
    assert list(archive.archive_dir(settings).iterdir()) == []


def test_archive_sync_commits_and_pushes_across_two_machines(settings: Settings, tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "-q", "--bare", "-b", "main")

    # Machine A initializes its transcripts dir and pushes one session.
    dir_a = archive.archive_dir(settings)
    dir_a.mkdir(parents=True)
    git(dir_a, "init", "-q", "-b", "main")
    git(dir_a, "config", "user.email", "t@example.com")
    git(dir_a, "config", "user.name", "Test")
    git(dir_a, "remote", "add", "origin", str(remote))
    (dir_a / ".gitkeep").write_text("")
    git(dir_a, "add", ".gitkeep")
    git(dir_a, "commit", "-q", "-m", "Init")
    git(dir_a, "push", "-q", "-u", "origin", "main")

    transcript(settings, "s1", "work on mac")
    warnings: list[str] = []
    assert archive.archive(replace(settings, archive_sync=True), warnings=warnings) == 1
    assert warnings == []

    # Machine B clones the same remote, adds its own session, and syncs cleanly.
    settings_b = replace(
        settings,
        projects_dir=tmp_path / "projects_b",
        state_dir=tmp_path / "state_b",
        archive_sync=True,
    )
    dir_b = archive.archive_dir(settings_b)
    dir_b.parent.mkdir(parents=True)
    git(dir_b.parent, "clone", "-q", str(remote), "transcripts")
    git(dir_b, "config", "user.email", "t@example.com")
    git(dir_b, "config", "user.name", "Test")

    transcript(settings_b, "s2", "work on linux")
    warnings_b: list[str] = []
    assert archive.archive(settings_b, warnings=warnings_b) == 1
    assert warnings_b == []

    # Machine A pulls on its next run and sees both sessions.
    assert archive.archive(replace(settings, archive_sync=True), warnings=warnings) == 0
    assert warnings == []
    assert set(archive.copies(settings)) == {"s1", "s2"}
