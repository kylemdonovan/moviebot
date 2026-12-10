# PANTHEON Ledger

## 2026-12-10 · Repository and baseline

- Verified [kylemdonovan/moviebot](https://github.com/kylemdonovan/moviebot). Main was `a3fef78`. Started `codex/cinematica` from `7a89e2b`, the head of [draft PR #1](https://github.com/kylemdonovan/moviebot/pull/1), to recover the async MongoDB client, command regressions, dependency pins and manual-only workflow.
- No additional remote branch, tags or stashes were present in the fresh clone. PR #1 records 10 Python 3.12 tests, compile and whitespace checks, a clean pip-audit at the time, and a hosted pass on an earlier revision. Those hosted and security results are historical. The updated PR head had no hosted run according to its description.
- Reproduced the 10 baseline tests with Python 3.12.14 and a clean virtual environment installed from `requirements.txt`. The suite mocks Discord, TMDB and MongoDB.
- The maintained bot offers bulk add, shared list and random selection. Add accepted TMDB's first search result and keyed writes by display name. It had no personal tracking or preference ranking. Older records may contain only a name.
- [Issue #2](https://github.com/kylemdonovan/moviebot/issues/2) tracks existing duplicate cleanup and owner approval. Use immutable identities for new records while preserving the existing collection and legacy documents.
