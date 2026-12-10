# MovieBot

MovieBot manages a shared movie and TV catalog in Discord, with personal watchlists, viewing history, and recommendations. It uses Discord.py and async PyMongo. TMDB and a local JSON catalog are optional metadata sources.

## Try the release candidate offline

Use Python 3.12. The demo and default tests need no Discord, MongoDB, or TMDB credentials.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check
python -m unittest discover -v
python demo.py
```

The demo ranks fictional titles from [the synthetic catalog](fixtures/cinematica.json). It shows a director and decade filter, discovery beyond familiar genres, and a group pick that satisfies both ballots. To also verify real persistence, install MongoDB Community Server and pass the path to its executable. The integration test starts and stops an isolated instance on loopback with a temporary data directory. MongoDB 8.0.18 was used for release testing.

```sh
MOVIEBOT_TEST_MONGOD=/absolute/path/to/mongod python -m unittest discover -v
```

## Install the Discord bot

1. Create a bot in the [Discord Developer Portal](https://discord.com/developers/applications). Enable **Message Content Intent** and invite the bot to a private test server with permission to view channels and send messages.
2. Start or provision MongoDB with a dedicated database user for MovieBot. Give it read/write access to the configured database. For an isolated test, use a fresh database.
3. Copy the example below and set `DISCORD_BOT_TOKEN` and `MONGODB_URI` through environment variables or your host's secret settings. Set `DATABASE_NAME` and `COLLECTION_NAME` to override the defaults `moviebot` and `watchlist`.
4. Enable metadata by setting `MOVIEBOT_CATALOG=fixtures/cinematica.json` for the synthetic catalog, or `TMDB_API_KEY` for TMDB movie and series metadata. An existing `config.py` with the same settings still works.

```sh
cp config.example.py config.py
MOVIEBOT_CATALOG=fixtures/cinematica.json python bot.py
```

The configured database uses `<COLLECTION_NAME>.movies` for the shared catalog and `<COLLECTION_NAME>.personal` for Discord user IDs, title snapshots, preferences, viewing dates, and user-supplied viewing ratings. Servers served by the same instance share the catalog. Restrict access to the bot's channels accordingly. Personal commands run in DMs and use the caller's Discord ID. Group preference ballots use the values supplied in the command. Movie-night votes use the channel's `<COLLECTION_NAME>.nights` record.

For TMDB, get a v3 key from [TMDB settings](https://www.themoviedb.org/settings/api) and follow TMDB's [API terms and attribution guidance](https://developer.themoviedb.org/docs/faq). This product uses the TMDB API but is not endorsed or certified by TMDB. Metadata covers titles, years, genres, directors where provided, original language, runtime, and ratings. MovieBot makes no claims about streaming availability. To see the real lookup end to end, set a key and test `!addmovie Alien (1979) [movie]` in a private test channel. The local fixture schema uses source IDs such as `local:tv:1`. Keep those IDs stable when editing metadata.

## Commands

| Command | Behavior |
| --- | --- |
| `!start` or `!help` | Show onboarding or command help |
| `!addmovie Signal at Dawn` | Show candidate IDs when a title is ambiguous |
| `!addmovie Signal at Dawn (1994) [movie]` | Resolve an exact title or alias with optional year and type |
| `!addmovie local:movie:1 * local:tv:1` | Save up to 10 movies or series using title queries or source IDs |
| `!listmovies`, `!randommovie` | Browse or sample the shared collection |
| `!search Signal -- type=tv` | Search saved titles and the local catalog by title or alias. Omit the title to browse, and use `page=2` after `--` for the next page |
| `!title local:tv:1` | Show catalog metadata for a matching title or ID |
| `!watchlist add local:movie:1` | Save a title in a DM. Use `list` to browse or `remove` with the same selector |
| `!pick runtime=90` | In a DM, pick an unwatched title from your watchlist. Use **Try another** for a different pick |
| `!history add local:movie:1` | Mark a title watched in a DM. Repeating it updates the latest watch date. Use `list` or `remove` to manage history |
| `!history rate 5 local:movie:1` | Privately rate a watched title from 1 to 5. Use `!history unrate local:movie:1` to clear it |
| `!preferences genre=drama director="Sam Ito" language=en era=1990s` | Replace your saved taste preferences in a DM. Call without arguments to view or use `clear` to reset |
| `!recommend type=movie runtime=110 limit=3 diversity=on discovery=on` | Rank unwatched titles in a DM with reasons |
| `!groupwatch genre=drama \| genre=comedy -- runtime=110` | Rank picks for two to eight volunteered ballots with optional shared filters |

Quotes preserve spaces in option values. Recommendation filters are `genre`, `director`, `era` (decade), `language` (original language code with TMDB), `type` (`movie` or `tv`), and `runtime` (maximum minutes, per episode for TV). A title with missing metadata is excluded when that field is filtered. Personal recommendations exclude recorded watches, favor saved preferences and titles on the personal watchlist, and use catalog ratings to break score ties. Viewing ratings gently move titles with similar genres or directors up or down. A rating of 3 is neutral. Use `feedback=off` in `!recommend` to ignore this signal for one request. Group recommendations use only the submitted ballots. Diversity reduces repeated genres across the returned picks. Discovery favors genres outside the genres seen in viewing history or explicitly preferred when history is empty. Group ranking combines average and lowest ballot fit and shows how many ballots each pick matched.

With no metadata match, a plain `!addmovie` title is saved as a name-only movie. Incomplete or ambiguous matches prompt for a choice. To resolve a title when a metadata provider is unavailable, use an ID from an enabled source. Names alone cannot safely resolve old entries with conflicting metadata.

## Movie-night voting

Run `!movienight` in a server channel to post a reusable **Plan a movie night** button. The button opens a private planner for the host.

1. Pick the group's preferred genres, an optional runtime cap, and two to five choices. The planner defaults to three picks and any runtime.
2. Select **Post voting poll** to vote right away, or **Open nominations** to reserve one or two slots for members to suggest saved titles. The host or a moderator can start voting once there are at least two choices.
3. Members click **Vote**. Clicking again changes their vote. The host or someone with **Manage Messages** clicks **Close voting** to announce the winner, a tie, or a no-vote result.

There is one active poll per channel, and voting stays open until closed. Use `!movienight status` to show the active poll or latest result. The channel setup button can be pinned and reused after bot restarts. If a private planner expires, open it again from the setup button.

The command shortcuts remain available for explicit title picks or more filters.

```text
!movienight open local:movie:1 | local:tv:1 | local:movie:3
!movienight suggest genre=drama | genre=comedy -- runtime=110 limit=3
!movienight vote 2
!movienight close
```

Polls and active votes survive a restart. MovieBot stores the host ID, shortlist, and one choice per voter while voting is open. Closing saves aggregate totals and removes the voter IDs and choices. Opening another poll replaces the previous result in MongoDB.

### Schedule the winning title

After a clear winner, the host or someone with **Manage Messages** can click **Schedule Discord event** on the result. Enter the start time with a UTC offset (for example, `2027-01-16 19:30 -05:00`), the duration in minutes, and the venue or meeting location.

MovieBot creates a Discord Scheduled Event named after the winning title and posts its link in the poll channel. Members open the event and select **Interested** to opt in through Discord. The bot needs the server's **Create Events** permission. Ties and polls with no votes need a decided winner before scheduling through MovieBot.

Use `!movienight status` to find the event link after scheduling. If Discord reports an uncertain result, MovieBot checks the server's Events list before it will confirm a repeat request.

### Vote on a time

Select **Vote on showtimes** on the title result to propose two or three dates and times. Enter the venue and duration once. Members click every time that works for them and can click again to withdraw availability. The host or a moderator closes the showtime vote and confirms a leading slot to create the Discord event. The host can choose among tied slots or reset showtimes before the event is created. Discord displays times in each member's timezone.

### After the credits and TV nights

After a newly scheduled event ends, MovieBot posts **Mark watched** in the poll channel. It logs the title to your private viewing history and offers optional rating buttons in a DM. A participant's vote or RSVP alone leaves their history untouched. If the event is still active when its scheduled end passes, MovieBot checks again later.

For TV nights, enter an episode code such as `S02E03` when scheduling or proposing showtimes. MovieBot logs episodes individually. The after-credits post offers **Plan S02E04** to the host or a moderator. Enter a new date and venue, and adjust the episode code if the season changes. Each subsequent episode has its own Discord event and opt-in link.

In your watchlist DM, **Pick up to 90 minutes** shuffles unwatched titles with a known runtime. Use `!pick runtime=120` for a different cap. TV entries use per-episode runtime.

## Existing data, duplicate review, and recovery

New catalog writes use MongoDB's unique `_id` with a source, media type, and provider ID, or a normalized key for name-only entries. This keeps repeated and concurrent adds of the same identity in one document. Remakes and TV series can have the same display name. Existing entries remain readable with their original IDs. A recognized unresolved name-only entry blocks a matching verified addition until reviewed. Source IDs belong to their own provider, so a title represented independently in both a custom catalog and TMDB may require reconciliation.

Before replacing an earlier deployment, stop its writers, back up the bot collections to a trusted local destination with MongoDB Database Tools, and test restoring to a separate database. With a read-only account, use the audit below. Its proposed retained IDs prefer a canonical `_id`, then metadata completeness, with the ID breaking ties. Review every conflict and preserve missing or differing fields before approval. Keep the report local if it contains private catalog details.

```sh
python catalog_audit.py --database moviebot --collection watchlist
```

For example, with writes paused, these commands create a compressed backup of the bot database and restore the bot collections into a fresh database for rehearsal. Configure MongoDB Database Tools authentication through a protected local tools config file. The restore command assumes the example database and collection names.

```sh
mongodump --config /path/to/tools-config.yml --db moviebot --archive=moviebot-backup.gz --gzip
mongorestore --config /path/to/tools-config.yml --archive=moviebot-backup.gz --gzip \
  --nsInclude='moviebot.watchlist.*' --nsFrom='moviebot.watchlist.*' --nsTo='moviebot_rehearsal.watchlist.*'
```

Verify counts, audit findings, catalog reads, and DM state in the restored database before any cutover. For rollback, pause writes, keep the affected database for review, restore the last verified snapshot to a fresh database, then switch `DATABASE_NAME` after checking it. Restore from the latest adequate backup to limit the loss of writes since the snapshot. Existing duplicates and any production cleanup or index cutover are tracked in [issue #2](https://github.com/kylemdonovan/moviebot/issues/2).

The bot can run on an existing always-on machine and needs no inbound HTTP port. Use local tests for release verification. The repository's GitHub Actions workflow remains manual.
