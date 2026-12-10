import logging
import os

import aiohttp
import discord
from discord.ext import commands
from pymongo import AsyncMongoClient
from pymongo.errors import DuplicateKeyError, PyMongoError
from pymongo.server_api import ServerApi

from catalog import (
    LocalCatalog, MetadataError, SELECTOR, TMDBCatalog, card, exact_matches,
    identity, normalize, numeric_rating, parse_title, year,
)

from discovery import search_titles, show_title
from messages import InputError, MESSAGE_LIMIT, send_chunks
from movie_events import MovieNightScheduleButton
from movie_night import MovieNightButton, MovieNightCloseButton, MovieNightSetupButton, movie_night
from recommendations import groupwatch, pick, preferences, recommend, start_here
from tracking import history, watchlist

LOGGER = logging.getLogger(__name__)


def capitalize_movie_name(movie_name):
    excluded = {"the", "to", "a", "of", "in", "and"}
    # Preserve the existing spelling convention used for database lookups.
    return " ".join(
        word.lower() if word.lower() in excluded else word.capitalize()
        for word in movie_name.split()
    )


class MovieBot(commands.Bot):
    def __init__(self, mongo_client, movies, tmdb_api_key, local_catalog=None, personal=None, nights=None):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.mongo_client = mongo_client
        self.movies = movies
        self.personal = personal
        self.nights = nights
        self.tmdb_api_key = tmdb_api_key
        self.session = None
        self.local_catalog = local_catalog or LocalCatalog()
        for command in (
            add_movie, random_movie, list_movies, watchlist, history,
            preferences, recommend, groupwatch, pick, start_here, search_titles, show_title, movie_night,
        ):
            self.add_command(command.copy())

    async def setup_hook(self):
        self.add_dynamic_items(
            MovieNightButton, MovieNightCloseButton, MovieNightSetupButton, MovieNightScheduleButton,
        )
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))

    async def close(self):
        try:
            await super().close()
        finally:
            try:
                if self.session is not None:
                    await self.session.close()
            finally:
                await self.mongo_client.close()

    async def on_ready(self):
        LOGGER.info("Logged in as %s", self.user)

    async def on_command_error(self, ctx, error):
        if isinstance(error, commands.PrivateMessageOnly):
            await ctx.send("Send me a direct message to use that personal command.")
        elif isinstance(error, commands.NoPrivateMessage):
            await ctx.send("Use that command in a server channel.")
        elif isinstance(error, commands.CommandNotFound):
            await ctx.send("I don't recognize that command. Try !help or !start.")
        elif isinstance(error, commands.UserInputError):
            await ctx.send(f"Check the command arguments with !help {ctx.command.qualified_name}.")
        elif isinstance(getattr(error, "original", None), InputError):
            await send_chunks(ctx, str(error.original))
        elif isinstance(getattr(error, "original", None), PyMongoError):
            LOGGER.warning("Movie database operation failed: %s", type(error.original).__name__)
            await ctx.send("The movie database is unavailable. Please try again later.")
        else:
            await super().on_command_error(ctx, error)

async def resolve_metadata(bot, query):
    tmdb = TMDBCatalog(bot.session, bot.tmdb_api_key) if bot.tmdb_api_key else None
    providers = {"tmdb": tmdb, "local": bot.local_catalog}
    if SELECTOR.fullmatch(query):
        provider = providers[query.split(":")[0]]
        if provider is None:
            raise InputError("That metadata source is disabled.")
        record = await provider.details(query)
        if record is None:
            raise InputError(f"No title found for {query}.")
        return record

    if query.casefold().startswith(("tmdb:", "local:")):
        raise InputError("Use a catalog ID like tmdb:movie:123 or local:tv:1.")

    title, release_year, kind = parse_title(query)
    candidates = {}
    complete = True
    for provider in (bot.local_catalog, tmdb):
        if provider is None:
            continue
        records, finished = await provider.search(title, release_year, kind)
        complete = complete and finished
        for record in records:
            candidates.setdefault(identity(record), (record, provider))
    matches = exact_matches((row for row, _ in candidates.values()), title, release_year, kind)
    if len(matches) == 1 and complete:
        key = identity(matches[0])
        record = await candidates[key][1].details(key)
        if record is None:
            raise MetadataError
        return record
    if candidates or not complete:
        choices = matches or [row for row, _ in candidates.values()]
        listing = "\n".join(f"- {card(row)} · {identity(row)}" for row in choices[:8])
        raise InputError(f"Please choose a catalog ID or narrow the title with (year) [movie/tv].\n{listing}".strip())
    if release_year or kind:
        raise InputError("No verified match. Check the title, year or media type.")
    return {"name": capitalize_movie_name(title), "media_type": "movie"}


async def save_title(collection, record):
    key = identity(record)
    name = record.get("name") or capitalize_movie_name(record["title"])
    legacy_names = {name, *(capitalize_movie_name(alias) for alias in record.get("aliases", []))}
    legacy_conditions = [{"catalog_id": None, "name": {"$in": sorted(legacy_names)}, "tmdb_id": None}]
    if key.startswith("tmdb:movie:"):
        legacy_conditions.append({"catalog_id": None, "tmdb_id": record["tmdb_id"]})
    if SELECTOR.fullmatch(key):
        legacy_conditions.append({"catalog_id": {"$in": [
            f"name:{normalize(label)}" for label in sorted(legacy_names)
        ]}})
    else:
        legacy_conditions.append({"name": name})
    if await collection.find_one({"$or": legacy_conditions}):
        return False
    entry = {**record, "_id": key, "catalog_id": key, "name": name}
    try:
        result = await collection.update_one({"_id": key}, {"$setOnInsert": entry}, upsert=True)
    except DuplicateKeyError:
        if await collection.find_one({"_id": key}):
            return False
        raise
    return result.upserted_id is not None


@commands.command(name="addmovie")
async def add_movie(ctx, *, movie_name: str):
    """Add a movie or TV series by title, title (year) [type], or catalog ID. Separate titles with *."""
    queries = {normalize(query): " ".join(query.split()) for query in movie_name.split("*") if query.strip()}
    if not queries or len(queries) > 10 or any(len(query) > 200 for query in queries.values()):
        await ctx.send("Provide 1–10 titles separated by *, with up to 200 characters per title.")
        return

    added = []
    for query in queries.values():
        try:
            record = await resolve_metadata(ctx.bot, query)
        except MetadataError:
            await ctx.send(f"Could not look up '{query}' on the metadata source. Please try again later.")
            continue
        except InputError as error:
            await send_chunks(ctx, str(error))
            continue
        label = card(record)
        if await save_title(ctx.bot.movies, record):
            added.append(label)
        else:
            await ctx.send(f"'{label}' is already in the list or matches an unresolved legacy entry.")

    if added:
        await send_chunks(ctx, f"✅ Added: {', '.join(added)}")


@commands.command(name="randommovie")
async def random_movie(ctx):
    """Pick a random movie from the list."""
    async with await ctx.bot.movies.aggregate([{"$sample": {"size": 1}}]) as cursor:
        movie = await anext(cursor, None)
    if movie is None:
        await ctx.send("The list is empty!")
        return

    rating = numeric_rating(movie.get("rating"))
    await send_chunks(
        ctx, f"🎬 **Random Pick:** {movie.get('title') or movie.get('name', 'Unknown')}\n"
        f"🗓️ Year: {year(movie.get('release_year')) or 'N/A'}\n"
        f"⭐ Rating: {rating if rating is not None else 'N/A'}"
    )

@commands.command(name="listmovies")
async def list_movies(ctx):
    """List saved movies alphabetically."""
    output = "**Current Movie List:**\n"
    async with ctx.bot.movies.find().sort("name", 1) as cursor:
        async for movie in cursor:
            label = movie.get("title") or movie.get("name") or "Unknown"
            key = identity(movie)
            if SELECTOR.fullmatch(key):
                line = f"- {card(movie)} · {key}\n"
            else:
                line = f"- {label} ({movie.get('release_year') or 'N/A'})\n"
            if len(output) + len(line) > MESSAGE_LIMIT:
                if output:
                    await ctx.send(output)
                output = ""
            if len(line) > MESSAGE_LIMIT:
                await send_chunks(ctx, line)
            else:
                output += line
    if output:
        await ctx.send(output)

def main():
    from config import COLLECTION_NAME, DATABASE_NAME, DISCORD_BOT_TOKEN, MONGODB_URI, TMDB_API_KEY

    logging.basicConfig(level=logging.INFO)
    local_catalog = LocalCatalog(os.environ.get("MOVIEBOT_CATALOG"))
    client = AsyncMongoClient(
        MONGODB_URI, server_api=ServerApi("1"), serverSelectionTimeoutMS=5000
    )
    # Earlier releases used client[database][collection].movies.
    movies = client[DATABASE_NAME][f"{COLLECTION_NAME}.movies"]
    personal = client[DATABASE_NAME][f"{COLLECTION_NAME}.personal"]
    nights = client[DATABASE_NAME][f"{COLLECTION_NAME}.nights"]
    MovieBot(client, movies, TMDB_API_KEY, local_catalog, personal, nights).run(DISCORD_BOT_TOKEN)


if __name__ == "__main__":
    main()
