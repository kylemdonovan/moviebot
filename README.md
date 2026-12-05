# Moviebot

Moviebot keeps a shared Discord watchlist in MongoDB and looks up movie
titles, release years, and ratings through TMDB.

| Command | Behavior |
| --- | --- |
| `!addmovie Alien * The Thing` | Add one or more titles, up to 200 characters each |
| `!listmovies` | Show the saved titles in alphabetical order |
| `!randommovie` | Pick a saved movie |
| `!help` | Show command help |

## Install and run

1. Install Python 3.12 and provision a MongoDB database with a dedicated
   user that has read and write access to the watchlist database.
2. In the [Discord Developer Portal](https://discord.com/developers/applications),
   create a bot and enable **Message Content Intent** on the Bot page.
   Install it in your server with permission to view channels and send messages.
3. Get a v3 API key from [TMDB](https://www.themoviedb.org/settings/api).
4. Install the pinned dependencies and copy the example configuration.

   ```sh
   python3.12 -m venv .venv
   . .venv/bin/activate
   python -m pip install -r requirements.txt
   cp config.example.py config.py
   ```

5. Supply `DISCORD_BOT_TOKEN`, `TMDB_API_KEY`, and `MONGODB_URI` through your
   shell environment or host's secret settings. Set `DATABASE_NAME` and
   `COLLECTION_NAME` if you need values other than `moviebot` and `watchlist`.
   Start the bot with `python bot.py`.

An existing `config.py` works with the same settings. The bot accesses
`<COLLECTION_NAME>.movies` inside the configured database, preserving the
collection used by earlier versions. Every server using a bot instance
shares its configured list. Restrict the bot's channel access to the
people who should use that list.

Successful TMDB searches with no matches save the supplied name. Failed
lookups return a retry message and leave the list unchanged for that title.

## Tests and hosting

Run `python -m unittest discover -v` to test the command callbacks without
Discord, TMDB, or MongoDB credentials.

Run one long-lived process on an existing always-on machine for minimal
additional hosting cost. The bot connects outbound to Discord, TMDB,
and MongoDB and needs no inbound HTTP port. A cloud worker or small VM
also works if it supports an always-on process. GitHub Actions is suitable
for testing. A MongoDB Atlas Free cluster is an option for small lists,
subject to its current quotas and database network access settings.
Use a process supervisor to restart the bot after failures and verify
`!addmovie`, `!listmovies`, and `!randommovie` in a private test channel
before wider use.
