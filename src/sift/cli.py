"""The `sift` command: `sift run`, `sift merge`, `sift schedule`, `sift setup`,
`sift archive`, `sift compact`, `sift extract`, `sift ui`."""

import argparse
import json
import sys

from . import archive, compact, config, llm, run, schedule, setup, ui
from .consumers import REGISTRY
from .consumers.skills import extract, merge
from .state import State


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="sift")
    commands = parser.add_subparsers(dest="command", required=True)

    run_cmd = commands.add_parser("run", help="archive transcripts and run registered consumers")
    run_cmd.add_argument("--since", type=run.day, help="only transcripts changed on or after YYYY-MM-DD")
    run_cmd.add_argument("--until", type=run.day, help="only transcripts changed before YYYY-MM-DD")
    run_cmd.add_argument("--no-write", action="store_true", help="count only; write no skill candidates")
    run_cmd.add_argument(
        "--no-archive", action="store_true", help="skip archiving raw logs; read existing archive only"
    )
    run_cmd.add_argument(
        "--consumer",
        action="append",
        choices=sorted(REGISTRY),
        help="run only the named consumer (may be repeated; default: all)",
    )

    merge_cmd = commands.add_parser(
        "merge", help="merge known workflows that are the same workflow under different names"
    )
    merge_cmd.add_argument("--method", choices=merge.METHODS, default="buckets")
    merge_cmd.add_argument("--dry-run", action="store_true", help="list the merges; change nothing")

    commands.add_parser("archive", help="copy new or changed transcripts, compacted, into the archive")

    compact_cmd = commands.add_parser("compact", help="print the compact form of transcripts")
    compact_cmd.add_argument("transcripts", nargs="+")

    extract_cmd = commands.add_parser("extract", help="list the workflows in one transcript, as JSON")
    extract_cmd.add_argument("--model", default="sonnet")
    extract_cmd.add_argument("transcript")

    schedule_cmd = commands.add_parser(
        "schedule", help="run sift on a daily or interval schedule with launchd (macOS) or cron (Linux)"
    )
    schedule_cmd.add_argument("action", choices=["install", "uninstall", "run-now"])
    schedule_cmd.add_argument("--at", default=None, help="daily run time, HH:MM (default 03:00)")
    schedule_cmd.add_argument(
        "--every",
        default=None,
        help="repeating interval instead of --at, e.g. 15m, 30m, 1h, 2h, 6h",
    )
    schedule_cmd.add_argument(
        "--command",
        dest="subcommand",
        choices=schedule.SUBCOMMANDS,
        default=None,
        help="which sift command to schedule or uninstall (default: run, or all for uninstall)",
    )

    setup_cmd = commands.add_parser(
        "setup", help="configure sift on this machine, clone a transcripts repo, and install the schedule"
    )
    setup_cmd.add_argument(
        "--role",
        choices=setup.ROLES,
        required=True,
        help="'archive' for a satellite machine (no LLM calls) or 'primary' for the analysis machine",
    )
    setup_cmd.add_argument("--transcripts-repo", help="private git URL to clone into <state_dir>/transcripts")
    setup_cmd.add_argument("--state-dir", help="override state_dir in config.json")
    setup_cmd.add_argument(
        "--backend",
        choices=llm.BACKENDS,
        help="analysis LLM backend (claude, codex, gemini, anthropic, openai)",
    )
    setup_cmd.add_argument("--at", default="03:00", help="daily schedule time, HH:MM (default 03:00)")
    setup_cmd.add_argument(
        "--every",
        default=None,
        help="repeating interval instead of --at (e.g. 30m, 1h), ideal for --role archive",
    )
    setup_cmd.add_argument(
        "--archive-every",
        default=None,
        help="also schedule periodic `sift archive` on --role primary (e.g. 30m, 1h)",
    )
    setup_cmd.add_argument("--no-schedule", action="store_true", help="skip installing the daily schedule")
    setup_cmd.add_argument("--no-verify", action="store_true", help="skip running `sift archive` to verify")

    ui_cmd = commands.add_parser(
        "ui", help="open a local web interface to review candidates, reports, and archived transcripts"
    )
    ui_cmd.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (default 8765)")
    ui_cmd.add_argument("--no-open", action="store_true", help="do not open the browser automatically")

    args = parser.parse_args(argv)
    if args.command == "run":
        print(
            run.run(
                args.since,
                args.until,
                write=not args.no_write,
                do_archive=not args.no_archive,
                consumers=args.consumer,
            )
        )
    elif args.command == "merge":
        settings = config.load()
        llm.configure(settings.backend, settings.llm_base_url)
        lines, cost = merge.merge(State(settings.state_dir), settings, args.method, args.dry_run)
        print("\n".join(lines or ["no duplicates found"]))
        print(f"Cost reported by {settings.backend}: ${cost:.2f}.")
    elif args.command == "schedule":
        if args.action == "install":
            if args.at is not None and args.every is not None:
                parser.error("use either --at or --every, not both")
            subcommand = args.subcommand or "run"
            at = args.at or "03:00"
            hour, minute = setup.parse_time(at)
            every_minutes = schedule.parse_interval(args.every) if args.every is not None else None
            settings = config.load()
            log = settings.state_dir / "sift.log"
            installed = schedule.install(
                hour,
                minute,
                log,
                subcommand=subcommand,
                backend=settings.backend,
                every_minutes=every_minutes,
            )
            cadence = (
                f"every {schedule.format_interval(every_minutes)}"
                if every_minutes is not None
                else f"daily at {at}"
            )
            print(f"installed {installed} (`sift {subcommand}`), {cadence}, logging to {log}")
        elif args.action == "uninstall":
            schedule.uninstall(subcommand=args.subcommand)
            print("uninstalled")
        else:
            schedule.run_now(subcommand=args.subcommand or "run")
            print("started")
    elif args.command == "setup":
        lines = setup.setup(
            role=args.role,
            transcripts_repo=args.transcripts_repo,
            state_dir=args.state_dir,
            backend=args.backend,
            at=args.at,
            every=args.every,
            archive_every=args.archive_every,
            install_schedule=not args.no_schedule,
            verify=not args.no_verify,
        )
        print("\n".join(lines))
    elif args.command == "archive":
        settings = config.load()
        warnings: list[str] = []
        count = archive.archive(settings, warnings=warnings)
        print(f"archived {count} transcripts to {archive.archive_dir(settings)}")
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
    elif args.command == "compact":
        for path in args.transcripts:
            sys.stdout.write(compact.compact_file(path))
    elif args.command == "ui":
        ui.serve(port=args.port, open_browser=not args.no_open)
    else:
        settings = config.load()
        llm.configure(settings.backend, settings.llm_base_url)
        result = extract.extract(args.transcript, args.model)
        json.dump(result, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
