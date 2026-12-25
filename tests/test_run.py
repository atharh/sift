import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

from sift import archive, config, llm, run, transcript
from sift.consumers import skills as skills_consumer
from sift.consumers.skills import merge, writer
from sift.state import State

from conftest import FakeModel, git, user, write_transcript

LAND = {"name": "Land a branch", "steps": ["commit", "merge"], "started_by": "user", "evidence": "git land"}
SWEEP = {"name": "Sweep the backlogs", "steps": ["read", "rank"], "started_by": "user", "evidence": "sweep"}


def test_counts_across_sessions_and_writes_at_two(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND, SWEEP], "s2": [LAND]})
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    digest = Path(run.run())
    assert written == [("Land a branch", 2)]
    text = digest.read_text()
    assert "Sessions read: 2" in text
    assert "- Land a branch: 2 sessions, 1 repos" in text
    assert "Land a branch (seen 2): written to" in text


def test_second_run_reads_nothing_and_writes_nothing(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    run.run()
    model.calls.clear()
    run.run()
    assert model.calls == []
    assert written == [("Land a branch", 2)]


def test_a_changed_transcript_is_reread_without_double_counting(
    setup, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    s2 = session("s2")
    run.run()
    write_transcript(s2, [user("work in s2"), user("more work in s2")], str(repo))
    stamp = time.time() - 1800
    os.utime(s2, (stamp, stamp))
    model.calls.clear()
    run.run()
    assert "extract s2" in model.calls
    st = State(settings.state_dir)
    [wid] = st.workflows
    assert len(st.counts()[wid].sessions) == 2
    assert written == [("Land a branch", 2)]


def test_mtime_bump_without_content_change_skips_reextraction(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    run.run()

    # Touching the archived file (e.g. git sync or external tool) changes mtime without changing bytes.
    archived = archive.copies(settings)["s2"]
    bumped = archived.stat().st_mtime + 120
    os.utime(archived, (bumped, bumped))

    model.calls.clear()
    run.run()
    assert model.calls == []
    saved = State(settings.state_dir).load_session("s2")
    assert saved is not None
    assert saved["mtime"] == archived.stat().st_mtime


def test_legacy_underscore_session_id_is_not_reextracted(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, _session = setup
    folder = archive.archive_dir(settings)
    folder.mkdir(parents=True)
    header = transcript.TranscriptHeader(
        schema_version=1,
        session="rs_b69e720d-305c",
        agent="grok",
        machine="mac",
        started="",
        repo="unknown",
        repo_id="local/mac/unknown",
        directory="",
    )
    body = "# session rs_b69e720d-305c in ? at ?\nU: hello from grok\n"
    legacy_path = folder / "undated_unknown_grok_rs_b69e720d-305c.md"
    legacy_path.write_text(transcript.render(header, body), encoding="utf-8")

    model = FakeModel({"rs_b69e720d-305c": [LAND]})
    monkeypatch.setattr(llm, "run", model)
    text = Path(run.run(do_archive=False)).read_text(encoding="utf-8")
    assert "Sessions read: 1" in text

    model.calls.clear()
    text = Path(run.run(do_archive=False)).read_text(encoding="utf-8")
    assert "Sessions read: 0" in text
    assert model.calls == []


def test_a_third_session_updates_the_count(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({"s1": [LAND], "s2": [LAND], "s3": [LAND]}))
    session("s1")
    session("s2")
    run.run()
    session("s3")
    run.run()
    assert written == [("Land a branch", 2), ("Land a branch", 3)]


def test_failed_extraction_is_logged_and_retried(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})
    model.fail_sessions = {"s2"}
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert "extract failed, will retry: 2026-09-27_repo_claude-code_s2.md: rate limited" in text
    assert written == []
    model.fail_sessions = set()
    run.run()
    assert written == [("Land a branch", 2)]


def test_skill_covered_workflows_are_not_written(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    monkeypatch.setattr(
        skills_consumer, "installed", lambda _s: [{"name": "land", "description": "Land a branch"}]
    )
    model = FakeModel({"s1": [LAND], "s2": [LAND]})

    def covered(model_name, prompt, text, **kwargs):
        data, cost = model(model_name, prompt, text, **kwargs)
        for m in data.get("matches", []):
            m["skill"] = "land"
        return data, cost

    monkeypatch.setattr(llm, "run", covered)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert written == []
    assert "covered by skill `land`" in text


def test_an_unknown_skill_from_matching_is_ignored(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})

    def hallucinated(model_name, prompt, text, **kwargs):
        data, cost = model(model_name, prompt, text, **kwargs)
        for m in data.get("matches", []):
            m["skill"] = "made-up"
        return data, cost

    monkeypatch.setattr(llm, "run", hallucinated)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert written == [("Land a branch", 2)]
    assert "covered by skill `made-up`" not in text


def test_a_newly_installed_skill_is_suggested_for_an_open_line(
    setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, written, session = setup
    skill_dir = tmp_path / "skills"
    monkeypatch.setattr(config, "load", lambda: replace(settings, skill_dirs=[skill_dir]))
    model = FakeModel({"s1": [LAND], "s2": [LAND]})
    model.coverage = {"Land a branch": "land"}
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    run.run()
    assert written == [("Land a branch", 2)]
    (skill_dir / "land").mkdir(parents=True)
    (skill_dir / "land" / "SKILL.md").write_text("---\nname: land\ndescription: Land a branch\n---\n")
    model.calls.clear()
    text = Path(run.run()).read_text()
    assert model.calls == ["recheck"]
    assert "installed skills changed (added: land; removed: none)" in text
    assert writer.suggestion("land") in writer.candidates_path(settings).read_text()
    model.calls.clear()
    run.run()
    assert model.calls == []


def test_pending_skips_recent_subagent_and_out_of_range(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _, session = setup
    session("old", age=5 * 86400)
    session("mid", age=3600)
    session("live", age=10)
    sub = settings.projects_dir / "proj" / "mid" / "subagents" / "agent.jsonl"
    write_transcript(sub, [user("x")])
    s = replace(settings, quiet_minutes=15)
    assert archive.archive(s) == 2
    archived = archive.copies(s)
    old, mid = archived["old"], archived["mid"]
    st = State(settings.state_dir)
    folder = archive.archive_dir(s)
    assert skills_consumer.pending(folder, st, None, None) == [old, mid]
    assert skills_consumer.pending(folder, st, time.time() - 86400, None) == [mid]
    assert skills_consumer.pending(folder, st, None, time.time() - 86400) == [old]


def test_workflows_in_several_repos_count_repos(
    setup, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings, _written, session = setup
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    monkeypatch.setattr(llm, "run", FakeModel({"s1": [LAND], "s2": [LAND]}))
    session("s1")
    session("s2", cwd=other)
    text = Path(run.run()).read_text()
    assert "- Land a branch: 2 sessions, 2 repos" in text


def test_no_write_counts_only(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({"s1": [LAND], "s2": [LAND]}))
    session("s1")
    session("s2")
    text = Path(run.run(write=False)).read_text()
    assert written == []
    assert "## Skill candidates not yet written\n- Land a branch (seen 2) -> " in text


def test_disabled_reads_nothing(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _, _session = setup
    monkeypatch.setattr(config, "load", lambda: replace(settings, enabled=False))
    assert run.run() == "sift is disabled in its config"


def test_a_failed_match_keeps_extractions_for_the_next_run(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})
    model.fail_match = True
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert "matching failed, will retry: overloaded" in text
    assert written == []
    model.fail_match = False
    model.calls.clear()
    run.run()
    assert model.calls == ["match", "review"]
    assert written == [("Land a branch", 2)]


def test_batches_keep_sessions_whole() -> None:
    records: list[dict] = [{"workflows": [{}] * n} for n in (2, 2, 1, 3)]
    groups = skills_consumer.batches(records, 3)
    assert [[len(r["workflows"]) for r in g] for g in groups] == [[2, 2], [1, 3]]
    assert skills_consumer.batches([], 3) == []


def test_sessions_started_by_a_program_are_skipped(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    session("person")
    program = session("program")
    program.write_text(program.read_text().replace('"entrypoint": "cli"', '"entrypoint": "sdk-py"'))
    os.utime(program, (time.time() - 3600, time.time() - 3600))
    assert archive.archive(settings) == 1
    assert skills_consumer.pending(archive.archive_dir(settings), State(settings.state_dir), None, None) == [
        archive.copies(settings)["person"]
    ]


def test_no_archive_reads_synced_archive_without_raw_transcripts(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, written, _session = setup
    folder = archive.archive_dir(settings)
    folder.mkdir(parents=True)
    for sid in ("s1", "s2"):
        header = transcript.TranscriptHeader(
            schema_version=1,
            session=sid,
            agent="claude-code",
            machine="remote-vm",
            started="2026-09-27T10:00:00Z",
            repo="sift",
            repo_id="github.com/owner/sift",
            directory="/home/dev/code/sift",
        )
        body = f"# session {sid} in /home/dev/code/sift at 2026-09-27T10:00:00Z\nU: work in {sid}\n"
        (folder / archive.file_name(header)).write_text(transcript.render(header, body), encoding="utf-8")
    monkeypatch.setattr(llm, "run", FakeModel({"s1": [LAND], "s2": [LAND]}))
    text = Path(run.run(do_archive=False)).read_text()
    assert "Sessions read: 2" in text
    assert written == [("Land a branch", 2)]
    assert {s["repo"] for s in State(settings.state_dir).sessions()} == {"github.com/owner/sift"}


def test_a_usage_limit_stops_the_run_and_the_next_run_resumes(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({f"s{i}": [LAND] for i in range(20)})
    model.limit_after = 2
    monkeypatch.setattr(llm, "run", model)
    for i in range(20):
        session(f"s{i}")
    text = Path(run.run()).read_text()
    assert text.count("stopped: usage limit reached") == 1
    assert "extract failed" not in text
    assert "match" not in model.calls
    assert written == []
    model.limit_after = None
    run.run()
    assert written == [("Land a branch", 20)]


def test_write_setting_false_counts_only(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, written, session = setup
    monkeypatch.setattr(config, "load", lambda: replace(settings, write=False))
    monkeypatch.setattr(llm, "run", FakeModel({"s1": [LAND], "s2": [LAND]}))
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert written == []
    assert "- Land a branch (seen 2) -> " in text


@pytest.fixture
def suggested(setup, monkeypatch: pytest.MonkeyPatch):
    """Land a branch written at 2 sessions, then found covered by skill `land` at the third."""
    settings, written, session = setup
    monkeypatch.setattr(
        skills_consumer, "installed", lambda _s: [{"name": "land", "description": "Land a branch"}]
    )
    model = FakeModel({s: [LAND] for s in ("s1", "s2", "s3", "s4", "s5")})
    covers = False

    def maybe_covered(model_name, prompt, text, **kwargs):
        data, cost = model(model_name, prompt, text, **kwargs)
        for m in data.get("matches", []):
            m["skill"] = "land" if covers else None
        return data, cost

    monkeypatch.setattr(llm, "run", maybe_covered)
    session("s1")
    session("s2")
    run.run()
    assert written == [("Land a branch", 2)]
    covers = True
    session("s3")
    text = Path(run.run()).read_text()
    cand_path = writer.candidates_path(settings)
    assert f"Land a branch: suggested skill `land` in {cand_path}" in text
    wid = next(iter(State(settings.state_dir).workflows))
    line = next(x for x in cand_path.read_text().splitlines() if writer.marker(wid) in x)
    assert line.startswith("- [ ]")
    assert line.endswith(" · sift thinks skill `land` covers this")
    assert "closed" not in State(settings.state_dir).written[wid]
    session("s4")
    run.run()
    assert written == [("Land a branch", 2)]
    assert "covers this" in cand_path.read_text()
    return settings, written, session, wid


def edit_candidates(settings: config.Settings, old: str, new: str) -> None:
    path = writer.candidates_path(settings)
    path.write_text(path.read_text().replace(old, new))


def test_a_confirmed_suggestion_closes_as_covered_and_is_removed(suggested) -> None:
    settings, written, session, wid = suggested
    edit_candidates(settings, "- [ ]", "- [x]")
    text = Path(run.run()).read_text()
    assert "Land a branch: covered, closed" in text
    entry = State(settings.state_dir).written[wid]
    assert (entry["closed"], entry["note"]) == ("covered", "covered by skill `land`")
    assert writer.marker(wid) not in writer.candidates_path(settings).read_text()
    session("s5")
    run.run()
    assert written == [("Land a branch", 2)]


def test_a_dismissed_suggestion_keeps_the_line_open_and_counting(suggested) -> None:
    settings, written, session, wid = suggested
    edit_candidates(settings, " · sift thinks skill `land` covers this", "")
    text = Path(run.run()).read_text()
    assert "Land a branch: suggested skill `land` dismissed" in text
    assert written == [("Land a branch", 2), ("Land a branch", 4)]
    entry = State(settings.state_dir).written[wid]
    assert entry["dismissed"]
    assert "closed" not in entry
    assert "covers this" not in writer.candidates_path(settings).read_text()
    session("s5")
    run.run()
    assert written[-1] == ("Land a branch", 5)
    assert "covers this" not in writer.candidates_path(settings).read_text()


def test_ticked_and_deleted_candidates_are_never_written_again(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, written, session = setup
    note = {"name": "Digest a talk", "steps": ["fetch", "write"], "started_by": "user", "evidence": "talk"}
    model = FakeModel({s: [LAND, SWEEP, note] for s in ("s1", "s2", "s3", "s4")})
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    run.run()
    assert sorted(written) == [("Digest a talk", 2), ("Land a branch", 2), ("Sweep the backlogs", 2)]
    ids = {wf["name"]: wid for wid, wf in State(settings.state_dir).workflows.items()}
    cand_path = writer.candidates_path(settings)
    cand_path.write_text(
        f"# Skill candidates\n\n"
        f"- [x] Land a branch {writer.marker(ids['Land a branch'])} skill `land`\n"
        f"- [ ] Digest a talk {writer.marker(ids['Digest a talk'])}\n"
    )
    session("s3")
    text = Path(run.run()).read_text()
    assert written[3:] == [("Digest a talk", 3)]
    assert "Land a branch: implemented, closed" in text
    assert "Sweep the backlogs: rejected, closed" in text
    assert State(settings.state_dir).written[ids["Land a branch"]]["closed"] == "implemented"
    assert State(settings.state_dir).written[ids["Land a branch"]]["note"] == "skill `land`"
    assert writer.marker(ids["Land a branch"]) not in cand_path.read_text()
    session("s4")
    run.run()
    assert written[4:] == [("Digest a talk", 4)]


def test_lines_closed_before_removal_existed_are_removed_with_their_note(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({"s1": [LAND, SWEEP], "s2": [LAND, SWEEP]}))
    session("s1")
    session("s2")
    run.run()
    st = State(settings.state_dir)
    ids = {wf["name"]: wid for wid, wf in st.workflows.items()}
    land, sweep = ids["Land a branch"], ids["Sweep the backlogs"]
    st.written[land]["closed"] = "implemented"
    st.save()
    path = writer.candidates_path(settings)
    path.write_text(
        path.read_text()
        .replace("- [ ] Land a branch", "- [x] Land a branch")
        .replace(writer.marker(land), f"{writer.marker(land)} · skill land")
    )
    run.run()
    assert State(settings.state_dir).written[land]["note"] == "skill land"
    text = path.read_text()
    assert writer.marker(land) not in text
    assert writer.line_status(text, sweep) == "open"


def test_two_names_for_one_workflow_are_merged_and_counted_together(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings, written, session = setup
    monkeypatch.setattr(merge, "MERGE_EVERY", 2)
    merge_branch = {**LAND, "name": "Merge a branch"}
    model = FakeModel({"s1": [LAND], "s2": [merge_branch]})
    model.duplicates = [["Land a branch", "Merge a branch"]]
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert model.calls[-2:] == ["merge", "review"]
    assert len(written) == 1
    assert written[0][1] == 2
    assert "merged '" in text


def test_a_missing_candidates_file_closes_nothing(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({"s1": [LAND], "s2": [LAND]}))
    session("s1")
    session("s2")
    run.run()
    writer.candidates_path(settings).unlink()
    run.run()
    entries = State(settings.state_dir).written.values()
    assert entries
    assert all(not entry.get("closed") for entry in entries)


def test_a_decline_ticked_back_is_written_as_a_candidate_the_same_run(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, written, session = setup
    model = FakeModel({s: [SWEEP] for s in ("s1", "s2")})
    model.declined = {"Sweep the backlogs": "generic reading"}
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    run.run()
    assert written == []
    path = writer.candidates_path(settings)
    path.write_text(path.read_text().replace("- [ ]", "- [x]"))
    text = Path(run.run()).read_text()
    assert "Sweep the backlogs: reopened by you" in text
    assert written == [("Sweep the backlogs", 2)]


def test_a_declined_candidate_is_never_written_and_its_line_moves_to_declined(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, written, session = setup
    model = FakeModel({s: [LAND, SWEEP] for s in ("s1", "s2", "s3")})
    model.declined = {"Sweep the backlogs": "generic reading"}
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert written == [("Land a branch", 2)]
    assert "Sweep the backlogs: declined by review: generic reading" in text
    # A line written before the review existed is declined and removed on the next run.
    model.declined = {"Land a branch": "routine"}
    st = State(settings.state_dir)
    wid = next(k for k, w in st.workflows.items() if w["name"] == "Land a branch")
    del st.workflows[wid]["review"]
    st.save()
    session("s3")
    run.run()
    assert written == [("Land a branch", 2)]
    _head, sections = writer.parse(writer.candidates_path(settings).read_text())
    [line] = [line for line in sections[writer.DECLINED] if writer.marker(wid) in line]
    assert "Land a branch · declined: routine · Steps: commit; merge" in line
    assert not any(writer.marker(wid) in line for line in sections.get("repo", []))
    st = State(settings.state_dir)
    assert st.written[wid]["closed"] == "declined"
    assert st.workflows[wid]["review"] == {"keep": False, "reason": "routine"}


def test_a_failed_review_writes_no_candidate(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})
    model.fail_review = True
    monkeypatch.setattr(llm, "run", model)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert written == []
    assert "candidate review failed, will retry" in text
    model.fail_review = False
    run.run()
    assert written == [("Land a branch", 2)]


def test_a_usage_limit_in_review_stops_later_model_calls(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})

    def limited(model_name, prompt, text, **kwargs):
        if "review proposed skill candidates" in prompt:
            raise llm.UsageLimitError("You've hit your session limit")
        return model(model_name, prompt, text, **kwargs)

    monkeypatch.setattr(llm, "run", limited)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert "stopped: usage limit reached" in text
    assert "review divergences" not in model.calls
    assert written == []


def test_a_usage_limit_in_workflow_matching_stops_capability_matching_and_writes(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings, written, session = setup
    model = FakeModel({"s1": [LAND], "s2": [LAND]})

    def limited(model_name, prompt, text, **kwargs):
        if "match newly found" in prompt:
            raise llm.UsageLimitError("You've hit your session limit")
        return model(model_name, prompt, text, **kwargs)

    monkeypatch.setattr(llm, "run", limited)
    session("s1")
    session("s2")
    text = Path(run.run()).read_text()
    assert text.count("stopped: usage limit reached") == 1
    assert "match capabilities" not in model.calls
    assert "review" not in model.calls
    assert written == []
