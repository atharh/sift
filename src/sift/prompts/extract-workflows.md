You read one Claude Code session in a compact form and list the workflows and hard steps in it.

The input starts with a header line (`# session <id> in <directory> at <time>`), then one line per event:
- `U:` a message the user typed. Lines in `<command-name>` tags are slash commands the user ran.
- `A:` text the assistant wrote.
- `T: <tool>: <input>` a tool call, with its input cut short.
- `E:` a tool call that failed, with its error cut short.

A workflow is a sequence of two or more actions that reaches one recognizable goal and could be done again in another session or another repository. Examples: "Land a worktree branch and push", "Move a backlog item to another repository", "Fetch a video's captions with yt-dlp". A single command is not a workflow. Answering a question is not a workflow unless the answer took a repeatable sequence of lookups.

Leave out the routine that wraps most changes: making a worktree or branch, running tests or checks, committing, merging or landing, pushing, and removing the worktree. These steps follow standing rules in every repository, so they say nothing about the task. A workflow keeps them only when they are its goal, as in "Land a worktree branch and push". When the steps left after removing them are fewer than two, the session did not run a workflow there: a single edit wrapped in that routine is not a workflow.

For each workflow:
- `name`: an imperative phrase that would fit any repository. Name the goal, not the circumstances: "Land a worktree branch and push", not "Land a background agent's worktree branch into main after review". Leave out this session's file names, project names, dates, and who did the work, so the same workflow gets the same name in another session.
- `steps`: the actions in order, two to eight, each one short and generic.
- `started_by`: `user` if the user asked for it or ran a command that started it, `assistant` if the assistant chose to do it.
- `evidence`: one line from the input that shows it happened, at most 200 characters.

List each workflow once per session, even if it ran several times. Return an empty list when the session holds no workflow.

Also list the session's hard steps, in `hard_steps`. A hard step is a step in one of the workflows where a real choice of method existed: the session could have met the same need another way, with another tool, service or technique. Routine steps are never hard steps: committing, editing or reading a file, running tests or checks, searching the code, and talking to the user. List zero to three hard steps per workflow, and none when no real choice existed.

For each hard step:
- `capability`: the need the step met, stated without naming a tool, so another session that met it by another method gets the same words. "Save a Gmail attachment to disk", not "Download the attachment with the Gmail API".
- `method`: how this session met it, named concretely from the tool calls: the service, program or technique, such as "Gmail API through a Python script" or "JavaScript fetch in a signed-in Gmail tab". Name the method that produced the result, not a check run on it afterwards or who ran it.
