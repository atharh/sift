import plistlib
import subprocess
from pathlib import Path

import pytest

from sift import cli, schedule


def test_plist_runs_sift_daily_with_a_usable_path(tmp_path: Path) -> None:
    command = Path("/p/.venv/bin/sift")
    data = plistlib.loads(schedule.plist(3, 5, tmp_path / "sift.log", "/a/bin:/usr/bin", command))
    assert data["Label"] == schedule.LABEL
    assert data["ProgramArguments"] == [str(command), "run"]
    assert data["StartCalendarInterval"] == {"Hour": 3, "Minute": 5}
    assert data["EnvironmentVariables"]["PATH"] == "/a/bin:/usr/bin"
    assert data["StandardOutPath"] == data["StandardErrorPath"] == str(tmp_path / "sift.log")


def test_search_path_holds_the_tools_directories(monkeypatch: pytest.MonkeyPatch) -> None:
    where = {"claude": "/a/bin/claude", "uv": "/b/bin/uv", "git": "/usr/bin/git"}
    monkeypatch.setattr(schedule.shutil, "which", lambda tool: where[tool])
    assert schedule.search_path() == "/a/bin:/b/bin:/usr/bin:/bin"


def test_search_path_fails_when_a_tool_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(schedule.shutil, "which", lambda tool: None)
    with pytest.raises(RuntimeError, match="claude is not on PATH"):
        schedule.search_path()


def test_sift_command_is_the_script_beside_the_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "sift").write_text("")
    monkeypatch.setattr(schedule.sys, "executable", str(tmp_path / "python"))
    assert schedule.sift_command() == tmp_path / "sift"


def test_sift_command_exits_when_the_script_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(schedule.sys, "executable", str(tmp_path / "python"))
    with pytest.raises(SystemExit, match="does not exist"):
        schedule.sift_command()


def test_install_writes_the_plist_and_loads_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "LaunchAgents" / "job.plist"
    calls: list[list[str]] = []
    monkeypatch.setattr(
        schedule,
        "plist_path",
        lambda label=schedule.LABEL: target if label == schedule.LABEL else tmp_path / f"{label}.plist",
    )
    monkeypatch.setattr(schedule, "search_path", lambda backend="claude": "/usr/bin:/bin")
    monkeypatch.setattr(schedule, "sift_command", lambda: Path("/p/.venv/bin/sift"))
    monkeypatch.setattr(schedule.sys, "platform", "darwin")

    def fake_run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(schedule.subprocess, "run", fake_run)
    assert schedule.install(3, 0, tmp_path / "logs" / "sift.log") == str(target)
    data = plistlib.loads(target.read_bytes())
    assert data["ProgramArguments"] == ["/p/.venv/bin/sift", "run"]
    assert data["StartCalendarInterval"] == {"Hour": 3, "Minute": 0}
    assert [c[:2] for c in calls] == [["launchctl", "bootout"], ["launchctl", "bootstrap"]]
    schedule.uninstall()
    assert not target.exists()


def test_archive_mode_and_non_claude_backends_search_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    where = {"uv": "/b/bin/uv", "git": "/usr/bin/git", "codex": "/c/bin/codex"}
    monkeypatch.setattr(schedule.shutil, "which", lambda tool: where.get(tool))
    assert schedule.search_path(None) == "/b/bin:/usr/bin:/bin"
    assert schedule.search_path("anthropic") == "/b/bin:/usr/bin:/bin"
    assert schedule.search_path("codex") == "/c/bin:/b/bin:/usr/bin:/bin"

    monkeypatch.setattr(schedule.sys, "platform", "linux")
    monkeypatch.setattr(schedule, "sift_command", lambda: Path("/p/.venv/bin/sift"))
    written: list[str] = []

    def fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd == ["crontab", "-l"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="0 1 * * * echo keep\nold # sift-archive\n0 3 * * * run # sift-schedule\n"
            )
        if cmd == ["crontab", "-"]:
            written.append(str(kwargs.get("input", "")))
            return subprocess.CompletedProcess(cmd, 0)
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(schedule.subprocess, "run", fake_run)
    assert schedule.install(4, 15, tmp_path / "sift.log", subcommand="archive") == "crontab"
    assert "0 1 * * * echo keep" in written[-1]
    assert "0 3 * * * run # sift-schedule" in written[-1]
    assert "old # sift-archive" not in written[-1]
    assert '15 4 * * * PATH="/b/bin:/usr/bin:/bin" "/p/.venv/bin/sift" archive' in written[-1]
    assert schedule.ARCHIVE_CRON_MARKER in written[-1]

    schedule.uninstall("archive")
    assert "0 3 * * * run # sift-schedule" in written[-1]
    assert schedule.ARCHIVE_CRON_MARKER not in written[-1]

    schedule.uninstall()
    assert written[-1] == "0 1 * * * echo keep\n"


def test_parse_interval_and_interval_schedules(tmp_path: Path) -> None:
    assert schedule.parse_interval("30m") == 30
    assert schedule.parse_interval("60m") == 60
    assert schedule.parse_interval("1h") == 60
    assert schedule.parse_interval("6H") == 360
    assert schedule.format_interval(30) == "30m"
    assert schedule.format_interval(60) == "1h"
    for bad in ("0m", "45m", "90m", "2d", "abc"):
        with pytest.raises(ValueError, match="interval"):
            schedule.parse_interval(bad)

    cmd = Path("/p/.venv/bin/sift")
    data = plistlib.loads(
        schedule.plist(0, 0, tmp_path / "sift.log", "/usr/bin", cmd, "archive", every_minutes=30)
    )
    assert data["Label"] == schedule.ARCHIVE_LABEL
    assert data["ProgramArguments"] == [str(cmd), "archive"]
    assert data["StartInterval"] == 1800
    assert "StartCalendarInterval" not in data

    assert schedule.cron_line(
        0, 0, tmp_path / "sift.log", "/usr/bin", cmd, "archive", every_minutes=30
    ).startswith("*/30 * * * * ")
    assert schedule.cron_line(
        0, 0, tmp_path / "sift.log", "/usr/bin", cmd, "archive", every_minutes=60
    ).startswith("0 * * * * ")
    assert schedule.cron_line(
        0, 0, tmp_path / "sift.log", "/usr/bin", cmd, "archive", every_minutes=120
    ).startswith("0 */2 * * * ")


def test_cli_schedule_install_parses_the_time_and_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    got: dict[str, object] = {}

    def fake_install(
        h: int,
        m: int,
        log: Path,
        subcommand: str = "run",
        backend: str | None = "claude",
        *,
        every_minutes: int | None = None,
    ) -> str:
        got.update(h=h, m=m, subcommand=subcommand, backend=backend, every_minutes=every_minutes)
        return str(tmp_path)

    monkeypatch.setattr(schedule, "install", fake_install)
    cli.main(["schedule", "install", "--at", "04:30", "--command", "archive"])
    assert got == {"h": 4, "m": 30, "subcommand": "archive", "backend": "claude", "every_minutes": None}

    got.clear()
    cli.main(["schedule", "install", "--every", "30m", "--command", "archive"])
    assert got == {"h": 3, "m": 0, "subcommand": "archive", "backend": "claude", "every_minutes": 30}

    with pytest.raises(SystemExit):
        cli.main(["schedule", "install", "--at", "03:00", "--every", "30m"])
