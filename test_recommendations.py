import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from catalog import LocalCatalog, identity
from catalog_audit import review
from demo import FIXTURES
from recommendations import FILTER_FIELDS, parse_options, rank, taste_from_ratings
from tracking import watchlist


class RecommendationEvaluations(unittest.TestCase):
    def setUp(self):
        self.catalog = LocalCatalog(FIXTURES)
        self.records = list(self.catalog.records.values())

    def test_combined_filters(self):
        options = parse_options('genre=Drama director="Sam Ito" era=1990s language=en runtime=102 type=movie', FILTER_FIELDS)
        selections = rank(self.records, [], options)
        self.assertEqual([identity(row) for row, _ in selections], ["local:movie:5"])

    def test_runtime_excludes_unknown_episode_lengths(self):
        selections = rank(self.records, [], {"type": "tv", "runtime": 60})
        self.assertEqual([identity(row) for row, _ in selections], ["local:tv:1"])

    def test_preference_scores_and_explanations_exclude_seen_titles(self):
        picks = rank(self.records, [{"director": "sam ito"}], seen={"local:movie:1"})
        first, reasons = picks[0]
        self.assertEqual(identity(first), "local:movie:5")
        self.assertEqual(reasons, ["preferred director sam ito"])
        self.assertNotIn("local:movie:1", [identity(row) for row, _ in picks])

    def test_group_prioritizes_overlap(self):
        picks = rank(self.records, [{"genre": "drama"}, {"genre": "comedy"}], {"limit": 1})
        self.assertEqual(identity(picks[0][0]), "local:movie:3")
        self.assertIn("matches 2/2 ballots", picks[0][1])

    def test_diversity_changes_order(self):
        plain = rank(self.records, [], {"limit": 3})
        diverse = rank(self.records, [], {"limit": 3, "diversity": "on"})
        self.assertEqual(identity(plain[2][0]), "local:movie:5")
        self.assertEqual(identity(diverse[2][0]), "local:movie:2")
        self.assertIn("adds genre variety", diverse[2][1])

    def test_discovery_boosts_unfamiliar_genres(self):
        profile = [{"genre": "drama"}]
        plain = rank(self.records, profile, {"limit": 1})
        discovery = rank(self.records, profile, {"limit": 1, "discovery": "on"}, familiar_genres={"drama"})
        self.assertEqual(identity(plain[0][0]), "local:movie:1")
        self.assertEqual(identity(discovery[0][0]), "local:movie:3")
        self.assertIn("discovery: comedy", discovery[0][1])

    def test_history_feedback_adjusts_order_and_can_be_disabled(self):
        watched = self.catalog.records["local:movie:1"]
        title_id = watched["catalog_id"]
        feedback = taste_from_ratings([{"title": watched, "viewing_rating": 5}])
        boosted = rank(self.records, [], {"limit": 1}, seen={title_id}, feedback=feedback)
        ignored = rank(self.records, [], {"limit": 1, "feedback": "off"}, seen={title_id}, feedback=feedback)
        self.assertEqual(identity(boosted[0][0]), "local:movie:5")
        self.assertIn("rated higher", boosted[0][1][0])
        self.assertEqual(identity(ignored[0][0]), "local:movie:4")

    def test_low_history_rating_reduces_rank_and_ignores_malformed_values(self):
        watched = self.catalog.records["local:movie:4"]
        feedback = taste_from_ratings([
            {"title": watched, "viewing_rating": 1},
            {"title": watched, "viewing_rating": True},
            {"title": watched, "viewing_rating": 50},
        ])
        picks = rank(self.records, [], {"limit": 10}, feedback=feedback)
        self.assertEqual(identity(picks[-1][0]), "local:movie:4")
        self.assertIn("rated lower", picks[-1][1][0])

    def test_malformed_options_and_catalog(self):
        for query in ('runtime=0', 'type=person', 'era=1994', 'genre="unclosed', 'genre=a genre=b', 'limit=2.5', 'discovery=maybe'):
            with self.subTest(query=query), self.assertRaises(ValueError):
                parse_options(query, FILTER_FIELDS)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.json"
            path.write_text('[{"catalog_id":"local:tv:1"}]')
            with self.assertRaisesRegex(ValueError, "Missing title"):
                LocalCatalog(path)

    def test_read_only_audit_distinguishes_remakes_from_identity_collisions(self):
        records = [
            {"_id": 1, "name": "Signal", "tmdb_id": 1},
            {"_id": "tmdb:movie:1", "name": "Signal", "catalog_id": "tmdb:movie:1"},
            {"_id": 3, "name": "Signal", "catalog_id": "tmdb:tv:1"},
            {"_id": 4, "name": "signal"},
            {"_id": 5, "name": None},
        ]
        report = review(records)
        self.assertEqual(report["duplicate_identities"], {"tmdb:movie:1": ["1", "tmdb:movie:1"]})
        self.assertEqual(report["proposed_retained_ids"], {"tmdb:movie:1": "tmdb:movie:1"})
        self.assertEqual(report["unresolved_title_collisions"], {"signal": ["1", "3", "4", "tmdb:movie:1"]})
        self.assertEqual(report["unidentified_records"], ["5"])


class PersonalCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_personal_command_requires_dm(self):
        from discord.ext.commands import PrivateMessageOnly

        with self.assertRaises(PrivateMessageOnly):
            watchlist.checks[0](SimpleNamespace(guild=object()))
        self.assertTrue(watchlist.checks[0](SimpleNamespace(guild=None)))

    async def test_malformed_action_stops_before_database_operation(self):
        ctx = SimpleNamespace(author=SimpleNamespace(id=1), bot=SimpleNamespace(personal=AsyncMock()))
        with self.assertRaisesRegex(ValueError, "Usage"):
            await watchlist(ctx, "unexpected")
        self.assertEqual(ctx.bot.personal.mock_calls, [])
