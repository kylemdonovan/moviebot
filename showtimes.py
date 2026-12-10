"""Collect availability for a winning movie-night title."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import discord
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from messages import InputError
from movie_events import event_details, schedule_event, winner_index
from night_followups import episode_number


def parse_slots(lines, duration, venue):
    slots = [line.strip() for line in lines.splitlines() if line.strip()]
    if not 2 <= len(slots) <= 3:
        raise InputError("Enter two or three showtimes, one per line.")
    details = [event_details(item, duration, venue) for item in slots]
    starts = sorted({starts.isoformat() for starts, _, _ in details})
    if len(starts) != len(slots):
        raise InputError("Choose distinct showtimes.")
    return {"key": uuid4().hex, "starts": starts, "duration": int(duration), "venue": details[0][2], "open": True, "votes": {}}


def available_leaders(availability):
    counts = availability["counts"]
    return [i for i, count in enumerate(counts) if count == max(counts)]


async def toggle_slot(collection, query, voter, slot):
    path = f"availability.votes.{voter}"
    result = await collection.find_one_and_update(
        {**query, "availability.open": True, f"availability.starts.{slot}": {"$exists": True}},
        [{"$set": {path: {"$let": {
            "vars": {"previous": {"$ifNull": ["$" + path, []]}},
            "in": {"$cond": [
                {"$in": [slot, "$$previous"]},
                {"$setDifference": ["$$previous", [slot]]},
                {"$setUnion": ["$$previous", [slot]]},
            ]},
        }}}}],
        projection={path: True}, return_document=ReturnDocument.AFTER,
    )
    if result is None:
        raise InputError("This showtime poll has closed or been replaced.")
    return slot in result["availability"]["votes"][voter]


async def close_availability(collection, query, slots):
    return await collection.find_one_and_update(
        {**query, "availability.open": True},
        [
            {"$set": {
                "availability.open": False,
                "availability.counts": {"$map": {
                    "input": {"$range": [0, slots]},
                    "as": "slot",
                    "in": {"$size": {"$filter": {
                        "input": {"$objectToArray": "$availability.votes"}, "as": "vote",
                        "cond": {"$in": ["$$slot", "$$vote.v"]},
                    }}},
                }},
            }},
            {"$unset": "availability.votes"},
        ],
        return_document=ReturnDocument.AFTER,
    )


def require_host(interaction, poll):
    if poll["host"] != str(interaction.user.id) and not interaction.permissions.manage_messages:
        raise InputError("Only the host or someone with Manage Messages can do that.")


class ShowtimesForm(discord.ui.Modal, title="Propose showtimes"):
    slots = discord.ui.TextInput(
        label="Two or three times with UTC offsets",
        placeholder="YYYY-MM-DD HH:MM -05:00", style=discord.TextStyle.paragraph, max_length=150,
    )
    duration = discord.ui.TextInput(label="Duration in minutes", default="120", max_length=4)
    venue = discord.ui.TextInput(label="Venue or meeting location", max_length=100)
    episode = discord.ui.TextInput(label="TV episode (optional)", placeholder="S01E01", max_length=8, required=False)

    def __init__(self, token):
        super().__init__(timeout=600)
        self.token = token

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        collection = interaction.client.nights
        query = {"_id": str(interaction.channel_id), "token": self.token, "open": False}
        try:
            poll = await collection.find_one(query)
            if not poll or winner_index(poll) is None:
                raise InputError("This vote has no available winner.")
            require_host(interaction, poll)
            availability = parse_slots(self.slots.value, self.duration.value, self.venue.value)
            if self.episode.value.strip():
                records = poll.get("records", [])
                if not records or records[winner_index(poll)].get("media_type") != "tv":
                    raise InputError("Episode numbers apply to TV series.")
                availability["episode"] = episode_number(self.episode.value)
            poll = await collection.find_one_and_update(
                {**query, "availability": {"$exists": False}, "event": {"$exists": False}},
                {"$set": {"availability": availability}}, return_document=ReturnDocument.AFTER,
            )
            if not poll:
                raise InputError("A showtime poll or event already exists. Use !movienight status.")
            await show_availability(interaction.channel, poll)
            message = "Showtime voting is open."
        except InputError as error:
            message = str(error)
        except (PyMongoError, discord.HTTPException):
            message = "The showtime poll could not be confirmed. Check !movienight status."
        await interaction.followup.send(message, ephemeral=True)


class ShowtimeButton(discord.ui.DynamicItem[discord.ui.Button],
                     template=r"movie-night:time:(?P<action>plan|vote|close|confirm|reset):(?P<key>[0-9a-f]{32}):(?P<slot>[0-2])"):
    def __init__(self, key, action, slot=0):
        label = {"plan": "Vote on showtimes", "vote": f"Time {slot + 1}", "close": "Close showtime vote",
                 "confirm": f"Schedule time {slot + 1}", "reset": "Reset showtimes"}[action]
        super().__init__(discord.ui.Button(
            label=label, custom_id=f"movie-night:time:{action}:{key}:{slot}",
            style=discord.ButtonStyle.primary if action != "reset" else discord.ButtonStyle.secondary,
        ))
        self.key, self.action, self.slot = key, action, slot

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["key"], match["action"], int(match["slot"]))

    async def callback(self, interaction):
        if self.action == "plan":
            await interaction.response.send_modal(ShowtimesForm(self.key))
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await self.apply(interaction)
        except InputError as error:
            message = str(error)
        except discord.Forbidden:
            message = "I need permission to create Discord events and post in this channel."
        except (PyMongoError, discord.HTTPException, OSError, TimeoutError):
            message = "The change could not be confirmed. Check !movienight status or the server's Events list."
        await interaction.followup.send(message, ephemeral=True)

    async def apply(self, interaction):
        collection = interaction.client.nights
        query = {"_id": str(interaction.channel_id), "open": False, "availability.key": self.key}
        if self.action == "vote":
            added = await toggle_slot(collection, query, str(interaction.user.id), self.slot)
            return f"Time {self.slot + 1} {'added to' if added else 'removed from'} your availability."
        poll = await collection.find_one(query)
        if not poll:
            raise InputError("This showtime poll is no longer available.")
        require_host(interaction, poll)
        availability = poll["availability"]
        if self.action == "close":
            closed = await close_availability(collection, query, len(availability["starts"]))
            if not closed:
                raise InputError("Showtime voting is already closed.")
            await show_availability(interaction.channel, closed)
            return "Showtime totals posted. Confirm a leading time to schedule the event."
        if self.action == "reset":
            result = await collection.update_one(
                {**query, "event": {"$exists": False}}, {"$unset": {"availability": ""}},
            )
            return "Showtimes reset. Use !movienight status to propose new times." if result.modified_count else "An event is already being scheduled."
        if availability["open"] or self.slot not in available_leaders(availability):
            raise InputError("Close voting and choose one of the leading times.")
        starts = datetime.fromisoformat(availability["starts"][self.slot])
        if starts <= datetime.now(UTC):
            raise InputError("That time has passed. Reset showtimes to choose new dates.")
        url, announce = await schedule_event(
            collection, interaction.guild, poll, winner_index(poll), starts,
            starts + timedelta(minutes=availability["duration"]), availability["venue"],
            conditions={"availability.key": self.key}, episode=availability.get("episode"),
        )
        if announce:
            await interaction.channel.send(f"**Movie night is scheduled.** Open the event to mark yourself interested.\n{url}")
        return f"Discord event · {url}"


async def show_availability(target, poll):
    availability = poll["availability"]
    key = availability["key"]
    view = discord.ui.View(timeout=None)
    starts = [int(datetime.fromisoformat(starts).timestamp()) for starts in availability["starts"]]
    if availability["open"]:
        lines = [f"{i + 1}. <t:{timestamp}:F>" for i, timestamp in enumerate(starts)]
        for i in range(len(starts)):
            view.add_item(ShowtimeButton(key, "vote", i))
        view.add_item(ShowtimeButton(key, "close"))
        heading = "Pick every time you can make. Click again to remove a time."
    else:
        lines = [f"{i + 1}. <t:{timestamp}:F> · {availability['counts'][i]} available" for i, timestamp in enumerate(starts)]
        for i in available_leaders(availability):
            view.add_item(ShowtimeButton(key, "confirm", i))
        heading = "The host can confirm a leading time to create the Discord event."
    view.add_item(ShowtimeButton(key, "reset"))
    await target.send("**Movie night showtimes**\n" + "\n".join(lines) + f"\n{heading}", view=view)
