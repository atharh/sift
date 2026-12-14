"""Run sift on a schedule with launchd (macOS) or cron (Linux).

Supports either a daily time (`--at HH:MM`) or a repeating interval (`--every 30m`,
`--every 1h`, etc.). `run` and `archive` use distinct job labels/markers so a primary
machine can run nightly analysis alongside frequent zero-LLM archive syncs.
"""

import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "dev.sift.schedule"
ARCHIVE_LABEL = "dev.sift.archive"
LEGACY_LABELS = ("com.github.atharh.sift",)
CRON_MARKER = "# sift-schedule"
ARCHIVE_CRON_MARKER = "# sift-archive"
SUBCOMMANDS = ("run", "archive")
CLI_BINARIES = {"claude": "claude", "codex": "codex", "gemini": "gemini"}
INTERVAL_RE = re.compile(r"^(\d+)\s*([mh])$", re.IGNORECASE)
VALID_INTERVAL_MINUTES = frozenset({1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60, 120, 180, 240, 360, 480, 720})


def label_for(subcommand: str) -> str:
    return ARCHIVE_LABEL if subcommand == "archive" else LABEL


def cron_marker_for(subcommand: str) -> str:
    return ARCHIVE_CRON_MARKER if subcommand == "archive" else CRON_MARKER


def parse_interval(value: str) -> int:
    """Parse an interval like `'30m'` or `'1h'` into minutes supported by both launchd and cron."""
    match = INTERVAL_RE.match(value.strip())
    if not match:
        raise ValueError(f"invalid interval {value!r}: expected e.g. '15m', '30m', '1h', '2h', '6h'")
    amount = int(match.group(1))
    unit = match.group(2).lower()
    minutes = amount * 60 if unit == "h" else amount
    if minutes not in VALID_INTERVAL_MINUTES:
        raise ValueError(
            f"unsupported interval {value!r}: use a divisor of 60m (e.g. 5m, 10m, 15m, 20m, 30m) "
            "or a divisor of 24h (1h, 2h, 3h, 4h, 6h, 8h, 12h)"
        )
    return minutes


def format_interval(minutes: int) -> str:
    return f"{minutes // 60}h" if minutes >= 60 and minutes % 60 == 0 else f"{minutes}m"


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
    *,
    every_minutes: int | None = None,
) -> bytes:
    payload: dict[str, object] = {
        "Label": label_for(subcommand),
        "ProgramArguments": [str(command), subcommand],
        "EnvironmentVariables": {"PATH": path_env, "HOME": str(Path.home())},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "WorkingDirectory": str(Path.home()),
    }
    if every_minutes is not None:
        payload["StartInterval"] = every_minutes * 60
    else:
        payload["StartCalendarInterval"] = {"Hour": hour, "Minute": minute}
    return plistlib.dumps(payload)


def _cron_schedule(hour: int, minute: int, every_minutes: int | None) -> str:
    if every_minutes is None:
        return f"{minute} {hour} * * *"
    if every_minutes == 1:
        return "* * * * *"
    if every_minutes < 60:
        return f"*/{every_minutes} * * * *"
    if every_minutes == 60:
        return "0 * * * *"
    return f"0 */{every_minutes // 60} * * *"


def cron_line(
    hour: int,
    minute: int,
    log: Path,
    path_env: str,
    command: Path,
    subcommand: str = "run",
    *,
    every_minutes: int | None = None,
) -> str:
    expr = _cron_schedule(hour, minute, every_minutes)
    marker = cron_marker_for(subcommand)
    return f'{expr} PATH="{path_env}" "{command}" {subcommand} >> "{log}" 2>&1 {marker}'


def domain() -> str:
    return f"gui/{os.getuid()}"


def _remove_legacy_launchd() -> None:
    for old_label in LEGACY_LABELS:
        old_path = plist_path(old_label)
        if old_path.exists():
            subprocess.run(["launchctl", "bootout", domain(), str(old_path)], capture_output=True)
            old_path.unlink(missing_ok=True)


def _install_launchd(
    hour: int,
    minute: int,
    log: Path,
    subcommand: str,
    backend: str | None,
    every_minutes: int | None,
) -> str:
    path = plist_path(label_for(subcommand))
    path.parent.mkdir(parents=True, exist_ok=True)
    log.parent.mkdir(parents=True, exist_ok=True)
    path_env = search_path(backend if subcommand == "run" else None)
    path.write_bytes(
        plist(hour, minute, log, path_env, sift_command(), subcommand, every_minutes=every_minutes)
    )
    if subcommand == "run":
        _remove_legacy_launchd()
    subprocess.run(["launchctl", "bootout", domain(), str(path)], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", domain(), str(path)], check=True)
    return str(path)


def _uninstall_launchd(subcommand: str | None = None) -> None:
    labels: tuple[str, ...]
    if subcommand is None:
        _remove_legacy_launchd()
        labels = (LABEL, ARCHIVE_LABEL)
    else:
        if subcommand == "run":
            _remove_legacy_launchd()
        labels = (label_for(subcommand),)
    for label in labels:
        path = plist_path(label)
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


def _install_cron(
    hour: int,
    minute: int,
    log: Path,
    subcommand: str,
    backend: str | None,
    every_minutes: int | None,
) -> str:
    log.parent.mkdir(parents=True, exist_ok=True)
    path_env = search_path(backend if subcommand == "run" else None)
    marker = cron_marker_for(subcommand)
    entry = cron_line(hour, minute, log, path_env, sift_command(), subcommand, every_minutes=every_minutes)
    kept = [line for line in _read_crontab() if marker not in line]
    kept.append(entry)
    _write_crontab(kept)
    return "crontab"


def _uninstall_cron(subcommand: str | None = None) -> None:
    markers = (CRON_MARKER, ARCHIVE_CRON_MARKER) if subcommand is None else (cron_marker_for(subcommand),)
    kept = [line for line in _read_crontab() if not any(m in line for m in markers)]
    _write_crontab(kept)


def install(
    hour: int,
    minute: int,
    log: Path,
    subcommand: str = "run",
    backend: str | None = "claude",
    *,
    every_minutes: int | None = None,
) -> str:
    if subcommand not in SUBCOMMANDS:
        raise ValueError(f"unsupported schedule subcommand: {subcommand!r}")
    if every_minutes is not None and every_minutes not in VALID_INTERVAL_MINUTES:
        raise ValueError(f"unsupported interval: {every_minutes} minutes")
    if sys.platform == "darwin":
        return _install_launchd(hour, minute, log, subcommand, backend, every_minutes)
    return _install_cron(hour, minute, log, subcommand, backend, every_minutes)


def uninstall(subcommand: str | None = None) -> None:
    if subcommand is not None and subcommand not in SUBCOMMANDS:
        raise ValueError(f"unsupported schedule subcommand: {subcommand!r}")
    if sys.platform == "darwin":
        _uninstall_launchd(subcommand)
    else:
        _uninstall_cron(subcommand)


def run_now(subcommand: str = "run") -> None:
    """Start the installed job now, to check it works."""
    if sys.platform == "darwin":
        subprocess.run(["launchctl", "kickstart", "-k", f"{domain()}/{label_for(subcommand)}"], check=True)
    else:
        subprocess.run([str(sift_command()), subcommand], check=True)
