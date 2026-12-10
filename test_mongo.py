"""Opt-in integration test using a temporary MongoDB instance on loopback."""

import asyncio
import os
import socket
import subprocess
import unittest

import discord
from datetime import UTC, datetime, timedelta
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
from movie_events import NextEpisodeButton
from movie_night import MovieNightNominationButton, add_nomination, close_poll, open_poll, record_vote
from night_followups import process_followups
from showtimes import ShowtimeButton, ShowtimesForm, toggle_slot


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
        await night(host)
        setup = host.send.await_args.kwargs["view"].children[0]
        self.assertEqual(setup.item.label, "Plan a movie night")
        ui = SimpleNamespace(
            client=bot, channel_id=100, channel=SimpleNamespace(send=host.send),
            user=host.author, permissions=host.permissions, edit_original_response=AsyncMock(),
            response=SimpleNamespace(defer=AsyncMock(), edit_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        await setup.callback(ui)
        planner = ui.edit_original_response.await_args.kwargs["view"]
        settings = {item.setting: item for item in planner.children if hasattr(item, "setting")}
        genre_select = settings["genres"]
        genre_select._values = [option.value for option in genre_select.options if option.label in {"Drama", "Comedy"}]
        settings["runtime"]._values = ["110"]
        settings["limit"]._values = ["2"]
        for dropdown in settings.values():
            await dropdown.callback(ui)
        ballots, filters = planner.selections()
        self.assertCountEqual(ballots, [{"genre": "drama"}, {"genre": "comedy"}])
        self.assertEqual(filters, {"runtime": 110, "limit": 2})
        await planner.post.callback(ui)
        active = await nights.find_one({"_id": "100"})
        self.assertIn("Paper Kites", active["choices"][0])
        buttons = host.send.await_args.kwargs["view"].children
        self.assertEqual([button.item.label for button in buttons], ["Vote 1", "Vote 2", "Close voting"])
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
        close_button = host.send.await_args.kwargs["view"].children[-1]
        ui.client = bot
        ui.user = outsider.author
        await close_button.callback(ui)
        self.assertIn("Only the host", ui.followup.send.await_args.args[0])
        ui.user = host.author
        await close_button.callback(ui)
        self.assertIn("Winner · Paper Kites", host.send.await_args.args[0])
        self.assertIn("results posted", ui.followup.send.await_args.args[0])
        closed = await nights.find_one({"_id": "100"})
        self.assertEqual(closed["counts"], [9, 1])
        self.assertNotIn("votes", closed)

        schedule = host.send.await_args.kwargs["view"].children[0]
        ui.response.send_modal = AsyncMock()
        await schedule.callback(ui)
        modal = ui.response.send_modal.await_args.args[0]
        begins = (datetime.now(UTC) + timedelta(days=2)).replace(microsecond=0)
        modal.start._value = begins.isoformat()
        modal.venue._value = "Screening room"
        modal.duration._value = "95"
        guild = SimpleNamespace(
            id=400, create_scheduled_event=AsyncMock(return_value=SimpleNamespace(id=500)),
            fetch_scheduled_events=AsyncMock(return_value=[]),
        )
        ui.guild = host.guild = guild
        ui.user = outsider.author
        await modal.on_submit(ui)
        guild.create_scheduled_event.assert_not_called()
        self.assertIn("Only the host", ui.followup.send.await_args.args[0])
        ui.user = host.author
        await modal.on_submit(ui)
        event = guild.create_scheduled_event.await_args.kwargs
        self.assertEqual(event["name"], "Paper Kites")
        self.assertEqual(event["end_time"], begins + timedelta(minutes=95))
        self.assertEqual(event["location"], "Screening room")
        url = "https://discord.com/events/400/500"
        self.assertIn(url, host.send.await_args.args[0])
        await modal.on_submit(ui)
        guild.create_scheduled_event.assert_awaited_once()
        self.assertIn(url, ui.followup.send.await_args.args[0])
        await night(host, "status")
        self.assertEqual(host.send.await_args.kwargs["view"].children[0].url, url)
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
        television = catalog.records["local:tv:1"]
        shortlist = await open_poll(nights, "100", "10", [television], nomination_limit=2)
        self.assertFalse(await record_vote(nights, "100", shortlist["token"], "50", 1))
        competing = await asyncio.gather(*(
            add_nomination(nights, "100", shortlist["token"], row)
            for row in [first, catalog.records["local:movie:2"], first]
        ))
        self.assertEqual(sum(competing), 1)
        await MovieNightNominationButton(shortlist["token"], "start").callback(ui)
        self.assertTrue(await record_vote(nights, "100", shortlist["token"], "50", 1))
        await night(host, "close")
        times = ShowtimesForm(shortlist["token"])
        times.slots._value = f"{begins.isoformat()}\n{(begins + timedelta(days=1)).isoformat()}"
        times.duration._value = "60"
        times.venue._value = "Screening room"
        times.episode._value = "S02E03"
        await times.on_submit(ui)
        current = await nights.find_one({"_id": "100"})
        time_key = current["availability"]["key"]
        query = {"_id": "100", "availability.key": time_key}
        self.assertTrue(await toggle_slot(nights, query, "50", 0))
        self.assertTrue(await toggle_slot(nights, query, "50", 1))
        self.assertFalse(await toggle_slot(nights, query, "50", 1))
        self.assertTrue(await toggle_slot(nights, query, "60", 0))
        await ShowtimeButton(time_key, "close").callback(ui)
        availability = (await nights.find_one({"_id": "100"}))["availability"]
        self.assertEqual(availability["counts"], [2, 0])
        self.assertNotIn("votes", availability)
        guild.create_scheduled_event.return_value = SimpleNamespace(id=700)
        await ShowtimeButton(time_key, "confirm", 0).callback(ui)
        self.assertEqual(guild.create_scheduled_event.await_args.kwargs["name"], "Signal at Dawn · S02E03")
        self.assertEqual(guild.create_scheduled_event.await_args.kwargs["start_time"], begins)

        await nights.update_one({"_id": "after:500"}, {"$set": {"canceled": True}})
        guild.fetch_scheduled_event = AsyncMock(return_value=SimpleNamespace(status=discord.EventStatus.completed))
        bot.get_guild = lambda guild_id: guild
        bot.get_partial_messageable = lambda channel_id: ui.channel
        await process_followups(bot, NextEpisodeButton, now=begins + timedelta(hours=2))
        followup = await nights.find_one({"_id": "after:700"})
        self.assertTrue(followup["posted"])
        mark, next_button = host.send.await_args.kwargs["view"].children
        self.assertEqual(next_button.episode, "S02E04")
        ui.guild_id = guild.id
        ui.user.send = AsyncMock()
        await mark.callback(ui)
        history_row = await bot.personal.find_one({"_id": "10:history:episode:local:tv:1:S02E03"})
        self.assertEqual(history_row["title"]["title"], "Signal at Dawn · S02E03")
        rating = ui.user.send.await_args.kwargs["view"].children[3]
        ui.guild_id = None
        await rating.callback(ui)
        self.assertEqual((await bot.personal.find_one({"_id": history_row["_id"]}))["viewing_rating"], 4)

        ui.guild_id = guild.id
        await next_button.callback(ui)
        next_modal = ui.response.send_modal.await_args.args[0]
        self.assertEqual(next_modal.episode.default, "S02E04")
        next_modal.start._value = (begins + timedelta(days=7)).isoformat()
        next_modal.duration._value = "60"
        next_modal.venue._value = "Screening room"
        next_modal.episode._value = "S02E04"
        guild.create_scheduled_event.return_value = SimpleNamespace(id=701)
        await next_modal.on_submit(ui)
        self.assertEqual(guild.create_scheduled_event.await_args.kwargs["name"], "Signal at Dawn · S02E04")

        await bot.get_command("watchlist")(ctx, "add", query="local:movie:4")
        await bot.get_command("watchlist")(ctx, "add", query="local:tv:1")
        await bot.get_command("pick")(ctx, query="runtime=90")
        pick_view = ctx.send.await_args.kwargs["view"]
        first_pick = ctx.send.await_args.args[0]
        await pick_view.again.callback(ui)
        second_pick = ui.response.edit_message.await_args.kwargs["content"]
        self.assertNotEqual(first_pick, second_pick)
        self.assertTrue(pick_view.again.disabled)
        await bot.close()

    async def connect_after_restart(self, binary, data, port):
        self.start_server(binary, data, port)
        return await self.connect(port)
