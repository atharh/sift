# sift

`README.md` explains what sift does, its architecture, and how a run works. `GLOSSARY.md` defines domain terms.

- Manage the project with `uv`. Add dependencies with `uv add` (or `uv add --dev`), never `pip`.
- Before committing, run all four checks and make them pass:
  `uv run ruff format --check . && uv run ruff check . && uv run mypy src tests && uv run pytest`
- Every module has tests. Tests never call real LLM CLIs or APIs: replace `llm.run` with a stand-in, or mock subprocess/HTTP calls as the existing tests do.
- Prompts live in `src/sift/prompts/` and ship with the package.
