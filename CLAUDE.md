# firstpass — working rules

- Read-only on the target repo: only GET requests to GitHub, never write to pymupdf/PyMuPDF.
- Never commit `data/`, `.env`, or raw issue text. Never print secrets.
- After each task, update `docs/PROJECT_LOG.md` (step log, decisions, open questions) before committing.
- Commit messages: short, descriptive summary of the change. **Never mention prompt numbers** (no "Prompt 5: ...").
- The owner is the only author: no `Co-Authored-By` lines, no "Generated with Claude" lines in commits or PRs.
- Push only after the owner confirms.
- Backtests may only use data from before each issue's creation.
- LLM spend goes through `firstpass/llm.py` (hard budget, cache, `llm_calls` log); total project budget is $5.
