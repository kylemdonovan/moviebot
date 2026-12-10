import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from movie_night import MovieNightButton, MovieNightPlanner, show_poll


class MovieNightTests(unittest.IsolatedAsyncioTestCase):
    async def test_vote_button_rebuilds_from_custom_id_and_replies_privately(self):
        token = "f" * 32
        pattern = MovieNightButton.__discord_ui_compiled_template__
        match = pattern.fullmatch(f"movie-night:{token}:2")
        interaction = SimpleNamespace(
            channel_id=100, user=SimpleNamespace(id=200),
            client=SimpleNamespace(nights=SimpleNamespace(update_one=AsyncMock(
                return_value=SimpleNamespace(matched_count=1),
            ))),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        button = await MovieNightButton.from_custom_id(interaction, None, match)
        await button.callback(interaction)
        interaction.client.nights.update_one.assert_awaited_once_with(
            {"_id": "100", "token": token, "open": True, "phase": {"$ne": "nominations"}, "choices.1": {"$exists": True}},
            {"$set": {"votes.200": 2}},
        )
        interaction.followup.send.assert_awaited_once_with("Your vote is set to 2.", ephemeral=True)

    async def test_planner_defaults_work_without_any_genre_metadata(self):
        view = MovieNightPlanner([{"name": "Legacy A"}, {"name": "Legacy B"}])
        self.assertEqual(view.selections(), ([], {"limit": 3}))
        self.assertEqual([item.label for item in view.children if hasattr(item, "label")], ["Post voting poll", "Open nominations"])

    async def test_ties_and_empty_results(self):
        ctx = SimpleNamespace(send=AsyncMock())
        poll = {"open": False, "choices": ["Paper Kites", "Signal at Dawn"], "counts": [2, 2]}
        await show_poll(ctx, poll)
        self.assertIn("Tie · Paper Kites / Signal at Dawn", ctx.send.await_args.args[0])
        poll["counts"] = [0, 0]
        await show_poll(ctx, poll)
        self.assertIn("closed with no votes", ctx.send.await_args.args[0])
