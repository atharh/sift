# sift

**A git-native session archive and skill/workflow sifter for coding agents.**

Coding agents forget past sessions once their local logs expire, and each session sees only itself — so workflows you repeat ten times, problems solved three different ways across repos, skills that quietly rot, and corrections you keep giving never surface.

**sift** splits the problem into two layers:

1. **Core archive (zero LLM, immediate value):** offline readers compact session logs from **Claude Code, Antigravity, Codex, and Grok** (~70× smaller) into searchable, frontmatter-validated Markdown under `~/.local/state/sift/transcripts/`, synced across computers via your own private git repo.
2. **Pluggable consumers (sifters on top):** independent analysis passes that read only the Markdown archive and write plain Markdown reports to `~/.local/state/sift/` — surfacing repeated workflows and divergent methods (`skill-candidates.md`), unused skills (`unused-skills.md`), recurring user corrections (`corrections.md`), and skipped or worked-around skills (`drift.md`).

### What sift is (and isn't)

sift is an **episodic session archive and procedural-skill miner** — not an auto-injected runtime memory database or API proxy:

- **Offline, zero runtime overhead:** reads native session logs after sessions go quiet; no hooks in every turn, no proxy in front of model APIs.
- **Plain Markdown, not a black-box DB:** transcripts and reports live as greppable Markdown files, not an opaque SQLite/vector store.
- **Distinct from working project memory:** your project Markdown files (`CLAUDE.md`, docs, backlogs, decisions) remain your curated working memory; sift preserves the raw chronological session log and distills *procedural* improvements (skills, edits, guardrails) out of it.
- **Human-gated:** sift proposes candidates, hooks, and `SKILL.md` edits for you to review (in Markdown or `sift ui`) — it never silently injects new skills or rules into your setup.

## Quickstart

**Requirements:** Python 3.11+, [`uv`](https://docs.astral.sh/uv/), `git`, and an analysis backend — by default the [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code) (`claude`, signed in), or set `"backend"` to `"codex"`, `"gemini"`, `"anthropic"` (`ANTHROPIC_API_KEY`), or `"openai"` (`OPENAI_API_KEY` / local `llm_base_url`). Satellite machines that only run `sift archive` need no LLM backend.

```sh
git clone https://github.com/atharh/sift.git ~/sift
cd ~/sift
uv sync

# 1. Archive your existing transcripts locally (no LLM calls)
uv run sift archive

# 2. Run analysis (or add --no-write to inspect digest.md without writing skill-candidates.md)
uv run sift run

# 3. Browse candidates, reports, and searchable transcripts locally
uv run sift ui
```

To schedule nightly runs automatically (`launchd` on macOS, `cron` on Linux):

```sh
uv run sift setup --role primary
```

## What it produces

### 1. Archived transcripts (`~/.local/state/sift/transcripts/`)

One compact Markdown file per session (`<YYYY-MM-DD>_<repo>_<agent>_<session>.md`) with strictly validated YAML frontmatter (~70× smaller than raw JSONL):

```markdown
---
schema_version: 1
session: 5ba1e105-69d5-4cc9-89c5-61fa5cd76831
agent: claude-code
machine: workstation
started: '2026-12-10T18:42:06Z'
repo: sift
repo_id: github.com/owner/sift
directory: /Users/you/sift
---
# session 5ba1e105-69d5-4cc9-89c5-61fa5cd76831 in /Users/you/sift at 2026-12-10T18:42:06Z
U: Fetch the captions for this YouTube talk and write a summary note
A: Running yt-dlp to download the English subtitles.
T: Bash: yt-dlp --write-auto-sub --skip-download https://...
E: HTTP Error 429: Too Many Requests
```

`U:` is the user, `A:` is assistant text, `T:` is a tool call (clipped to 300 chars), and `E:` is a failed tool result. Thinking blocks and successful tool outputs are dropped. `repo_id` is normalized from the git remote URL (or root commit SHA if remote-less, or `local/<machine>/<dir>` for non-git folders) so the same repo matches across machines and worktrees.

### 2. Skill candidates (`~/.local/state/sift/skill-candidates.md`)

```markdown
## Seen in several repos
- [ ] 2026-12-10 · Fetch YouTube captions into a summary note · seen 4 times across 3 repos (notes, learning, blog) · Steps: fetch subtitles; clean transcript; write summary <!-- sift:fetch-youtube-captions-a1b2c3 -->

## Solved differently
- [ ] 2026-12-10 · Render a document to PDF · 3 methods across 3 repos · pandoc + chrome (notes); weasyprint (reports); wkhtmltopdf (invoices) · sift's pick: pandoc + chrome. Handles CSS cleanly without native libs. <!-- sift:cap:render-a-document-to-pdf-d4e5f6 -->

## Declined by review
- [ ] 2026-12-10 · Refresh mirrored course materials · declined: Single wrapper around an existing script. · Steps: run script; commit; push <!-- sift:refresh-mirrored-course-9f8e7d -->
```

You stay in control of the file (either by editing Markdown directly or via `sift ui`; symlink or copy it elsewhere if you want it versioned in another repo):
- **Tick (`- [x]`)** an open line (optionally appending `· skill <name>`) once it's implemented — sift records it as done in `written.json` and removes the line on the next run.
- **Delete** an open line to reject it permanently.
- **Skill suggestion:** when an installed skill appears to cover an open line, sift appends `` · sift thinks skill `<name>` covers this `` — tick to confirm, or delete that note to disagree and keep counting.
- **Undo a decline:** tick a line under `## Declined by review` within `declined_days` (14) to bring it back permanently; ignore or delete it to let the decline stand.

### 3. Reports & local review UI (`~/.local/state/sift/` & `sift ui`)

All consumer outputs live together as plain Markdown under `<state_dir>` (`~/.local/state/sift/` by default):
- **`digest.md`** — per-run summary: sessions read, reported cost, `## Warnings` on broken/partial runs, changes/problems, divergences, unused skills, and top repeated workflows.
- **`unused-skills.md`** — zero-LLM scan of installed skills with no recorded invocation in the last `unused_days` (30).
- **`corrections.md`** — recurring user corrections grouped across sessions, proposing a structural guardrail/hook once a mistake repeats.
- **`drift.md`** — installed skills that sessions skipped or worked around, with concrete proposed `SKILL.md` edits.

Run `uv run sift ui` to open a zero-dependency local web interface (`127.0.0.1:8765`) for triaging `skill-candidates.md`, reading all four reports, searching/reading archived transcripts across repos and agents, and syncing the archive on demand (`Sync archive` — zero LLM calls).

## Architecture

```text
src/sift/readers/              src/sift/archive.py           src/sift/consumers/
├── claude_code.py  ──┐                                 ├──► skills/           ──► skill-candidates.md + digest.md
├── antigravity.py  ──┤                                 ├──► unused_skills.py  ──► unused-skills.md (no LLM)
├── codex.py        ──┼──► archive (no LLM) ──► transcripts/*.md ──┼──► corrections.py    ──► corrections.md (2nd violation → hook)
└── grok.py         ──┘    + YAML frontmatter + canonical repo_id  └──► drift.py          ──► drift.md (skipped/worked-around skills)
```

- **Add an agent:** add a reader module in `src/sift/readers/` that yields `RawSession` objects and register it in `READERS`.
- **Add a use case:** add a consumer module in `src/sift/consumers/` that reads from `transcripts/*.md` and register it in `REGISTRY`.
- **Run specific consumers:** `uv run sift run --no-archive --consumer unused-skills`, `--consumer corrections --since YYYY-MM-DD`, or `--consumer drift --since YYYY-MM-DD` (default consumers are configured via `"consumers"` in `config.json`).

## How `sift run` works

1. **Archive (`sift archive`).** Registered readers scan quiet main sessions (skipping subagents and SDK/program sessions), compact them, validate YAML frontmatter, and write `<state_dir>/transcripts/<date>_<repo>_<agent>_<session>.md`. If `archive_sync` is enabled, pulls before archiving and commits/pushes afterwards.
2. **Extract.** The `skills` consumer reads new or changed archived `.md` files (validating frontmatter, never touching raw agent logs) and makes one call per session through the configured LLM backend (`claude -p` / Sonnet by default) to extract repeatable **workflows** and **hard steps** (`{capability, method}`).
3. **Match & recheck coverage.** Scans `~/.claude/skills` plus plugins enabled in `~/.claude/settings.json` and project `.claude/settings.json` files. When installed skill names change, rechecks coverage across known workflows and capabilities (updating or clearing stale suggestions on open candidate lines). Maps new workflows and hard steps onto known lists in `workflows.json` and `capabilities.json`.
4. **Merge duplicates.** Every 100 newly discovered workflows, buckets and merges duplicate names (recorded in `merges.json` so merges are reversible; also runnable manually via `sift merge`).
5. **Review & write.** Runs the `review` model (Opus by default) with your installed skills and `review_rules` (`~/.claude/CLAUDE.md` by default) to filter out routine work and pick a recommended method for divergences (2+ methods across 2+ repos within `divergence_days`). Writes updates directly to `<state_dir>/skill-candidates.md`.
6. **Digest.** Writes `<state_dir>/digest.md` with sessions read, reported cost, `## Warnings` when a run fails or stops early, changes/problems, unwritten candidates, divergences, unused skills, and top repeated workflows.

When using the default `claude` backend, every `claude -p` call runs with `--no-session-persistence`, no skills, no MCP servers, and no user settings, so sift's own calls never create transcripts for a later run. A rate or usage limit stops the run cleanly and the next run resumes from saved state.

## Multi-computer setup

Keep one **private** git repository for `<state_dir>/transcripts/`. Each machine writes one file per unique session ID (so pushes never conflict), and only the primary machine runs analysis.

On a **satellite computer** (macOS or Linux — no `claude` CLI needed; add `--every 30m` or `--every 1h` to sync continuously instead of once daily):

```sh
git clone https://github.com/atharh/sift.git ~/sift
uv run --directory ~/sift sift setup --role archive --transcripts-repo <private-transcripts-repo-url> --every 30m
```

On the **primary analysis machine** (`--archive-every` adds a separate zero-LLM archive sync job alongside nightly `sift run`):

```sh
uv run --directory ~/sift sift setup --role primary --transcripts-repo <private-transcripts-repo-url> --at 03:15 --archive-every 30m
```

`sift setup` is idempotent: it merges `~/.config/sift/config.json`, clones the transcripts repo if needed, installs the schedule (`launchd` on macOS, `crontab` on Linux — `run` and `archive` use separate job labels so they can run on different cadences), and verifies `sift archive`. On a primary machine that only consumes synced transcripts from other machines, run `sift run --no-archive`.

## Configuration

`~/.config/sift/config.json` (or `$SIFT_CONFIG`). Every key is optional; all defaults live in `src/sift/config.py`.

```json
{
  "archive_sync": true,
  "min_sessions": 3,
  "models": {
    "extract": "sonnet",
    "match": "default",
    "merge": "sonnet",
    "review": "opus"
  }
}
```

Key options:
- `archive_sync`: pull before archiving/consuming and commit+push `<state_dir>/transcripts/` (`false` by default).
- `candidates_file`: filename under `state_dir` for skill candidates (`"skill-candidates.md"` by default).
- `backend` / `llm_base_url`: analysis backend (`"claude"`, `"codex"`, `"gemini"`, `"anthropic"`, `"openai"`); `llm_base_url` overrides the API endpoint for OpenRouter, Ollama, or vLLM. *(For scheduled `launchd`/`cron` runs using API backends, make sure `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is exported in the job's environment.)*
- `min_sessions` / `min_sessions_multi_repo` / `min_repos` / `workflow_days`: control workflow thresholds (e.g. `min_sessions: 5`, `min_sessions_multi_repo: 3`, `workflow_days: 90`).
- `antigravity_dirs`, `codex_dirs`, `grok_dirs`: directories searched for non-Claude agent transcripts.
- `enabled`: set `false` to disable all runs; `write`: set `false` to count only (same as `--no-write`).

## Claude Code plugin

This repo is also a Claude Code plugin shipping three skills:
- **`skill-candidates`** — reviews open and declined lines in `skill-candidates.md` and enforces safe marker edits.
- **`build-skill`** — inspects the archived sessions behind one candidate line, searches existing skills, and drafts the best skill for review.
- **`past-sessions`** — searches `~/.local/state/sift/transcripts/` with `rg` when you ask about earlier work.

Install locally from your checkout:

```sh
claude plugin marketplace add ~/sift
claude plugin install sift@sift
```

## Commands

With [`just`](https://just.systems/) installed, run `just` to list shorthand recipes for all user-facing and dev commands (e.g. `just ui`, `just archive`, `just dry-run`, `just unused-skills`, `just corrections`, `just drift`, `just check`).

```sh
uv run sift ui [--port 8765] [--no-open] # open local web UI to review candidates, reports, and transcripts
uv run sift setup --role {archive,primary} [--transcripts-repo URL] [--backend NAME] [--at HH:MM] [--every 30m|1h] [--archive-every 30m|1h]
uv run sift archive                      # compact new/changed agent transcripts into the archive (no LLM)
uv run sift run [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--no-write] [--no-archive] [--consumer NAME]
uv run sift merge [--method buckets|single] [--dry-run]
uv run sift schedule install|uninstall|run-now [--at HH:MM | --every 30m|1h] [--command run|archive]
uv run sift compact TRANSCRIPT.jsonl...
uv run sift extract [--model sonnet] TRANSCRIPT   # archived .md or raw .jsonl
```

## Development

```sh
uv sync
uv run ruff format --check . && uv run ruff check . && uv run mypy src tests && uv run pytest
```

Tests never call real LLM CLIs or APIs: pipeline tests use stand-ins, and backend tests invoke fake executables or mock HTTP responses.
