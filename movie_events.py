"""Schedule a Discord event from a completed movie-night vote."""

import logging
from datetime import UTC, datetime, timedelta

import discord
from pymongo.errors import PyMongoError

from catalog import text
from messages import InputError

LOGGER = logging.getLogger(__name__)


def winner_index(poll):
    counts = poll.get("counts", [])
    if not counts or max(counts) == 0:
        return None
    highest = max(counts)
    return counts.index(highest) if counts.count(highest) == 1 else None


def event_details(start, duration, venue, *, now=None):
    try:
        begins = datetime.fromisoformat(start.strip())
        if begins.utcoffset() is None:
            raise ValueError
        begins = begins.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise InputError("Enter a date and time with a UTC offset, like 2027-01-16 19:30 -05:00.") from error
    if begins <= (now or datetime.now(UTC)):
        raise InputError("Choose a start time in the future.")
    value = duration.strip()
    if not value.isascii() or not value.isdecimal() or len(value) > 4 or not 15 <= int(value) <= 1440:
        raise InputError("Enter a duration of 15–1440 minutes.")
    venue = " ".join(venue.split())
    if not 1 <= len(venue) <= 100:
        raise InputError("Enter a venue or meeting location of up to 100 characters.")
    try:
        ends = begins + timedelta(minutes=int(value))
    except OverflowError as error:
        raise InputError("Choose an earlier date for movie night.") from error
    return begins, ends, venue


def event_url(guild, event_id):
    return f"https://discord.com/events/{guild.id}/{event_id}"


async def schedule_event(collection, guild, poll, index, begins, ends, venue):
    """Create one event per poll and reconcile a previously uncertain Discord request."""
    current = {"_id": poll["_id"], "token": poll["token"], "open": False}
    claim = await collection.update_one(
        {**current, "event": {"$exists": False}}, {"$set": {"event": {"pending": True}}},
    )
    marker = f"MovieBot poll {poll['token']}"
    if claim.modified_count:
        titles = poll.get("event_titles")
        title = titles[index] if titles else poll["choices"][index].partition(" · ")[0]
        title = text(" ".join(title.split()), "Movie night", 100)
        if len(title) == 1:
            title = f"Movie night · {title}"
        try:
            event = await guild.create_scheduled_event(
                name=title, description=f"Winner of the movie-night vote.\n\n{marker}",
                entity_type=discord.EntityType.external, privacy_level=discord.PrivacyLevel.guild_only,
                start_time=begins, end_time=ends, location=venue, reason="Movie night poll winner",
            )
        except discord.HTTPException as error:
            # A definitive rejection allows a corrected submission. For ambiguous failures,
            # keep the claim and look up the event before considering any further action.
            if 400 <= error.status < 500 and error.status != 429:
                await collection.update_one({**current, "event.pending": True}, {"$unset": {"event": ""}})
            raise
    else:
        latest = await collection.find_one(current)
        if latest is None:
            raise InputError("This result has been replaced by a newer movie night.")
        saved = latest.get("event", {})
        if saved.get("id"):
            return event_url(guild, saved["id"]), False
        events = await guild.fetch_scheduled_events(with_counts=False)
        event = next((event for event in events if marker in (event.description or "").splitlines()), None)
        if event is None:
            raise InputError(
                "A scheduling request is still pending or could not be confirmed. "
                "Check the server's Events list before retrying."
            )

    result = await collection.update_one(
        {**current, "event.pending": True}, {"$set": {"event": {"id": str(event.id)}}},
    )
    return event_url(guild, event.id), bool(result.modified_count)


class ScheduleMovieNight(discord.ui.Modal, title="Schedule movie night"):
    start = discord.ui.TextInput(
        label="Start date and time with UTC offset",
        placeholder="2027-01-16 19:30 -05:00", max_length=35,
    )
    duration = discord.ui.TextInput(label="Duration in minutes", default="120", max_length=4)
    venue = discord.ui.TextInput(label="Venue or meeting location", max_length=100)

    def __init__(self, token):
        super().__init__(timeout=600)
        self.token = token

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        collection = interaction.client.nights
        try:
            poll = await collection.find_one({"_id": str(interaction.channel_id), "token": self.token, "open": False})
            index = winner_index(poll) if poll else None
            if index is None:
                raise InputError("This result is no longer available or has no clear winner.")
            if poll["host"] != str(interaction.user.id) and not interaction.permissions.manage_messages:
                raise InputError("Only the host or someone with Manage Messages can schedule this movie night.")
            begins, ends, venue = event_details(self.start.value, self.duration.value, self.venue.value)
            url, announce = await schedule_event(collection, interaction.guild, poll, index, begins, ends, venue)
        except InputError as error:
            message = str(error)
        except discord.Forbidden:
            message = "I need permission to create Discord events in this server."
        except discord.HTTPException as error:
            LOGGER.warning("Discord movie-night event request failed: %s", error.status)
            message = "Discord could not confirm event creation. Check the server's Events list before retrying."
        except (PyMongoError, OSError, TimeoutError) as error:
            LOGGER.warning("Movie-night scheduling failed: %s", type(error).__name__)
            message = "I could not confirm the event. Check the server's Events list before retrying."
        else:
            message = f"Discord event · {url}"
            if announce:
                try:
                    await interaction.channel.send(f"**Movie night is scheduled.** Open the event to mark yourself interested.\n{url}")
                except discord.HTTPException:
                    message = f"The event is scheduled. Share this link in the channel.\n{url}"
        await interaction.followup.send(message, ephemeral=True)


class MovieNightScheduleButton(discord.ui.DynamicItem[discord.ui.Button],
                               template=r"movie-night:schedule:(?P<token>[0-9a-f]{32})"):
    def __init__(self, token):
        super().__init__(discord.ui.Button(
            label="Schedule Discord event", style=discord.ButtonStyle.primary,
            custom_id=f"movie-night:schedule:{token}",
        ))
        self.token = token

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["token"])

    async def callback(self, interaction):
        await interaction.response.send_modal(ScheduleMovieNight(self.token))
