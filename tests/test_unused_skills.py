import datetime
from dataclasses import replace
from pathlib import Path

from sift import archive, transcript
from sift.config import Settings
from sift.consumers import unused_skills
from sift.transcript import TranscriptHeader


def write_archived(folder: Path, sid: str, started: str, body_lines: list[str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    header = TranscriptHeader(
        schema_version=1,
        session=sid,
        agent="claude-code",
        machine="mac",
        started=started,
        repo="sift",
        repo_id="github.com/owner/sift",
        directory="/repo",
    )
    body = f"# session {sid} in /repo at {started}\n" + "\n".join(body_lines) + "\n"
    path = folder / archive.file_name(header)
    path.write_text(transcript.render(header, body), encoding="utf-8")
    return path


def add_skill(skill_dir: Path, name: str) -> None:
    d = skill_dir / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Does {name}\n---\n", encoding="utf-8")


def test_skills_used_in_body_detects_claude_and_antigravity_invocations() -> None:
    body = "\n".join(
        [
            "# session s1 in /repo at 2026-12-10T10:00:00Z",
            "T: Skill: my-plugin:backlog",
            "T: Skill: code-review",
            "T: read_file: /Users/me/.gemini/config/skills/writing-style/SKILL.md",
            "T: Read: /Users/me/.claude/skills/clarity/SKILL.md",
            "T: Bash: ls",
        ]
    )
    used = unused_skills.skills_used_in_body(body)
    assert {"backlog", "my-plugin:backlog", "code-review", "writing-style", "clarity"} <= used


def test_scan_respects_window_and_lists_unused_installed_skills(settings: Settings, tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills"
    for name in ("backlog", "writing-style", "stale-skill", "never-used"):
        add_skill(skill_dir, name)
    s = replace(settings, skill_dirs=[skill_dir], unused_days=30)
    folder = archive.archive_dir(s)

    today = datetime.date(2026, 12, 11)
    write_archived(folder, "s1", "2026-12-10T10:00:00Z", ["T: Skill: my-plugin:backlog"])
    write_archived(folder, "s2", "2026-12-01T10:00:00Z", ["T: read_file: /x/skills/writing-style/SKILL.md"])
    # Outside the 30-day window -> stale-skill should appear as unused.
    write_archived(folder, "s3", "2026-10-01T10:00:00Z", ["T: Skill: stale-skill"])

    report = unused_skills.scan(folder, s, today=today)
    assert report.sessions_scanned == 2
    assert report.used == {"writing-style": 1, "backlog": 1}
    assert report.unused == ["never-used", "stale-skill"]


def test_run_writes_markdown_report(settings: Settings, tmp_path: Path) -> None:
    skill_dir = tmp_path / "skills"
    add_skill(skill_dir, "active")
    add_skill(skill_dir, "dormant")
    s = replace(settings, skill_dirs=[skill_dir])
    folder = archive.archive_dir(s)
    today_iso = datetime.date.today().isoformat() + "T10:00:00Z"
    write_archived(folder, "s1", today_iso, ["T: Skill: active"])

    out = Path(unused_skills.run(folder, s))
    assert out == s.state_dir / "unused-skills.md"
    text = out.read_text(encoding="utf-8")
    assert "## Installed skills with no recorded use\n- `dormant`" in text
    assert "## Used skills\n- `active`: 1 session" in text
