from pathlib import Path

import pytest

from sift import llm, transcript
from sift.consumers.skills import extract
from sift.transcript import FrontmatterError, TranscriptHeader

from conftest import assistant, user, write_transcript

WORKFLOW = {"name": "Land a branch", "steps": ["a", "b"], "started_by": "user", "evidence": "git land"}
HARD = {"capability": "Save a Gmail attachment to disk", "method": "Gmail API"}


def test_sends_the_compact_form_and_returns_workflows_and_hard_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def fake_run(model, prompt, text, schema=None, **_):
        calls.append((model, text, schema))
        return {"workflows": [WORKFLOW], "hard_steps": [HARD]}, 0.1

    monkeypatch.setattr(llm, "run", fake_run)
    path = write_transcript(
        tmp_path / "sess.jsonl", [user("land it"), assistant([{"type": "text", "text": "ok"}])]
    )
    result = extract.extract(path, "sonnet")
    assert result == {
        "session": "sess",
        "directory": "/repo",
        "started": "2026-09-27T10:00:00Z",
        "workflows": [WORKFLOW],
        "hard_steps": [HARD],
        "cost_usd": 0.1,
    }
    [(model, text, schema)] = calls
    assert model == "sonnet"
    assert text.startswith("# session sess in /repo")
    assert schema is extract.SCHEMA


def test_empty_session_makes_no_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args, **_kwargs):
        raise AssertionError("no call expected")

    monkeypatch.setattr(llm, "run", fail)
    path = write_transcript(tmp_path / "e.jsonl", [{"type": "attachment", "cwd": "/repo"}])
    result = extract.extract(path, "sonnet")
    assert (result["workflows"], result["hard_steps"]) == ([], [])


def test_extract_archive_validates_frontmatter_and_sends_body_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def fake_run(model, prompt, text, schema=None, **_):
        calls.append((model, text, schema))
        return {"workflows": [WORKFLOW], "hard_steps": [HARD]}, 0.1

    monkeypatch.setattr(llm, "run", fake_run)
    header = TranscriptHeader(
        schema_version=1,
        session="s1",
        agent="claude-code",
        machine="macbook",
        started="2026-09-27T10:00:00Z",
        repo="sift",
        repo_id="github.com/owner/sift",
        directory="/Users/you/sift",
    )
    body = "# session s1 in /Users/you/sift at 2026-09-27T10:00:00Z\nU: land it\nA: ok\n"
    archived = tmp_path / "2026-09-27_sift_s1.md"
    archived.write_text(transcript.render(header, body), encoding="utf-8")

    result = extract.extract(archived, "sonnet")
    assert result == {
        "session": "s1",
        "directory": "/Users/you/sift",
        "started": "2026-09-27T10:00:00Z",
        "repo": "github.com/owner/sift",
        "agent": "claude-code",
        "machine": "macbook",
        "workflows": [WORKFLOW],
        "hard_steps": [HARD],
        "cost_usd": 0.1,
    }
    [(model, text, _schema)] = calls
    assert model == "sonnet"
    assert text == body
    assert not text.startswith("---")

    bad = tmp_path / "bad.md"
    bad.write_text("---\nschema_version: 99\n---\nU: hi\n", encoding="utf-8")
    with pytest.raises(FrontmatterError):
        extract.extract_archive(bad, "sonnet")


def test_prompt_file_ships_with_the_package() -> None:
    assert "workflow" in extract.PROMPT.read_text()
