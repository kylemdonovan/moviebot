"""Opt-in integration test using a temporary MongoDB instance on loopback."""

import asyncio
import os
import socket
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pymongo import AsyncMongoClient
from pymongo.errors import PyMongoError
from pymongo.server_api import ServerApi

from bot import MovieBot, save_title
from catalog import LocalCatalog
from catalog_audit import review
from demo import FIXTURES
from messages import InputError
from movie_night import close_poll, open_poll, record_vote


@unittest.skipUnless(os.environ.get("MOVIEBOT_TEST_MONGOD"), "set MOVIEBOT_TEST_MONGOD to a local mongod executable")
class MongoIntegration(unittest.IsolatedAsyncioTestCase):
    def start_server(self, binary, data, port):
        self.process = subprocess.Popen(
            [binary, "--dbpath", data, "--port", str(port), "--bind_ip", "127.0.0.1",
             "--logpath", str(Path(data) / "mongod.log")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def stop_server(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)

    async def connect(self, port):
        client = AsyncMongoClient(
            f"mongodb://127.0.0.1:{port}", server_api=ServerApi("1"),
            serverSelectionTimeoutMS=500, timeoutMS=3000,
        )
        self.addAsyncCleanup(client.close)
        for _ in range(20):
            try:
                await client.admin.command("ping")
                return client
            except PyMongoError:
                if self.process.poll() is not None:
                    break
                await asyncio.sleep(0.1)
        self.fail("Temporary mongod did not start")

    async def test_concurrent_add_legacy_read_and_restart(self):
        binary = os.environ["MOVIEBOT_TEST_MONGOD"]
        data = self.enterContext(TemporaryDirectory())
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.start_server(binary, data, port)
        self.addCleanup(self.stop_server)
        client = await self.connect(port)
        movies, personal = client.cinematica.movies, client.cinematica.personal
        catalog = LocalCatalog(FIXTURES)
        nights = client.cinematica.nights
        bot = MovieBot(client, movies, None, catalog, personal, nights)
        first = catalog.records["local:movie:1"]
        alternate = {**first, "title": "Dawn Signal"}
        adds = await asyncio.gather(*(save_title(movies, row) for row in [first, alternate] * 8))
        self.assertEqual(sum(adds), 1)
        await movies.insert_one({"name": "Legacy"})
        self.assertTrue(await save_title(movies, catalog.records["local:tv:1"]))
        self.assertEqual(await movies.count_documents({}), 3)
        report = review(await movies.find().to_list())
        self.assertFalse(report["duplicate_identities"])

        ctx = SimpleNamespace(bot=bot, author=SimpleNamespace(id=10), send=AsyncMock())
        watchlist = bot.get_command("watchlist")
        await asyncio.gather(*(watchlist(ctx, "add", query="local:movie:1") for _ in range(8)))
        self.assertEqual(await personal.count_documents({"bucket": "watchlist"}), 1)
        history = bot.get_command("history")
        await history(ctx, "add", query="local:movie:1")
        await history(ctx, "rate", query="5 local:movie:1")
        await history(ctx, "add", query="local:movie:1")
        await bot.get_command("preferences")(ctx, query='director="Sam Ito"')
        host = SimpleNamespace(
            bot=bot, channel=SimpleNamespace(id=100), author=SimpleNamespace(id=10),
            send=AsyncMock(), permissions=SimpleNamespace(manage_messages=False),
        )
        night = bot.get_command("movienight")
        await night(host, "suggest", query="genre=drama | genre=comedy -- limit=2")
        active = await nights.find_one({"_id": "100"})
        self.assertIn("Paper Kites", active["choices"][0])
        buttons = host.send.await_args.kwargs["view"].children
        self.assertEqual(len(buttons), 2)
        with self.assertRaisesRegex(InputError, "already has a poll"):
            await open_poll(nights, "100", "20", [first, catalog.records["local:tv:1"]])
        await asyncio.gather(*(
            record_vote(nights, "100", active["token"], str(voter), 1)
            for voter in range(20, 30)
        ))
        await record_vote(nights, "100", active["token"], "20", 2)
        self.assertFalse(await record_vote(nights, "100", active["token"], "20", 3))
        self.assertFalse(await record_vote(nights, "200", active["token"], "20", 2))
        await bot.close()
        self.stop_server()

        reopened = await self.connect_after_restart(binary, data, port)
        nights = reopened.cinematica.nights
        bot = MovieBot(reopened, reopened.cinematica.movies, None, catalog, reopened.cinematica.personal, nights)
        host.bot = bot
        night = bot.get_command("movienight")
        outsider = SimpleNamespace(**{**vars(host), "author": SimpleNamespace(id=20)})
        with self.assertRaisesRegex(InputError, "Only the host"):
            await night(outsider, "close")
        await night(host, "status")
        self.assertEqual(host.send.await_args.kwargs["view"].children[0].token, active["token"])
        await night(host, "close")
        self.assertIn("Winner · Paper Kites", host.send.await_args.args[0])
        closed = await nights.find_one({"_id": "100"})
        self.assertEqual(closed["counts"], [9, 1])
        self.assertNotIn("votes", closed)
        await night(host, "open", query="local:movie:1 | local:tv:1")
        self.assertFalse(await record_vote(nights, "100", active["token"], "20", 2))
        latest = await nights.find_one({"_id": "100"})
        result, *accepted = await asyncio.gather(
            close_poll(nights, latest),
            *(record_vote(nights, "100", latest["token"], str(voter), 2) for voter in range(20, 30)),
        )
        self.assertEqual(result["counts"], [0, sum(accepted)])
        ctx.bot = bot
        await bot.get_command("recommend")(ctx, query="limit=1")
        recommendation = ctx.send.await_args.args[0]
        self.assertIn("local:movie:5", recommendation)
        self.assertIn("rated higher", recommendation)
        history = bot.get_command("history")
        await history(ctx)
        self.assertIn("your rating 5/5", ctx.send.await_args.args[0])
        other = SimpleNamespace(bot=bot, author=SimpleNamespace(id=20), send=AsyncMock())
        await bot.get_command("watchlist")(other)
        other.send.assert_awaited_once_with("Your watchlist is empty.")
        await history(other, "rate", query="1 local:movie:1")
        self.assertIn("Mark that title watched", other.send.await_args.args[0])
        await history(ctx, "unrate", query="local:movie:1")
        await history(ctx)
        self.assertNotIn("your rating", ctx.send.await_args.args[0])
        await reopened.cinematica.movies.delete_one({"_id": "local:movie:1"})
        await bot.get_command("watchlist")(ctx, "remove", query="local:movie:1")
        self.assertEqual(await reopened.cinematica.personal.count_documents({"bucket": "watchlist"}), 0)
        await bot.close()

    async def connect_after_restart(self, binary, data, port):
        self.start_server(binary, data, port)
        return await self.connect(port)
