import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from messages import InputError
from movie_events import event_details, schedule_event, winner_index
from night_followups import episode_number, next_episode
from showtimes import parse_slots


class MovieEventTests(unittest.IsolatedAsyncioTestCase):
    def test_offset_time_validation(self):
        now = datetime(2027, 1, 1, tzinfo=UTC)
        begins, ends, venue = event_details("2027-01-16 19:30 -05:00", "95", "Screening room", now=now)
        self.assertEqual(begins.isoformat(), "2027-01-17T00:30:00+00:00")
        self.assertEqual(ends.isoformat(), "2027-01-17T02:05:00+00:00")
        self.assertEqual(venue, "Screening room")
        for start, duration, location in [
            ("2027-01-16 19:30", "95", "Room"),
            ("2026-01-16 19:30 -05:00", "95", "Room"),
            ("2027-01-16 19:30 -05:00", "0", "Room"),
            ("2027-01-16 19:30 -05:00", "95", "  "),
        ]:
            with self.subTest(start=start, duration=duration, venue=location), self.assertRaises(InputError):
                event_details(start, duration, location, now=now)

    def test_requires_unique_winner(self):
        self.assertIsNone(winner_index({"counts": [4, 4]}))
        self.assertIsNone(winner_index({"counts": [0, 0]}))
        self.assertEqual(winner_index({"counts": [4, 6]}), 1)

    def test_showtimes_reject_equivalent_offsets(self):
        with self.assertRaisesRegex(InputError, "distinct"):
            parse_slots("2099-01-16 19:30 -05:00\n2099-01-17 00:30 +00:00", "95", "Room")

    def test_episode_progress_is_editable_across_seasons(self):
        self.assertEqual(episode_number("s2e9"), "S02E09")
        self.assertEqual(next_episode("S02E09"), "S02E10")
        with self.assertRaises(InputError):
            episode_number("S02E00")

    async def test_recovers_accepted_event_without_recreating(self):
        poll = {"_id": "123", "token": "f" * 32, "host": "10", "choices": ["Paper Kites"], "event": {"pending": True}}
        event = SimpleNamespace(id=456, description=f"Vote winner\n\nMovieBot poll {poll['token']}")
        collection = SimpleNamespace(
            update_one=AsyncMock(side_effect=[SimpleNamespace(modified_count=0), SimpleNamespace(modified_count=1), SimpleNamespace(modified_count=1)]),
            find_one=AsyncMock(return_value=poll),
        )
        guild = SimpleNamespace(
            id=789, create_scheduled_event=AsyncMock(),
            fetch_scheduled_events=AsyncMock(return_value=[event]),
        )
        url, announce = await schedule_event(collection, guild, poll, 0, None, None, "Room")
        self.assertEqual(url, "https://discord.com/events/789/456")
        self.assertTrue(announce)
        guild.create_scheduled_event.assert_not_called()
