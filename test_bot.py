import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from discord.ext import commands
from pymongo.errors import ConnectionFailure

from bot import MovieBot


class MovieBotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = AsyncMock()
        self.movies = MagicMock()
        self.movies.find_one = AsyncMock(return_value=None)
        self.movies.update_one = AsyncMock(return_value=SimpleNamespace(upserted_id=1))
        self.bot = MovieBot(self.client, self.movies, "test-key")
        self.bot.session = MagicMock()
        self.bot.session.close = AsyncMock()
        self.ctx = SimpleNamespace(bot=self.bot, send=AsyncMock())
        self.response = self.bot.session.get.return_value.__aenter__.return_value
        self.response.raise_for_status = MagicMock()
        self.response.json = AsyncMock(return_value={"results": []})

    async def invoke(self, name, **kwargs):
        command = self.bot.get_command(name)
        await command(self.ctx, **kwargs)

    async def test_add_command_registers_title_argument(self):
        command = self.bot.get_command("addmovie")
        self.assertEqual(list(command.clean_params), ["movie_name"])

    async def test_add_normalizes_and_deduplicates_titles(self):
        self.response.json.return_value = {
            "results": [{"title": "The Movie", "id": 42, "release_date": None}]
        }
        await self.invoke("addmovie", movie_name=" * THE   movie * the Movie * ")
        self.movies.find_one.assert_awaited_once_with({"name": "the Movie"})
        self.movies.update_one.assert_awaited_once_with(
            {"name": "the Movie"},
            {"$setOnInsert": {
                "name": "the Movie", "title": "The Movie", "release_year": "????",
                "rating": 0, "tmdb_id": 42,
            }},
            upsert=True,
        )
        self.ctx.send.assert_awaited_once_with("✅ Added: the Movie")

    async def test_add_rejects_blank_and_overlong_titles(self):
        for title in (" * * ", "x" * 201):
            with self.subTest(title=title):
                await self.invoke("addmovie", movie_name=title)
        self.movies.find_one.assert_not_awaited()
        self.bot.session.get.assert_not_called()
        self.assertEqual(self.ctx.send.await_count, 2)

    async def test_existing_movie_skips_tmdb_and_write(self):
        self.movies.find_one.return_value = {"name": "Movie"}
        await self.invoke("addmovie", movie_name="movie")
        self.bot.session.get.assert_not_called()
        self.movies.update_one.assert_not_awaited()
        self.ctx.send.assert_awaited_once_with("⚠️ 'Movie' is already in the list.")

    async def test_add_unmatched_title_and_report_existing_at_write(self):
        self.movies.update_one.side_effect = [
            SimpleNamespace(upserted_id=1), SimpleNamespace(upserted_id=None)
        ]
        await self.invoke("addmovie", movie_name="unmatched * existing")
        self.movies.update_one.assert_any_await(
            {"name": "Unmatched"}, {"$setOnInsert": {"name": "Unmatched"}}, upsert=True
        )
        self.ctx.send.assert_any_await("⚠️ 'Existing' is already in the list.")
        self.ctx.send.assert_any_await("✅ Added: Unmatched")

    async def test_tmdb_timeout_reports_failure_without_writing(self):
        self.response.json.side_effect = TimeoutError
        await self.invoke("addmovie", movie_name="movie")
        self.movies.update_one.assert_not_awaited()
        self.ctx.send.assert_awaited_once_with(
            "Could not look up 'Movie' on TMDB. Please try again later."
        )

    async def test_random_sample_handles_legacy_and_empty_collection(self):
        cursor = MagicMock()
        cursor.__aenter__.return_value = cursor
        cursor.__anext__.side_effect = [{"name": "Legacy"}, StopAsyncIteration]
        self.movies.aggregate = AsyncMock(return_value=cursor)
        await self.invoke("randommovie")
        await self.invoke("randommovie")
        self.movies.aggregate.assert_awaited_with([{"$sample": {"size": 1}}])
        self.ctx.send.assert_any_await("🎬 **Random Pick:** Legacy\n🗓️ Year: N/A\n⭐ Rating: N/A")
        self.ctx.send.assert_any_await("The list is empty!")
        self.assertEqual(cursor.__aexit__.await_count, 2)

    async def test_list_chunks_long_legacy_names_without_dropping_data(self):
        cursor = self.movies.find.return_value.sort.return_value
        cursor.__aenter__.return_value = cursor
        cursor.__aiter__.return_value = [{"name": "A" * 2100}, {"name": "B"}]
        await self.invoke("listmovies")
        messages = [call.args[0] for call in self.ctx.send.await_args_list]
        self.assertTrue(all(0 < len(message) <= 2000 for message in messages))
        self.assertEqual("".join(messages), "**Current Movie List:**\n- " + "A" * 2100 + " (N/A)\n- B (N/A)\n")
        self.movies.find.return_value.sort.assert_called_once_with("name", 1)
        cursor.__aexit__.assert_awaited_once()

    async def test_database_error_has_generic_reply(self):
        error = commands.CommandInvokeError(ConnectionFailure("private details"))
        await self.bot.on_command_error(self.ctx, error)
        self.ctx.send.assert_awaited_once_with(
            "The movie database is unavailable. Please try again later."
        )

    async def test_close_releases_session_and_database(self):
        async with self.bot:
            pass
        self.bot.session.close.assert_awaited_once()
        self.client.close.assert_awaited_once()
