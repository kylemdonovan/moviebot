# PANTHEON Ledger

## 2026-12-10 · Repository and baseline

- Verified [kylemdonovan/moviebot](https://github.com/kylemdonovan/moviebot). Main was `a3fef78`. Started `codex/cinematica` from `7a89e2b`, the head of [draft PR #1](https://github.com/kylemdonovan/moviebot/pull/1), to recover the async MongoDB client, command regressions, dependency pins and manual-only workflow.
- No additional remote branch, tags or stashes were present in the fresh clone. PR #1 records 10 Python 3.12 tests, compile and whitespace checks, a clean pip-audit at the time, and a hosted pass on an earlier revision. Those hosted and security results are historical. The updated PR head had no hosted run according to its description.
- Reproduced the 10 baseline tests with Python 3.12.14 and a clean virtual environment installed from `requirements.txt`. The suite mocks Discord, TMDB and MongoDB.
- The maintained bot offers bulk add, shared list and random selection. Add accepted TMDB's first search result and keyed writes by display name. It had no personal tracking or preference ranking. Older records may contain only a name.
- [Issue #2](https://github.com/kylemdonovan/moviebot/issues/2) tracks existing duplicate cleanup and owner approval. Use immutable identities for new records while preserving the existing collection and legacy documents.

## 2026-12-10 · Cinematica release candidate

- Added typed catalog IDs, exact title/alias, year and media-type matching, explicit ambiguity choices, async TMDB details, and a local JSON adapter. Reused the shared collection, kept name-only entries readable, and made new upserts atomic per identity through MongoDB's built-in unique `_id`.
- Added DM watchlist, latest-watch history, and stored taste preferences in a companion collection. Added explainable ranking, all five metadata filters, diversity, discovery, and opt-in group ballots processed in memory.
- Added a read-only duplicate and malformed-row audit, retained-ID suggestions for review, fixture-based ranking evaluations, an offline demo, and backup and restore instructions. Existing duplicates remain pending owner review under issue #2. Distinct provider IDs can still represent the same work.
- Verified Python 3.12.14, pinned install, 25 local tests including MongoDB Community Server 8.0.18 on loopback, offline demo, compile, and Git whitespace checks. The Mongo test verifies simultaneous adds, personal state isolation, and recovery through a database restart.
- The release was qualified using synthetic catalog data and mocked Discord and TMDB boundaries. Live Discord and TMDB smoke tests require a test server and credentials. No production database access or hosted workflow dispatch took place.

## 2026-12-10 · Draft follow-up

- Added `!search` with title and alias matching, shared metadata filters, and pagination. Added `!title` for runtime, language, credits, and catalog rating details.
- Added optional 1–5 ratings on existing private viewing-history entries. Private recommendations use genre and director feedback as a bounded score adjustment and explain its effect. Each request can disable that signal with `feedback=off`.
- Verified 30 local tests, including rating persistence through a MongoDB Community Server 8.0.18 restart, owner isolation, clearing ratings, and synthetic ranking evaluations. The offline demo, compile, and Git whitespace checks passed.

## 2026-12-10 · Movie-night voting

- Added channel polls from an explicit catalog shortlist or existing group recommendations. Registered persistent Discord buttons, a command fallback, and host or moderator close.
- Added one MongoDB record per channel. Vote changes replace the member's previous choice. Closing atomically tallies the votes and removes member choices. Poll tokens reject stale buttons after a new poll starts.
- Qualified 32 local tests with temporary MongoDB Community 8.0.18, including concurrent votes and closing, restart recovery, stale buttons, ties and no-vote results. Live Discord button delivery still requires a private test server.

## 2026-12-10 · Movie-night button planner

- Made `!movienight` post a reusable setup button. The private planner accepts catalog genres, a runtime cap and shortlist size through dropdowns, then posts the poll in the same channel.
- Added a persistent **Close voting** button with the same host and moderator permissions as the command. Preserved typed shortcuts for manual choices and advanced filters.
- Passed 33 local tests, exercising setup, dropdown selection, poll posting, close authorization, and restart recovery against temporary MongoDB. Live Discord rendering and delivery still need a private test server.

## 2026-12-10 · Discord events from movie-night winners

- Added a scheduling button to decisive poll results. Authorized hosts and moderators enter a start time with UTC offset, duration, and meeting location. MovieBot uses the winning title for a server-only Discord Scheduled Event and posts the opt-in link.
- Stored the Discord event ID with the completed poll. Repeat submissions reuse the event, and an uncertain Discord response can be reconciled from the server's event list.
- Passed 36 local tests including MongoDB persistence, event name and timing, authorization, repeat submissions, and reconciliation. Discord event creation used a mocked API. Live creation and RSVP still require a private Discord test server and Create Events permission.

## 2026-12-10 · Movie-night lifecycle and watchlist picks

- Added member nominations with atomic capacity and duplicate checks, followed by host or moderator voting controls.
- Added persistent showtime availability polls for two or three dates. Members choose every slot they can attend. Hosts confirm a leading slot before event creation.
- Added durable after-credits jobs, click-to-log viewing history, optional private ratings, and per-episode history. The next-episode button preloads the following episode code, which the host can edit at season changes.
- Added private watchlist shuffle with a runtime cap and nonrepeating **Try another** picks.
- Verified 38 local tests, including the closed-title-to-scheduled-event flow, follow-up and DM callbacks, episode rescheduling, and shortlist and watchlist behavior against MongoDB Community 8.0.18. Discord interactions and event API calls used local stand-ins.
