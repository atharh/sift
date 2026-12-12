import json
from pathlib import Path

import pytest

from sift import config, llm
from sift.consumers.skills import coverage
from sift.state import State

GMAIL = {"name": "gmail", "description": "Download emails"}
CHROME = {"name": "google-chrome", "description": "Read Chrome tabs"}


class Recheck:
    """Stands in for the recheck call: answers each item from `skills` by name."""

    def __init__(self, skills: dict[str, str]):
        self.skills = skills
        self.requests: list[dict] = []
        self.fail = False

    def __call__(self, model, prompt, text, schema=None, **_):
        assert "already covers each capability and workflow" in prompt
        if self.fail:
            raise llm.CallError("overloaded")
        request = json.loads(text)
        self.requests.append(request)
        return {
            "covered": [{"id": i["id"], "skill": self.skills.get(i["name"])} for i in request["items"]]
        }, 0.1


@pytest.fixture
def st(tmp_path: Path) -> State:
    state = State(tmp_path / "state")
    state.capabilities = {
        "search-email": {"name": "search the user's email", "methods": {}},
        "extract-pdf": {"name": "extract text from a pdf", "methods": {}, "skill": "pdf"},
    }
    state.workflows = {
        "land-branch": {"name": "Land a branch", "steps": ["merge", "push"], "skill": "static-site"}
    }
    return state


def test_first_recheck_replaces_every_recorded_skill(
    st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Recheck({"search the user's email": "gmail"})
    monkeypatch.setattr(llm, "run", model)
    log, cost = coverage.recheck(st, [GMAIL, CHROME], settings)
    assert st.capabilities["search-email"]["skill"] == "gmail"
    assert st.capabilities["extract-pdf"]["skill"] is None
    assert st.workflows["land-branch"]["skill"] is None
    assert [i["id"] for i in model.requests[0]["items"]] == [
        "cap:search-email",
        "cap:extract-pdf",
        "land-branch",
    ]
    assert model.requests[0]["items"][2]["steps"] == ["merge", "push"]
    assert cost == pytest.approx(0.1)
    assert log == [
        "installed skills changed (added: gmail, google-chrome; removed: none): "
        "rechecked 3 capabilities and workflows, 3 now covered by a different skill or none"
    ]
    reloaded = State(st.dir)
    assert reloaded.skills == ["gmail", "google-chrome"]
    assert reloaded.capabilities["search-email"]["skill"] == "gmail"


def test_same_skills_as_last_time_make_no_call(
    st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st.skills = ["gmail", "google-chrome"]
    monkeypatch.setattr(llm, "run", Recheck({}))
    assert coverage.recheck(st, [CHROME, GMAIL], settings) == ([], 0.0)
    assert st.capabilities["extract-pdf"]["skill"] == "pdf"


def test_a_skill_name_that_is_not_installed_counts_as_none(
    st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(llm, "run", Recheck({"extract text from a pdf": "pdf"}))
    coverage.recheck(st, [GMAIL], settings)
    assert st.capabilities["extract-pdf"]["skill"] is None


def test_a_failed_call_changes_nothing_so_the_next_run_retries(
    st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Recheck({})
    model.fail = True
    monkeypatch.setattr(llm, "run", model)
    with pytest.raises(llm.CallError):
        coverage.recheck(st, [GMAIL], settings)
    assert st.capabilities["extract-pdf"]["skill"] == "pdf"
    assert st.skills is None


def test_no_installed_skills_at_the_first_recheck_clears_coverage_without_a_call(
    st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Recheck({})
    monkeypatch.setattr(llm, "run", model)
    coverage.recheck(st, [], settings)
    assert model.requests == []
    assert st.capabilities["extract-pdf"]["skill"] is None
    assert st.skills == []


def test_a_scan_that_finds_no_skills_leaves_coverage_alone(
    st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st.skills = ["pdf"]
    monkeypatch.setattr(llm, "run", Recheck({}))
    assert coverage.recheck(st, [], settings) == (
        ["skill scan found no skills; coverage left as it was"],
        0.0,
    )
    assert st.capabilities["extract-pdf"]["skill"] == "pdf"
    assert st.skills == ["pdf"]


def test_an_item_the_model_leaves_out_keeps_a_skill_still_installed(
    st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def partial(model, prompt, text, schema=None, **_):
        return {"covered": [{"id": "cap:search-email", "skill": "gmail"}]}, 0.1

    monkeypatch.setattr(llm, "run", partial)
    coverage.recheck(st, [GMAIL, {"name": "pdf", "description": "Read PDFs"}], settings)
    assert st.capabilities["extract-pdf"]["skill"] == "pdf"
    assert st.workflows["land-branch"]["skill"] is None


def test_items_go_in_batches(st: State, settings: config.Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    model = Recheck({"Land a branch": "gmail"})
    monkeypatch.setattr(llm, "run", model)
    monkeypatch.setattr(coverage, "BATCH", 2)
    coverage.recheck(st, [GMAIL], settings)
    assert [len(r["items"]) for r in model.requests] == [2, 1]
    assert st.workflows["land-branch"]["skill"] == "gmail"
