import json
from pathlib import Path

import pytest

from sift import archive, cli, config, schedule, setup

from conftest import git


def make_remote_transcripts(tmp_path: Path) -> Path:
    remote = tmp_path / "remote-transcripts.git"
    remote.mkdir()
    git(remote, "init", "-q", "--bare", "-b", "main")
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    git(seed, "config", "user.email", "t@example.com")
    git(seed, "config", "user.name", "Test")
    (seed / ".gitignore").write_text(".DS_Store\n")
    git(seed, "add", ".gitignore")
    git(seed, "commit", "-q", "-m", "Init")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-q", "-u", "origin", "main")
    return remote


def test_setup_archive_role_clones_writes_config_schedules_and_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = make_remote_transcripts(tmp_path)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"parallel": 6}))
    state = tmp_path / "state"
    scheduled: list[tuple[int, int, str]] = []

    def fake_install(
        h: int,
        m: int,
        log: Path,
        subcommand: str = "run",
        backend: str | None = "claude",
        *,
        every_minutes: int | None = None,
    ) -> str:
        scheduled.append((h, m, subcommand))
        _ = every_minutes
        return "launchd"

    monkeypatch.setattr(schedule, "install", fake_install)
    monkeypatch.setattr(archive, "archive", lambda settings, warnings=None: 0)

    out = setup.setup(
        role="archive",
        transcripts_repo=str(remote),
        state_dir=str(state),
        at="03:15",
        config_path=cfg,
    )
    assert any("cloned" in line for line in out)
    assert scheduled == [(3, 15, "archive")]
    assert (state / "transcripts" / ".git").exists()

    loaded = config.load(cfg)
    assert loaded.archive_sync is True
    assert loaded.parallel == 6
    assert loaded.state_dir == state

    # Second run is idempotent and does not re-clone.
    again = setup.setup(
        role="archive",
        transcripts_repo=str(remote),
        state_dir=str(state),
        at="03:15",
        config_path=cfg,
    )
    assert any("already present" in line for line in again)


def test_setup_primary_role_configures_backend_and_schedules_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.json"
    state = tmp_path / "state"
    scheduled: list[tuple[str, int | None]] = []

    def record_install(
        h: int,
        m: int,
        log: Path,
        subcommand: str = "run",
        backend: str | None = "claude",
        *,
        every_minutes: int | None = None,
    ) -> str:
        scheduled.append((subcommand, every_minutes))
        return "cron"

    monkeypatch.setattr(schedule, "install", record_install)

    setup.setup(
        role="primary",
        backend="codex",
        state_dir=str(state),
        archive_every="30m",
        verify=False,
        config_path=cfg,
    )
    loaded = config.load(cfg)
    assert loaded.backend == "codex"
    assert scheduled == [("run", None), ("archive", 30)]


def test_setup_refuses_to_clobber_non_empty_non_git_transcripts_dir(tmp_path: Path) -> None:
    remote = make_remote_transcripts(tmp_path)
    state = tmp_path / "state"
    existing = state / "transcripts"
    existing.mkdir(parents=True)
    (existing / "old.md").write_text("keep me\n")
    with pytest.raises(RuntimeError, match="non-empty"):
        setup.setup(
            role="archive",
            transcripts_repo=str(remote),
            state_dir=str(state),
            install_schedule=False,
            verify=False,
            config_path=tmp_path / "config.json",
        )


def test_parse_time_rejects_bad_values() -> None:
    assert setup.parse_time("03:05") == (3, 5)
    for bad in ("25:00", "03:60", "3", "ab:cd"):
        with pytest.raises(ValueError, match="invalid"):
            setup.parse_time(bad)


def test_cli_setup_passes_flags(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    got: dict[str, object] = {}

    def fake_setup(**kwargs: object) -> list[str]:
        got.update(kwargs)
        return ["ok"]

    monkeypatch.setattr(setup, "setup", fake_setup)
    cli.main(
        [
            "setup",
            "--role",
            "archive",
            "--transcripts-repo",
            "https://example.com/transcripts.git",
            "--at",
            "04:00",
            "--no-verify",
        ]
    )
    assert got == {
        "role": "archive",
        "transcripts_repo": "https://example.com/transcripts.git",
        "state_dir": None,
        "backend": None,
        "at": "04:00",
        "every": None,
        "archive_every": None,
        "install_schedule": True,
        "verify": False,
    }
    assert capsys.readouterr().out.strip() == "ok"
