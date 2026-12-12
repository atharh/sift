import datetime
from pathlib import Path

import pytest

from sift import llm
from sift.config import Settings
from sift.consumers.skills import writer
from sift.state import Seen

WORKFLOW = {"name": "Land a branch", "steps": ["commit", "merge", "push"]}
TODAY = datetime.date.today().isoformat()


def seen(n: int, *repos: Path) -> Seen:
    return Seen(sessions={f"s{i}" for i in range(n)}, repos={str(r) for r in repos})


def candidates(settings: Settings) -> str:
    return writer.candidates_path(settings).read_text()


def test_item_text_names_count_repos_steps_and_marker(repo: Path) -> None:
    text = writer.item_text("w1", WORKFLOW, seen(3, repo))
    assert "seen 3 times across 1 repo (repo)" in text
    assert "Steps: commit; merge; push" in text
    assert text.endswith("<!-- sift:w1 -->")


def test_section(repo: Path, tmp_path: Path) -> None:
    assert writer.section(seen(2, repo)) == "repo"
    assert writer.section(seen(2, repo, tmp_path)) == writer.SEVERAL


def part(name: str, *lines: str) -> str:
    """A section as render writes it: heading, intro, then lines."""
    return f"\n## {name}\n\n{writer.intro(name)}\n\n" + "".join(f"{line}\n" for line in lines)


def test_with_item_appends_under_its_section_and_creates_sections_in_order() -> None:
    text = writer.with_item("# Head\n", "w1", "- one <!-- sift:w1 -->", "zeta")
    assert text == writer.HEADER + part("zeta", "- one <!-- sift:w1 -->").lstrip("\n")
    text = writer.with_item(text, "w2", "- two <!-- sift:w2 -->", "Alpha")
    text = writer.with_item(text, "w3", "- three <!-- sift:w3 -->", writer.SEVERAL)
    text = writer.with_item(text, "w4", "- four <!-- sift:w4 -->", "zeta")
    assert text == (
        writer.HEADER.rstrip("\n")
        + "\n"
        + part(writer.SEVERAL, "- three <!-- sift:w3 -->")
        + part("Alpha", "- two <!-- sift:w2 -->")
        + part("zeta", "- one <!-- sift:w1 -->", "- four <!-- sift:w4 -->")
    )


def test_with_item_replaces_in_place_and_moves_across_sections() -> None:
    head = writer.HEADER.rstrip("\n") + "\n"
    text = head + part("a", "- one <!-- sift:w1 -->", "- two <!-- sift:w2 -->")
    text = writer.with_item(text, "w1", "- ONE <!-- sift:w1 -->", "a")
    assert text == head + part("a", "- ONE <!-- sift:w1 -->", "- two <!-- sift:w2 -->")
    text = writer.with_item(text, "w1", "- ONE+ <!-- sift:w1 -->", writer.SEVERAL)
    assert text == head + part(writer.SEVERAL, "- ONE+ <!-- sift:w1 -->") + part(
        "a", "- two <!-- sift:w2 -->"
    )
    assert text.count("sift:w1") == 1


def test_each_section_explains_itself_and_an_old_header_is_replaced() -> None:
    old = "# Skill candidates\n\nAn older intro.\n\n## repo\n\n- one <!-- sift:w1 -->\n"
    text = writer.with_item(old, "w2", "- two <!-- sift:w2 -->", writer.DECLINED)
    assert "An older intro." not in text
    assert text.startswith(writer.HEADER)
    assert f"## repo\n\n{writer.REPO_INTRO}\n\n- one" in text
    assert f"## {writer.DECLINED}\n\n{writer.INTROS[writer.DECLINED]}\n\n- two" in text
    # Reading the file back does not stack a second copy of each intro.
    assert writer.with_item(text, "w2", "- two <!-- sift:w2 -->", writer.DECLINED) == text
    # An intro from an older sift, or one edited by hand, gives way to the current one.
    edited = text.replace(writer.REPO_INTRO, "An older repo intro.")
    assert writer.with_item(edited, "w2", "- two <!-- sift:w2 -->", writer.DECLINED) == text
    assert [line for line in writer.parse(text)[1]["repo"] if line] == ["- one <!-- sift:w1 -->"]


def test_creates_the_file_in_state_dir(
    repo: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_model(*_args, **_kwargs):
        raise AssertionError("the writer must not call the model")

    monkeypatch.setattr(llm, "run", no_model)
    status, cost = writer.write("w1", WORKFLOW, seen(2, repo), settings)
    expected = settings.state_dir / "skill-candidates.md"
    assert status == f"written to {expected}"
    assert cost == 0.0
    text = candidates(settings)
    assert text.startswith(writer.HEADER)
    assert f"\n## repo\n\n{writer.REPO_INTRO}\n\n- [ ] " in text
    assert text.endswith(f"- [ ] {TODAY} · {writer.item_text('w1', WORKFLOW, seen(2, repo))}\n")


def test_updates_the_count_in_place(repo: Path, settings: Settings) -> None:
    writer.write("w1", WORKFLOW, seen(2, repo), settings)
    writer.write("w2", {"name": "Other", "steps": ["x"]}, seen(2, repo), settings)
    status, _ = writer.write("w1", WORKFLOW, seen(5, repo), settings)
    assert status.startswith("written")
    text = candidates(settings)
    assert text.count("<!-- sift:w1 -->") == 1
    assert "seen 5 times" in text
    assert "seen 2 times" in text.split("<!-- sift:w1 -->")[1]


def test_a_line_seen_in_a_second_repo_moves_to_the_several_section(
    repo: Path, tmp_path: Path, settings: Settings
) -> None:
    writer.write("w1", WORKFLOW, seen(2, repo), settings)
    writer.write("w1", WORKFLOW, seen(3, repo, tmp_path), settings)
    text = candidates(settings)
    assert text.count("<!-- sift:w1 -->") == 1
    assert text.index(f"## {writer.SEVERAL}") < text.index("seen 3 times")
    assert "## repo" not in text


def test_unchanged_when_the_line_is_already_there(repo: Path, settings: Settings) -> None:
    writer.write("w1", WORKFLOW, seen(2, repo), settings)
    status, _ = writer.write("w1", WORKFLOW, seen(2, repo), settings)
    assert status.startswith("unchanged")


def test_remove_deletes_only_the_given_lines_and_drops_an_empty_section(
    repo: Path, tmp_path: Path, settings: Settings
) -> None:
    writer.write("w1", WORKFLOW, seen(2, repo), settings)
    writer.write("w2", {"name": "Other", "steps": ["x"]}, seen(2, repo, tmp_path), settings)
    status = writer.remove({"w2"}, settings)
    assert status == f"removed 1 closed candidate from {settings.state_dir / 'skill-candidates.md'}"
    text = candidates(settings)
    assert writer.line_status(text, "w1") == "open"
    assert "sift:w2" not in text
    assert f"## {writer.SEVERAL}" not in text


def test_suggest_marks_only_the_open_line(repo: Path, settings: Settings) -> None:
    writer.write("w1", WORKFLOW, seen(2, repo), settings)
    writer.write("w2", {"name": "Other", "steps": ["x"]}, seen(2, repo), settings)
    status = writer.suggest("w1", "land", settings)
    assert status == f"suggested skill `land` in {settings.state_dir / 'skill-candidates.md'}"
    text = candidates(settings)
    assert "<!-- sift:w1 --> · sift thinks skill `land` covers this" in text
    assert writer.line_status(text, "w1") == "open"
    assert "covers this" not in next(x for x in text.splitlines() if "sift:w2" in x)
    assert writer.suggest("w3", "land", settings).startswith("unchanged")
    assert writer.suggest("w1", "land", settings) == status
    assert candidates(settings).count("covers this") == 1


def test_note_is_what_the_person_added_after_or_before_the_marker() -> None:
    m = writer.marker("w1")
    assert writer.note(f"- [x] d · Land · Steps: a; b {m} · skill land", "w1") == "skill land"
    assert writer.note(f"- [x] d · Land · Steps: a; b {m} skill `land`", "w1") == "skill `land`"
    assert (
        writer.note(f"- [x] d · Land · Steps: a; b · skill: private-repo {m}", "w1") == "skill: private-repo"
    )
    assert (
        writer.note(f"- [x] d · Land · Steps: a; b → bin/land {m}", "w1")
        == "- [x] d · Land · Steps: a; b → bin/land"
    )


def test_line_status() -> None:
    text = "# Head\n\n- [ ] a <!-- sift:w1 -->\n- [x] b <!-- sift:w2 --> skill `land`\n"
    assert writer.line_status(text, "w1") == "open"
    assert writer.line_status(text, "w2") == "implemented"
    assert writer.line_status(text, "w3") == "rejected"
    assert writer.line_status(text.replace("[x]", "[X]"), "w2") == "implemented"
    assert writer.line_status("", "w1") == "rejected"


def test_a_line_that_is_not_a_workflow_is_written_suggested_noted_and_removed(
    repo: Path, settings: Settings
) -> None:
    writer.write("w1", WORKFLOW, seen(2, repo), settings)
    key = "cap:gmail-1a2b"
    status, _ = writer.write_line(
        key, "Get mail · 2 methods · Methods: API (a)", "Solved differently", settings
    )
    assert status.startswith("written")
    writer.write_line(
        key, "Get mail · 3 methods · Methods: API (a); mbox (b)", "Solved differently", settings
    )
    text = candidates(settings)
    assert text.count(writer.marker(key)) == 1
    _head, sections = writer.parse(text)
    assert [x for x in sections["Solved differently"] if x] == [
        f"- [ ] {TODAY} · Get mail · 3 methods · Methods: API (a); mbox (b) {writer.marker(key)}"
    ]
    writer.suggest(key, "gmail", settings)
    assert writer.line_status(candidates(settings), key) == "open"
    m = writer.marker(key)
    assert (
        writer.note(f"- [x] d · Get mail · Methods: API (a) · skill gmail {m}", key, "Methods:")
        == "skill gmail"
    )
    assert writer.note(f"- [x] d · Get mail · Methods: API (a) {m}", key, "Methods:") == (
        "- [x] d · Get mail · Methods: API (a)"
    )
    writer.remove({key}, settings)
    text = candidates(settings)
    assert m not in text
    assert "## Solved differently" not in text
    assert writer.line_status(text, "w1") == "open"
