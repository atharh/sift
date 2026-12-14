"""Local web UI for reviewing sift's skill candidates, reports, and transcript archive.

Runs a stdlib `ThreadingHTTPServer` bound strictly to 127.0.0.1 with zero extra
dependencies. Candidate actions edit `<state_dir>/skill-candidates.md` safely
under an in-process lock.
"""

import datetime
import json
import re
import threading
import webbrowser
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import archive, config, transcript
from .config import Settings
from .consumers.skills import writer

STATIC_DIR = Path(__file__).parent / "static"
STATIC_HTML = STATIC_DIR / "ui.html"
STATIC_ASSETS = {
    "/static/ui.css": ("ui.css", "text/css; charset=utf-8"),
    "/static/ui.js": ("ui.js", "text/javascript; charset=utf-8"),
}
_WRITE_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()
MARKER_RE = re.compile(r"<!-- sift:([^\s>]+) -->")
SUGGESTION_RE = re.compile(r"\s*·\s*sift thinks skill `([^`]+)` covers this")
DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*·\s*(.*)$")

DOCS = {
    "digest": "digest.md",
    "corrections": "corrections.md",
    "unused-skills": "unused-skills.md",
    "drift": "drift.md",
}


def _parse_candidate_line(line: str, section: str) -> dict[str, Any] | None:
    match = MARKER_RE.search(line)
    if not match:
        return None
    key = match.group(1)
    ticked = bool(writer.TICKED.match(line))
    before, _, after = line.partition(writer.marker(key))
    body = re.sub(r"^\s*- \[[ xX]\]\s*", "", before).strip()
    date = ""
    date_match = DATE_PREFIX_RE.match(body)
    if date_match:
        date, body = date_match.group(1), date_match.group(2).strip()

    sugg_match = SUGGESTION_RE.search(after)
    suggested_skill = sugg_match.group(1) if sugg_match else None
    note_after = SUGGESTION_RE.sub("", after).strip().removeprefix("·").strip()

    parts = [p.strip() for p in body.split(" · ")]
    title = parts[0] if parts else body
    details = parts[1:] if len(parts) > 1 else []
    return {
        "key": key,
        "section": section,
        "date": date,
        "title": title,
        "details": details,
        "ticked": ticked,
        "suggested_skill": suggested_skill,
        "note": note_after,
        "is_declined": section == writer.DECLINED,
        "is_divergence": key.startswith("cap:"),
    }


def list_candidates(settings: Settings) -> dict[str, Any]:
    """Return structured sections and items from `<state_dir>/skill-candidates.md`."""
    path = writer.candidates_path(settings)
    if not path.exists():
        return {"path": str(path), "sections": [], "total_open": 0, "total_declined": 0}
    head, raw_sections = writer.parse(path.read_text(encoding="utf-8"))
    ordered = sorted(
        raw_sections,
        key=lambda n: (n == writer.DECLINED, n != writer.SEVERAL, n != writer.DIVERGENT, n.lower()),
    )
    sections: list[dict[str, Any]] = []
    total_open = 0
    total_declined = 0
    for name in (["Uncategorized"] if any(MARKER_RE.search(line) for line in head) else []) + ordered:
        raw_lines = head if name == "Uncategorized" else raw_sections[name]
        items = [item for line in raw_lines if (item := _parse_candidate_line(line, name)) is not None]
        if not items:
            continue
        sections.append({"name": name, "items": items})
        for item in items:
            if item["is_declined"]:
                total_declined += 1
            elif not item["ticked"]:
                total_open += 1
    return {
        "path": str(path),
        "sections": sections,
        "total_open": total_open,
        "total_declined": total_declined,
    }


def apply_candidate_action(settings: Settings, key: str, action: str, note: str = "") -> tuple[bool, str]:
    """Safely apply one allowed edit (`tick`, `reject`, `dismiss_suggestion`)."""
    if action not in ("tick", "reject", "dismiss_suggestion"):
        return False, f"unknown action: {action!r}"
    if not key or "\n" in key:
        return False, "invalid candidate key"
    with _WRITE_LOCK:
        return _apply_candidate_action_locked(settings, key, action, note)


def _apply_candidate_action_locked(settings: Settings, key: str, action: str, note: str) -> tuple[bool, str]:
    path = writer.candidates_path(settings)
    if not path.exists():
        return False, f"{path} does not exist"
    text = path.read_text(encoding="utf-8")
    token = writer.marker(key)
    head, sections = writer.parse(text)
    found = False
    summary = ""

    for sec_name, lines in [("", head), *sections.items()]:
        for i, line in enumerate(lines):
            if token not in line:
                continue
            found = True
            if action == "reject":
                del lines[i]
                summary = f"Reject skill candidate {key}"
            elif action == "dismiss_suggestion":
                new_line = SUGGESTION_RE.sub("", line)
                if new_line == line:
                    return False, "line has no skill suggestion to dismiss"
                lines[i] = new_line
                summary = f"Dismiss skill suggestion for {key}"
            else:  # tick
                ticked = re.sub(r"^(\s*)- \[[ xX]\]", r"\1- [x]", line)
                clean_note = " ".join(note.replace("<!--", "").replace("-->", "").split())
                if clean_note and sec_name != writer.DECLINED:
                    before, _, after = ticked.partition(token)
                    suffix = after.strip()
                    ticked = f"{before}{token} · {clean_note}" + (f" {suffix}" if suffix else "")
                lines[i] = ticked
                verb = (
                    "Overturn declined candidate" if sec_name == writer.DECLINED else "Tick skill candidate"
                )
                summary = f"{verb} {key}"
            break
        if found:
            break

    if not found:
        return False, f"candidate {key!r} not found in {path}"

    rendered = writer.render(head, sections)
    if rendered == text:
        return True, "no change"
    path.write_text(rendered, encoding="utf-8")
    return True, summary


def read_doc(settings: Settings, doc_name: str) -> dict[str, Any] | None:
    filename = DOCS.get(doc_name)
    if filename is None:
        return None
    path = settings.state_dir / filename
    if not path.exists():
        return {"name": doc_name, "path": str(path), "exists": False, "updated": "", "content": ""}
    mtime = datetime.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    return {
        "name": doc_name,
        "path": str(path),
        "exists": True,
        "updated": mtime,
        "content": path.read_text(encoding="utf-8"),
    }


_TRANSCRIPT_META_CACHE: dict[Path, tuple[int, int, transcript.TranscriptHeader, str]] = {}


def _strip_frontmatter(raw: str) -> str:
    """Return the transcript body without leading YAML frontmatter."""
    if not raw.startswith(("---\n", "---\r\n")):
        return raw
    lines = raw.splitlines(keepends=True)
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    return "".join(lines[end + 1 :]) if end is not None else raw


def _cached_transcript_meta(path: Path) -> tuple[transcript.TranscriptHeader, str] | None:
    """Return cached `(header, first_user_line)` keyed on `(mtime_ns, size)`."""
    try:
        st = path.stat()
    except OSError:
        return None
    with _CACHE_LOCK:
        cached = _TRANSCRIPT_META_CACHE.get(path)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2], cached[3]
    try:
        raw = path.read_text(encoding="utf-8")
        header, body = transcript.parse(raw, path)
    except (OSError, transcript.FrontmatterError):
        return None
    first_u = next((line[:240] for line in body.splitlines() if line.startswith("U: ")), "")
    with _CACHE_LOCK:
        _TRANSCRIPT_META_CACHE[path] = (st.st_mtime_ns, st.st_size, header, first_u)
    return header, first_u


def search_transcripts(
    settings: Settings,
    *,
    query: str = "",
    repo: str = "",
    agent: str = "",
    limit: int = 60,
) -> dict[str, Any]:
    """List or search archived transcripts, newest first."""
    folder = archive.archive_dir(settings)
    if not folder.exists():
        return {"total": 0, "repos": [], "agents": [], "results": []}

    q = query.strip().lower()
    repo_f = repo.strip().lower()
    agent_f = agent.strip().lower()
    files = sorted(folder.glob("*.md"), key=lambda p: p.name, reverse=True)
    repos: set[str] = set()
    agents: set[str] = set()
    results: list[dict[str, Any]] = []

    for path in files:
        meta = _cached_transcript_meta(path)
        if meta is None:
            continue
        header, first_u = meta
        repos.add(header.repo)
        agents.add(header.agent)
        if repo_f and header.repo.lower() != repo_f:
            continue
        if agent_f and header.agent.lower() != agent_f:
            continue

        snippets: list[str] = []
        if q:
            try:
                body_text = _strip_frontmatter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            if q not in body_text.lower() and q not in path.name.lower():
                continue
            for line in body_text.splitlines():
                if q in line.lower():
                    snippets.append(line[:240])
                    if len(snippets) >= 3:
                        break
        elif first_u:
            snippets.append(first_u)

        results.append(
            {
                "filename": path.name,
                "session": header.session,
                "date": header.started[:10] or path.name[:10],
                "repo": header.repo,
                "repo_id": header.repo_id,
                "agent": header.agent,
                "machine": header.machine,
                "snippets": snippets,
            }
        )

    return {
        "total": len(results),
        "repos": sorted(repos),
        "agents": sorted(agents),
        "results": results[:limit],
    }


def read_transcript(settings: Settings, filename: str) -> dict[str, Any] | None:
    """Safely read one archived transcript by basename."""
    if not filename or Path(filename).name != filename or not filename.endswith(".md"):
        return None
    path = archive.archive_dir(settings) / filename
    if not path.is_file():
        return None
    try:
        header, body = transcript.parse(path.read_text(encoding="utf-8"), path)
    except (OSError, transcript.FrontmatterError):
        return None
    return {
        "filename": filename,
        "header": asdict(header),
        "body": body,
    }


def _digest_health(state_dir: Path) -> tuple[bool, list[str]]:
    """Return `(is_stale, warning_lines)` for `<state_dir>/digest.md`."""
    path = state_dir / "digest.md"
    if not path.exists():
        return False, []
    age_seconds = datetime.datetime.now().timestamp() - path.stat().st_mtime
    stale = age_seconds > 24 * 3600
    warnings: list[str] = []
    in_warnings = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() == "## Warnings":
            in_warnings = True
            continue
        if in_warnings:
            if line.startswith("## "):
                break
            if line.startswith("- "):
                warnings.append(line[2:].strip())
    return stale, warnings


def sync_archive(settings: Settings) -> dict[str, Any]:
    """Run `sift archive` (zero LLM calls: pull, compact local sessions, and push if archive_sync is on)."""
    warnings: list[str] = []
    with _WRITE_LOCK:
        try:
            archived = archive.archive(settings, warnings=warnings)
        except Exception as error:  # noqa: BLE001 - surface unexpected archive failure cleanly to UI
            detail = str(error)[:200]
            return {
                "ok": False,
                "archived": 0,
                "warnings": [detail],
                "message": f"Archive sync failed: {detail}",
            }
    with _CACHE_LOCK:
        _TRANSCRIPT_META_CACHE.clear()
    noun = "transcript" if archived == 1 else "transcripts"
    if warnings:
        return {
            "ok": False,
            "archived": archived,
            "warnings": warnings,
            "message": f"Archived {archived} {noun}, with warnings: {'; '.join(warnings)}",
        }
    summary = f"Synced archive ({archived} {noun} updated)" if archived else "Synced archive (up to date)"
    return {"ok": True, "archived": archived, "warnings": [], "message": summary}


def overview(settings: Settings) -> dict[str, Any]:
    cand = list_candidates(settings)
    folder = archive.archive_dir(settings)
    transcript_count = sum(1 for _ in folder.glob("*.md")) if folder.exists() else 0
    digest_stale, digest_warnings = _digest_health(settings.state_dir)
    return {
        "state_dir": str(settings.state_dir),
        "digest_stale": digest_stale,
        "digest_warnings": digest_warnings,
        "counts": {
            "open_candidates": cand["total_open"],
            "declined_candidates": cand["total_declined"],
            "transcripts": transcript_count,
            "has_digest": (settings.state_dir / "digest.md").exists(),
            "has_corrections": (settings.state_dir / "corrections.md").exists(),
            "has_unused_skills": (settings.state_dir / "unused-skills.md").exists(),
            "has_drift": (settings.state_dir / "drift.md").exists(),
        },
    }


def _is_local_origin(origin: str) -> bool:
    if not origin:
        return True
    parsed = urlparse(origin)
    return parsed.hostname in ("127.0.0.1", "localhost", "::1")


def _json_response(payload: Any, status: int = HTTPStatus.OK) -> tuple[int, str, bytes]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return int(status), "application/json; charset=utf-8", body


def dispatch(
    settings: Settings,
    method: str,
    target: str,
    *,
    origin: str = "",
    body: bytes = b"",
) -> tuple[int, str, bytes]:
    """Route a single HTTP request to `(status, content_type, body_bytes)`."""
    parsed = urlparse(target)
    path = parsed.path

    if method == "GET":
        if path in ("/", "/index.html"):
            return int(HTTPStatus.OK), "text/html; charset=utf-8", STATIC_HTML.read_bytes()
        asset = STATIC_ASSETS.get(path)
        if asset is not None:
            filename, content_type = asset
            return int(HTTPStatus.OK), content_type, (STATIC_DIR / filename).read_bytes()
        if path == "/api/overview":
            return _json_response(overview(settings))
        if path == "/api/candidates":
            return _json_response(list_candidates(settings))
        if path.startswith("/api/doc/"):
            name = path.removeprefix("/api/doc/")
            doc = read_doc(settings, name)
            if doc is None:
                return _json_response({"error": "unknown document"}, HTTPStatus.NOT_FOUND)
            return _json_response(doc)
        if path == "/api/transcripts":
            qs = parse_qs(parsed.query)
            try:
                limit = int(qs.get("limit", ["60"])[0])
            except ValueError:
                limit = 60
            return _json_response(
                search_transcripts(
                    settings,
                    query=qs.get("q", [""])[0],
                    repo=qs.get("repo", [""])[0],
                    agent=qs.get("agent", [""])[0],
                    limit=max(1, min(limit, 200)),
                )
            )
        if path.startswith("/api/transcripts/"):
            filename = unquote(path.removeprefix("/api/transcripts/"))
            item = read_transcript(settings, filename)
            if item is None:
                return _json_response({"error": "transcript not found"}, HTTPStatus.NOT_FOUND)
            return _json_response(item)
        return _json_response({"error": "not found"}, HTTPStatus.NOT_FOUND)

    if method == "POST":
        if not _is_local_origin(origin):
            return _json_response({"ok": False, "error": "forbidden origin"}, HTTPStatus.FORBIDDEN)
        if path == "/api/archive/sync":
            result = sync_archive(settings)
            status = HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_GATEWAY
            return _json_response(result, status)
        if path != "/api/candidates/action":
            return _json_response({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return _json_response({"ok": False, "error": "invalid JSON"}, HTTPStatus.BAD_REQUEST)
        if not isinstance(payload, dict):
            return _json_response({"ok": False, "error": "invalid JSON object"}, HTTPStatus.BAD_REQUEST)
        ok, message = apply_candidate_action(
            settings,
            key=str(payload.get("key") or ""),
            action=str(payload.get("action") or ""),
            note=str(payload.get("note") or ""),
        )
        status = HTTPStatus.OK if ok else HTTPStatus.CONFLICT
        return _json_response({"ok": ok, "message": message}, status)

    return _json_response({"error": "method not allowed"}, HTTPStatus.METHOD_NOT_ALLOWED)


def make_server(settings: Settings, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            _ = (format, args)

        def _respond(self, method: str, body: bytes = b"") -> None:
            status, content_type, data = dispatch(
                settings,
                method,
                self.path,
                origin=self.headers.get("Origin", ""),
                body=body,
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            self._respond("GET")

        def do_POST(self) -> None:
            try:
                length = max(0, int(self.headers.get("Content-Length", "0")))
            except ValueError:
                length = 0
            raw = self.rfile.read(min(length, 65_536))
            self._respond("POST", raw)

    return ThreadingHTTPServer((host, port), Handler)


def serve(
    settings: Settings | None = None, *, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True
) -> None:
    cfg = settings or config.load()
    server = make_server(cfg, host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print(f"sift ui running at {url} (Ctrl-C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
