set positional-arguments

# Show available commands
[private]
default:
    @just --list --unsorted

# Open local web UI to review candidates, reports, and transcripts
[group('sift')]
ui *args:
    uv run sift ui "$@"

# Archive new or changed agent transcripts (no LLM)
[group('sift')]
archive:
    uv run sift archive

# Archive transcripts and run configured consumers
[group('sift')]
run *args:
    uv run sift run "$@"

# Run analysis without modifying skill-candidates.md
[group('sift')]
dry-run *args:
    uv run sift run --no-write "$@"

# Merge duplicate known workflows (pass --dry-run to preview)
[group('sift')]
merge *args:
    uv run sift merge "$@"

# Run only the skills consumer over the existing archive
[group('consumers')]
skills *args:
    uv run sift run --no-archive --consumer skills "$@"

# Report installed skills not used recently (no LLM)
[group('consumers')]
unused-skills *args:
    uv run sift run --no-archive --consumer unused-skills "$@"

# Scan archived transcripts for repeated user corrections
[group('consumers')]
corrections *args:
    uv run sift run --no-archive --consumer corrections "$@"

# Detect skipped or worked-around skills and propose SKILL.md edits
[group('consumers')]
drift *args:
    uv run sift run --no-archive --consumer drift "$@"

# Print the latest digest report
[group('inspect')]
digest:
    @uv run python -c "import sys; from sift import config; p = config.load().state_dir / 'digest.md'; sys.stdout.write(p.read_text(encoding='utf-8')) if p.exists() else print(f'No digest found at {p}')"

# Print compact Markdown for one or more raw transcripts
[group('inspect')]
compact +transcripts:
    uv run sift compact "$@"

# Extract workflows from one transcript (.md or .jsonl) as JSON
[group('inspect')]
extract transcript *args:
    uv run sift extract "$@"

# Configure sift on this machine (pass --role archive|primary ...)
[group('setup')]
setup *args:
    uv run sift setup "$@"

# Manage daily schedule (install, uninstall, or run-now)
[group('setup')]
schedule action *args:
    uv run sift schedule "$@"

# Install or update dependencies with uv
[group('dev')]
sync:
    uv sync

# Run format check, lint, typecheck, and tests
[group('dev')]
check:
    uv run ruff format --check .
    uv run ruff check .
    uv run mypy src tests
    uv run pytest

# Format code with ruff
[group('dev')]
fmt:
    uv run ruff format .

# Run pytest
[group('dev')]
test *args:
    uv run pytest "$@"
