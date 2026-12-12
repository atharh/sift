import json
from pathlib import Path
from typing import Any

import pytest

from sift import llm
from sift.config import Settings
from sift.consumers.skills import merge
from sift.state import State


def state(settings: Settings, sessions: dict[str, list[str]], **workflows: dict[str, Any]) -> State:
    """A state with the given known workflows and sessions, each session a list of workflow ids."""
    st = State(settings.state_dir)
    st.workflows = {
        wid: {"name": wid.upper(), "steps": ["x"], "skill": None, **wf} for wid, wf in workflows.items()
    }
    for sid, ids in sessions.items():
        st.save_session(
            {
                "session": sid,
                "repo": "/repo",
                "mtime": 1.5,
                "workflows": [{"name": w, "known_id": w} for w in ids],
            }
        )
    st.save()
    return st


def answer(
    monkeypatch: pytest.MonkeyPatch, pairs: list[list[str]], buckets: list[list[str]] | None = None
) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Stands in for the model: the pair call returns `pairs` among the ids it was sent,
    the bucket call returns `buckets`. Returns the calls made: (kind, request, extra arguments)."""
    calls = []

    def fake(model, prompt, text, schema=None, **extra):
        request = json.loads(text)
        extra["model"] = model
        if "Sort these workflows into buckets" in prompt:
            calls.append(("buckets", request, extra))
            return {"buckets": [{"name": f"b{i}", "ids": ids} for i, ids in enumerate(buckets or [])]}, 0.1
        assert "Find those duplicates" in prompt
        calls.append(("pairs", request, extra))
        sent = {k["id"] for k in request["known"]}
        found = [{"ids": p, "reason": f"{p[0]} is {p[1]}"} for p in pairs if set(p) <= sent or "nope" in p]
        return {"pairs": found}, 0.5

    monkeypatch.setattr(llm, "run", fake)
    return calls


def test_merges_a_pair_and_retags_its_sessions(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    st = state(settings, {"s1": ["a", "b"], "s2": ["a"], "s3": ["b"], "s4": ["a"]}, a={}, b={}, c={})
    calls = answer(monkeypatch, [["b", "a"], ["a", "nope"]])
    log, cost = merge.merge(st, settings, "single")
    assert cost == 0.5
    [(_, request, extra)] = calls
    assert request["known"][0] == {"id": "a", "name": "A", "steps": ["x"], "sessions": 3}
    assert extra["model"] == "sonnet"
    assert extra["effort"] == "medium"
    assert log == ["ignored 1 pairs that did not name two known workflows", "merged 'B' (2) into 'A' (3)"]

    st = State(settings.state_dir)
    assert set(st.workflows) == {"a", "c"}
    assert st.counts()["a"].sessions == {"s1", "s2", "s3", "s4"}
    s1 = st.load_session("s1")
    assert s1 is not None
    assert [wf["known_id"] for wf in s1["workflows"]] == ["a", "a"]
    assert s1["mtime"] == 1.5

    record = json.loads(merge.log_path(st).read_text())
    assert record["known_after"] == 2
    [entry] = record["merges"]
    assert entry["kept"] == "a"
    assert entry["merged"]["b"]["workflow"]["name"] == "B"
    assert entry["merged"]["b"]["sessions"] == {"s1": [1], "s3": [0]}


def test_pairs_that_share_a_workflow_form_one_group(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = state(settings, {"s1": ["a"], "s2": ["a"], "s3": ["b"], "s4": ["c"]}, a={}, b={}, c={}, d={})
    answer(monkeypatch, [["b", "c"], ["c", "a"]])
    log, _ = merge.merge(st, settings, "single")
    assert log == ["merged 'B' (1), 'C' (1) into 'A' (2)"]
    assert set(State(settings.state_dir).workflows) == {"a", "d"}


def test_dry_run_lists_merges_with_reasons_and_changes_nothing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = state(settings, {"s1": ["a"], "s2": ["b"]}, a={}, b={"skill": "land"})
    answer(monkeypatch, [["a", "b"]])
    before = {p.name: p.read_text() for p in settings.state_dir.rglob("*.json")}
    log, _ = merge.merge(st, settings, "single", dry_run=True)
    assert log == ["merged 'B' (1) into 'A' (1)", "    because: a is b"]
    assert st.workflows["a"]["skill"] is None
    assert {p.name: p.read_text() for p in settings.state_dir.rglob("*.json")} == before


def test_buckets_compare_only_within_a_bucket(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    st = state(settings, {"s1": ["a"], "s2": ["b"], "s3": ["c"]}, a={}, b={}, c={}, d={})
    calls = answer(monkeypatch, [["a", "b"], ["a", "c"]], buckets=[["a", "b"], ["c"], ["d", "zz"]])
    log, cost = merge.merge(st, settings, "buckets")
    assert [kind for kind, _, _ in calls] == ["buckets", "pairs"]
    assert [k["id"] for k in calls[1][1]["known"]] == ["a", "b"]
    assert cost == pytest.approx(0.6)
    assert log == ["buckets: 3, 1 with two or more workflows", "merged 'B' (1) into 'A' (1)"]


def test_workflows_left_out_of_every_bucket_are_logged(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = state(settings, {}, a={}, b={}, c={})
    answer(monkeypatch, [], buckets=[["a"]])
    log, _ = merge.merge(st, settings, "buckets", dry_run=True)
    assert log == [
        "buckets: 1, 0 with two or more workflows",
        "buckets: 2 workflows the model left out of every bucket",
    ]


def test_a_workflow_with_a_candidate_line_keeps_its_id(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = state(settings, {"s1": ["a"], "s2": ["a"], "s3": ["b"]}, a={}, b={})
    st.written["b"] = {"repo": "/repo", "count": 2, "closed": "rejected"}
    answer(monkeypatch, [["a", "b"]])
    merge.merge(st, settings, "single")
    st = State(settings.state_dir)
    assert set(st.workflows) == {"b"}
    assert st.written == {"b": {"repo": "/repo", "count": 2, "closed": "rejected"}}
    assert st.counts()["b"].sessions == {"s1", "s2", "s3"}


def test_two_open_lines_are_kept_apart(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    st = state(settings, {"s1": ["a"], "s2": ["b"]}, a={}, b={})
    st.written = {"a": {"repo": "/r1", "count": 2}, "b": {"repo": "/r2", "count": 3}}
    answer(monkeypatch, [["a", "b"]])
    log, _ = merge.merge(st, settings, "single")
    assert log == ["kept apart: B has a candidate line of its own"]
    assert set(State(settings.state_dir).workflows) == {"a", "b"}


def test_a_closed_line_is_not_merged_into_an_open_one(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    st = state(settings, {"s1": ["a"], "s2": ["b"]}, a={}, b={})
    st.written = {"a": {"repo": "/r1", "count": 2}, "b": {"repo": "/r1", "count": 2, "closed": "rejected"}}
    answer(monkeypatch, [["a", "b"]])
    log, _ = merge.merge(st, settings, "single")
    assert log == ["kept apart: B has a candidate line of its own"]
    st = State(settings.state_dir)
    assert set(st.workflows) == {"a", "b"}
    assert st.written["b"]["closed"] == "rejected"


def test_the_kept_workflow_takes_a_merged_skill(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    st = state(settings, {"s1": ["a"], "s2": ["a"], "s3": ["b"]}, a={}, b={"skill": "land"})
    answer(monkeypatch, [["a", "b"]])
    merge.merge(st, settings, "single")
    assert State(settings.state_dir).workflows["a"]["skill"] == "land"


def test_due_once_the_known_list_grew_by_merge_every(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(merge, "MERGE_EVERY", 2)
    st = state(settings, {}, a={}, b={})
    assert merge.due(st)
    answer(monkeypatch, [])
    merge.merge(st, settings, "single")
    assert not merge.due(st)
    st.add_workflow("C", ["x"], None)
    assert not merge.due(st)
    st.add_workflow("D", ["x"], None)
    assert merge.due(st)


def test_no_merge_log_means_the_list_is_measured_from_zero(tmp_path: Path) -> None:
    st = State(tmp_path)
    for i in range(merge.MERGE_EVERY - 1):
        st.add_workflow(f"W{i}", ["x"], None)
    assert not merge.due(st)
    st.add_workflow("last", ["x"], None)
    assert merge.due(st)
