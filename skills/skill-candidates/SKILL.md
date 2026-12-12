---
name: skill-candidates
description: Review and act on the skill candidates in ~/.local/state/sift/skill-candidates.md, where sift lists workflows and divergences it counted across agent sessions as proposals for skills. Use when asked to review, go through, process, or work on the skill candidates; when turning a candidate into a skill or command; when rejecting one; or before editing skill-candidates.md for any reason.
---

# Skill candidates

sift reads archived agent session transcripts, counts workflows that repeat, and writes each one
seen often enough as a line in one file: `skill-candidates.md` in `<state_dir>`
(`~/.local/state/sift/skill-candidates.md` by default, or `state_dir` / `candidates_file` in
`~/.config/sift/config.json`). A workflow seen in one repo goes under that repo's
`## <repo>` section; one seen in several repos goes under `## Seen in several repos`. When a
workflow is later seen in a second repo, sift moves its line to that section. A capability that
sessions in two or more repos met by two or more methods (a divergence) goes under
`## Solved differently`, as one line naming the capability and each method with its repos, marked
`<!-- sift:cap:<id> -->`; sift rewrites it when a method or repo is added. A capability an installed
skill already covers gets no line. Before writing any line, sift has a model review it; a kept
divergence line ends with `· sift's pick: <method>. <why>`, the review's choice of method, judged
from the line alone. A candidate the review declines goes under `## Declined by review`, at the end
of the file, with its reason for `declined_days` (14 by default), then sift removes it. Ticking,
deleting and sift's suggestion work the same on divergence lines as on workflow lines. The backlog
is not involved: it holds only work the user chose.

## The file

Each line is one candidate:

```
- [ ] 2026-09-28 · Land a worktree branch into main and push · seen 45 times across 11 repos (…) · Steps: … <!-- sift:land-a-worktree-branch-into-main-and-pus-c74d29 -->
```

Under each `## ` heading, sift writes a short intro saying what the section holds and what a
tick or a deletion there does, and it rewrites the file's intro and every section intro each
time it saves the file (`intro()` in `src/sift/consumers/skills/writer.py`). To change that text, change
the code, not the file.

The hidden marker at the end is how sift finds the line again. sift rewrites an open line when
its count changes, and reads the file at the start of every run:

- **Ticked** (`- [x]`): done. sift records it as done and removes the line at its next run,
  keeping the text after the marker in its own state (`written.json`) as the record of what
  covers it. sift never proposes the workflow again.
- **Deleted**: rejected. sift never proposes the workflow again.
- **Unticked**: open.

When sift finds that an installed skill seems to cover an open line, it appends
`` · sift thinks skill `<name>` covers this `` to the line and leaves it open for the user to
confirm.

Only these edits are allowed:

1. **Implemented:** change `- [ ]` to `- [x]` and append ` · skill <name>` after the marker:

   ```
   - [x] 2026-09-28 · Land a worktree branch into main and push · … <!-- sift:land-a-worktree-branch-into-main-and-pus-c74d29 --> · skill land
   ```

   A line that became a script or a CLAUDE.md rule gets ` · script <path>` or ` · rule <file>`
   instead.

2. **Rejected:** delete the whole line.
3. **Suggestion confirmed:** tick a line that carries sift's suggestion, and leave the
   suggestion text as it is. sift closes the line as covered by that skill.
4. **Suggestion dismissed:** delete only `` · sift thinks skill `<name>` covers this `` from the
   line. The line stays open and keeps counting, and sift never suggests that skill for it again.
5. **Decline overturned:** tick a line under `## Declined by review`. There a tick means the
   opposite of done: sift brings the candidate back as an ordinary open line at its next run
   and never declines it again. Deleting a line there, or leaving it, lets the decline stand.
6. Nothing else. Never edit a marker, reword a line, reorder lines, move a line to another
   section, or add a line: sift owns the file, and a changed marker makes sift read the line
   as rejected.

## Reviewing the candidates

When asked to review or work through the file:

0. Check `<state_dir>/digest.md` (`~/.local/state/sift/digest.md` by default): if it is missing,
   older than 24 hours, or contains a `## Warnings` section, warn the user before proceeding
   (scheduled runners report that a job started, not that it succeeded).
1. Resolve `<state_dir>` (default `~/.local/state/sift`) and `candidates_file` (default
   `skill-candidates.md`) from `~/.config/sift/config.json`, open
   `<state_dir>/<candidates_file>`, and list the open lines in the current repo's section, in
   `## Seen in several repos` and in `## Solved differently`, or in every section when asked for all.
   Then list the lines under `## Declined by review`, each with its reason and, where you
   think the review was wrong, one sentence on why; the user picks which to tick back.
   First, if any open line in the whole file carries sift's suggestion, show those lines in
   the chat, each with the workflow and the skill sift named, and ask one multi-select
   question: which ones the user disagrees with. Tick each line they did not pick (sift
   then closes it as covered and removes it), and delete the suggestion text from each line
   they picked before reviewing the rest.
2. Find what already exists: the skills in this session's skill list, `~/.claude/skills/`, the
   repo's `.claude/skills/`, its scripts, and its CLAUDE.md.
3. Sort each open line into one group, with one sentence of evidence:
   - **Already covered:** an existing skill, command, or script does this. Name it.
   - **Outdated:** the workflow no longer happens here, for example because the repo, tool,
     or process it depends on changed. Say what changed.
   - **Better as a rule or script:** the steps are fixed and need no judgment, so a line in
     CLAUDE.md or a script does the job with less to maintain than a skill.
   - **Worth a skill:** say in one line what the skill would do and when it would trigger.
4. Ask the user one multi-select question: which lines to build, and which to reject. Mark
   your recommendation for each. Ticking the "already covered" lines needs no question.
   sift removes every ticked line at its next run, so a tick is final.
5. For each line they pick, build it:
   - A workflow under a repo's section becomes a project skill in that repo's
     `.claude/skills/<name>/SKILL.md`, or a script or CLAUDE.md line if that was the group.
   - A workflow seen in several repos goes in the user's global skills directory (e.g.
     `~/.claude/skills/` or their skills repo).
   - A divergence becomes one global skill that uses the best method, or joins
     the skill that already meets that capability. The `build-skill` skill does this: it
     compares the methods from the sessions behind the line, searches for an existing skill,
     and drafts it for review.
   - Then tick its line and append the name.
6. Delete the lines they rejected.
7. Commit any new skills in their repo following its commit conventions (no commit is needed for
   `<state_dir>/skill-candidates.md` itself).

Edit files under `.claude/` with the Write or Edit tool, not through Bash: sandboxes often deny
Bash writes there.
