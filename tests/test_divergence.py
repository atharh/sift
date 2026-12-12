import json
from dataclasses import replace
from pathlib import Path

import pytest

from sift import config, llm, run, skills
from sift.consumers import skills as skills_consumer
from sift.consumers.skills import writer
from sift.state import State, save_json, workflow_id

from conftest import FakeModel, git

GMAIL = "Save a Gmail attachment to disk"
API = {"capability": GMAIL, "method": "Gmail API"}
CHROME = {"capability": GMAIL, "method": "JavaScript fetch in a Gmail tab"}


@pytest.fixture
def other(tmp_path: Path) -> Path:
    root = tmp_path / "other"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    return root


def gmail(settings: config.Settings) -> tuple[str, dict]:
    """The Gmail capability's id and entry, checking it is the only one added to the seeded ones."""
    caps = State(settings.state_dir).capabilities
    assert {cap["name"] for cap in caps.values()} - set(json.loads(SEED.read_text())) == {GMAIL}
    [found] = [(cid, cap) for cid, cap in caps.items() if cap["name"] == GMAIL]
    return found


def solved(settings: config.Settings) -> list[str]:
    """The lines under `## Solved differently` in the candidates file."""
    path = writer.candidates_path(settings)
    text = path.read_text() if path.exists() else ""
    body = text.partition("## Solved differently\n")[2].partition("\n## ")[0]
    return [line for line in body.splitlines() if line.startswith("- ")]


def test_two_methods_in_two_repos_write_one_line(setup, other: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME]}))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    [line] = solved(settings)
    assert (
        f"{GMAIL} · 2 methods across 2 repos · Gmail API (repo); JavaScript fetch in a Gmail tab (other)"
    ) in line
    assert "<!-- sift:cap:save-a-gmail-attachment-to-disk-" in line


def test_the_reviews_pick_ends_the_line(setup, other: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    model = FakeModel({}, {"s1": [API], "s2": [CHROME]})
    model.picks = {GMAIL: "Gmail API"}
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    [line] = solved(settings)
    assert "(other) · sift's pick: Gmail API. It needs no setup. <!-- sift:cap:" in line


def test_a_declined_divergence_writes_no_line(setup, other: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    model = FakeModel({}, {"s1": [API], "s2": [CHROME]})
    model.declined = {GMAIL: "either works"}
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    text = Path(run.run()).read_text()
    assert solved(settings) == []
    assert f"{GMAIL}: declined by review: either works" in text


def test_two_methods_in_one_repo_write_no_line(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME]}))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", started="2026-10-01T10:00:00Z")
    text = Path(run.run()).read_text()
    assert solved(settings) == []
    assert "## Solved differently\n\n" in text


def test_a_method_older_than_the_window_is_left_out(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME], "s3": [CHROME]}))
    session("s1", started="2026-08-31T10:00:00Z")
    session("s2", cwd=other, started="2026-09-20T10:00:00Z")
    session("s3", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    assert solved(settings) == []


def test_a_repo_used_only_before_the_window_is_left_out(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [API], "s3": [CHROME]}))
    session("s1", cwd=other, started="2026-03-01T10:00:00Z")
    session("s2", started="2026-09-20T10:00:00Z")
    session("s3", started="2026-10-01T10:00:00Z")
    run.run()
    assert solved(settings) == []


def test_a_method_on_the_window_edge_counts(setup, other: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME]}))
    session("s1", started="2026-09-01T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T23:00:00Z")
    run.run()
    [line] = solved(settings)
    assert "2 methods across 2 repos" in line


def test_the_window_does_not_depend_on_todays_date(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME]}))
    session("s1", started="2020-03-01T10:00:00Z")
    session("s2", cwd=other, started="2020-03-15T10:00:00Z")
    run.run()
    [line] = solved(settings)
    assert "2 methods across 2 repos" in line


def test_differently_worded_tags_for_one_capability_count_once(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    worded = {"capability": "Download a Gmail attachment", "method": "Gmail API"}
    model = FakeModel({}, {"s1": [API], "s2": [worded]})
    model.same_capability = {"Download a Gmail attachment": GMAIL}
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    assert solved(settings) == []
    cap = gmail(settings)[1]
    assert (cap["name"], len(cap["methods"])) == (GMAIL, 1)


def test_a_third_method_rewrites_the_line_in_place(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    takeout = {"capability": GMAIL, "method": "Takeout mbox export"}
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME], "s3": [takeout]}))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    session("s3", cwd=other, started="2026-10-05T10:00:00Z")
    text = Path(run.run()).read_text()
    [line] = solved(settings)
    assert "3 methods across 2 repos" in line
    assert "; Takeout mbox export (other)" in line
    assert f"{GMAIL} (solved 3 ways): written to" in text


def test_the_digest_lists_divergences_newest_use_first(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _settings, _written, session = setup
    pdf = "Extract text from a PDF"
    hard = {
        "s1": [API, {"capability": pdf, "method": "pdftotext"}],
        "s2": [CHROME],
        "s3": [{"capability": pdf, "method": "PyMuPDF"}],
    }
    monkeypatch.setattr(llm, "run", FakeModel({}, hard))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    session("s3", cwd=other, started="2026-10-07T10:00:00Z")
    text = Path(run.run(write=False)).read_text()
    section = text.partition("## Solved differently\n")[2].partition("\n\n")[0]
    assert section.splitlines() == [
        f"- {pdf} (newest use 2026-10-07): PyMuPDF (other); pdftotext (repo)",
        f"- {GMAIL} (newest use 2026-10-01): Gmail API (repo); JavaScript fetch in a Gmail tab (other)",
    ]


def test_a_usage_limit_in_capability_matching_stops_and_the_next_run_resumes(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    model = FakeModel({}, {"s1": [API], "s2": [CHROME]})
    model.limit_capabilities = True
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    text = Path(run.run()).read_text()
    assert text.count("stopped: usage limit reached") == 1
    assert solved(settings) == []
    model.limit_capabilities = False
    model.calls.clear()
    run.run()
    assert model.calls == ["match capabilities", "review divergences"]
    [line] = solved(settings)
    assert "2 methods across 2 repos" in line
    model.calls.clear()
    run.run()
    assert model.calls == []
    cap = gmail(settings)[1]
    assert len(cap["methods"]) == 2


def test_a_failed_capability_match_is_retried_next_run(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    model = FakeModel({}, {"s1": [API], "s2": [CHROME]})
    model.fail_capabilities = True
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    text = Path(run.run()).read_text()
    assert "capability matching failed, will retry: overloaded" in text
    assert solved(settings) == []
    model.fail_capabilities = False
    run.run()
    assert len(solved(settings)) == 1


@pytest.mark.parametrize("how", ["flag", "setting"])
def test_counting_only_runs_write_no_divergence_line(
    how: str, setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    if how == "setting":
        monkeypatch.setattr(config, "load", lambda: replace(settings, write=False))
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME]}))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    text = Path(run.run(write=how != "flag")).read_text()
    assert solved(settings) == []
    assert f"- {GMAIL} (newest use 2026-10-01)" in text


def test_a_covered_capability_writes_no_line_and_the_digest_names_its_skill(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(skills_consumer, "installed", lambda _s: [{"name": "gmail", "description": "Gmail"}])
    model = FakeModel({}, {"s1": [API], "s2": [CHROME]})
    model.capability_skills = {GMAIL: "gmail"}
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    text = Path(run.run()).read_text()
    assert solved(settings) == []
    assert (
        f"- {GMAIL} (newest use 2026-10-01): Gmail API (repo); JavaScript fetch in a Gmail tab (other), "
        "covered by skill `gmail`"
    ) in text
    cap = gmail(settings)[1]
    assert cap.get("skill") == "gmail"


def test_an_unknown_skill_from_capability_matching_is_ignored(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    model = FakeModel({}, {"s1": [API], "s2": [CHROME]})
    model.capability_skills = {GMAIL: "made-up"}
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    assert len(solved(settings)) == 1
    assert gmail(settings)[1].get("skill") is None


def test_the_first_covering_skill_returned_is_kept(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(
        skills_consumer,
        "installed",
        lambda _s: [{"name": "gmail", "description": "Gmail"}, {"name": "mail-tools", "description": "Mail"}],
    )
    model = FakeModel({}, {"s1": [API], "s2": [CHROME]})
    model.capability_skills = {GMAIL: "gmail"}
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    run.run()
    model.capability_skills = {GMAIL: "mail-tools"}
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    cap = gmail(settings)[1]
    assert cap.get("skill") == "gmail"


@pytest.fixture
def suggested(setup, other: Path, monkeypatch: pytest.MonkeyPatch):
    """The Gmail divergence written at two methods, then found covered by skill `gmail` at a third session."""
    settings, _written, session = setup
    monkeypatch.setattr(skills_consumer, "installed", lambda _s: [{"name": "gmail", "description": "Gmail"}])
    model = FakeModel({}, {"s1": [API], "s2": [CHROME], "s3": [API], "s4": [CHROME], "s5": [API]})
    monkeypatch.setattr(llm, "run", model)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    assert len(solved(settings)) == 1
    model.capability_skills = {GMAIL: "gmail"}
    session("s3", cwd=other, started="2026-10-02T10:00:00Z")
    text = Path(run.run()).read_text()
    assert f"{GMAIL}: suggested skill `gmail` in {writer.candidates_path(settings)}" in text
    [line] = solved(settings)
    assert line.startswith("- [ ]")
    assert line.endswith(" · sift thinks skill `gmail` covers this")
    cid = gmail(settings)[0]
    return settings, session, cid, model


def edit_candidates(settings: config.Settings, old: str, new: str) -> None:
    path = writer.candidates_path(settings)
    path.write_text(path.read_text().replace(old, new))


def test_a_confirmed_suggestion_closes_the_divergence_as_covered(suggested) -> None:
    settings, session, cid, _model = suggested
    edit_candidates(settings, "- [ ]", "- [x]")
    text = Path(run.run()).read_text()
    assert f"{GMAIL}: covered, closed" in text
    entry = State(settings.state_dir).written[f"cap:{cid}"]
    assert (entry["closed"], entry["note"]) == ("covered", "covered by skill `gmail`")
    assert solved(settings) == []
    session("s4", started="2026-10-03T10:00:00Z")
    run.run()
    assert solved(settings) == []


def test_a_dismissed_suggestion_keeps_the_divergence_open_and_current(suggested) -> None:
    settings, session, cid, model = suggested
    edit_candidates(settings, " · sift thinks skill `gmail` covers this", "")
    text = Path(run.run()).read_text()
    assert f"{GMAIL}: suggested skill `gmail` dismissed" in text
    entry = State(settings.state_dir).written[f"cap:{cid}"]
    assert entry["dismissed"]
    assert "closed" not in entry
    model.hard_steps["s4"] = [{"capability": GMAIL, "method": "Takeout mbox export"}]
    session("s4", started="2026-10-03T10:00:00Z")
    run.run()
    [line] = solved(settings)
    assert "3 methods across 2 repos" in line
    assert "covers this" not in line


def test_a_ticked_divergence_is_removed_with_its_note_and_never_written_again(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    takeout = {"capability": GMAIL, "method": "Takeout mbox export"}
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME], "s3": [takeout]}))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    edit_candidates(settings, "- [ ]", "- [x]")
    edit_candidates(settings, "(other) <!--", "(other) · merged into skill gmail <!--")
    text = Path(run.run()).read_text()
    assert f"{GMAIL}: implemented, closed" in text
    assert solved(settings) == []
    [entry] = State(settings.state_dir).written.values()
    assert (entry["closed"], entry["note"]) == ("implemented", "merged into skill gmail")
    session("s3", cwd=other, started="2026-10-05T10:00:00Z")
    run.run()
    assert solved(settings) == []


def test_a_ticked_divergence_with_nothing_added_keeps_the_whole_line(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME]}))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    edit_candidates(settings, "- [ ]", "- [x]")
    run.run()
    [entry] = State(settings.state_dir).written.values()
    assert entry["note"].startswith("- [x] ")
    assert entry["note"].endswith("Gmail API (repo); JavaScript fetch in a Gmail tab (other)")


def test_a_deleted_divergence_is_never_written_again(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    takeout = {"capability": GMAIL, "method": "Takeout mbox export"}
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME], "s3": [takeout]}))
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    run.run()
    [line] = solved(settings)
    edit_candidates(settings, line + "\n", "")
    session("s3", cwd=other, started="2026-10-05T10:00:00Z")
    text = Path(run.run()).read_text()
    assert f"{GMAIL}: rejected, closed" in text
    assert solved(settings) == []
    [entry] = State(settings.state_dir).written.values()
    assert entry["closed"] == "rejected"


def test_a_failed_skill_scan_is_logged_and_the_run_goes_on(
    setup, other: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}, {"s1": [API], "s2": [CHROME]}))

    def unreadable(_dirs: list[Path]) -> list[dict[str, str]]:
        raise PermissionError("SKILL.md")

    monkeypatch.setattr(skills, "installed", unreadable)
    session("s1", started="2026-09-20T10:00:00Z")
    session("s2", cwd=other, started="2026-10-01T10:00:00Z")
    text = Path(run.run()).read_text()
    assert "skill scan failed, will retry: SKILL.md" in text
    assert State(settings.state_dir).written == {}


SEED = Path(__file__).parent.parent / "src" / "sift" / "capabilities-seed.json"


def test_a_run_with_no_capability_list_creates_it_from_the_seed(
    setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _written, _session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}))
    run.run()
    caps = State(settings.state_dir).capabilities
    canonical = set(json.loads(SEED.read_text()))
    assert sorted(cap["name"] for cap in caps.values()) == sorted(canonical)
    assert all(cap["methods"] == {} for cap in caps.values())


def test_an_empty_capability_list_is_started_from_the_seed(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, _session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}))
    save_json(settings.state_dir / "capabilities.json", {})
    run.run()
    assert len(State(settings.state_dir).capabilities) == len(set(json.loads(SEED.read_text())))


def test_a_run_with_a_capability_list_leaves_it_alone(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, _session = setup
    monkeypatch.setattr(llm, "run", FakeModel({}))
    known = {"mine-abc123": {"name": "Something of mine", "methods": {}}}
    save_json(settings.state_dir / "capabilities.json", known)
    run.run()
    assert State(settings.state_dir).capabilities == known


def test_a_pair_mapped_to_a_seeded_capability_lands_on_it(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, _written, session = setup
    seeded = "read a public web page"
    model = FakeModel({}, {"s1": [{"capability": seeded, "method": "curl"}]})
    answers = []

    def recording(*args, **kwargs):
        data, cost = model(*args, **kwargs)
        answers.append(data)
        return data, cost

    monkeypatch.setattr(llm, "run", recording)
    session("s1")
    run.run()
    # The matcher found the seeded capability among the known ones, rather than naming a new one.
    assert [m["capability_id"] for a in answers for m in a.get("matches", [])] == [workflow_id(seeded)]
    st = State(settings.state_dir)
    record = st.load_session("s1")
    assert record
    [step] = record["hard_steps"]
    assert step["capability_id"] == workflow_id(seeded)
    assert list(st.capabilities[workflow_id(seeded)]["methods"].values()) == [{"name": "curl"}]
