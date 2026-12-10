"""Deterministic ranking and recommendation commands for the shared catalog."""

import shlex
from collections import Counter, defaultdict

from discord.ext import commands

from catalog import SELECTOR, card, identity, normalize, numeric_rating, positive_int, strings, text, year
from messages import InputError, send_chunks
from tracking import send_watchlist_pick, state_key, upsert, viewing_rating

TASTE_FIELDS = {"genre": 3, "director": 4, "language": 2, "era": 2}
CATALOG_FILTERS = {*TASTE_FIELDS, "runtime", "type"}
FILTER_FIELDS = {*CATALOG_FILTERS, "limit", "diversity", "discovery"}


def parse_options(query, allowed):
    try:
        tokens = shlex.split(query)
    except ValueError as error:
        raise InputError("Close any quotes around values with spaces.") from error
    options = {}
    for token in tokens:
        key, sep, value = token.partition("=")
        key, value = normalize(key), normalize(value)
        if not sep or key not in allowed or not value or key in options:
            raise InputError(f"Use each option once as key=value. Options: {', '.join(sorted(allowed))}.")
        options[key] = value
    for key, lower, upper in (("runtime", 1, 1440), ("limit", 1, 10), ("page", 1, 999)):
        if key in options:
            value = options[key]
            if not value.isascii() or not value.isdecimal() or len(value) > 4 or not lower <= int(value) <= upper:
                raise InputError(f"{key} must be a whole number from {lower} to {upper}.")
            options[key] = int(value)
    if "era" in options:
        value = options["era"].removesuffix("s")
        if len(value) != 4 or year(value) is None or not value.endswith("0"):
            raise InputError("Use a decade such as era=1990s.")
        options["era"] = value
    if "type" in options and options["type"] not in {"movie", "tv"}:
        raise InputError("Use type=movie or type=tv.")
    for key in ("diversity", "discovery", "feedback"):
        if key in options and options[key] not in {"on", "off"}:
            raise InputError(f"Use {key}=on or {key}=off.")
    return options


def features(record):
    release_year = year(record.get("release_year"))
    return {
        "genre": set(map(normalize, strings(record.get("genres")))),
        "director": set(map(normalize, strings(record.get("directors")))),
        "language": {normalize(text(record.get("language")))} - {""},
        "era": {str(release_year // 10 * 10)} if release_year else set(),
    }


def matches_filters(record, tags, options):
    if any(field in options and options[field] not in tags[field] for field in TASTE_FIELDS):
        return False
    duration = positive_int(record.get("runtime"))
    if "runtime" in options and (duration is None or duration > options["runtime"]):
        return False
    return "type" not in options or record.get("media_type", "movie") == options["type"]


def preference_score(tags, prefs):
    weights = [weight for field, weight in TASTE_FIELDS.items() if field in prefs]
    matches = [field for field in TASTE_FIELDS if prefs.get(field) in tags[field]]
    score = sum(TASTE_FIELDS[field] for field in matches) / sum(weights) if weights else 0
    return score, matches


def taste_from_ratings(history):
    totals = defaultdict(list)
    for entry in history:
        rating = viewing_rating(entry.get("viewing_rating"))
        if rating is None:
            continue
        tags = features(entry["title"])
        for field in ("genre", "director"):
            for value in tags[field]:
                totals[field, value].append((rating - 3) / 2)
    return {tag: sum(ratings) / len(ratings) for tag, ratings in totals.items()}


def feedback_adjustment(tags, feedback):
    matches = sorted(
        (score, field, value)
        for (field, value), score in feedback.items()
        if value in tags[field]
    )
    if not matches:
        return 0, None
    score = sum(item[0] for item in matches) / len(matches)
    if score > 0:
        _, field, value = matches[-1]
        return 0.8 * score, f"shares {field} {value} with titles you rated higher"
    if score < 0:
        _, field, value = matches[0]
        return 0.8 * score, f"shares {field} {value} with titles you rated lower"
    return 0, None


def rank(records, profiles, options=None, *, seen=(), familiar_genres=(), saved=(), feedback=None):
    options = options or {}
    familiar_genres, seen, saved = set(familiar_genres), set(seen), set(saved)
    candidates = {}
    for record in records:
        key = identity(record)
        if key == "name:" or key in seen or key in candidates:
            continue
        tags = features(record)
        if not matches_filters(record, tags, options):
            continue

        votes = [preference_score(tags, profile) for profile in profiles]
        scores = [score for score, _ in votes]
        rating = numeric_rating(record.get("rating")) or 0
        # Mean preference fit rewards consensus; the minimum gives underserved voters a say.
        score = (sum(scores) / len(scores) + min(scores)) * 2 if scores else 0
        reasons = []
        if len(votes) > 1:
            reasons.append(f"matches {sum(bool(fields) for _, fields in votes)}/{len(votes)} ballots")
        elif len(votes) == 1:
            reasons.extend(f"preferred {field} {profiles[0][field]}" for field in votes[0][1])
        if key in saved:
            score += 0.35
            reasons.append("on your watchlist")
        new_genres = tags["genre"] - familiar_genres
        if options.get("discovery") == "on" and familiar_genres and new_genres:
            score += 1.25
            reasons.append(f"discovery: {', '.join(sorted(new_genres))}")
        if feedback and options.get("feedback") != "off":
            adjustment, explanation = feedback_adjustment(tags, feedback)
            score += adjustment
            if explanation:
                reasons.append(explanation)
        candidates[key] = (record, tags["genre"], score, rating, reasons)

    chosen = []
    represented = Counter()
    while candidates and len(chosen) < options.get("limit", 5):
        def order(key):
            record, genres, score, rating, _ = candidates[key]
            penalty = max((represented[genre] for genre in genres), default=0)
            if options.get("diversity") != "on":
                penalty = 0
            return (-score + 0.75 * penalty, -rating, normalize(card(record)), key)

        key = min(candidates, key=order)
        record, genres, _, rating, reasons = candidates.pop(key)
        if options.get("diversity") == "on" and genres and represented and genres.isdisjoint(represented):
            reasons.append("adds genre variety")
        represented.update(genres)
        if not reasons:
            reasons.append(f"catalog rating {rating:g}/10" if rating else "eligible catalog title")
        chosen.append((record, reasons))
    return chosen


async def catalog_rows(bot):
    async with bot.movies.find() as cursor:
        rows = [record async for record in cursor]
    rows.extend(bot.local_catalog.records.values())
    return rows


async def show(ctx, ranked):
    if not ranked:
        await ctx.send("No eligible titles. Try loosening filters or adding titles with !addmovie.")
        return
    lines = []
    for record, reasons in ranked:
        key = identity(record)
        selector = f" · {key}" if SELECTOR.fullmatch(key) else ""
        lines.append(f"- {card(record)}{selector} · {'; '.join(reasons)}")
    await send_chunks(ctx, "\n".join(lines))


@commands.command()
@commands.dm_only()
async def preferences(ctx, *, query: str = ""):
    """In a DM, view, replace or clear taste settings. Example: !preferences genre=drama language=en."""
    owner = str(ctx.author.id)
    key = state_key(owner, "preferences")
    collection = ctx.bot.personal
    if not query:
        row = await collection.find_one({"_id": key})
        options = row.get("options") if row else None
        if not isinstance(options, dict) or not options:
            await ctx.send("No preferences saved. Try !preferences genre=drama language=en.")
            return
        await ctx.send("Your preferences · " + ", ".join(f"{k}={v}" for k, v in options.items()))
    elif query.casefold() == "clear":
        await collection.delete_one({"_id": key})
        await ctx.send("Cleared your preferences.")
    else:
        options = parse_options(query, TASTE_FIELDS)
        if not options:
            raise InputError("Supply at least one preference or use !preferences clear.")
        await upsert(collection, key, {"$set": {"owner": owner, "bucket": "preferences", "options": options}})
        await ctx.send("Saved your preferences. Try !recommend.")


@commands.command()
@commands.dm_only()
async def recommend(ctx, *, query: str = ""):
    """In a DM, rank unwatched titles. Options: genre, director, era, language, runtime, type, limit, diversity, discovery, feedback."""
    options = parse_options(query, {*FILTER_FIELDS, "feedback"})
    owner = str(ctx.author.id)
    collection = ctx.bot.personal
    async with collection.find({"owner": owner}) as cursor:
        rows = [row async for row in cursor]
    profile, seen, saved, familiar, history = {}, set(), set(), set(), []
    for row in rows:
        bucket = row.get("bucket")
        title = row.get("title")
        if bucket == "preferences" and isinstance(row.get("options"), dict):
            for field, value in row["options"].items():
                if field in TASTE_FIELDS and isinstance(value, str):
                    profile[field] = value
        elif bucket == "history" and isinstance(title, dict):
            history.append(row)
            seen.add(identity(title))
            familiar.update(features(title)["genre"])
        elif bucket == "watchlist" and isinstance(title, dict):
            saved.add(identity(title))
    if not familiar and profile.get("genre"):
        familiar.add(profile["genre"])
    await show(ctx, rank(
        await catalog_rows(ctx.bot), [profile], options, seen=seen,
        familiar_genres=familiar, saved=saved, feedback=taste_from_ratings(history),
    ))


async def group_picks(bot, query, *, max_choices=10):
    ballot_text, _, filter_text = query.partition(" -- ")
    ballots = ballot_text.split("|")
    if not 2 <= len(ballots) <= 8:
        raise InputError("Provide 2–8 ballots, such as genre=drama | genre=comedy -- runtime=110 diversity=on.")
    profiles = [parse_options(ballot, TASTE_FIELDS) for ballot in ballots]
    if any(not profile for profile in profiles):
        raise InputError("Add at least one preference to each ballot.")
    options = parse_options(filter_text, FILTER_FIELDS)
    options["limit"] = min(options.get("limit", 5), max_choices)
    familiar = {profile["genre"] for profile in profiles if "genre" in profile}
    return rank(await catalog_rows(bot), profiles, options, familiar_genres=familiar)


@commands.command()
async def groupwatch(ctx, *, query: str):
    """Rank titles for 2–8 opt-in ballots separated by |. Add shared filters after --."""
    await show(ctx, await group_picks(ctx.bot, query))


@commands.command(name="start")
async def start_here(ctx):
    """Get started with MovieBot."""
    await ctx.send(
        "Use !addmovie <title> to save a title to the shared list. If asked to choose, "
        "repeat the command with the catalog ID. Use !search or !randommovie to explore.\n"
        "DM me for !watchlist, !history, !preferences and !recommend. "
        "For a group pick, use !groupwatch or open a vote with !movienight. Type !help for command details."
    )


@commands.command()
@commands.dm_only()
async def pick(ctx, *, query: str = ""):
    """Pick an unwatched title from your watchlist. Example: !pick runtime=90."""
    runtime = parse_options(query, {"runtime"}).get("runtime", 90)
    await send_watchlist_pick(ctx, ctx.bot, str(ctx.author.id), runtime)
