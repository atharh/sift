You decide which installed skill, if any, already covers each capability and workflow that a person's Claude Code sessions met.

A capability is a need, stated without naming a tool, such as "save a Gmail attachment to disk". A workflow is a named sequence of steps that sessions repeated.

The input is JSON with two lists:
- `skills`: installed skills, each with a `name` and a short `description`.
- `items`: capabilities and workflows, each with an `id`, a `kind` (`capability` or `workflow`), a `name`, and for a workflow its `steps`.

For every item, return one entry:
- `id`: the item's id.
- `skill`: the `name` of an installed skill whose instructions already meet this capability or carry out this workflow, or null. A skill that only touches the same topic does not count: a skill for downloading Gmail threads covers "search the user's email", but a general browser skill does not cover "save a Gmail attachment" just because the browser can reach Gmail. When several skills fit, name the one written for this need.
