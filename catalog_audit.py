"""Read-only review of shared catalog identity conflicts."""

import argparse
import asyncio
import json
import os
from collections import defaultdict

from pymongo import AsyncMongoClient
from pymongo.server_api import ServerApi

from catalog import identity, normalize


def review(records):
    by_identity = defaultdict(list)
    by_label = defaultdict(list)
    rows_by_identity = defaultdict(list)
    malformed = []
    for record in records:
        key = identity(record)
        record_id = str(record["_id"])
        if key == "name:":
            malformed.append(record_id)
            continue
        by_identity[key].append(record_id)
        rows_by_identity[key].append(record)
        labels = {normalize(value) for field in ("name", "title")
                  if isinstance(value := record.get(field), str) and value.strip()}
        for label in labels:
            by_label[label].append((key, record_id))
    return {
        "duplicate_identities": {
            key: sorted(ids) for key, ids in sorted(by_identity.items()) if len(ids) > 1
        },
        "proposed_retained_ids": {
            key: str(min(rows, key=lambda row: (
                row["_id"] != key, -sum(row.get(field) is not None for field in (
                    "title", "release_year", "genres", "directors", "runtime", "language", "rating",
                )), str(row["_id"]),
            ))["_id"])
            for key, rows in sorted(rows_by_identity.items()) if len(rows) > 1
        },
        "unresolved_title_collisions": {
            label: sorted({record_id for _, record_id in entries})
            for label, entries in sorted(by_label.items())
            if len({key for key, _ in entries}) > 1 and any(key.startswith("name:") for key, _ in entries)
        },
        "unidentified_records": sorted(malformed),
    }


async def main(database, collection):
    async with AsyncMongoClient(os.environ["MONGODB_URI"], server_api=ServerApi("1"),
                                serverSelectionTimeoutMS=5000) as client:
        async with client[database][f"{collection}.movies"].find(
            {}, {"catalog_id": 1, "tmdb_id": 1, "name": 1, "title": 1, "release_year": 1,
                 "genres": 1, "directors": 1, "runtime": 1, "language": 1, "rating": 1}
        ) as cursor:
            report = review([row async for row in cursor])
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", default=os.environ.get("DATABASE_NAME", "moviebot"))
    parser.add_argument("--collection", default=os.environ.get("COLLECTION_NAME", "watchlist"))
    args = parser.parse_args()
    asyncio.run(main(args.database, args.collection))
