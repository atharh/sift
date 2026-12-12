from dataclasses import replace
from pathlib import Path

import pytest

from sift import transcript
from sift.transcript import FrontmatterError, TranscriptHeader

from conftest import git


def sample_header(**overrides) -> TranscriptHeader:
    base = TranscriptHeader(
        schema_version=1,
        session="s1",
        agent="claude-code",
        machine="macbook",
        started="2026-12-10T18:42:06Z",
        repo="sift",
        repo_id="github.com/owner/sift",
        directory="/Users/you/sift",
    )
    return replace(base, **overrides)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:owner/sift.git", "github.com/owner/sift"),
        ("https://github.com/owner/sift.git", "github.com/owner/sift"),
        ("https://GitHub.com/owner/sift/", "github.com/owner/sift"),
        ("ssh://git@github.com:22/owner/sift.git", "github.com/owner/sift"),
        ("git@gitlab.com:org/sub/repo.git", "gitlab.com/org/sub/repo"),
        ("", ""),
        ("not-a-url", ""),
    ],
)
def test_normalize_remote(url: str, expected: str) -> None:
    assert transcript.normalize_remote(url) == expected


def test_repo_identity_uses_normalized_remote_across_clones_and_worktrees(repo: Path, tmp_path: Path) -> None:
    git(repo, "remote", "add", "origin", "git@github.com:owner/sift.git")
    assert transcript.repo_identity(str(repo), machine="mac") == ("sift", "github.com/owner/sift")
    assert transcript.repo_identity(f"{repo}/.claude/worktrees/feat", machine="mac") == (
        "sift",
        "github.com/owner/sift",
    )

    other = tmp_path / "different-folder-name"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    git(other, "remote", "add", "origin", "https://github.com/owner/sift.git")
    assert transcript.repo_identity(str(other), machine="linux") == ("sift", "github.com/owner/sift")


def test_repo_identity_falls_back_to_root_commit_without_remote(repo: Path) -> None:
    slug, repo_id = transcript.repo_identity(str(repo), machine="mac")
    assert slug == "repo"
    assert repo_id.startswith("git/")
    assert repo_id.endswith("/repo")


def test_repo_identity_scopes_non_git_dir_to_machine(tmp_path: Path) -> None:
    plain = tmp_path / "scratch"
    plain.mkdir()
    assert transcript.repo_identity(str(plain), machine="mac") == ("scratch", "local/mac/scratch")
    assert transcript.repo_identity(str(plain), machine="linux") == ("scratch", "local/linux/scratch")


def test_render_and_parse_round_trip() -> None:
    header = sample_header()
    body = "# session s1 in /Users/you/sift at 2026-12-10T18:42:06Z\nU: hello\n"
    rendered = transcript.render(header, body)
    assert rendered.startswith("---\n")
    parsed_header, parsed_body = transcript.parse(rendered)
    assert parsed_header == header
    assert parsed_body == body


def test_parse_rejects_invalid_frontmatter() -> None:
    # Unclosed frontmatter
    with pytest.raises(FrontmatterError, match="unclosed"):
        transcript.parse("---\nschema_version: 1\n")

    # Malformed YAML
    with pytest.raises(FrontmatterError, match="invalid YAML"):
        transcript.parse("---\n: [broken\n---\nbody\n")

    # Missing required field
    with pytest.raises(FrontmatterError, match="missing required"):
        transcript.parse("---\nschema_version: 1\nsession: s1\n---\nbody\n")

    # Unknown extra field
    good = transcript.render(sample_header(), "U: hi\n")
    with_extra = good.replace("directory: /Users/you/sift\n", "directory: /Users/you/sift\nextra: 1\n")
    with pytest.raises(FrontmatterError, match="unknown frontmatter"):
        transcript.parse(with_extra)

    # Wrong schema_version
    wrong_ver = good.replace("schema_version: 1", "schema_version: 2")
    with pytest.raises(FrontmatterError, match="schema_version"):
        transcript.parse(wrong_ver)

    # Bad started date
    bad_date = good.replace("2026-12-10T18:42:06Z", "not-a-date")
    with pytest.raises(FrontmatterError, match="started"):
        transcript.parse(bad_date)

    # Empty required string
    empty_agent = good.replace("agent: claude-code", "agent: ''")
    with pytest.raises(FrontmatterError, match="agent"):
        transcript.parse(empty_agent)

    # Neither frontmatter nor legacy header
    with pytest.raises(FrontmatterError, match="missing YAML frontmatter"):
        transcript.parse("just random text\n")


def test_parse_accepts_legacy_header_only_archive() -> None:
    legacy = "# session s1 in /no/such/demo-app at 2026-09-27T10:00:00Z\nU: renew\n"
    header, body = transcript.parse(legacy)
    assert header.schema_version == 0
    assert header.session == "s1"
    assert header.repo == "demo-app"
    assert header.started == "2026-09-27T10:00:00Z"
    assert body == legacy
