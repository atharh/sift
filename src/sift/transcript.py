"""Archived session transcripts: canonical repo identity and validated YAML frontmatter.

Every archived session is one Markdown file:
    ---
    schema_version: 1
    session: <session-id>
    agent: claude-code
    machine: <short-hostname>
    started: '2026-12-10T18:42:06Z'
    repo: sift
    repo_id: github.com/owner/sift
    directory: /Users/you/sift
    ---
    # session <session-id> in /Users/you/sift at 2026-12-10T18:42:06Z
    U: ...

Frontmatter is validated on every write and every read so consumers can trust
it without touching raw agent logs or guessing repo roots from foreign paths.
"""

import datetime
import functools
import re
import socket
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

WORKTREE_MARKER = "/.claude/worktrees/"
SCHEMA_VERSION = 1
REQUIRED_FIELDS = frozenset(
    {"schema_version", "session", "agent", "machine", "started", "repo", "repo_id", "directory"}
)
NON_EMPTY_STR_FIELDS = ("session", "agent", "machine", "repo", "repo_id")
OPTIONAL_STR_FIELDS = ("started", "directory")
SCP_REMOTE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(.+)$")
LEGACY_HEADER = re.compile(r"^# session (\S+) in (.+?) at (.+)$")
SLUG_BAD = re.compile(r"[^A-Za-z0-9._-]+")


class FrontmatterError(ValueError):
    """Raised when an archived transcript's YAML frontmatter is missing or invalid."""


@dataclass(frozen=True)
class TranscriptHeader:
    schema_version: int
    session: str
    agent: str
    machine: str
    started: str
    repo: str
    repo_id: str
    directory: str


def machine_name() -> str:
    """Short local hostname, sanitized for metadata and local fallback repo IDs."""
    raw = socket.gethostname().split(".", 1)[0].strip()
    return sanitize_slug(raw) if raw else "unknown"


def sanitize_slug(value: str) -> str:
    cleaned = SLUG_BAD.sub("-", value.strip()).strip("-")
    return cleaned or "unknown"


def normalize_remote(url: str) -> str:
    """Normalize a git remote URL (SSH, HTTPS, SCP-style) to `<host>/<owner>/<repo>`."""
    raw = url.strip()
    if not raw:
        return ""
    host = ""
    path = ""
    if "://" in raw:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        path = parsed.path
    else:
        match = SCP_REMOTE.match(raw)
        if not match:
            return ""
        host = match.group(1).lower()
        path = match.group(2)
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    path = path.strip("/")
    if not host or not path:
        return ""
    return f"{host}/{path}"


def _git_stdout(directory: str, *args: str) -> str:
    proc = subprocess.run(["git", "-C", directory, *args], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def repo_root(directory: str) -> str:
    """The repository a session ran in, with worktrees folded into their repo."""
    if WORKTREE_MARKER in directory:
        return directory.split(WORKTREE_MARKER, 1)[0]
    if Path(directory).is_dir():
        common_str = _git_stdout(directory, "rev-parse", "--path-format=absolute", "--git-common-dir")
        common = Path(common_str)
        if common_str and common.name == ".git":
            return str(common.parent)
    return directory


@functools.lru_cache(maxsize=256)
def canonical_repo(repo: str) -> str:
    """Normalize a legacy local filesystem path (from pre-archive sessions/*.json) to its
    canonical `repo_id` when the directory exists locally; pass canonical IDs through unchanged."""
    if repo.startswith("/") and Path(repo).is_dir():
        return repo_identity(repo)[1]
    return repo


def repo_identity(directory: str, machine: str | None = None) -> tuple[str, str]:
    """Return `(repo, repo_id)` for a local directory.

    - Git repo with a remote: `(<repo-slug>, <host>/<owner>/<repo>)` — identical across
      computers and worktrees regardless of clone path or SSH vs HTTPS.
    - Git repo with commits but no remote: `(<repo-slug>, git/<root-sha12>/<repo-slug>)` —
      still matches across copies of the same history.
    - Plain directory / unborn repo / missing path: `(<dir-slug>, local/<machine>/<dir-slug>)` —
      scoped to the machine so two computers' unrelated `~/scratch` folders don't collide.
    """
    host = sanitize_slug(machine) if machine else machine_name()
    if not directory:
        return "unknown", f"local/{host}/unknown"

    root = repo_root(directory)
    fallback_slug = sanitize_slug(Path(root).name or "unknown")
    if Path(root).is_dir():
        remote_url = _git_stdout(root, "remote", "get-url", "origin")
        if not remote_url:
            remotes = _git_stdout(root, "remote").splitlines()
            if remotes:
                remote_url = _git_stdout(root, "remote", "get-url", remotes[0])
        normalized = normalize_remote(remote_url)
        if normalized:
            slug = sanitize_slug(normalized.rsplit("/", 1)[-1])
            return slug, normalized
        root_commits = _git_stdout(root, "rev-list", "--max-parents=0", "HEAD").splitlines()
        if root_commits:
            return fallback_slug, f"git/{root_commits[0][:12]}/{fallback_slug}"
    return fallback_slug, f"local/{host}/{fallback_slug}"


def validate_header(data: Any) -> TranscriptHeader:
    """Strictly validate a parsed frontmatter mapping and return a `TranscriptHeader`."""
    if not isinstance(data, dict):
        raise FrontmatterError("frontmatter must be a YAML mapping")
    keys = set(data)
    missing = sorted(REQUIRED_FIELDS - keys)
    if missing:
        raise FrontmatterError(f"missing required frontmatter fields: {', '.join(missing)}")
    extra = sorted(keys - REQUIRED_FIELDS)
    if extra:
        raise FrontmatterError(f"unknown frontmatter fields: {', '.join(extra)}")

    version = data["schema_version"]
    if isinstance(version, bool) or not isinstance(version, int) or version != SCHEMA_VERSION:
        raise FrontmatterError(f"schema_version must be {SCHEMA_VERSION}, got {version!r}")

    cleaned: dict[str, str] = {}
    for field in NON_EMPTY_STR_FIELDS:
        value = data[field]
        if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
            raise FrontmatterError(f"frontmatter field {field!r} must be a non-empty single-line string")
        cleaned[field] = value.strip()

    for field in OPTIONAL_STR_FIELDS:
        value = data[field]
        if not isinstance(value, str) or "\n" in value or "\r" in value:
            raise FrontmatterError(f"frontmatter field {field!r} must be a single-line string")
        cleaned[field] = value.strip()

    started = cleaned["started"]
    if started:
        try:
            datetime.date.fromisoformat(started[:10])
        except ValueError as error:
            raise FrontmatterError(
                f"frontmatter field 'started' must start with YYYY-MM-DD: {started!r}"
            ) from error

    return TranscriptHeader(
        schema_version=version,
        session=cleaned["session"],
        agent=cleaned["agent"],
        machine=cleaned["machine"],
        started=started,
        repo=cleaned["repo"],
        repo_id=cleaned["repo_id"],
        directory=cleaned["directory"],
    )


def render(header: TranscriptHeader, body: str) -> str:
    """Validate `header` and serialize an archived transcript with YAML frontmatter."""
    validated = validate_header(asdict(header))
    dumped = yaml.safe_dump(asdict(validated), sort_keys=False, allow_unicode=True)
    body_text = body if not body or body.endswith("\n") else body + "\n"
    return f"---\n{dumped}---\n{body_text}"


@functools.lru_cache(maxsize=512)
def _cached_legacy_identity(directory: str) -> tuple[str, str]:
    return repo_identity(directory, machine="legacy")


def _parse_legacy(text: str, path: Path | None) -> tuple[TranscriptHeader, str]:
    """Parse a pre-frontmatter archived `.md` file (`# session <id> in <dir> at <time>`)."""
    first = text.splitlines()[0] if text else ""
    match = LEGACY_HEADER.match(first)
    if not match:
        raise FrontmatterError("missing YAML frontmatter")
    session, directory, started = match.group(1), match.group(2), match.group(3)
    directory = "" if directory == "?" else directory
    started = "" if started == "?" else started
    if directory:
        repo, repo_id = _cached_legacy_identity(directory)
    elif path is not None:
        parts = path.stem.split("_")
        repo = sanitize_slug("_".join(parts[1:-1])) if len(parts) >= 3 else "unknown"
        repo_id = f"local/legacy/{repo}"
    else:
        repo, repo_id = "unknown", "local/legacy/unknown"
    return (
        TranscriptHeader(
            schema_version=0,
            session=session,
            agent="claude-code",
            machine="unknown",
            started=started,
            repo=repo,
            repo_id=repo_id,
            directory=directory,
        ),
        text,
    )


def parse(text: str, path: Path | None = None) -> tuple[TranscriptHeader, str]:
    """Parse and validate an archived transcript, returning `(header, body)`.

    Files starting with `---` must pass strict YAML frontmatter validation.
    Older archives written before frontmatter existed (`# session ...`) are still readable.
    """
    if text.startswith(("---\n", "---\r\n")):
        lines = text.splitlines(keepends=True)
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
        if end is None:
            raise FrontmatterError("unclosed YAML frontmatter")
        raw_yaml = "".join(lines[1:end])
        try:
            data = yaml.safe_load(raw_yaml)
        except yaml.YAMLError as error:
            raise FrontmatterError(f"invalid YAML frontmatter: {error}") from error
        header = validate_header(data)
        body = "".join(lines[end + 1 :])
        return header, body
    return _parse_legacy(text, path)


def has_events(body: str) -> bool:
    """Whether a compact transcript body contains at least one event line beyond `# session ...`."""
    return any(line and not line.startswith("# session ") for line in body.splitlines())
