"""Orchestrate a sift run: archive raw transcripts, then run registered archive consumers."""

import datetime

from . import archive, config, llm
from .consumers import REGISTRY


def day(value: str) -> float:
    return datetime.datetime.strptime(value, "%Y-%m-%d").timestamp()


def run(
    since: float | None = None,
    until: float | None = None,
    write: bool = True,
    do_archive: bool = True,
    consumers: list[str] | None = None,
) -> str:
    settings = config.load()
    if not settings.enabled:
        return "sift is disabled in its config"
    llm.configure(settings.backend, settings.llm_base_url)

    names = list(settings.consumers) if consumers is None else consumers
    unknown = [name for name in names if name not in REGISTRY]
    if unknown:
        raise ValueError(f"unknown consumers: {', '.join(unknown)}")

    log_prefix: list[str] = []
    if do_archive:
        archived = archive.archive(settings, warnings=log_prefix)
        if archived:
            log_prefix.append(f"archived {archived} transcripts to {archive.archive_dir(settings)}")
    elif settings.archive_sync:
        err = archive.sync_pull(archive.archive_dir(settings))
        if err:
            log_prefix.append(err)

    outputs = [
        REGISTRY[name](archive.archive_dir(settings), settings, since, until, write, log_prefix)
        for name in names
    ]
    return "\n".join(outputs)
