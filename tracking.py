"""Personal watchlist and history documents in the configured MongoDB database."""

from datetime import UTC, datetime

from discord.ext import commands
from pymongo.errors import DuplicateKeyError

from catalog import SELECTOR, card, exact_matches, identity, parse_title
from messages import InputError, send_chunks


def state_key(owner, bucket, key=""):
    return f"{owner}:{bucket}:{key}"


async def upsert(collection, key, update):
    try:
        return await collection.update_one({"_id": key}, update, upsert=True)
    except DuplicateKeyError:
        result = await collection.update_one({"_id": key}, update)
        if not result.matched_count:
            raise
        return result


async def saved_title(ctx, query):
    if len(query) > 200:
        raise InputError("Use a title of up to 200 characters or a catalog ID.")
    local = ctx.bot.local_catalog
    if SELECTOR.fullmatch(query):
        filters = [{"catalog_id": query}]
        if query.startswith("tmdb:movie:"):
            filters.append({"catalog_id": None, "tmdb_id": int(query.rsplit(":", 1)[1])})
        record = await ctx.bot.movies.find_one({"$or": filters})
        record = record or local.records.get(query)
        if record:
            return record
    else:
        async with ctx.bot.movies.find() as cursor:
            records = [row async for row in cursor]
        records.extend(local.records.values())
        matches = exact_matches(records, *parse_title(query))
        if len(matches) == 1:
            return matches[0]
        if matches:
            choices = "\n".join(f"- {card(row)} · {identity(row)}" for row in matches[:6])
            raise InputError(f"Choose a catalog ID or add the year and type.\n{choices}")
    raise InputError("Title not found. Check !listmovies or add it with !addmovie first.")


def viewing_rating(value):
    return value if type(value) is int and 1 <= value <= 5 else None


async def find_personal_title(collection, owner, bucket, query):
    if len(query) > 200:
        raise InputError("Use a title of up to 200 characters or a catalog ID.")
    if SELECTOR.fullmatch(query):
        return await collection.find_one({"_id": state_key(owner, bucket, query), "owner": owner, "bucket": bucket})

    async with collection.find({"owner": owner, "bucket": bucket}) as cursor:
        rows = [row async for row in cursor if isinstance(row.get("title"), dict)]
    matches = exact_matches((row["title"] for row in rows), *parse_title(query))
    if len(matches) > 1:
        raise InputError(f"Several entries match. Use the year and type or a catalog ID from !{bucket} list.")
    if matches:
        key = identity(matches[0])
        return next(row for row in rows if identity(row["title"]) == key)
    return None


async def rate_history(ctx, action, query):
    if action == "rate":
        value, _, query = (query or "").partition(" ")
        query = query.strip()
        if value not in {"1", "2", "3", "4", "5"} or not query:
            raise InputError("Use !history rate <1–5> <title or catalog ID>.")
        rating = int(value)
        update = {"$set": {"viewing_rating": rating}}
        success = f"Saved your rating of {rating}/5."
    else:
        if not query:
            raise InputError("Use !history unrate <title or catalog ID>.")
        update = {"$unset": {"viewing_rating": ""}}
        success = "Cleared your rating."

    owner = str(ctx.author.id)
    collection = ctx.bot.personal
    row = await find_personal_title(collection, owner, "history", query)
    result = await collection.update_one(
        {"_id": row["_id"], "owner": owner, "bucket": "history"}, update
    ) if row else None
    await ctx.send(success if result and result.matched_count else "Mark that title watched with !history add first.")


async def modify(ctx, bucket, action, query):
    owner = str(ctx.author.id)
    collection = ctx.bot.personal
    if action == "list" and query is None:
        async with collection.find({"owner": owner, "bucket": bucket}).sort([("updated", -1), ("_id", 1)]).limit(21) as cursor:
            rows = [row async for row in cursor if isinstance(row.get("title"), dict)]
        if not rows:
            await ctx.send(f"Your {bucket} is empty.")
            return
        lines = [f"**Your {bucket}**"]
        for row in rows[:20]:
            title = row["title"]
            when = row.get("updated")
            details = f" · {when.date().isoformat()}" if bucket == "history" and isinstance(when, datetime) else ""
            rating = viewing_rating(row.get("viewing_rating")) if bucket == "history" else None
            if rating is not None:
                details += f" · your rating {rating}/5"
            key = identity(title)
            selector = f" · {key}" if SELECTOR.fullmatch(key) else ""
            lines.append(f"- {card(title)}{selector}{details}")
        if len(rows) > 20:
            lines.append("Showing 20 most recent entries.")
        await send_chunks(ctx, "\n".join(lines))
        return

    if action not in {"add", "remove"} or not query:
        raise InputError(f"Usage: !{bucket} list, !{bucket} add <title>, or !{bucket} remove <title>.")
    if action == "remove":
        # Use the stored snapshot so a removed catalog title remains removable.
        row = await find_personal_title(collection, owner, bucket, query)
        if row is None:
            await ctx.send(f"That title is absent from your {bucket}.")
            return
        result = await collection.delete_one({"_id": row["_id"], "owner": owner, "bucket": bucket})
        message = f"Removed {card(row['title'])} from your {bucket}." if result.deleted_count else f"That title is absent from your {bucket}."
        await ctx.send(message)
        return

    title = dict(await saved_title(ctx, query))
    title.pop("_id", None)
    key = state_key(owner, bucket, identity(title))
    if bucket == "history":
        await upsert(collection, key, {
            "$setOnInsert": {"owner": owner, "bucket": bucket},
            "$set": {"title": title},
            "$currentDate": {"updated": True},
        })
        await ctx.send(f"Recorded {card(title)} in your viewing history.")
    else:
        result = await upsert(collection, key, {"$setOnInsert": {
            "owner": owner, "bucket": bucket, "updated": datetime.now(UTC), "title": title,
        }})
        message = f"Added {card(title)} to your watchlist." if result.upserted_id else f"{card(title)} is already on your watchlist."
        await ctx.send(message)


@commands.command()
@commands.dm_only()
async def watchlist(ctx, action: str = "list", *, query: str = None):
    """In a DM, list, add or remove titles from your personal watchlist."""
    await modify(ctx, "watchlist", action.casefold(), query)


@commands.command()
@commands.dm_only()
async def history(ctx, action: str = "list", *, query: str = None):
    """In a DM, list, add, remove, rate or unrate watched titles."""
    action = action.casefold()
    if action in {"rate", "unrate"}:
        await rate_history(ctx, action, query)
        return
    await modify(ctx, "history", action, query)
