import datetime
import json

import pytest

from sift import config, llm
from sift.consumers.skills import declined, review, writer
from sift.state import State

TODAY = datetime.date(2026, 11, 3)
LATER = TODAY + datetime.timedelta(days=14)


@pytest.fixture
def s(settings: config.Settings) -> config.Settings:
    return settings


@pytest.fixture
def st(s: config.Settings) -> State:
    state = State(s.state_dir)
    state.workflows = {
        "land": {"name": "Land a branch", "steps": ["commit", "push"], "review": {"keep": False}}
    }
    for i in range(4):
        state.save_session({"session": f"s{i}", "repo": "/r/resume", "workflows": [{"known_id": "land"}]})
    state.written["land"] = {
        "closed": "declined",
        "reason": "routine",
        "declined_on": TODAY.isoformat(),
        "declined_at": 2,
    }
    state.save()
    return state


def candidates(settings: config.Settings) -> dict[str, list[str]]:
    """Each section's candidate lines."""
    sections = writer.parse(writer.candidates_path(settings).read_text())[1]
    return {name: [line for line in lines if line.startswith("- ")] for name, lines in sections.items()}


def edit(settings: config.Settings, old: str, new: str) -> None:
    path = writer.candidates_path(settings)
    path.write_text(path.read_text().replace(old, new))


def test_a_decline_shows_under_its_section_once(st: State, s: config.Settings) -> None:
    assert declined.show(st, s, TODAY) == []
    [line] = candidates(s)[writer.DECLINED]
    assert line.endswith("· Land a branch · declined: routine · Steps: commit; push <!-- sift:land -->")
    before = writer.candidates_path(s).read_text()
    declined.show(st, s, TODAY + datetime.timedelta(days=3))
    assert writer.candidates_path(s).read_text() == before


def test_an_open_line_moves_under_declined_keeping_what_the_person_added(
    st: State, s: config.Settings
) -> None:
    writer.write_line("land", "Land a branch · Steps: commit", "resume", s)
    edit(s, "<!-- sift:land -->", "<!-- sift:land --> · ask Sam")
    declined.show(st, s, TODAY)
    lines = candidates(s)
    assert "resume" not in lines
    [line] = lines[writer.DECLINED]
    assert "declined: routine" in line
    assert State(st.dir).written["land"]["note"] == "ask Sam"


def test_an_open_line_ticked_before_its_decline_moved_is_done(st: State, s: config.Settings) -> None:
    writer.write_line("land", "Land a branch · Steps: commit", "resume", s)
    edit(s, "- [ ]", "- [x]")
    log = declined.show(st, s, TODAY)
    assert log == ["Land a branch: ticked before its decline was shown, closed as implemented"]
    assert State(st.dir).written["land"]["closed"] == "implemented"
    assert writer.DECLINED not in candidates(s)


def test_a_ticked_decline_is_reopened_for_good_and_its_line_removed(st: State, s: config.Settings) -> None:
    declined.show(st, s, TODAY)
    edit(s, "- [ ]", "- [x]")
    log = declined.show(st, s, TODAY)
    assert log[0] == "Land a branch: reopened by you"
    saved = State(st.dir)
    assert "land" not in saved.written
    assert saved.workflows["land"]["review"] == {"keep": True, "reason": "reopened by you"}
    assert writer.marker("land") not in writer.candidates_path(s).read_text()


def test_a_decline_whose_days_are_up_is_removed_and_stands(st: State, s: config.Settings) -> None:
    declined.show(st, s, TODAY)
    log = declined.show(st, s, LATER)
    assert log == [f"removed 1 closed candidate from {writer.candidates_path(s)}"]
    assert writer.DECLINED not in candidates(s)
    # Settled by the next run, once the line is gone.
    assert "settled" not in State(st.dir).written["land"]
    assert declined.show(st, s, LATER) == []
    entry = State(st.dir).written["land"]
    assert entry["settled"] == "expired"
    assert entry["note"] == "declined by review: routine"


def test_a_decline_the_person_deleted_stands_and_is_never_reviewed_again(
    st: State, s: config.Settings
) -> None:
    declined.show(st, s, TODAY)
    writer.candidates_path(s).write_text(writer.HEADER)
    declined.show(st, s, TODAY)
    assert State(st.dir).written["land"]["settled"] == "deleted"
    assert writer.marker("land") not in writer.candidates_path(s).read_text()
    assert declined.regrown(st, s) == []


def test_a_workflow_seen_in_twice_its_sessions_is_reviewed_again(st: State, s: config.Settings) -> None:
    st.written["land"]["declined_at"] = 3
    assert declined.regrown(st, s) == []
    st.written["land"]["declined_at"] = 2
    st.written["land"]["settled"] = "expired"
    assert declined.regrown(st, s) == ["Land a branch: seen 4 times, 2 when declined, reviewed again"]
    # The entry stays until the review answers, so the decline is still tracked if it fails.
    assert st.written["land"]["regrown"] is True
    assert "review" not in st.workflows["land"]
    assert declined.regrown(st, s) == []


def test_a_decline_reviewed_again_is_kept_or_declined_afresh(
    st: State, s: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st.written["land"].update(regrown=True, settled="expired")
    del st.workflows["land"]["review"]
    answers = [False, True]

    def model(name, prompt, text, **_):
        [c] = json.loads(text)["candidates"]
        return {"verdicts": [{"id": c["id"], "keep": answers.pop(0), "reason": "still routine"}]}, 0.1

    monkeypatch.setattr(llm, "run", model)
    review.review(st, ["land"], [], s)
    entry = st.written["land"]
    assert (entry["closed"], entry["declined_at"]) == ("declined", 4)
    assert "regrown" not in entry
    assert "settled" not in entry
    del st.workflows["land"]["review"]
    review.review(st, ["land"], [], s)
    assert "land" not in st.written


def test_an_expired_decline_declined_again_is_shown_again(
    st: State, s: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    declined.show(st, s, TODAY)
    declined.show(st, s, LATER)
    declined.show(st, s, LATER)
    assert State(st.dir).written["land"]["settled"] == "expired"
    assert declined.regrown(st, s)

    def model(name, prompt, text, **_):
        [c] = json.loads(text)["candidates"]
        return {"verdicts": [{"id": c["id"], "keep": False, "reason": "still routine"}]}, 0.1

    monkeypatch.setattr(llm, "run", model)
    review.review(st, ["land"], [], s)
    assert "shown" not in st.written["land"]
    redeclined = datetime.date.today()
    declined.show(st, s, redeclined)
    [line] = candidates(s)[writer.DECLINED]
    assert "declined: still routine" in line
    assert "settled" not in State(st.dir).written["land"]


def test_a_divergence_with_a_new_method_is_reviewed_again(st: State, s: config.Settings) -> None:
    st.capabilities = {
        "pdf": {
            "name": "render a pdf",
            "methods": {"a": {"name": "pandoc"}, "b": {"name": "build script"}, "c": {"name": "Safari"}},
            "review": {"methods": ["Safari", "build script", "pandoc"], "keep": False},
        }
    }
    st.written = {
        "cap:pdf": {"closed": "declined", "reason": "either works", "declined_on": TODAY.isoformat()}
    }
    for i, (method, repo) in enumerate([("a", "/r/one"), ("b", "/r/two")]):
        st.save_session(
            {
                "session": f"d{i}",
                "repo": repo,
                "started": "2026-11-01",
                "hard_steps": [{"capability_id": "pdf", "method_id": method}],
            }
        )
    # A method that dropped out of the window is no new evidence.
    assert declined.regrown(st, s) == []
    st.capabilities["pdf"]["review"]["methods"] = ["pandoc"]
    assert declined.regrown(st, s) == ["render a pdf: a method was added since its decline, reviewed again"]
    assert st.written["cap:pdf"]["regrown"] is True


def test_a_reopened_divergence_stays_kept_whatever_its_methods(st: State) -> None:
    st.capabilities = {"pdf": {"name": "render a pdf", "methods": {}}}
    st.written["cap:pdf"] = {"closed": "declined"}
    declined.reopen(st, "cap:pdf")
    found = review.Divergence("pdf", "render a pdf", TODAY, None, {"x": {"/r/a"}, "y": {"/r/b"}})
    verdict = review.current(st, found)
    assert verdict is not None
    assert verdict["by_person"] is True
    assert "cap:pdf" not in st.written
