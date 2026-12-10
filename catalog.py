"""Title identities and optional metadata providers."""

import json
import math
import re
import unicodedata
from pathlib import Path

import aiohttp

from messages import InputError

TMDB_API = "https://api.themoviedb.org/3"
SELECTOR = re.compile(r"(tmdb|local):(movie|tv):([1-9][0-9]{0,11})")
TITLE_QUERY = re.compile(r"(.+?)(?:\s+\(([0-9]{4})\))?(?:\s+\[(movie|tv)\])?", re.I)


class MetadataError(Exception):
    """A metadata provider could not finish the lookup."""


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def strings(values):
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(v.strip() for v in values if isinstance(v, str) and v.strip()))


def text(value, default="", limit=200):
    if isinstance(value, str) and value.strip():
        return value.strip()[:limit]
    return default


def positive_int(value):
    return value if type(value) is int and value > 0 else None


def year(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}(?:-.*)?", value):
        value = int(value[:4])
    return value if type(value) is int and 1000 <= value <= 9999 else None


def numeric_rating(value):
    if type(value) in (float, int) and 0 <= value <= 10 and math.isfinite(value):
        return value
    return None


def card(doc):
    title = text(doc.get("title"), text(doc.get("name"), "Untitled"))
    release_year = year(doc.get("release_year"))
    kind = doc.get("media_type") if doc.get("media_type") in ("movie", "tv") else "movie"
    return f"{title} ({release_year or 'year unknown'}, {kind})"


def identity(doc):
    key = doc.get("catalog_id")
    if isinstance(key, str) and key:
        return key
    if positive_int(doc.get("tmdb_id")):
        return f"tmdb:movie:{doc['tmdb_id']}"
    for label in (doc.get("name"), doc.get("title")):
        if isinstance(label, str) and normalize(label):
            return f"name:{normalize(label)}"
    return "name:"


def parse_title(query):
    match = TITLE_QUERY.fullmatch(query.strip())
    if not match:
        raise InputError("Provide a title, optionally followed by (year) and [movie] or [tv].")
    title, release_year, kind = match.groups()
    return title, year(release_year), kind.lower() if kind else None


def exact_matches(records, title, release_year, kind):
    matches = {}
    for record in records:
        if release_year and year(record.get("release_year")) != release_year:
            continue
        if kind and record.get("media_type", "movie") != kind:
            continue
        labels = [record.get("name"), record.get("title"), *strings(record.get("aliases"))]
        if any(isinstance(label, str) and normalize(label) == normalize(title) for label in labels):
            matches.setdefault(identity(record), record)
    return list(matches.values())


class LocalCatalog:
    def __init__(self, path=None):
        self.records = {}
        if path:
            with Path(path).open(encoding="utf-8") as source:
                rows = json.load(source)
            if not isinstance(rows, list):
                raise ValueError("The local catalog must contain a JSON array.")
            for row in rows:
                key = row.get("catalog_id") if isinstance(row, dict) else None
                if not isinstance(key, str) or not SELECTOR.fullmatch(key) or not key.startswith("local:"):
                    raise ValueError("Each local record needs a local:movie:ID or local:tv:ID.")
                title = text(row.get("title"))
                if not title or key in self.records:
                    raise ValueError(f"Missing title or duplicate local ID: {key}")
                self.records[key] = {
                    "catalog_id": key, "media_type": key.split(":")[1],
                    "title": title, "aliases": strings(row.get("aliases")),
                    "release_year": year(row.get("release_year")),
                    "genres": strings(row.get("genres")), "directors": strings(row.get("directors")),
                    "language": text(row.get("language"), limit=40),
                    "runtime": positive_int(row.get("runtime")), "rating": numeric_rating(row.get("rating")),
                }

    async def search(self, title, release_year=None, kind=None):
        records = list(self.records.values())
        matches = exact_matches(records, title, release_year, kind)
        if not matches:
            matches = [
                row for row in records
                if (not release_year or row["release_year"] == release_year)
                and (not kind or row["media_type"] == kind)
                and normalize(title) in normalize(row["title"])
            ]
        return matches, True

    async def details(self, key):
        return self.records.get(key)


class TMDBCatalog:
    def __init__(self, session, api_key):
        self.session = session
        self.api_key = api_key

    async def request(self, path, **params):
        try:
            async with self.session.get(f"{TMDB_API}/{path}", params={**params, "api_key": self.api_key}) as response:
                if response.status == 404:
                    return None
                response.raise_for_status()
                data = await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as error:
            raise MetadataError from error
        if not isinstance(data, dict):
            raise MetadataError
        return data

    @staticmethod
    def record(data, kind):
        if not isinstance(data, dict):
            return None
        label, date = ("title", "release_date") if kind == "movie" else ("name", "first_air_date")
        title = text(data.get(label))
        tmdb_id = positive_int(data.get("id"))
        if not title or tmdb_id is None or tmdb_id >= 10**12:
            return None
        return {
            "catalog_id": f"tmdb:{kind}:{tmdb_id}", "media_type": kind,
            "tmdb_id": tmdb_id, "title": title,
            "release_year": year(data.get(date)), "rating": numeric_rating(data.get("vote_average")),
            "language": text(data.get("original_language"), limit=40),
            "aliases": strings([data.get(f"original_{label}")]),
        }

    async def search(self, title, release_year=None, kind=None):
        path = f"search/{kind or 'multi'}"
        params = {"query": title, "include_adult": "false"}
        if release_year and kind:
            field = "primary_release_year" if kind == "movie" else "first_air_date_year"
            params[field] = release_year
        data = await self.request(path, **params)
        if data is None or not isinstance(data.get("results"), list):
            raise MetadataError
        records = []
        for row in data["results"]:
            if not isinstance(row, dict):
                raise MetadataError
            media_type = kind or row.get("media_type")
            if media_type in ("movie", "tv"):
                record = self.record(row, media_type)
                if record is None:
                    raise MetadataError
                if not release_year or record["release_year"] == release_year:
                    records.append(record)
        valid_page_count = type(data.get("total_pages")) is int and 0 <= data["total_pages"] <= 1
        return records, valid_page_count

    async def details(self, key):
        _, kind, tmdb_id = key.split(":")
        data = await self.request(f"{kind}/{tmdb_id}", append_to_response="credits")
        if data is None:
            return None
        record = self.record(data, kind)
        if record is None or record["catalog_id"] != key:
            raise MetadataError
        genres = data.get("genres")
        credits = data.get("credits")
        crew = credits.get("crew") if isinstance(credits, dict) else None
        runtimes = data.get("episode_run_time")
        episode_runtime = next((v for v in runtimes if positive_int(v)), None) if isinstance(runtimes, list) else None
        record.update(
            genres=strings([row.get("name") for row in genres if isinstance(row, dict)]) if isinstance(genres, list) else [],
            directors=strings([
                row.get("name") for row in crew
                if isinstance(row, dict) and row.get("job") == "Director"
            ]) if isinstance(crew, list) else [],
            runtime=positive_int(data.get("runtime")) if kind == "movie" else episode_runtime,
        )
        return record
