"""Post a durable after-credits prompt and collect optional private ratings."""

from datetime import UTC, datetime, timedelta
import logging
import re

import discord
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from catalog import card, identity
from messages import InputError
from tracking import state_key, upsert

LOGGER = logging.getLogger(__name__)
EPISODE = re.compile(r"S([0-9]{1,2})E([0-9]{1,3})", re.I)


def episode_number(value):
    match = EPISODE.fullmatch(value.strip())
    if not match or int(match[2]) == 0:
        raise InputError("Use an episode number such as S01E01.")
    return f"S{int(match[1]):02}E{int(match[2]):02}"


def next_episode(episode):
    match = EPISODE.fullmatch(episode or "")
    if not match or int(match[2]) >= 999:
        return None
    return f"S{int(match[1]):02}E{int(match[2]) + 1:02}"


def history_title(job):
    row = dict(job["record"])
    if job.get("episode"):
        series_key = identity(row)
        title = row.get("title") or row.get("name") or "Series"
        row.update(title=f"{title} · {job['episode']}", catalog_id=f"episode:{series_key}:{job['episode']}")
    return row


async def mark_after_credits(collection, job, user):
    row = history_title(job)
    key = state_key(user, "history", identity(row))
    result = await upsert(collection, key, {"$setOnInsert": {
        "title": row, "owner": user, "bucket": "history", "updated": datetime.now(UTC),
    }})
    return result.upserted_id is not None


async def save_followup(collection, poll, record, guild_id, event_id, ends, episode):
    await upsert(collection, f"after:{event_id}", {"$setOnInsert": {
        "kind": "after_credits", "guild": str(guild_id), "channel": poll.get("channel", poll["_id"]),
        "event_id": str(event_id), "host": poll["host"], "ends": ends, "due": ends,
        "record": record, "episode": episode,
    }})


class AfterCreditsButton(discord.ui.DynamicItem[discord.ui.Button],
                         template=r"movie-night:after:(?P<event>[0-9]+):(?P<rating>[0-5])"):
    def __init__(self, event_id, rating=0):
        label = f"{rating} / 5" if rating else "Mark watched"
        super().__init__(discord.ui.Button(
            label=label, style=discord.ButtonStyle.primary,
            custom_id=f"movie-night:after:{event_id}:{rating}",
        ))
        self.event_id, self.rating = event_id, rating

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["event"], int(match["rating"]))

    async def callback(self, interaction):
        private = interaction.guild_id is None
        await interaction.response.defer(ephemeral=not private, thinking=True)
        user = str(interaction.user.id)
        try:
            job = await interaction.client.nights.find_one({"_id": f"after:{self.event_id}", "posted": True})
            if not job or (not self.rating and str(interaction.channel_id) != job["channel"]):
                raise InputError("This watch prompt is no longer available here.")
            history = interaction.client.personal
            row = history_title(job)
            if self.rating:
                if not private:
                    raise InputError("Use the rating buttons in your DM.")
                result = await history.update_one(
                    {"_id": state_key(user, "history", identity(row)), "owner": user, "bucket": "history"},
                    {"$set": {"viewing_rating": self.rating}},
                )
                if not result.matched_count:
                    raise InputError("Mark the title watched before rating it.")
                message = f"Saved your rating of {self.rating}/5."
            elif await mark_after_credits(history, job, user):
                view = discord.ui.View(timeout=None)
                for rating in range(1, 6):
                    view.add_item(AfterCreditsButton(self.event_id, rating))
                try:
                    await interaction.user.send(f"Rate {card(row)} if you'd like.", view=view)
                    message = "Logged in your viewing history. Check your DMs if you'd like to rate it."
                except discord.HTTPException:
                    message = "Logged in your viewing history. You can rate it with !history rate in a DM."
            else:
                message = "This title is already in your viewing history."
        except InputError as error:
            message = str(error)
        except PyMongoError:
            message = "The movie database is unavailable. Please try again later."
        await interaction.followup.send(message, ephemeral=not private)


async def process_followups(bot, next_button, *, now=None):
    now = now or datetime.now(UTC)
    for _ in range(20):
        job = await bot.nights.find_one_and_update(
            {"kind": "after_credits", "due": {"$lte": now},
             "posted": {"$ne": True}, "canceled": {"$ne": True}},
            {"$set": {"due": now + timedelta(minutes=5)}}, sort=[("due", 1)],
            return_document=ReturnDocument.AFTER,
        )
        if not job:
            return
        try:
            guild = bot.get_guild(int(job["guild"]))
            if guild is None:
                continue
            event = await guild.fetch_scheduled_event(int(job["event_id"]))
            if event.status is discord.EventStatus.cancelled:
                await bot.nights.update_one({"_id": job["_id"]}, {"$set": {"canceled": True}})
                continue
            if event.status is discord.EventStatus.active:
                continue
            channel = bot.get_partial_messageable(int(job["channel"]))
            view = discord.ui.View(timeout=None)
            view.add_item(AfterCreditsButton(job["event_id"]))
            following = next_episode(job.get("episode"))
            if following:
                view.add_item(next_button(job["event_id"], following))
            await channel.send(f"**After the credits** · {card(history_title(job))}\nWatched it? Add it to your private history.", view=view)
        except discord.NotFound:
            await bot.nights.update_one({"_id": job["_id"]}, {"$set": {"canceled": True}})
        except (discord.HTTPException, OSError, TimeoutError) as error:
            LOGGER.warning("Movie-night follow-up failed: %s", type(error).__name__)
        else:
            await bot.nights.update_one({"_id": job["_id"]}, {"$set": {"posted": True}})
