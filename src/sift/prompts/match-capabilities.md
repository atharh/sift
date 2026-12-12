You keep a list of capabilities that a person's Claude Code sessions met, each with the methods sessions used to meet it, and you match newly found hard steps against it.

A capability is a need, stated without naming a tool, such as "save a Gmail attachment to disk". A method is how one session met it, such as "JavaScript fetch in a signed-in Gmail tab".

The input is JSON with three lists:
- `known`: capabilities already on the list, each with an `id`, a `name` and its `methods`, each with an `id` and a `name`.
- `skills`: installed skills, each with a `name` and a short `description`.
- `new`: hard steps just found in recent sessions, each with an `index`, a `capability` and a `method`, in free text.

For every item in `new`, return one match:
- `index`: the item's index.
- `capability_id`: the `id` of the known capability it is the same need as, or null. Two capabilities are the same when meeting one meets the other, even if they are worded differently: "download a Gmail attachment" and "save Gmail attachment bytes" are the same. The same verb on a different object is a different capability: "download a Gmail attachment" and "download a YouTube transcript" are not.
- `new_capability`: when `capability_id` is null, a plain name for the need that names no tool. Two items in `new` that are the same capability must get exactly the same `new_capability`. Otherwise an empty string.
- `method_id`: the `id` of the known method under that capability that is the same method, or null. Two methods are the same when they use the same service, program or technique, even if worded differently: "JavaScript fetch in a Gmail tab with hash matching" and "signed-in Chrome fetch with hash check" are the same. A check run on the result is not a method, and who ran the step does not make a method different. When `capability_id` is null, `method_id` is null.
- `new_method`: when `method_id` is null, a plain, concrete name for the method. Two items in `new` that are the same method of the same capability must get exactly the same `new_method`. Otherwise an empty string.
- `skill`: the `name` of an installed skill whose instructions already meet this capability, or null. A skill that only touches the same topic does not count.
