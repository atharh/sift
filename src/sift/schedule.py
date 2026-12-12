"""Run sift daily with launchd (macOS) or cron (Linux).

On macOS, launchd runs a job that was due while the machine slept as soon as it
wakes. On Linux, a tagged crontab entry schedules the same daily command. Each
run catches up on every transcript since the last one, so a closed laptop loses
nothing.
"""

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "dev.sift.schedule"
LEGACY_LABELS = ("com.github.atharh.sift",)
CRON_MARKER = "# sift-schedule"
SUBCOMMANDS = ("run", "archive")
CLI_BINARIES = {"claude": "claude", "codex": "codex", "gemini": "gemini"}


def plist_path(label: str = LABEL) -> Path:
    return Path("~/Library/LaunchAgents").expanduser() / f"{label}.plist"


def search_path(backend: str | None = "claude") -> str:
    """A PATH for the job that finds git, uv, and any CLI binary needed by `backend`."""
    cli_tool = CLI_BINARIES.get(backend) if backend else None
    tools = (cli_tool, "uv", "git") if cli_tool else ("uv", "git")
    dirs = []
    for tool in tools:
        found = shutil.which(tool)
        if not found:
            raise RuntimeError(f"{tool} is not on PATH")
        dirs.append(str(Path(found).parent))
    return ":".join(dict.fromkeys([*dirs, "/usr/bin", "/bin"]))


def sift_command() -> Path:
    """The `sift` script beside the running interpreter, `.venv/bin/sift` under `uv run`.

    The job starts this script and not uv, because macOS Login Items names a
    background item after the program its job starts. The path is kept
    unresolved: resolving `.venv/bin/python` would leave the virtualenv.
    """
    command = Path(sys.executable).parent / "sift"
    if not command.exists():
        raise SystemExit(
            f"{command} does not exist; run `uv sync`, then `uv run sift schedule install` again"
        )
    return command


def plist(
    hour: int,
    minute: int,
    log: Path,
    path_env: str,
    command: Path,
    subcommand: str = "run",
) -> bytes:
    return plistlib.dumps(
        {
            "Label": LABEL,
            "ProgramArguments": [str(command), subcommand],
            "StartCalendarInterval": {"Hour": hour, "Minute": minute},
            "EnvironmentVariables": {"PATH": path_env, "HOME": str(Path.home())},
            "StandardOutPath": str(log),
            "StandardErrorPath": str(log),
            "WorkingDirectory": str(Path.home()),
        }
    )


def cron_line(
    hour: int,
    minute: int,
    log: Path,
    path_env: str,
    command: Path,
    subcommand: str = "run",
) -> str:
    return f'{minute} {hour} * * * PATH="{path_env}" "{command}" {subcommand} >> "{log}" 2>&1 {CRON_MARKER}'


def domain() -> str:
    return f"gui/{os.getuid()}"


def _remove_legacy_launchd() -> None:
    for old_label in LEGACY_LABELS:
        old_path = plist_path(old_label)
        if old_path.exists():
            subprocess.run(["launchctl", "bootout", domain(), str(old_path)], capture_output=True)
            old_path.unlink(missing_ok=True)


def _install_launchd(hour: int, minute: int, log: Path, subcommand: str, backend: str | None) -> str:
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    path_env = search_path(backend if subcommand == "run" else None)
    path.write_bytes(plist(hour, minute, log, path_env, sift_command(), subcommand))
    _remove_legacy_launchd()
    subprocess.run(["launchctl", "bootout", domain(), str(path)], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain(), str(path)], check=True)
    return str(path)


def _uninstall_launchd() -> None:
    _remove_legacy_launchd()
    path = plist_path()
    subprocess.run(["launchctl", "bootout", domain(), str(path)], capture_output=True)
    path.unlink(missing_ok=True)


def _read_crontab() -> list[str]:
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if proc.returncode != 0:
        return []
    return proc.stdout.splitlines()


def _write_crontab(lines: list[str]) -> None:
    text = ("\n".join(lines) + "\n") if lines else ""
    subprocess.run(["crontab", "-"], input=text, text=True, check=True)


def _install_cron(hour: int, minute: int, log: Path, subcommand: str, backend: str | None) -> str:
    log.parent.mkdir(parents=True, exist_ok=True)
    path_env = search_path(backend if subcommand == "run" else None)
    entry = cron_line(hour, minute, log, path_env, sift_command(), subcommand)
    kept = [line for line in _read_crontab() if CRON_MARKER not in line]
    kept.append(entry)
    _write_crontab(kept)
    return "crontab"


def _uninstall_cron() -> None:
    kept = [line for line in _read_crontab() if CRON_MARKER not in line]
    _write_crontab(kept)


def install(
    hour: int,
    minute: int,
    log: Path,
    subcommand: str = "run",
    backend: str | None = "claude",
) -> str:
    if subcommand not in SUBCOMMANDS:
        raise ValueError(f"unsupported schedule subcommand: {subcommand!r}")
    if sys.platform == "darwin":
        return _install_launchd(hour, minute, log, subcommand, backend)
    return _install_cron(hour, minute, log, subcommand, backend)


def uninstall() -> None:
    if sys.platform == "darwin":
        _uninstall_launchd()
    else:
        _uninstall_cron()


def run_now(subcommand: str = "run") -> None:
    """Start the installed job now, to check it works."""
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "kickstart", "-k", f"{domain()}/{LABEL}"], check=True)
    else:
        subprocess.run([str(sift_command()), subcommand], check=True)
