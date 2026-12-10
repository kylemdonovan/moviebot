"""Browse the saved and local catalogs without requesting external metadata."""

from discord.ext import commands

from catalog import SELECTOR, card, identity, normalize, numeric_rating, positive_int, strings, text
from messages import InputError, send_chunks
from recommendations import CATALOG_FILTERS, catalog_rows, features, matches_filters, parse_options
from tracking import saved_title

PAGE_SIZE = 8


def search_catalog(records, query, options):
    matches = {}
    key_query = normalize(query)
    for record in records:
        key = identity(record)
        if key == "name:" or key in matches:
            continue
        labels = {normalize(label) for label in strings([
            record.get("title"), record.get("name"), *strings(record.get("aliases")),
        ])}
        if key_query and key_query != key and not any(key_query in label for label in labels):
            continue
        if not matches_filters(record, features(record), options):
            continue
        priority = 0 if key_query in labels or key_query == key else 1
        matches[key] = (priority, normalize(card(record)), key, record)
    return [row[3] for row in sorted(matches.values())]


def title_line(record):
    key = identity(record)
    return f"{card(record)} · {key}" if SELECTOR.fullmatch(key) else card(record)


@commands.command(name="search")
async def search_titles(ctx, *, query: str = ""):
    """Browse titles by title/alias and filters. Example: !search signal -- type=tv"""
    title, sep, filters = query.partition(" -- ")
    if title.startswith("-- "):
        title, sep, filters = "", "--", title[3:]
    if len(title) > 200:
        raise InputError("Search for a title or alias of up to 200 characters.")
    options = parse_options(filters if sep else "", {*CATALOG_FILTERS, "page"})
    page = options.pop("page", 1)
    results = search_catalog(await catalog_rows(ctx.bot), title, options)
    if not results:
        await ctx.send("No catalog matches. Try a shorter title or fewer filters.")
        return
    start = (page - 1) * PAGE_SIZE
    pages = (len(results) + PAGE_SIZE - 1) // PAGE_SIZE
    if start >= len(results):
        await ctx.send(f"Results have {pages} pages. Use page=1 through page={pages} after --.")
        return
    lines = [f"**Catalog matches · page {page}/{pages} ({len(results)} matches)**"]
    lines.extend(f"- {title_line(row)}" for row in results[start:start + PAGE_SIZE])
    await send_chunks(ctx, "\n".join(lines))


@commands.command(name="title")
async def show_title(ctx, *, query: str):
    """Show metadata for a saved title, exact title and year, or catalog ID."""
    record = await saved_title(ctx, query)
    details = [
        ("Genres", ", ".join(strings(record.get("genres")))),
        ("Directors", ", ".join(strings(record.get("directors")))),
        ("Original language", text(record.get("language"))),
    ]
    duration = positive_int(record.get("runtime"))
    if duration:
        unit = "min/episode" if record.get("media_type") == "tv" else "min"
        details.append(("Runtime", f"{duration} {unit}"))
    rating = numeric_rating(record.get("rating"))
    if rating is not None:
        details.append(("Catalog rating", f"{rating:g}/10"))
    lines = [f"**{title_line(record)}**"]
    lines.extend(f"{label} · {value}" for label, value in details if value)
    await send_chunks(ctx, "\n".join(lines))
