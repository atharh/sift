import json
import os
from dataclasses import replace
from pathlib import Path

from sift import archive, llm, transcript
from sift.config import Settings
from sift.consumers import drift
from sift.state import State
from sift.transcript import TranscriptHeader


def _write_archive(settings: Settings, sid: str, repo: str, body: str) -> Path:
    folder = archive.archive_dir(settings)
    folder.mkdir(parents=True, exist_ok=True)
    header = TranscriptHeader(
        schema_version=1,
        session=sid,
        agent="claude-code",
        machine="mac",
        started="2026-12-10T12:00:00Z",
        repo=repo,
        repo_id=f"github.com/owner/{repo}",
        directory=f"/Users/me/{repo}",
    )
    path = folder / archive.file_name(header)
    path.write_text(transcript.render(header, body), encoding="utf-8")
    return path


def _install_skill(root: Path, name: str, body: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "SKILL.md"
    path.write_text(f"---\nname: {name}\ndescription: Helper for {name}\n---\n\n{body}\n", encoding="utf-8")
    return path


def test_drift_consumer_detects_skipped_and_worked_around_and_caches(
    settings: Settings, tmp_path: Path, monkeypatch
) -> None:
    skill_root = tmp_path / "skills"
    _install_skill(skill_root, "gmail", "Use gmail API script to fetch messages.")
    _install_skill(skill_root, "deploy", "Run deploy.sh to ship.")
    s = replace(settings, skill_dirs=[skill_root])

    # s1: matched workflow covered by `gmail`, but session never invoked `gmail` -> skipped trigger.
    _write_archive(
        s,
        "s1",
        "app",
        "# session s1 in /Users/me/app at 2026-12-10T12:00:00Z\nU: fetch email\nT: Bash: curl mail\n",
    )
    # s2: invoked `deploy`, hit an error -> worked_around trigger.
    _write_archive(
        s,
        "s2",
        "app",
        "# session s2 in /Users/me/app at 2026-12-10T12:00:00Z\n"
        "U: ship app\nT: Skill: deploy\nE: deploy.sh: flag --prod removed\nT: Bash: deploy.sh --env prod\n",
    )
    # s3: invoked `deploy` cleanly with NO errors -> not sent to model!
    _write_archive(
        s,
        "s3",
        "app",
        "# session s3 in /Users/me/app at 2026-12-10T12:00:00Z\nU: ship app\nT: Skill: deploy\nA: Done.\n",
    )

    st = State(s.state_dir)
    wid = st.add_workflow("Fetch email", ["fetch"], "gmail")
    st.save_session(
        {
            "session": "s1",
            "directory": "/Users/me/app",
            "repo": "github.com/owner/app",
            "started": "2026-12-10T12:00:00Z",
            "workflows": [{"name": "Fetch email", "steps": ["fetch"], "known_id": wid}],
            "hard_steps": [],
        }
    )
    st.save()

    calls: list[tuple[str, str]] = []

    def fake_run(model, prompt, text, schema=None, **_):
        req = json.loads(text)
        skill_name = req["skill"]["name"]
        trigger = req["trigger"]
        calls.append((skill_name, trigger))
        if skill_name == "deploy":
            return (
                {
                    "drifted": True,
                    "kind": "worked_around",
                    "summary": "deploy.sh replaced --prod with --env prod",
                    "evidence": "E: deploy.sh: flag --prod removed",
                    "proposed_lines": ["Use `--env prod` instead of `--prod` with `deploy.sh`."],
                },
                0.02,
            )
        return (
            {
                "drifted": True,
                "kind": "skipped",
                "summary": "Agent curled mail manually instead of loading gmail skill.",
                "evidence": "T: Bash: curl mail",
                "proposed_lines": ["Trigger on 'fetch email' requests."],
            },
            0.01,
        )

    monkeypatch.setattr(llm, "run", fake_run)

    out_path = Path(drift.run(archive.archive_dir(s), s))
    assert sorted(calls) == [("deploy", "worked_around"), ("gmail", "skipped")]

    report = out_path.read_text(encoding="utf-8")
    assert "### `deploy`" in report
    assert "Use `--env prod` instead of `--prod`" in report
    assert "### `gmail`" in report
    assert "Trigger on 'fetch email' requests." in report

    # Second run on unchanged transcripts makes zero LLM calls (cached by mtime).
    calls.clear()
    drift.run(archive.archive_dir(s), s)
    assert calls == []

    # Touching archived transcripts without changing content also makes zero LLM calls (cached by hash).
    for archived in archive.archive_dir(s).glob("*.md"):
        bumped = archived.stat().st_mtime + 60
        os.utime(archived, (bumped, bumped))
    drift.run(archive.archive_dir(s), s)
    assert calls == []
