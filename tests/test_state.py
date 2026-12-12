from pathlib import Path

from sift.state import State, repo_root, workflow_id

from conftest import git


def record(session: str, repo: str, *ids: str) -> dict:
    return {"session": session, "repo": repo, "workflows": [{"name": i, "known_id": i} for i in ids]}


def test_workflow_id_is_stable_and_readable() -> None:
    wid = workflow_id("Land a worktree branch and push")
    assert wid == workflow_id("Land a worktree branch and push")
    assert wid.startswith("land-a-worktree-branch-and-push-")
    assert wid != workflow_id("Land a worktree branch and push!")


def test_counts_sessions_and_repos(tmp_path: Path) -> None:
    st = State(tmp_path)
    st.save_session(record("s1", "/a", "w1", "w2"))
    st.save_session(record("s2", "/b", "w1"))
    counts = st.counts()
    assert counts["w1"].sessions == {"s1", "s2"}
    assert counts["w1"].repos == {"/a", "/b"}
    assert counts["w2"].sessions == {"s1"}


def test_rewriting_a_session_does_not_double_count(tmp_path: Path) -> None:
    st = State(tmp_path)
    st.save_session(record("s1", "/a", "w1"))
    st.save_session(record("s1", "/a", "w1"))
    assert st.counts()["w1"].sessions == {"s1"}


def test_state_round_trips(tmp_path: Path) -> None:
    st = State(tmp_path)
    wid = st.add_workflow("Do a thing", ["a", "b"], None)
    st.written[wid] = {"repo": "/a", "count": 2}
    st.save()
    again = State(tmp_path)
    assert again.workflows[wid] == {"name": "Do a thing", "steps": ["a", "b"], "skill": None}
    assert again.written[wid]["count"] == 2


def test_add_workflow_keeps_the_first_definition(tmp_path: Path) -> None:
    st = State(tmp_path)
    wid = st.add_workflow("Do a thing", ["a"], None)
    assert st.add_workflow("Do a thing", ["b"], "skill") == wid
    assert st.workflows[wid]["steps"] == ["a"]


def test_repo_root_folds_worktrees_into_their_repo(repo: Path) -> None:
    assert repo_root(f"{repo}/.claude/worktrees/feature") == str(repo)
    git(repo, "worktree", "add", "-q", str(repo.parent / "elsewhere"), "-b", "other")
    assert repo_root(str(repo.parent / "elsewhere")) == str(repo.resolve())
    (repo / "sub").mkdir()
    assert repo_root(str(repo / "sub")) == str(repo.resolve())


def test_repo_root_of_a_missing_or_plain_directory(tmp_path: Path) -> None:
    assert repo_root("/no/such/dir") == "/no/such/dir"
    plain = tmp_path / "plain"
    plain.mkdir()
    assert repo_root(str(plain)) == str(plain)
