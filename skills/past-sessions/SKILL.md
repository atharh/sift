---
name: past-sessions
description: Search past coding-agent sessions archived by sift as compact Markdown in ~/.local/state/sift/transcripts/. Use when asked what was done, decided or tried before, when something last happened, which session or repo some work happened in, or how an earlier problem was solved, and when a task depends on work from an earlier session that no repo file records.
---

# Past sessions

sift archives coding-agent session transcripts (Claude Code, Antigravity, etc.), compacted, into one folder on each scheduled run and keeps them past the agent's own cleanup:

`~/.local/state/sift/transcripts/` (or `<state_dir>/transcripts/` if `~/.config/sift/config.json` sets `state_dir`)

## The files

- One file per session: `<YYYY-MM-DD>_<repo>_<agent>_<session-id>.md` (older files omit `_<agent>`).
- Files start with validated YAML frontmatter (`schema_version`, `session`, `agent`, `machine`, `started`, `repo`, `repo_id`, `directory`), followed by `# session <id> in <directory> at <start time>`. Older archived files start directly with `# session ...`.
- Every event line is one of:
  - `U:` a message from the user
  - `A:` the assistant's text
  - `T: <tool>: <input>` one tool call, cut to 300 characters
  - `E:` a failed tool result
- Thinking, successful tool output and file contents are not kept. To learn what a file said at the time, use `git log` and `git show` in its repo.

## How to search

Use `rg` (ripgrep), or the Grep tool, which runs ripgrep. It searches the files in parallel, so it is faster than `grep` over the whole folder. Use `grep -r` with the same patterns only when `rg` is not installed.

1. Narrow by file name first, by date, repo, or agent:
   `rg --files ~/.local/state/sift/transcripts/ -g '*_my-repo_*'`
   `rg --files ~/.local/state/sift/transcripts/ -g '2026-12-*'`
   `rg --files ~/.local/state/sift/transcripts/ -g '*_antigravity_*'`
2. Search the content, case-insensitive, listing files newest first:
   `rg -il 'insurance' ~/.local/state/sift/transcripts/ | sort -r`
3. Read the matching lines with context:
   `rg -i -n -C3 'insurance' <file>`
4. Prefer `U:` and `A:` lines for what was asked and decided, and `T:` lines for commands and tools that were run:
   `rg -N --no-filename '^T: (Bash|run_command):.*launchctl' ~/.local/state/sift/transcripts/`

## Sessions not in the archive yet

The archive is filled on the scheduled run, so sessions from today, and any session still running, may only be in the agent's own live logs (e.g. `~/.claude/projects/*/*.jsonl`). To fill the archive now without waiting for the schedule: `uv run --directory ~/sift sift archive`.

## Answering

Quote the line that answers the question, and name the file (its date and repo) it came from. Say when nothing was found, and which searches you ran.
