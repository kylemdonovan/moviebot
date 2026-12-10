"""Channel-scoped movie-night polls with persistent Discord buttons."""

import logging
from uuid import uuid4

import discord
from discord.ext import commands
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from catalog import SELECTOR, card, identity
from messages import InputError, send_chunks
from recommendations import group_picks
from tracking import saved_title

LOGGER = logging.getLogger(__name__)
MAX_CHOICES = 5
USAGE = (
    "Use `!movienight open <title> | <title>` or "
    "`!movienight suggest genre=drama | genre=comedy` to start a vote. "
    "Use `!movienight status` to show the poll and `!movienight close` to tally it."
)


async def open_poll(collection, channel, host, records):
    entries = {identity(row): card(row) for row in records}
    choices = [
        f"{label} · {key}" if SELECTOR.fullmatch(key) else label
        for key, label in entries.items()
    ]
    if not 2 <= len(choices) <= MAX_CHOICES:
        raise InputError("A movie night needs 2–5 distinct titles. Add titles or loosen the filters.")
    poll = {
        "_id": channel, "token": uuid4().hex, "host": host,
        "open": True, "choices": choices, "votes": {},
    }
    try:
        await collection.replace_one({"_id": channel, "open": False}, poll, upsert=True)
    except DuplicateKeyError as error:
        if await collection.find_one({"_id": channel}):
            raise InputError("This channel already has a poll. Use !movienight status.") from error
        raise
    return poll


async def record_vote(collection, channel, token, voter, choice):
    # Number and token guard both the choice bounds and races with closing or replacing a poll.
    result = await collection.update_one(
        {"_id": channel, "token": token, "open": True, f"choices.{choice - 1}": {"$exists": True}},
        {"$set": {f"votes.{voter}": choice}},
    )
    return bool(result.matched_count)


async def close_poll(collection, poll):
    # Tally and discard individual votes in the same atomic transition that closes the poll.
    return await collection.find_one_and_update(
        {"_id": poll["_id"], "token": poll["token"], "open": True},
        [
            {"$set": {
                "open": False,
                "counts": {"$map": {
                    "input": {"$range": [1, len(poll["choices"]) + 1]},
                    "as": "choice",
                    "in": {"$size": {"$filter": {
                        "input": {"$objectToArray": "$votes"},
                        "as": "vote",
                        "cond": {"$eq": ["$$vote.v", "$$choice"]},
                    }}},
                }},
            }},
            {"$unset": "votes"},
        ],
        return_document=ReturnDocument.AFTER,
    )


class MovieNightButton(discord.ui.DynamicItem[discord.ui.Button],
                       template=r"movie-night:(?P<token>[0-9a-f]{32}):(?P<choice>[1-5])"):
    def __init__(self, token, choice):
        super().__init__(discord.ui.Button(
            label=f"Vote {choice}", style=discord.ButtonStyle.primary,
            custom_id=f"movie-night:{token}:{choice}",
        ))
        self.token = token
        self.choice = choice

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["token"], int(match["choice"]))

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            voted = await record_vote(
                interaction.client.nights, str(interaction.channel_id),
                self.token, str(interaction.user.id), self.choice,
            )
            message = f"Your vote is set to {self.choice}." if voted else "This poll has closed or been replaced."
        except PyMongoError as error:
            LOGGER.warning("Movie night vote failed: %s", type(error).__name__)
            message = "The movie database is unavailable. Please try again later."
        await interaction.followup.send(message, ephemeral=True)


async def show_poll(ctx, poll):
    choices = poll["choices"]
    if poll["open"]:
        view = discord.ui.View(timeout=None)
        for number in range(1, len(choices) + 1):
            view.add_item(MovieNightButton(poll["token"], number))
        options = "\n".join(f"{number}. {name}" for number, name in enumerate(choices, 1))
        await ctx.send(f"**Movie night · voting open**\n{options}\nChoose a button to vote or change your pick.", view=view)
        return

    counts = poll["counts"]
    highest = max(counts)
    if highest == 0:
        headline = "Movie night closed with no votes."
    else:
        leaders = [name for name, count in zip(choices, counts) if count == highest]
        headline = f"Winner · {leaders[0]}" if len(leaders) == 1 else f"Tie · {' / '.join(leaders)}"
    tally = "\n".join(f"{count} · {name}" for name, count in zip(choices, counts))
    # The tally and tie headline can repeat all five long titles in one result.
    await send_chunks(ctx, f"**{headline}**\n{tally}")


@commands.command(name="movienight")
@commands.guild_only()
async def movie_night(ctx, action: str = "help", *, query: str = ""):
    """Open, suggest, view, vote in, or close a movie-night poll. Use !movienight for usage."""
    action = action.casefold()
    collection = ctx.bot.nights
    channel = str(ctx.channel.id)
    user = str(ctx.author.id)
    if action == "help" and not query:
        await ctx.send(USAGE)
        return
    if action in {"open", "suggest"}:
        if action == "open":
            selectors = [value.strip() for value in query.split("|")]
            if not 2 <= len(selectors) <= MAX_CHOICES or not all(selectors):
                raise InputError("Separate 2–5 catalog titles or IDs with |.")
            records = [await saved_title(ctx, selector) for selector in selectors]
        else:
            records = [row for row, _ in await group_picks(ctx.bot, query, max_choices=MAX_CHOICES)]
        await show_poll(ctx, await open_poll(collection, channel, user, records))
        return

    if action not in {"status", "close", "vote"} or (action != "vote" and query):
        raise InputError(USAGE)
    poll = await collection.find_one({"_id": channel})
    if poll is None:
        raise InputError("There is no movie night in this channel. Use !movienight to get started.")
    if action == "status":
        await show_poll(ctx, poll)
    elif action == "vote":
        if query not in {str(i) for i in range(1, len(poll["choices"]) + 1)}:
            raise InputError("Use !movienight vote followed by an option number from the poll.")
        if not await record_vote(collection, channel, poll["token"], user, int(query)):
            raise InputError("This poll has closed or been replaced. Use !movienight status.")
        await ctx.send(f"Your vote is set to {query}.")
    else:
        if poll["host"] != user and not ctx.permissions.manage_messages:
            raise InputError("Only the host or someone with Manage Messages can close this poll.")
        if not poll["open"]:
            await show_poll(ctx, poll)
            return
        closed = await close_poll(collection, poll)
        if closed is None:
            raise InputError("This poll has already closed. Use !movienight status for the result.")
        await show_poll(ctx, closed)
