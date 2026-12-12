You sort a list of known workflows that a person runs with Claude Code into buckets, so that possible duplicates can be compared side by side later. Sort these workflows into buckets.

The input is JSON with one list, `known`: workflows, each with an `id`, a `name` and its `steps`.

Return `buckets`: each bucket has a short `name` and the `ids` in it. A bucket holds one narrow task, such as "remove stale git worktrees" or "send a message to another agent session", never a broad area such as "git" or "backlog". Put two workflows in the same bucket when one could be a differently worded or narrower version of the other. Put every `id` in exactly one bucket, exactly as given. A workflow with no likely duplicate gets a bucket of its own. Keep each bucket under 25 workflows.
