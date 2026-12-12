# sift

sift archives coding-agent session transcripts and runs pluggable consumers to surface skill candidates, divergences, corrections, and skill drift.

## Language

**Workflow**:
A sequence of two or more actions in one session that reaches one recognizable goal, named so it fits any repo.
_Avoid_: task, procedure

**Known workflow**:
A workflow on sift's running list, which every newly extracted workflow is matched against.

**Skill candidate**:
A line in `<state_dir>/skill-candidates.md` proposing that a workflow or divergence become a skill or join one.
_Avoid_: suggestion, proposal

**Hard step**:
A step in a workflow where a real choice of method existed. Routine steps (commit, edit, test) are not hard steps.

**Capability**:
A need a hard step meets, stated without naming a tool, such as "save a Gmail attachment to disk".
_Avoid_: task, problem, need

**Method**:
How one session met a capability, such as "JavaScript fetch in a Gmail tab".
_Avoid_: approach, technique, variant

**Divergence**:
A capability met by two or more methods in two or more repos, counting only methods used within a set number of days before the capability's newest use.
_Avoid_: variant, inconsistency, duplicate
