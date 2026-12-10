"""Schedule a Discord event from a completed movie-night vote."""

import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import discord
from pymongo.errors import PyMongoError

from catalog import text
from messages import InputError
from night_followups import episode_number, save_followup
from tracking import upsert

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


async def schedule_event(collection, guild, poll, index, begins, ends, venue, *, conditions=None, episode=None):
    """Create one event per poll and reconcile a previously uncertain Discord request."""
    current = {"_id": poll["_id"], "token": poll["token"], "open": False}
    if conditions:
        current.update(conditions)
    title = (poll.get("event_titles") or [choice.partition(" · ")[0] for choice in poll["choices"]])[index]
    records = poll.get("records")
    record = records[index] if records else {"title": title}
    if record.get("media_type") == "tv":
        episode = episode_number(episode) if episode else None
    elif episode:
        raise InputError("Episode numbers apply to TV series.")
    claim = await collection.update_one(
        {**current, "event": {"$exists": False}},
        {"$set": {"event": {"pending": True, "ends": ends, "episode": episode}}},
    )
    marker = f"MovieBot poll {poll['token']}"
    if claim.modified_count:
        title = text(" ".join(title.split()), "Movie night", 100)
        if episode:
            title = f"{title[:100 - len(episode) - 3]} · {episode}"
        elif len(title) == 1:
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
        episode = saved.get("episode")
        ends = saved.get("ends") or ends
        events = await guild.fetch_scheduled_events(with_counts=False)
        event = next((event for event in events if marker in (event.description or "").splitlines()), None)
        if event is None:
            raise InputError(
                "A scheduling request is still pending or could not be confirmed. "
                "Check the server's Events list before retrying."
            )

    await save_followup(collection, poll, record, guild.id, event.id, ends, episode)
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
    episode = discord.ui.TextInput(label="TV episode (optional)", placeholder="S01E01", max_length=8, required=False)

    def __init__(self, token, *, previous=None, episode=None):
        super().__init__(timeout=600)
        self.token = token
        self.previous = previous
        if episode:
            self.episode.default = episode

    async def get_poll(self, interaction, collection):
        channel = str(interaction.channel_id)
        if self.previous is None:
            return await collection.find_one({"_id": channel, "token": self.token, "open": False})
        source = await collection.find_one({"_id": f"after:{self.previous}", "posted": True, "channel": channel})
        if not source or source["record"].get("media_type") != "tv":
            raise InputError("That series night is no longer available here.")
        if source["host"] != str(interaction.user.id) and not interaction.permissions.manage_messages:
            raise InputError("Only the host or a moderator can plan the next episode.")
        title = source["record"].get("title") or source["record"].get("name") or "Series"
        key = f"next:{self.previous}"
        await upsert(collection, key, {"$setOnInsert": {
            "kind": "series_night", "token": uuid4().hex, "host": source["host"], "channel": channel,
            "open": False, "choices": [title], "event_titles": [title], "counts": [1], "records": [source["record"]],
        }})
        return await collection.find_one({"_id": key})

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        collection = interaction.client.nights
        try:
            poll = await self.get_poll(interaction, collection)
            index = winner_index(poll) if poll else None
            if index is None:
                raise InputError("This result is no longer available or has no clear winner.")
            if poll["host"] != str(interaction.user.id) and not interaction.permissions.manage_messages:
                raise InputError("Only the host or someone with Manage Messages can schedule this movie night.")
            if poll.get("availability") and not poll.get("event", {}).get("id"):
                raise InputError("Confirm a time from the showtime vote or reset showtimes first.")
            begins, ends, venue = event_details(self.start.value, self.duration.value, self.venue.value)
            url, announce = await schedule_event(collection, interaction.guild, poll, index, begins, ends, venue,
                conditions={"availability": {"$exists": False}} if "availability" not in poll else None,
                episode=self.episode.value.strip() or None,
            )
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

class NextEpisodeButton(discord.ui.DynamicItem[discord.ui.Button],
                        template=r"movie-night:next:(?P<event>[0-9]+):(?P<episode>S[0-9]{2}E[0-9]{2,3})"):
    def __init__(self, event_id, episode):
        super().__init__(discord.ui.Button(
            label=f"Plan {episode}", style=discord.ButtonStyle.secondary,
            custom_id=f"movie-night:next:{event_id}:{episode}",
        ))
        self.event_id, self.episode = event_id, episode

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["event"], match["episode"])

    async def callback(self, interaction):
        await interaction.response.send_modal(ScheduleMovieNight(None, previous=self.event_id, episode=self.episode))
