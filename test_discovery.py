import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from bot import MovieBot
from catalog import LocalCatalog
from demo import FIXTURES


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.catalog = LocalCatalog(FIXTURES)
        movies = MagicMock()
        cursor = movies.find.return_value
        cursor.__aenter__.return_value = cursor
        cursor.__aiter__.return_value = [self.catalog.records["local:movie:1"], {"name": "Signal Legacy"}]
        movies.find_one = AsyncMock(return_value=None)
        self.bot = MovieBot(AsyncMock(), movies, None, self.catalog)
        self.ctx = SimpleNamespace(bot=self.bot, send=AsyncMock())

    async def test_search_alias_id_and_filter(self):
        search = self.bot.get_command("search")
        await search(self.ctx, query="Dawn Signal")
        reply = self.ctx.send.await_args.args[0]
        self.assertIn("(1 matches)", reply)
        self.assertIn("local:movie:1", reply)
        await search(self.ctx, query="local:movie:2")
        self.assertIn("local:movie:2", self.ctx.send.await_args.args[0])
        await search(self.ctx, query="-- type=tv runtime=50")
        reply = self.ctx.send.await_args.args[0]
        self.assertIn("local:tv:1", reply)
        self.assertNotIn("local:tv:2", reply)

    async def test_search_pages(self):
        cursor = self.bot.movies.find.return_value
        cursor.__aiter__.return_value = [{"name": f"Extra {i:02}"} for i in range(9)]
        await self.bot.get_command("search")(self.ctx, query="Extra -- page=2")
        self.assertIn("page 2/2", self.ctx.send.await_args.args[0])
        self.assertIn("Extra 08", self.ctx.send.await_args.args[0])
        self.assertNotIn("Extra 00", self.ctx.send.await_args.args[0])

    async def test_title_shows_details_and_disambiguates(self):
        title = self.bot.get_command("title")
        await title(self.ctx, query="local:tv:1")
        reply = self.ctx.send.await_args.args[0]
        self.assertIn("44 min/episode", reply)
        self.assertIn("Catalog rating · 8/10", reply)
        self.assertIn("Directors · Sam Ito", reply)
        with self.assertRaisesRegex(ValueError, "Choose a catalog ID"):
            await title(self.ctx, query="Signal at Dawn")
