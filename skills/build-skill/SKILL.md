---
name: build-skill
description: Turn one line of skill-candidates.md into the best skill for it, from the sessions sift recorded behind the line and a search for existing skills, drafted for review. Use when asked to build, draft, or research a skill for a capability or a candidate, when asked which of the methods under "Solved differently" is best, or when asked whether a well-known skill already does something before writing one.
---

# Build a skill

A line in `<state_dir>/skill-candidates.md` is a summary (`state_dir` defaults to `~/.local/state/sift`, configurable in `~/.config/sift/config.json`). Under `## Solved differently`, it names a capability and the methods sessions used for it. In the other sections, it names a workflow and its steps. The evidence behind the line is in sift's state (`<state_dir>`) and the archived sessions in its `transcripts/` folder. This skill reads that evidence, checks whether a skill already exists, and drafts the best skill for review.

Below, `S` stands for `<state_dir>` (default `~/.local/state/sift`) and `R` stands for the target skills directory or git repo (e.g. `~/.claude/skills` or the user's skills repo). Resolve `S` from `~/.config/sift/config.json` first and write the expanded paths in each command.

## 1. Find the line

Read `S/skill-candidates.md` (or `candidates_file` from `~/.config/sift/config.json`) and find the line the user named. Its hidden marker gives the id:

- `<!-- sift:cap:<id> -->` is a capability, and its record is `.["<id>"]` in `S/capabilities.json`.
- `<!-- sift:<id> -->` is a workflow, and its record is `.["<id>"]` in `S/workflows.json`.

When the user named a capability that has no line, look its id up by name in `S/capabilities.json`.

Done when you hold the id, the record, and the line's text.

## 2. Gather the evidence

List every session behind the line. For a capability:

```sh
rg -l '"capability_id": *"<id>"' S/sessions \
  | xargs jq -r '. as $s | .hard_steps[] | select(.capability_id=="<id>") | "\($s.started[:10]) \($s.repo) \($s.session) \(.method_id)"'
```

For a workflow, match `"known_id": *"<id>"` in the same files and print `.workflows[] | select(.known_id=="<id>")`.

Then read each session's archived copy, `S/transcripts/*_<session>.md` (`<date>_<repo>_<agent>_<session>.md`, or `<date>_<repo>_<session>.md` for older files). The `past-sessions` skill describes the format: `U:` is the user, `A:` is the assistant, `T:` is a tool call, `E:` is a failed tool result. Find the `T:` lines where the method ran. For each method, write down:

- the sessions and repos that used it, and the dates;
- whether it worked on the first try, or how many `E:` lines and retries came before it worked;
- what it needed: a disabled sandbox, a login, a network host, an installed tool, or a manual step;
- what the user said about it in `U:` lines, such as a correction or a complaint.

Done when every method on the line has those four entries, from transcripts you read. A method whose transcripts you could not find says so.

## 3. Search for existing skills

Check what is installed first: the skills in this session's skill list, `R/skills/`, and `~/.claude/plugins/`. An installed skill that already meets the capability usually wins: extend it rather than add a second one.

Then dispatch a research subagent (or search yourself) to look outside with two or three phrasings:

- the skills.sh index: `npx --yes skills find "<phrase>"`;
- public repositories containing `SKILL.md` files (e.g. GitHub search or Firecrawl developer search).

Return at most five candidates. For each: the source URL, install count, repository stars and last commit date, license, and a summary of the full `SKILL.md`. Install counts on skills.sh include forks and copies of one skill, so the original repository counts. Install nothing without approval.

Done when you have read the candidates and opened the `SKILL.md` of any you would recommend yourself.

## 4. Choose

Pick one outcome and give the evidence for it:

- **Use an existing skill.** An installed or external skill does the job as well as the best method from step 2. For an external skill, give its install command and stop at step 6. Installing third-party code is the user's call.
- **Extend an installed skill** with the best method.
- **Write a new skill** around the best method.
- **A rule or a script instead.** The steps are fixed and need no judgment, so a CLAUDE.md line or a script does the job.

The best method is the one that worked first time, needed the fewest workarounds, and ran in the most repos, in that order. A method the user corrected loses. A divergence line may end with `· sift's pick: <method>`: sift's review chose it from the line alone, without the sessions, so the session evidence decides when the two disagree.

## 5. Draft on a branch

Draft in a new worktree of the skills repo, so `main`, which plugins load, never holds the draft. Commit before you reply so the branch holds the draft:

```sh
git -C R worktree add "$TMPDIR/skill-<name>" -b skill/<name>
```

Follow the skills repo's `CLAUDE.md` conventions if it has one. The skill should name one method and give its exact commands, and mention each rejected method in one line with the reason from step 2 so later sessions do not retry it. Validate the plugin (`claude plugin validate .` if applicable) and commit on the branch. Do not push the branch, and do not tick the candidate line yet.

Done when the branch has one commit and validation passes.

## 6. Raise it for review

Reply with:

- one line per method: sessions, repos, and how it went;
- the external candidates, each with its URL, or that none fitted and why;
- the outcome from step 4 and its reason;
- the branch, and the command to read it: `git -C R diff main...skill/<name>`.

Then ask one question, with the recommended answer first: land the branch, change it, or reject it.

- **Land.** Fast-forward `main` to `skill/<name>` in `R`, push if desired, then tick the candidate line in `S/skill-candidates.md` with ` · skill <name>` after the marker (as the `skill-candidates` skill specifies).
- **Reject.** Remove the worktree (`rm -rf "$TMPDIR/skill-<name>"`), run `git -C R worktree prune` and `git -C R branch -D skill/<name>`, and leave the line for the user to tick or delete.
- **Use an existing skill** (step 4 drew no branch): once installed and confirmed, tick the line with ` · skill <name>`.
