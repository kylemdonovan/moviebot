import asyncio
import logging

import aiohttp
import discord
from discord.ext import commands
from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from pymongo.server_api import ServerApi

LOGGER = logging.getLogger(__name__)
TMDB_SEARCH_URL = "https://api.themoviedb.org/3/search/movie"
MESSAGE_LIMIT = 2000


def capitalize_movie_name(movie_name):
    excluded = {"the", "to", "a", "of", "in", "and"}
    # Preserve the existing spelling convention used for database lookups.
    return " ".join(
        word.lower() if word.lower() in excluded else word.capitalize()
        for word in movie_name.split()
    )


class MovieBot(commands.Bot):
    def __init__(self, mongo_client, movies, tmdb_api_key):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.mongo_client = mongo_client
        self.movies = movies
        self.tmdb_api_key = tmdb_api_key
        self.session = None
        for command in (add_movie, random_movie, list_movies):
            self.add_command(command.copy())

    async def setup_hook(self):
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
        if isinstance(error, commands.MissingRequiredArgument) and ctx.command.name == "addmovie":
            await ctx.send("Usage: !addmovie <title> or !addmovie <title> * <title>")
        elif isinstance(getattr(error, "original", None), PyMongoError):
            LOGGER.warning("Movie database operation failed: %s", type(error.original).__name__)
            await ctx.send("The movie database is unavailable. Please try again later.")
        else:
            await super().on_command_error(ctx, error)

@commands.command(name="addmovie")
async def add_movie(ctx, *, movie_name: str):
    """Add one movie or multiple titles separated by *."""
    names = dict.fromkeys(capitalize_movie_name(name) for name in movie_name.split("*"))
    names.pop("", None)
    if not names or any(len(name) > 200 for name in names):
        await ctx.send("Provide at least one title, with up to 200 characters per title.")
        return

    added = []
    for name in names:
        if await ctx.bot.movies.find_one({"name": name}):
            await ctx.send(f"⚠️ '{name}' is already in the list.")
            continue

        try:
            async with ctx.bot.session.get(
                TMDB_SEARCH_URL, params={"api_key": ctx.bot.tmdb_api_key, "query": name}
            ) as response:
                response.raise_for_status()
                results = (await response.json())["results"]
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
            await ctx.send(f"Could not look up '{name}' on TMDB. Please try again later.")
            continue

        movie = {"name": name}
        if results:
            match = results[0]
            movie.update(
                title=match["title"],
                release_year=(match.get("release_date") or "????")[:4],
                rating=match.get("vote_average", 0),
                tmdb_id=match["id"],
            )
        result = await ctx.bot.movies.update_one(
            {"name": name}, {"$setOnInsert": movie}, upsert=True
        )
        if result.upserted_id is None:
            await ctx.send(f"⚠️ '{name}' is already in the list.")
        else:
            added.append(name)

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

    await ctx.send(
        f"🎬 **Random Pick:** {movie.get('title') or movie.get('name', 'Unknown')}\n"
        f"🗓️ Year: {movie.get('release_year', 'N/A')}\n"
        f"⭐ Rating: {movie.get('rating', 'N/A')}"
    )

@commands.command(name="listmovies")
async def list_movies(ctx):
    """List saved movies alphabetically."""
    output = "**Current Movie List:**\n"
    async with ctx.bot.movies.find().sort("name", 1) as cursor:
        async for movie in cursor:
            line = f"- {movie['name']} ({movie.get('release_year', 'N/A')})\n"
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

async def send_chunks(ctx, message):
    for start in range(0, len(message), MESSAGE_LIMIT):
        await ctx.send(message[start:start + MESSAGE_LIMIT])


def main():
    from config import COLLECTION_NAME, DATABASE_NAME, DISCORD_BOT_TOKEN, MONGODB_URI, TMDB_API_KEY

    logging.basicConfig(level=logging.INFO)
    client = AsyncMongoClient(
        MONGODB_URI, server_api=ServerApi("1"), serverSelectionTimeoutMS=5000
    )
    # Earlier releases used client[database][collection].movies.
    movies = client[DATABASE_NAME][f"{COLLECTION_NAME}.movies"]
    MovieBot(client, movies, TMDB_API_KEY).run(DISCORD_BOT_TOKEN)


if __name__ == "__main__":
    main()
