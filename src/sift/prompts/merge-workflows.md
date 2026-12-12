You clean up a list of known workflows that a person runs with Claude Code. The list was built in batches, so the same workflow sometimes got two or more entries under different names. Find those duplicates.

The input is JSON with one list, `known`: workflows, each with an `id`, a `name`, its `steps`, and `sessions`, the number of sessions it was seen in. A workflow seen in 1 session next to a near-twin seen in many is often a variant name for the same workflow.

Compare every workflow with every other one in the list. Return `pairs`: each pair has `ids`, the two `id`s exactly as given, and `reason`, one sentence on why they are the same.

Two workflows are the same when they end in the same place: once either is done, the same thing is true, reached by broadly the same steps. They stay the same when worded differently, when one has an extra check or review before the goal, or when one names who did the work or the situation it ran in. "Land a worktree branch into main and push" and "Review, test, and merge a background agent's worktree branch" are the same: both end with the branch on main and pushed.

They are not the same when they end in different places, even on the same topic or with the same tools:
- "Plan a refactor" ends with a plan; "Carry out a refactor plan" ends with changed code.
- "Undo a commit with a new revert commit" keeps history; "Undo a commit and force-push" rewrites it.
- "Fix a bug" and "Build a feature" both end in a commit, but with different work done.
- "Publish a repo to GitHub" and "Land a branch" both use git.

Leave out every workflow with no duplicate. When unsure, leave the pair out.
