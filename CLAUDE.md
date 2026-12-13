# firstpass — working rules

- Read-only on the target repo: only GET requests to GitHub, never write to pymupdf/PyMuPDF.
- The GitHub App (`firstpass/app/`) is the only code that writes to GitHub: one issue comment per issue, only on repos in `ALLOWED_REPOS` set to `suggest` mode (the owner's sandbox). pymupdf/PyMuPDF is blocked in code. Never apply labels, close, lock, assign or edit.
- Never commit `data/`, `.env`, or raw issue text. Never print secrets.
- After each task, update `docs/PROJECT_LOG.md` (step log, decisions, open questions) before committing.
- Commit messages: short, descriptive summary of the change. **Never mention prompt numbers** (no "Prompt 5: ...").
- The owner is the only author: no `Co-Authored-By` lines, no "Generated with Claude" lines in commits or PRs.
- Push only after the owner confirms.
- Backtests may only use data from before each issue's creation.
- LLM spend goes through `firstpass/llm.py` (hard budget, cache, `llm_calls` log); total project budget is $5.
