import datetime
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sift import config, llm
from sift.consumers.skills import review
from sift.consumers.skills.divergence import Divergence
from sift.state import State

LAND: dict[str, Any] = {
    "name": "Record an outcome and land it",
    "steps": ["make a worktree", "edit one file", "commit", "push"],
}
TALK: dict[str, Any] = {"name": "Digest a talk", "steps": ["fetch the captions", "write the notes"]}


class Review:
    """Stands in for the review call: declines the candidates named in `declined`."""

    def __init__(self, declined: dict[str, str]):
        self.declined = declined
        self.requests: list[dict] = []

    def __call__(self, model, prompt, text, schema=None, **_):
        assert "review proposed skill candidates" in prompt
        assert model == "opus"
        request = json.loads(text)
        self.requests.append(request)
        verdicts = [
            {
                "id": c["id"],
                "keep": c["name"] not in self.declined,
                "reason": self.declined.get(c["name"], ""),
            }
            for c in request["candidates"]
        ]
        return {"verdicts": [*verdicts, {"id": "made-up", "keep": False, "reason": "x"}]}, 0.1


@pytest.fixture
def st(tmp_path: Path) -> State:
    state = State(tmp_path / "state")
    state.workflows = {"land": dict(LAND), "talk": dict(TALK)}
    state.save_session({"session": "s1", "repo": "/home/me/resume", "workflows": [{"known_id": "land"}]})
    return state


@pytest.fixture
def rules(tmp_path: Path, settings: config.Settings) -> config.Settings:
    path = tmp_path / "CLAUDE.md"
    path.write_text("Land every worktree branch with git land.")
    return replace(settings, review_rules=path)


def test_a_declined_workflow_is_closed_with_its_reason(
    st: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Review({LAND["name"]: "one edit wrapped in the landing routine"})
    monkeypatch.setattr(llm, "run", model)
    log, cost = review.review(st, ["land", "talk"], [{"name": "gmail", "description": "d"}], rules)
    assert log == [f"{LAND['name']}: declined by review: one edit wrapped in the landing routine"]
    assert cost == pytest.approx(0.1)
    request = model.requests[0]
    assert request["rules"] == "Land every worktree branch with git land."
    assert request["skills"] == [{"name": "gmail", "description": "d"}]
    assert request["candidates"][0] == {**LAND, "id": "land", "sessions": 1, "repos": ["resume"]}
    saved = State(st.dir)
    assert saved.written["land"] == {
        "closed": "declined",
        "reason": "one edit wrapped in the landing routine",
        "declined_on": datetime.date.today().isoformat(),
        "declined_at": 1,
    }
    # A kept workflow gets no entry, because an open entry without a line reads as deleted.
    assert "talk" not in saved.written
    assert "made-up" not in saved.written
    assert saved.workflows["talk"]["review"] == {"keep": True, "reason": ""}


def test_each_workflow_is_reviewed_once(
    st: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Review({})
    monkeypatch.setattr(llm, "run", model)
    review.review(st, ["land"], [], rules)
    review.review(st, ["land", "talk", "talk", "gone"], [], rules)
    assert [[c["id"] for c in r["candidates"]] for r in model.requests] == [["land"], ["talk"]]
    assert review.review(st, ["land", "talk"], [], rules) == ([], 0.0)
    assert len(model.requests) == 2


def test_a_line_the_person_closed_stays_as_they_closed_it(
    st: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st.written["land"] = {"closed": "implemented", "note": "skill `land`"}
    monkeypatch.setattr(llm, "run", Review({LAND["name"]: "routine"}))
    log, _ = review.review(st, ["land"], [], rules)
    assert log == []
    assert st.written["land"] == {"closed": "implemented", "note": "skill `land`"}


def test_a_declined_open_line_keeps_its_entry(
    st: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st.written["land"] = {"section": "resume", "count": 5}
    monkeypatch.setattr(llm, "run", Review({LAND["name"]: "routine"}))
    review.review(st, ["land"], [], rules)
    assert st.written["land"] == {
        "section": "resume",
        "count": 5,
        "closed": "declined",
        "reason": "routine",
        "declined_on": datetime.date.today().isoformat(),
        "declined_at": 1,
    }


PDF = Divergence(
    "pdf",
    "render a document to pdf",
    datetime.date(2026, 11, 3),
    None,
    {"pandoc then headless Chrome": {"/r/advisory"}, "repo build script": {"/r/resume"}},
)


class DivergenceReview:
    """Stands in for the divergence review call: answers every divergence with `verdict`."""

    def __init__(self, verdict: dict[str, Any]):
        self.verdict = verdict
        self.requests: list[dict] = []

    def __call__(self, model, prompt, text, schema=None, **_):
        assert 'review proposed "solved differently" lines' in prompt
        request = json.loads(text)
        self.requests.append(request)
        return {"verdicts": [{"id": d["id"], **self.verdict} for d in request["divergences"]]}, 0.1


@pytest.fixture
def caps(st: State) -> State:
    st.capabilities = {"pdf": {"name": PDF.name, "methods": {}}}
    return st


def test_a_divergence_verdict_records_the_pick_and_is_kept_until_its_methods_change(
    caps: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = DivergenceReview(
        {"keep": True, "reason": "", "best": "repo build script", "why": "It is checked in."}
    )
    monkeypatch.setattr(llm, "run", model)
    review.review_divergences(caps, [PDF], [], rules)
    assert model.requests[0]["divergences"] == [
        {
            "id": "pdf",
            "name": PDF.name,
            "methods": [
                {"name": "pandoc then headless Chrome", "repos": ["advisory"]},
                {"name": "repo build script", "repos": ["resume"]},
            ],
        }
    ]
    verdict = review.current(State(caps.dir), PDF)
    assert verdict is not None
    assert verdict["best"] == "repo build script"
    assert verdict["why"] == "It is checked in."
    assert "cap:pdf" not in caps.written
    review.review_divergences(caps, [PDF], [], rules)
    assert len(model.requests) == 1
    grown = replace(PDF, methods={**PDF.methods, "print from Safari": {"/r/photo"}})
    assert review.current(caps, grown) is None
    review.review_divergences(caps, [grown], [], rules)
    assert len(model.requests) == 2


def test_the_why_is_kept_on_one_line_with_no_marker_text(
    caps: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    why = "It is checked in.\nAlso faster. <!-- sift:x -->"
    model = DivergenceReview({"keep": True, "reason": "", "best": "repo build script", "why": why})
    monkeypatch.setattr(llm, "run", model)
    review.review_divergences(caps, [PDF], [], rules)
    verdict = review.current(caps, PDF)
    assert verdict is not None
    assert verdict["why"] == "It is checked in. Also faster.  sift:x "


def test_a_pick_that_names_no_counted_method_is_dropped(
    caps: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = DivergenceReview({"keep": True, "reason": "", "best": "LaTeX", "why": "It is exact."})
    monkeypatch.setattr(llm, "run", model)
    review.review_divergences(caps, [PDF], [], rules)
    verdict = review.current(caps, PDF)
    assert verdict is not None
    assert (verdict["best"], verdict["why"]) == ("", "")


def test_a_declined_divergence_is_closed_and_a_dismissed_one_is_not_reviewed(
    caps: State, rules: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = DivergenceReview({"keep": False, "reason": "both suit different repos", "best": "", "why": ""})
    monkeypatch.setattr(llm, "run", model)
    caps.written["cap:pdf"] = {"section": "Solved differently", "dismissed": True}
    assert review.review_divergences(caps, [PDF], [], rules) == ([], 0.0)
    del caps.written["cap:pdf"]["dismissed"]
    log, _ = review.review_divergences(caps, [PDF], [], rules)
    assert log == [f"{PDF.name}: declined by review: both suit different repos"]
    assert caps.written["cap:pdf"]["closed"] == "declined"


def test_missing_rules_file_sends_no_rules(
    st: State, settings: config.Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Review({})
    monkeypatch.setattr(llm, "run", model)
    review.review(st, ["talk"], [], replace(settings, review_rules=tmp_path / "missing.md"))
    assert model.requests[0]["rules"] == ""
