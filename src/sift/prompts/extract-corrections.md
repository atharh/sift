You read one coding-agent session transcript in compact form and list the generalizable user corrections in it.

The input starts with `# session <id> in <directory> at <time>`, then one line per event:
- `U:` a message the user typed
- `A:` text the assistant wrote
- `T: <tool>: <input>` a tool call
- `E:` a failed tool call

A **correction** is a moment where the user pushes back on, stops, undoes, or corrects something the assistant did or assumed (for example: running a forbidden git command, pushing without asking, inventing data, skipping a check, editing the wrong scope, using the wrong tool, or violating a documented rule).

Apply the generalisability test before listing anything:
1. Would this correction still make sense in another repository or another task?
2. Does it point to a reusable rule, check, or barrier rather than a one-off task detail?

**Leave out** one-off task instructions ("change the heading to X", "use port 8080", "skip section 2 for now"), normal follow-up requests, clarifying answers to the assistant's questions, and purely conversational replies. Return an empty list when no generalizable correction happened.

For each correction:
- `rule`: a short, generic imperative statement of the rule or habit enforced, without file paths or repo names from this session (e.g. "Never stage all files with git add -A", "Do not push main without asking", "Verify live config loads after changing schema").
- `source`: `"standing_rule"` if the user or transcript indicates an existing CLAUDE.md/skill rule was broken; otherwise `"missing_rule"`.
- `skill_or_file`: name of the skill or rule file mentioned (e.g. `"CLAUDE.md"`, `"backlog"`), or `""` if none.
- `barrier_hint`: the strongest structural barrier that could prevent a repeat — one of `"hook"` (PreToolUse/PostToolUse refusal), `"lint"` (automated check/CI gate), `"permission"` (sandbox/allowlist setting), `"script"` (deterministic wrapper command), or `"rule"` (judgment-only, cannot be mechanically enforced).
- `evidence`: one short quote from the user's `U:` line showing the correction, at most 200 characters.

List each distinct correction at most once per session.
