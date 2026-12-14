import json
import os
import time
from pathlib import Path

from sift import archive, transcript, ui
from sift.config import Settings
from sift.consumers.skills import writer
from sift.transcript import TranscriptHeader

CANDIDATES_MD = "\n".join(
    [
        writer.HEADER.rstrip("\n"),
        f"## {writer.SEVERAL}",
        "",
        writer.intro(writer.SEVERAL),
        "",
        (
            "- [ ] 2026-12-10 · Fetch captions · seen 4 times across 2 repos (a, b)"
            " · Steps: fetch; write <!-- sift:fetch-111 -->"
        ),
        (
            "- [ ] 2026-12-10 · Check email · seen 3 times across 2 repos (a, b)"
            " · Steps: search <!-- sift:mail-222 --> · sift thinks skill `gmail` covers this"
        ),
        "",
        f"## {writer.DIVERGENT}",
        "",
        writer.intro(writer.DIVERGENT),
        "",
        (
            "- [ ] 2026-12-10 · Render PDF · 2 methods across 2 repos"
            " · pandoc (a); weasyprint (b) <!-- sift:cap:pdf-333 -->"
        ),
        "",
        f"## {writer.DECLINED}",
        "",
        writer.intro(writer.DECLINED),
        "",
        "- [ ] 2026-12-10 · Routine edit · declined: routine · Steps: edit; commit <!-- sift:routine-444 -->",
        "",
    ]
)


def write_candidates_file(settings: Settings) -> Path:
    path = writer.candidates_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(CANDIDATES_MD, encoding="utf-8")
    return path


def write_sample_transcript(settings: Settings, sid: str, repo_name: str, agent: str, text: str) -> Path:
    folder = archive.archive_dir(settings)
    folder.mkdir(parents=True, exist_ok=True)
    header = TranscriptHeader(
        schema_version=1,
        session=sid,
        agent=agent,
        machine="mac",
        started="2026-12-10T10:00:00Z",
        repo=repo_name,
        repo_id=f"github.com/owner/{repo_name}",
        directory=f"/Users/me/{repo_name}",
    )
    body = f"# session {sid} in {header.directory} at {header.started}\nU: {text}\n"
    path = folder / archive.file_name(header)
    path.write_text(transcript.render(header, body), encoding="utf-8")
    return path


def test_list_candidates_and_actions_edit_safely(settings: Settings) -> None:
    path = write_candidates_file(settings)

    data = ui.list_candidates(settings)
    assert data["path"] == str(path)
    assert data["total_open"] == 3
    assert data["total_declined"] == 1
    by_key = {item["key"]: item for sec in data["sections"] for item in sec["items"]}
    assert by_key["mail-222"]["suggested_skill"] == "gmail"
    assert by_key["cap:pdf-333"]["is_divergence"] is True
    assert by_key["routine-444"]["is_declined"] is True

    # Dismiss suggestion keeps the line open without the suggestion text.
    ok, _ = ui.apply_candidate_action(settings, "mail-222", "dismiss_suggestion")
    assert ok
    assert "sift thinks skill `gmail`" not in path.read_text(encoding="utf-8")
    assert "<!-- sift:mail-222 -->" in path.read_text(encoding="utf-8")

    # Tick with note marks [x], strips HTML comment markers, and appends note after marker.
    ok, _ = ui.apply_candidate_action(settings, "fetch-111", "tick", note="skill <!-- captions -->")
    assert ok
    assert "- [x] 2026-12-10 · Fetch captions" in path.read_text(encoding="utf-8")
    assert "<!-- sift:fetch-111 --> · skill captions" in path.read_text(encoding="utf-8")

    # Overturning a declined candidate marks [x] and must NOT append any note.
    ok, msg = ui.apply_candidate_action(settings, "routine-444", "tick", note="should not be appended")
    assert ok
    assert "Overturn declined" in msg
    declined_line = next(
        line for line in path.read_text(encoding="utf-8").splitlines() if "routine-444" in line
    )
    assert declined_line.startswith("- [x] ")
    assert "should not be appended" not in declined_line

    # Reject deletes the line.
    ok, _ = ui.apply_candidate_action(settings, "cap:pdf-333", "reject")
    assert ok
    assert "<!-- sift:cap:pdf-333 -->" not in path.read_text(encoding="utf-8")


def test_search_and_read_transcripts_guards_path_traversal(settings: Settings) -> None:
    p1 = write_sample_transcript(settings, "s1", "sift", "claude-code", "check launchd schedule")
    write_sample_transcript(settings, "s2", "app", "antigravity", "debug css grid")

    all_res = ui.search_transcripts(settings)
    assert all_res["total"] == 2
    assert all_res["agents"] == ["antigravity", "claude-code"]
    assert all_res["repos"] == ["app", "sift"]

    filtered = ui.search_transcripts(settings, query="launchd", repo="sift", agent="claude-code")
    assert [r["session"] for r in filtered["results"]] == ["s1"]

    # Frontmatter keys must not pollute body text search.
    fm_search = ui.search_transcripts(settings, query="schema_version")
    assert fm_search["total"] == 0

    read = ui.read_transcript(settings, p1.name)
    assert read is not None
    assert read["header"]["session"] == "s1"
    assert "U: check launchd schedule" in read["body"]

    # Path traversal is rejected.
    assert ui.read_transcript(settings, "../secrets.md") is None
    assert ui.read_transcript(settings, "sub/file.md") is None


def test_dispatch_serves_ui_api_and_blocks_cross_origin_post(settings: Settings) -> None:
    write_candidates_file(settings)
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    digest_path = settings.state_dir / "digest.md"
    digest_path.write_text(
        "# sift run\n\n## Warnings\n- usage limit stopped early\n\n## Changes\n- ok\n",
        encoding="utf-8",
    )
    old = time.time() - 36 * 3600
    os.utime(digest_path, (old, old))
    p1 = write_sample_transcript(settings, "s1", "sift", "claude-code", "check launchd schedule")
    s = settings

    status, ctype, data = ui.dispatch(s, "GET", "/")
    assert status == 200
    assert ctype.startswith("text/html")
    assert '<meta name="color-scheme" content="light dark">' in data.decode("utf-8")

    for asset, prefix in (("/static/ui.css", "text/css"), ("/static/ui.js", "text/javascript")):
        status, ctype, asset_bytes = ui.dispatch(s, "GET", asset)
        assert status == 200
        assert ctype.startswith(prefix)
        assert len(asset_bytes) > 100

    status, _, data = ui.dispatch(s, "GET", "/api/overview")
    assert status == 200
    ov = json.loads(data.decode("utf-8"))
    assert ov["counts"]["open_candidates"] == 3
    assert ov["counts"]["transcripts"] == 1
    assert ov["counts"]["has_digest"] is True
    assert ov["digest_stale"] is True
    assert ov["digest_warnings"] == ["usage limit stopped early"]

    status, _, data = ui.dispatch(s, "GET", "/api/doc/digest")
    assert status == 200
    doc = json.loads(data.decode("utf-8"))
    assert doc["exists"] is True
    assert "# sift run" in doc["content"]

    status, _, _ = ui.dispatch(s, "GET", "/api/doc/nonexistent")
    assert status == 404

    status, _, data = ui.dispatch(s, "GET", "/api/transcripts?q=launchd&limit=bad")
    assert status == 200
    assert json.loads(data.decode("utf-8"))["total"] == 1

    status, _, data = ui.dispatch(s, "GET", f"/api/transcripts/{p1.name}")
    assert status == 200
    assert json.loads(data.decode("utf-8"))["header"]["session"] == "s1"

    status, _, _ = ui.dispatch(s, "GET", "/api/transcripts/../secrets.md")
    assert status == 404

    payload = json.dumps({"key": "fetch-111", "action": "reject"}).encode("utf-8")

    # Cross-origin POST is rejected with 403.
    status, _, _ = ui.dispatch(
        s,
        "POST",
        "/api/candidates/action",
        origin="https://evil.example",
        body=payload,
    )
    assert status == 403

    # Invalid JSON is rejected with 400.
    status, _, _ = ui.dispatch(
        s,
        "POST",
        "/api/candidates/action",
        origin="http://127.0.0.1:8765",
        body=b"not-json",
    )
    assert status == 400

    # Same-origin POST succeeds.
    status, _, data = ui.dispatch(
        s,
        "POST",
        "/api/candidates/action",
        origin="http://127.0.0.1:8765",
        body=payload,
    )
    assert status == 200
    assert json.loads(data.decode("utf-8"))["ok"] is True


def test_archive_sync_endpoint_runs_archive_and_guards_origin(settings: Settings, monkeypatch) -> None:
    calls: list[int] = []

    def fake_archive(cfg: Settings, warnings: list[str] | None = None) -> int:
        calls.append(1)
        if len(calls) == 2 and warnings is not None:
            warnings.append("archive push failed: offline")
        return 2 if len(calls) == 1 else 0

    monkeypatch.setattr(archive, "archive", fake_archive)

    # Cross-origin POST is rejected with 403.
    status, _, _ = ui.dispatch(settings, "POST", "/api/archive/sync", origin="https://evil.example")
    assert status == 403
    assert calls == []

    # Same-origin POST succeeds and reports updated transcript count.
    status, _, data = ui.dispatch(settings, "POST", "/api/archive/sync", origin="http://127.0.0.1:8765")
    assert status == 200
    body = json.loads(data.decode("utf-8"))
    assert body["ok"] is True
    assert body["archived"] == 2
    assert "2 transcripts updated" in body["message"]

    # Sync warnings return 502 with error details.
    status, _, data = ui.dispatch(settings, "POST", "/api/archive/sync", origin="http://127.0.0.1:8765")
    assert status == 502
    body = json.loads(data.decode("utf-8"))
    assert body["ok"] is False
    assert "offline" in body["message"]
