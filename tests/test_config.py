import json
from pathlib import Path

import pytest

from sift import config


def test_defaults_without_a_file(tmp_path: Path) -> None:
    s = config.load(tmp_path / "missing.json")
    assert s.enabled is True
    assert s.projects_dir == Path("~/.claude/projects").expanduser()
    assert s.antigravity_dirs == [
        Path("~/.gemini/antigravity-cli").expanduser(),
        Path("~/.gemini/antigravity").expanduser(),
    ]
    assert s.candidates_file == "skill-candidates.md"
    assert s.models == {
        "extract": "sonnet",
        "match": "default",
        "merge": "sonnet",
        "review": "opus",
    }
    assert s.review_rules == Path("~/.claude/CLAUDE.md").expanduser()
    assert s.entrypoints == ["cli", "claude-desktop"]
    assert s.write is True
    assert s.divergence_days == 30
    assert s.declined_days == 14
    assert s.archive_sync is False


def test_file_overrides_and_merges_models(tmp_path: Path) -> None:
    file = tmp_path / "c.json"
    file.write_text(
        json.dumps({"models": {"match": "opus"}, "candidates_file": "custom.md", "archive_sync": True})
    )
    s = config.load(file)
    assert s.models == {
        "extract": "sonnet",
        "match": "opus",
        "merge": "sonnet",
        "review": "opus",
    }
    assert s.candidates_file == "custom.md"
    assert s.archive_sync is True


def test_unknown_setting_is_an_error(tmp_path: Path) -> None:
    file = tmp_path / "c.json"
    file.write_text(json.dumps({"state_dri": "/x"}))
    with pytest.raises(ValueError, match="state_dri"):
        config.load(file)


def test_sift_config_env_names_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "c.json"
    file.write_text(json.dumps({"enabled": False}))
    monkeypatch.setenv("SIFT_CONFIG", str(file))
    assert config.load().enabled is False
