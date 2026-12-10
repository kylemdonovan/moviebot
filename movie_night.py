"""Channel-scoped movie-night polls with persistent Discord buttons."""

import logging
from collections import Counter
from types import SimpleNamespace
from uuid import uuid4

import discord
from discord.ext import commands
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from catalog import SELECTOR, card, identity, text
from messages import InputError, send_chunks
from movie_events import MovieNightScheduleButton, event_url, winner_index
from recommendations import catalog_rows, features, group_picks, rank
from showtimes import ShowtimeButton, show_availability
from tracking import saved_title

LOGGER = logging.getLogger(__name__)
MAX_CHOICES = 5
USAGE = (
    "Use `!movienight` for the button menu. Use `!movienight open <title> | <title>` or "
    "`!movienight suggest genre=drama | genre=comedy` to start a vote. "
    "Use `!movienight status` to show the poll and `!movienight close` to tally it."
)


def title_snapshot(row):
    return {key: value for key, value in row.items() if key != "_id"}


def choice_label(row):
    key = identity(row)
    label = card(row)
    return f"{label} · {key}" if SELECTOR.fullmatch(key) else label


async def open_poll(collection, channel, host, records, *, nomination_limit=None):
    entries = {identity(row): title_snapshot(row) for row in records}
    choices = [choice_label(row) for row in entries.values()]
    if nomination_limit is None and not 2 <= len(choices) <= MAX_CHOICES:
        raise InputError("A movie night needs 2–5 distinct titles. Add titles or loosen the filters.")
    poll = {
        "_id": channel, "token": uuid4().hex, "host": host,
        "open": True, "choices": choices, "votes": {}, "choice_keys": list(entries),
        "records": list(entries.values()),
        "event_titles": [text(row.get("title"), text(row.get("name"), "Movie night")) for row in entries.values()],
    }
    if nomination_limit is not None:
        poll["phase"] = "nominations"
        poll["nomination_limit"] = nomination_limit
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
        {"_id": channel, "token": token, "open": True, "phase": {"$ne": "nominations"},
         f"choices.{choice - 1}": {"$exists": True}},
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


class MovieNightSetupButton(discord.ui.DynamicItem[discord.ui.Button],
                            template=r"movie-night:start"):
    def __init__(self):
        super().__init__(discord.ui.Button(
            label="Plan a movie night", style=discord.ButtonStyle.primary,
            custom_id="movie-night:start",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls()

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            rows = await catalog_rows(interaction.client)
        except PyMongoError as error:
            LOGGER.warning("Movie night setup failed: %s", type(error).__name__)
            await interaction.edit_original_response(content="The movie database is unavailable. Please try again later.")
            return
        if len({identity(row) for row in rows} - {"name:"}) < 2:
            await interaction.edit_original_response(content="Add at least two catalog titles before starting a poll.")
            return
        await interaction.edit_original_response(
            content=(
                "**Plan a movie night**\n"
                "Choose the group's favorite genres, a runtime cap, and the number of picks. "
                "With no genre selected, picks come from the whole catalog."
            ),
            view=MovieNightPlanner(rows),
        )


class PlannerSelect(discord.ui.Select):
    def __init__(self, setting, **kwargs):
        super().__init__(**kwargs)
        self.setting = setting

    async def callback(self, interaction):
        for option in self.options:
            option.default = option.value in self.values
        await interaction.response.edit_message(view=self.view)


class MovieNightPlanner(discord.ui.View):
    def __init__(self, rows):
        super().__init__(timeout=600)
        counts = Counter(genre for row in rows for genre in features(row)["genre"])
        genres = sorted(counts, key=lambda genre: (-counts[genre], genre))[:25]
        if genres:
            self.add_item(PlannerSelect(
                "genres", row=0, placeholder="Preferred genres (optional)",
                min_values=0, max_values=min(8, len(genres)),
                options=[
                    discord.SelectOption(label=genre.title()[:100], value=str(index))
                    for index, genre in enumerate(genres)
                ],
            ))
        self.genres = genres
        self.add_item(PlannerSelect(
            "runtime", row=1, placeholder="Maximum runtime",
            options=[discord.SelectOption(label="Any runtime", value="any", default=True)]
            + [discord.SelectOption(label=f"{minutes} minutes", value=str(minutes))
               for minutes in (60, 90, 110, 120, 150)],
        ))
        self.add_item(PlannerSelect(
            "limit", row=2, placeholder="Number of picks",
            options=[discord.SelectOption(label=f"{number} picks", value=str(number), default=number == 3)
                     for number in range(2, MAX_CHOICES + 1)],
        ))

    def selections(self):
        profiles = []
        options = {}
        for item in self.children:
            if not isinstance(item, PlannerSelect):
                continue
            values = [option.value for option in item.options if option.default]
            if item.setting == "genres":
                profiles = [{"genre": self.genres[int(value)]} for value in values]
            elif values and values[0] != "any":
                options[item.setting] = int(values[0])
        return profiles, options

    @discord.ui.button(label="Post voting poll", style=discord.ButtonStyle.primary, row=3)
    async def post(self, interaction, button):
        await self.publish(interaction, nominate=False)

    @discord.ui.button(label="Open nominations", style=discord.ButtonStyle.secondary, row=3)
    async def nominations(self, interaction, button):
        await self.publish(interaction, nominate=True)

    async def publish(self, interaction, *, nominate):
        profiles, options = self.selections()
        limit = options["limit"]
        if nominate:
            options["limit"] = max(1, limit - 2)
        await interaction.response.defer()
        try:
            rows = await catalog_rows(interaction.client)
            picks = rank(rows, profiles, options)
            poll = await open_poll(
                interaction.client.nights, str(interaction.channel_id),
                str(interaction.user.id), [row for row, _ in picks],
                nomination_limit=limit if nominate else None,
            )
        except InputError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        except PyMongoError as error:
            LOGGER.warning("Movie night creation failed: %s", type(error).__name__)
            await interaction.followup.send("The movie database is unavailable. Please try again later.", ephemeral=True)
            return
        try:
            await show_poll(interaction.channel, poll)
        except discord.HTTPException:
            await interaction.edit_original_response(
                content="The poll was saved but could not be posted. Use !movienight status to show it.", view=None,
            )
        else:
            message = "Nominations are open." if nominate else "The voting poll is posted in this channel."
            await interaction.edit_original_response(content=message, view=None)
        self.stop()


async def add_nomination(collection, channel, token, row):
    key = identity(row)
    # Match against the current capacity and all existing IDs inside the atomic write.
    result = await collection.update_one(
        {"_id": channel, "token": token, "phase": "nominations", "choice_keys": {"$ne": key},
         "$expr": {"$lt": [{"$size": "$choices"}, "$nomination_limit"]}},
        {"$push": {
            "choices": choice_label(row), "choice_keys": key, "records": title_snapshot(row),
            "event_titles": text(row.get("title"), text(row.get("name"), "Movie night")),
        }},
    )
    return bool(result.modified_count)


class NominateTitle(discord.ui.Modal, title="Nominate a title"):
    selector = discord.ui.TextInput(label="Saved title or catalog ID", max_length=200)

    def __init__(self, token):
        super().__init__(timeout=600)
        self.token = token

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            row = await saved_title(SimpleNamespace(bot=interaction.client), self.selector.value.strip())
            added = await add_nomination(
                interaction.client.nights, str(interaction.channel_id), self.token, row,
            )
            message = f"Nominated {card(row)}." if added else "That title is already listed, or nominations are full or closed."
        except InputError as error:
            message = str(error)
        except PyMongoError:
            message = "The movie database is unavailable. Please try again later."
        await interaction.followup.send(message, ephemeral=True)


class MovieNightNominationButton(discord.ui.DynamicItem[discord.ui.Button],
                                 template=r"movie-night:nom:(?P<action>add|start|cancel):(?P<token>[0-9a-f]{32})"):
    def __init__(self, token, action):
        labels = {"add": "Nominate a title", "start": "Start voting", "cancel": "Cancel nominations"}
        super().__init__(discord.ui.Button(label=labels[action], custom_id=f"movie-night:nom:{action}:{token}"))
        self.token, self.action = token, action

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["token"], match["action"])

    async def callback(self, interaction):
        if self.action == "add":
            await interaction.response.send_modal(NominateTitle(self.token))
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        collection = interaction.client.nights
        query = {"_id": str(interaction.channel_id), "token": self.token, "phase": "nominations"}
        if not interaction.permissions.manage_messages:
            query["host"] = str(interaction.user.id)
        try:
            if self.action == "cancel":
                result = await collection.delete_one(query)
                message = "Nominations canceled." if result.deleted_count else "The host or a moderator can cancel open nominations."
            else:
                poll = await collection.find_one_and_update(
                    {**query, "choices.1": {"$exists": True}},
                    {"$unset": {"phase": "", "nomination_limit": ""}}, return_document=ReturnDocument.AFTER,
                )
                if poll:
                    await show_poll(interaction.channel, poll)
                    message = "Voting is open."
                else:
                    message = "The host or a moderator can start open nominations once there are two choices."
        except PyMongoError:
            message = "The movie database is unavailable. Please try again later."
        except discord.HTTPException:
            message = "Voting was saved but could not be posted. Use !movienight status to show it."
        await interaction.followup.send(message, ephemeral=True)


async def finish_poll(collection, poll, user, can_moderate):
    if poll.get("phase") == "nominations":
        raise InputError("Start voting or cancel nominations from the nomination buttons.")
    if poll["host"] != user and not can_moderate:
        raise InputError("Only the host or someone with Manage Messages can close this poll.")
    if not poll["open"]:
        return poll
    closed = await close_poll(collection, poll)
    if closed is None:
        raise InputError("This poll has already closed. Use !movienight status for the result.")
    return closed


class MovieNightCloseButton(discord.ui.DynamicItem[discord.ui.Button],
                            template=r"movie-night:close:(?P<token>[0-9a-f]{32})"):
    def __init__(self, token):
        super().__init__(discord.ui.Button(
            label="Close voting", style=discord.ButtonStyle.secondary,
            custom_id=f"movie-night:close:{token}",
        ), row=1)
        self.token = token

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["token"])

    async def callback(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        collection = interaction.client.nights
        try:
            poll = await collection.find_one({"_id": str(interaction.channel_id), "token": self.token, "open": True})
            if poll is None:
                raise InputError("This poll has closed or been replaced.")
            result = await finish_poll(collection, poll, str(interaction.user.id), interaction.permissions.manage_messages)
        except InputError as error:
            message = str(error)
        except PyMongoError as error:
            LOGGER.warning("Movie night close failed: %s", type(error).__name__)
            message = "The movie database is unavailable. Please try again later."
        else:
            try:
                await show_poll(interaction.channel, result)
            except discord.HTTPException:
                message = "Voting closed. Use !movienight status to see the result."
            else:
                message = "Voting closed and results posted."
        await interaction.followup.send(message, ephemeral=True)


async def show_poll(ctx, poll):
    choices = poll["choices"]
    if poll.get("phase") == "nominations":
        view = discord.ui.View(timeout=None)
        for action in ("add", "start", "cancel"):
            view.add_item(MovieNightNominationButton(poll["token"], action))
        listing = "\n".join(f"- {label}" for label in choices) or "No titles yet."
        slots = poll["nomination_limit"] - len(choices)
        await ctx.send(f"**Movie night · nominations open**\n{listing}\n{slots} slots left.", view=view)
        return
    if poll["open"]:
        view = discord.ui.View(timeout=None)
        for number in range(1, len(choices) + 1):
            view.add_item(MovieNightButton(poll["token"], number))
        view.add_item(MovieNightCloseButton(poll["token"]))
        options = "\n".join(f"{number}. {name}" for number, name in enumerate(choices, 1))
        await ctx.send(f"**Movie night · voting open**\n{options}\nChoose a button to vote or change your pick.", view=view)
        return

    if poll.get("availability") and not poll.get("event", {}).get("id"):
        await show_availability(ctx, poll)
        return
    counts = poll["counts"]
    highest = max(counts)
    if highest == 0:
        headline = "Movie night closed with no votes."
    else:
        leaders = [name for name, count in zip(choices, counts) if count == highest]
        headline = f"Winner · {leaders[0]}" if len(leaders) == 1 else f"Tie · {' / '.join(leaders)}"
    tally = "\n".join(f"{count} · {name}" for name, count in zip(choices, counts))
    if winner_index(poll) is not None and poll.get("token"):
        view = discord.ui.View(timeout=None)
        event_id = poll.get("event", {}).get("id")
        if event_id:
            view.add_item(discord.ui.Button(label="View Discord event", url=event_url(ctx.guild, event_id)))
        else:
            view.add_item(MovieNightScheduleButton(poll["token"]))
            view.add_item(ShowtimeButton(poll["token"], "plan"))
        await ctx.send(f"**{headline}**\n{tally}", view=view)
        return
    # The tally and tie headline can repeat all five long titles in one result.
    await send_chunks(ctx, f"**{headline}**\n{tally}")


@commands.command(name="movienight")
@commands.guild_only()
async def movie_night(ctx, action: str = "menu", *, query: str = ""):
    """Open, suggest, view, vote in, or close a movie-night poll. Use !movienight to open the planner."""
    action = action.casefold()
    collection = ctx.bot.nights
    channel = str(ctx.channel.id)
    user = str(ctx.author.id)
    if action == "menu" and not query:
        view = discord.ui.View(timeout=None)
        view.add_item(MovieNightSetupButton())
        await ctx.send("**Movie night**\nBuild a poll from the catalog.", view=view)
        return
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
        await show_poll(ctx, await finish_poll(collection, poll, user, ctx.permissions.manage_messages))
