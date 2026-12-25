"""Shared helpers for archive consumers: pending-file scan, batching, and parallel LLM execution."""

import concurrent.futures
import hashlib
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, Protocol, TypeVar

from .. import llm, transcript

T = TypeVar("T")


class ReportLike(Protocol):
    log: list[str]
    cost: float
    limit_hit: bool


def file_hash(path: Path) -> str:
    """SHA-256 hex digest of an archived transcript's bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_saved_for_path(
    path: Path, load_saved: Callable[[str], dict[str, Any] | None]
) -> dict[str, Any] | None:
    """Look up saved consumer state by filename suffix, falling back to frontmatter `session`."""
    filename_id = path.stem.rsplit("_", 1)[-1]
    saved = load_saved(filename_id)
    if saved is not None:
        return saved
    try:
        header, _ = transcript.parse(path.read_text(encoding="utf-8"), path)
    except (OSError, transcript.FrontmatterError):
        return None
    if header.session == filename_id:
        return None
    return load_saved(header.session)


def pending_transcripts(
    archive_dir: Path,
    load_saved: Callable[[str], dict[str, Any] | None],
    since: float | None,
    until: float | None,
    save_saved: Callable[[dict[str, Any]], None] | None = None,
) -> list[Path]:
    """Archived `.md` transcripts that are new or changed since last processed."""
    if not archive_dir.exists():
        return []
    found: list[Path] = []
    for path in archive_dir.glob("*.md"):
        mtime = path.stat().st_mtime
        if (since and mtime < since) or (until and mtime >= until):
            continue
        saved = _load_saved_for_path(path, load_saved)
        if saved:
            if saved.get("mtime") == mtime:
                continue
            saved_hash = saved.get("content_hash")
            if isinstance(saved_hash, str) and saved_hash == file_hash(path):
                if save_saved is not None:
                    save_saved({**saved, "mtime": mtime})
                continue
        found.append(path)
    return sorted(found, key=lambda p: p.stat().st_mtime)


def batches(records: list[dict[str, Any]], size: int, items: str) -> list[list[dict[str, Any]]]:
    """Group whole session records so each batch holds roughly `size` of their `items`."""
    groups: list[list[dict[str, Any]]] = [[]]
    count = 0
    for record in records:
        if count >= size:
            groups.append([])
            count = 0
        groups[-1].append(record)
        count += len(record[items])
    return [g for g in groups if g]


def run_parallel(
    items: Sequence[T],
    worker: Callable[[T], dict[str, Any]],
    label_of: Callable[[T], str],
    *,
    what: str,
    parallel: int,
    report: ReportLike,
) -> Iterator[dict[str, Any]]:
    """Run `worker` over `items` in parallel, handling usage limits, cost, and retryable errors.

    A `UsageLimitError` cancels unstarted futures and sets `report.limit_hit = True`.
    Any other failure is logged to `report.log` and skipped so the next run retries it.
    """
    with concurrent.futures.ThreadPoolExecutor(parallel) as pool:
        futures = {pool.submit(worker, item): label_of(item) for item in items}
        for future in concurrent.futures.as_completed(futures):
            if future.cancelled():
                continue
            try:
                result = future.result()
            except llm.UsageLimitError as error:
                if not report.limit_hit:
                    report.log.append(f"stopped: usage limit reached ({error}); the next run continues")
                report.limit_hit = True
                for other in futures:
                    other.cancel()
                continue
            except Exception as error:  # noqa: BLE001 - unsaved item is retried on the next run
                report.log.append(f"{what} failed, will retry: {futures[future]}: {str(error)[:200]}")
                continue
            report.cost += result.pop("cost_usd", 0.0)
            yield result
